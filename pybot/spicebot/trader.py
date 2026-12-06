"""PLAYING phase: per tick, for every store we own

1. observe what happened (deliveries, units sold, rating change),
2. calibrate the demand curve and estimate rivals' prices,
3. pick tomorrow's price by maximising money + value of the rating change,
4. keep stock flowing with prepaid supplier contracts (cheapest supplier with
   free capacity), cancelling each one right before its overpriced last delivery.
"""
from __future__ import annotations

import logging
import math
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .api import ApiError
from .model import (BLOCK_PRICE, DemandCalibrator, PriceProblem, ZoneView, contract_plan,
                    contract_refund, demand_fraction, unit_cost, willing_units, zone_customers)

if TYPE_CHECKING:
    from .bot import Bot

log = logging.getLogger("spicebot.trade")


@dataclass
class Contract:
    id: int
    supplier_id: int
    store_id: int
    q: int
    price: int
    duration: int
    start_tick: int | None
    end_tick: int
    status: str

    @property
    def submitted(self) -> int:
        return self.end_tick - self.duration


@dataclass
class StoreBook:
    id: int
    name: str
    shelf: int
    inventory: int = 0
    rating: float = 3.0
    inv_at: dict[int, int] = field(default_factory=dict)
    rating_at: dict[int, float] = field(default_factory=dict)
    prices: list[tuple[float, int]] = field(default_factory=list)  # (ack local time, price)
    current_price: int | None = None
    po_est: float | None = None       # rivals' average price, estimated
    pu: int | None = None             # last unconstrained optimal price
    qu: int = 0                       # ... and its sales per tick
    last: dict = field(default_factory=dict)

    def price_for_tick(self, recv_time: float | None) -> int | None:
        """Price in force during a tick, given when that tick's event arrived."""
        if recv_time is None:
            return self.prices[-1][1] if self.prices else None
        chosen = None
        for ack, price in self.prices:
            if ack < recv_time - 0.005:
                chosen = price
        return chosen


@dataclass
class Actions:
    cancels: dict[int, str] = field(default_factory=dict)           # contract id -> reason
    prices: list[tuple[StoreBook, int]] = field(default_factory=list)
    contracts: list[tuple[int, StoreBook, int, int, int]] = field(default_factory=list)  # sup, book, q, price, D


class Trader:
    # Price solver; the simulator's field opponents swap in a scheduled-price variant.
    problem_cls = PriceProblem

    def __init__(self, bot: "Bot"):
        self.bot = bot
        self.reset()

    def reset(self) -> None:
        s = self.bot.settings
        self.started = False
        self.books: dict[int, StoreBook] = {}
        self.contracts: dict[int, Contract] = {}
        self.prev_live: dict[int, Contract] = {}
        self.prev_tick: int | None = None
        self.done_tick = -1
        self.ratings_at: dict[int, dict[int, float]] = {}
        self.premium: dict[int, int] = defaultdict(int)
        self.last_fail: dict[int, int] = {}
        self.pressure: dict[int, float] = defaultdict(float)
        self.prev_used: dict[int, int] = {}
        self.reserved: dict[int, int] = defaultdict(int)
        self.dmax: int | None = None
        self.contract_limit_hit = False
        self.calib = DemandCalibrator(s.demand_per_customer, s.elasticity_k * 20.0)
        self.prev_revenue: int | None = None

    # ------------------------------------------------------------ events
    def on_market(self, data: dict, tick: int) -> None:
        for st in data.get("stores") or []:
            sid = int(st["storeId"])
            b = self.books.get(sid)
            if b is None:
                b = self.books[sid] = StoreBook(sid, st.get("storeName") or str(sid),
                                                int(st.get("shelfCapacity") or 0))
            b.shelf = int(st.get("shelfCapacity") or b.shelf)
            b.inventory = int(st.get("usedShelfSpace") or 0)
            b.rating = float(st.get("rating") or b.rating)
            b.inv_at[tick] = b.inventory
            b.rating_at[tick] = b.rating
            w_store = self.bot.world.stores.get(sid)
            if w_store is not None:
                w_store.rating = b.rating
                w_store.shelf = b.shelf

    def on_contracts(self, data: dict) -> None:
        live: dict[int, Contract] = {}
        for c in data.get("contracts") or []:
            live[int(c["contractId"])] = Contract(
                int(c["contractId"]), int(c["supplierId"]), int(c["storeId"]),
                int(c["quantityPerTick"]), int(c["offeredPrice"]), int(c["durationTicks"]),
                None if c.get("startTick") is None else int(c["startTick"]),
                int(c["endTick"]), c.get("status") or "QUEUED")
        for cid in list(data.get("expired") or []) + list(data.get("cancelled") or []):
            live.pop(int(cid), None)
        self.contracts = live

    # ------------------------------------------------------------ lifecycle
    def start(self, tick: int) -> None:
        """PLAYING has begun: load our stores, probe the contract cap, act at once."""
        bot = self.bot
        bot.refresh_world()
        try:
            bot.world.load_suppliers(bot.api.suppliers())
        except ApiError as e:
            log.warning("suppliers unavailable: %s", e)
        self.calib.reset_prior(bot.settings.demand_per_customer, self.reservation_prior())
        for sid in sorted(bot.my_stores):
            if sid in self.books and self.books[sid].shelf:
                continue
            try:
                info = bot.api.store(sid)
            except ApiError as e:
                log.warning("store %s unreadable: %s", sid, e)
                continue
            inv = sum(int(i.get("quantity") or 0) for i in info.get("inventory") or [])
            b = self.books.setdefault(sid, StoreBook(sid, info["name"], int(info["shelfCapacity"])))
            b.shelf = int(info["shelfCapacity"])
            b.inventory = inv
            b.rating = float(info.get("rating") or b.rating)
            for p in info.get("pricing") or []:
                b.current_price = int(p["price"])
        for b in self.books.values():
            b.inv_at.setdefault(tick, b.inventory)
            b.rating_at.setdefault(tick, b.rating)
        self.ratings_at[tick] = bot.world.ratings_snapshot()
        self.started = True
        if not self.books:
            log.warning("PLAYING without a store: nothing to trade")
            return
        self.probe_contract_cap()
        log.info("trading starts at tick %d with %d store(s); game length %d ticks, contract cap %s",
                 tick, len(self.books), bot.T, self.dmax)
        self.on_tick(tick)

    def reservation_prior(self) -> float:
        return self.bot.settings.elasticity_k * self.bot.world.average_supplier_price()

    def probe_contract_cap(self) -> None:
        """An over-long contract is rejected (400, no charge) with the exact cap."""
        bot = self.bot
        if not self.books or not bot.world.suppliers:
            return
        sup = min(bot.world.suppliers.values(), key=lambda x: x.price)
        store = next(iter(self.books.values()))
        try:
            bot.api.submit_contract(sup.id, store.id, 1, sup.price, 100_001)
            log.error("probe contract was accepted?!")  # impossible: playingTicks <= 100000
        except ApiError as e:
            m = re.search(r"limit of (\d+) ticks", e.message or "")
            if m:
                self.dmax = int(m.group(1))
                bot.on_contract_cap(self.dmax)
            else:
                log.warning("contract cap probe: %s", e)

    # ------------------------------------------------------------ helpers
    def plan_last(self, c: Contract, last_tick: int) -> int:
        """Last tick we intend to receive a delivery from this contract."""
        if c.end_tick > last_tick:
            return last_tick  # its cancellation value counts in the final score
        if self.bot.settings.cancel_trick and c.duration >= 3:
            return c.end_tick - 1
        return c.end_tick

    def schedule(self, contracts: list[Contract], t: int, last_tick: int) -> dict[int, int]:
        sched: dict[int, int] = defaultdict(int)
        for c in contracts:
            if c.status == "ACTIVE" and c.start_tick is not None:
                first = max(c.start_tick + 1, t + 1)
            else:
                first = t + 2
            for tau in range(first, self.plan_last(c, last_tick) + 1):
                sched[tau] += c.q
        return sched

    def zone_views(self, b: StoreBook, ratings: dict[int, float], d: float, res: float) -> list[ZoneView]:
        w = self.bot.world
        st = w.stores.get(b.id)
        if st is None:
            return []
        r = ratings.get(b.id, b.rating)
        views = []
        for zid in sorted(st.zone_ids):
            zone = w.zones[zid]
            owned = [sid for sid in zone.store_ids if w.stores[sid].owner]
            if b.id not in owned:
                owned.append(b.id)
            rsum = math.fsum(ratings.get(sid, w.stores[sid].rating) for sid in owned)
            cust = zone_customers(zone.population, r, rsum, len(owned))
            others = rsum - r
            others_cust = zone.population * others / rsum if rsum > 0 else 0.0
            po = self.rival_price(b, zid, res)
            others_units = others_cust * d * demand_fraction(po, res)
            views.append(ZoneView(zid, zone.population, cust, others, others_units, po))
        return views

    def rival_price(self, b: StoreBook, zone_id: int, res: float) -> float:
        w = self.bot.world
        if w.public_prices:
            zone = w.zones[zone_id]
            num = den = 0.0
            for sid in zone.store_ids:
                st = w.stores[sid]
                if sid == b.id or not st.owner or st.price is None or st.price >= res:
                    continue
                weight = st.rating * (1 - st.price / res)
                num += weight * st.price
                den += weight
            if den > 0:
                return num / den
        if b.po_est is not None:
            return b.po_est
        return 0.5 * res

    def rating_value(self, zones: list[ZoneView], r: float, t: int, d: float, res: float,
                     cost: float, p_ref: float, shelf_bound: bool) -> float:
        remaining = self.bot.T - (t + 1)
        if remaining <= 0:
            return 0.0
        s = self.bot.settings
        scale = 1.0
        if s.endgame_harvest_ticks > 0 and remaining < s.endgame_harvest_ticks:
            if s.endgame_rating_scale <= 0.0:
                return 0.0
            scale = s.endgame_rating_scale
        margin = d * demand_fraction(p_ref, res) * max(0.0, p_ref - cost)
        dcust = sum(z.population * z.others_rating / (r + z.others_rating) ** 2
                    for z in zones if z.others_rating > 0)
        g = s.rating_discount
        annuity = g * (1 - g ** remaining) / (1 - g) if g < 1 else float(remaining)
        return 0.8 * margin * dcust * annuity * (0.4 if shelf_bound else 1.0) * scale

    def cash_guarded(self, rv: float, volume: float, unit_cost: float, duration: int, cash: float) -> float:
        """Scale the rating value down while free cash covers less than rating_cash_guard
        restock contracts of `volume` units/tick. Units sold cheaply for rating are cash
        missing for the next contract; while capital is short its growth is worth more."""
        guard = self.bot.settings.rating_cash_guard
        if guard <= 0 or rv <= 0:
            return rv
        need = guard * volume * unit_cost * max(1, duration)
        if need <= 0 or cash >= need:
            return rv
        return rv * max(0.0, cash) / need

    def supply_options(self, t: int, last_tick: int):
        """(offered price, unit cost, supplier) for suppliers with free capacity."""
        s = self.bot.settings
        keep = self.bot.rules.keep_fraction
        d_use = self.duration_for(t, last_tick)
        out = []
        if d_use < 2:
            return out, d_use
        for sup in self.bot.world.suppliers.values():
            free = self.free_capacity(sup)
            if free < 3:
                continue
            offered = sup.price + self.premium[sup.id]
            uc = unit_cost(offered, d_use, t, last_tick, s.cancel_trick, keep)
            out.append((offered, uc, sup))
        out.sort(key=lambda x: (x[1], -x[2].headroom))
        return out, d_use

    def duration_for(self, t: int, last_tick: int) -> int:
        cap = self.dmax or self.bot.dmax_estimate()
        return max(0, min(self.bot.settings.preferred_duration, cap, last_tick + 1 - t))

    def margin(self, sup_id: int) -> int:
        sup = self.bot.world.suppliers[sup_id]
        if sup.queued is not None:  # rivals' waiting demand is visible: smaller blind margin
            return int(max(3, 0.02 * sup.capacity) + 0.25 * self.pressure[sup_id])
        return int(max(5, 0.03 * sup.capacity) + 0.5 * self.pressure[sup_id])

    def free_capacity(self, sup) -> int:
        """Units/tick we can still expect to activate at this supplier."""
        free = sup.headroom - self.reserved[sup.id] - self.margin(sup.id)
        if sup.queued is not None:
            ours = sum(c.q for c in self.contracts.values()
                       if c.supplier_id == sup.id and c.status == "QUEUED")
            free -= max(0, sup.queued - ours)
        return free

    # ------------------------------------------------------------ per tick
    def on_tick(self, t: int) -> None:
        bot = self.bot
        if not self.started or t <= self.done_tick or not self.books:
            return
        self.done_tick = t
        if t >= bot.T and bot.phase == "PLAYING":
            bot.extend_game(t)
        last_tick = bot.T
        try:
            bot.world.load_suppliers(bot.api.suppliers())
        except ApiError as e:
            log.warning("suppliers refresh failed: %s", e)
        self.update_supplier_pressure(t)
        if bot.world.public_prices:
            try:
                bot.world.load_state(bot.api.game_state(), bot.team_name)
            except ApiError:
                pass
        self.ratings_at[t] = bot.world.ratings_snapshot()
        for b in self.books.values():
            self.observe(b, t)

        acts = Actions()
        self.reserved.clear()
        cash = bot.balance - 300
        ordered = sorted(self.books.values(), key=lambda x: -(x.qu or 0))
        for b in ordered:
            cash = self.plan_store(b, t, last_tick, acts, cash)
        self.execute(acts, t)
        self.prev_live = {cid: c for cid, c in self.contracts.items() if cid not in acts.cancels}
        self.prev_tick = t
        self.log_tick(t)

    def update_supplier_pressure(self, t: int) -> None:
        for sid, sup in self.bot.world.suppliers.items():
            prev = self.prev_used.get(sid)
            if prev is not None:
                self.pressure[sid] = 0.7 * self.pressure[sid] + 0.3 * max(0, sup.used - prev)
            self.prev_used[sid] = sup.used
            if self.premium[sid] > 0 and t - self.last_fail.get(sid, -99) >= 5 and t % 5 == 0:
                self.premium[sid] -= 1

    def observe(self, b: StoreBook, t: int) -> None:
        """Infer units sold during tick t and learn from it."""
        bot = self.bot
        i_prev, i_now = b.inv_at.get(t - 1), b.inv_at.get(t)
        if i_prev is None or i_now is None or self.prev_tick != t - 1:
            return
        incoming = sum(c.q for c in self.prev_live.values()
                       if c.store_id == b.id and c.status == "ACTIVE" and c.end_tick >= t)
        delivered = min(incoming, max(0, b.shelf - i_prev))
        avail = i_prev + delivered
        sold = avail - i_now
        price = b.price_for_tick(bot.tick_recv.get(t))
        b.last = {"avail": avail, "sold": sold, "price": price}
        if sold < 0 or price is None or price >= BLOCK_PRICE or avail <= 0:
            return
        ratings = self.ratings_at.get(t - 1)
        if ratings is None:
            return
        d, res = self.calib.estimate()
        zones = self.zone_views(b, ratings, d, res)
        if not zones:
            return
        customers = sum(z.customers for z in zones)
        censored = i_now == 0
        if not censored and customers > 0:
            self.calib.add(price, customers, sold)
        r_prev, r_now = b.rating_at.get(t - 1), b.rating_at.get(t)
        rules = bot.rules
        if (sold > 0 and r_prev is not None and r_now is not None
                and rules.min_rating + 1e-9 < r_now < rules.max_rating - 1e-9):
            frac = demand_fraction(price, res)
            willing = sum(willing_units(z.customers, d, frac) for z in zones) if censored else sold
            resid = (r_now - r_prev) - rules.fulfillment_delta(max(willing, sold), sold)
            self.estimate_rival_price(b, zones, r_prev, price, sold, resid, d, res)

    def estimate_rival_price(self, b: StoreBook, zones: list[ZoneView], r: float, price: int,
                             sold: int, resid: float, d: float, res: float) -> None:
        contested = [z for z in zones if z.others_rating > 0]
        if not contested or self.bot.world.public_prices:
            return
        frac = demand_fraction(price, res)
        wz = [willing_units(z.customers, d, frac) for z in zones]
        total = sum(wz) or 1
        scale = self.bot.rules.rating_delta_scale
        prev = b.po_est if b.po_est is not None else float(price)
        best, best_err = None, math.inf
        po = 1.0
        while po < res:
            pred = 0.0
            for z, w_i in zip(zones, wz):
                if z.others_rating <= 0 or w_i <= 0:
                    continue
                ours = sold * w_i / total
                others_units = z.population * z.others_rating / (r + z.others_rating) * d * demand_fraction(po, res)
                if others_units <= 0.5:
                    continue
                avg = (ours * price + others_units * po) / (ours + others_units)
                pred += (ours / sold) * (avg - price) / avg
            err = abs(scale * pred - resid) + 1e-5 * abs(po - prev)
            if err < best_err:
                best, best_err = po, err
            po += 0.5
        if best is None:
            return
        b.po_est = best if b.po_est is None else 0.5 * b.po_est + 0.5 * best

    def leftover_value(self, b: StoreBook, t: int, last_tick: int, supply_cost: float,
                       zones: list[ZoneView], d: float, res: float, stock_next: int,
                       sched: dict[int, int]) -> float:
        v_end = float(self.bot.world.cheapest_supplier_price())
        if t + 1 >= last_tick:
            return v_end
        if math.isfinite(supply_cost) and b.pu is not None and supply_cost < b.pu:
            return supply_cost
        # No more restocking: value units by what clearing them would earn.
        ticks = last_tick - (t + 1)
        future = sum(sched.get(tau, 0) for tau in range(t + 2, last_tick + 1))
        per_tick = (max(0, stock_next - b.qu) + future) / max(1, ticks)
        w_max = sum(willing_units(z.customers, d, 1.0) for z in zones) or 1
        p_clear = res * max(0.0, 1 - per_tick / w_max)
        return max(v_end, min(res, 2 * p_clear - res))

    def plan_store(self, b: StoreBook, t: int, last_tick: int, acts: Actions, cash: float) -> float:
        bot = self.bot
        s, rules = bot.settings, bot.rules
        d, res = self.calib.estimate()
        ratings = self.ratings_at.get(t) or bot.world.ratings_snapshot()
        r = b.rating
        zones = self.zone_views(b, ratings, d, res)
        if not zones:
            fallback = int(res / 2)
            if b.current_price != fallback:
                acts.prices.append((b, fallback))
            return cash

        live = [c for c in self.contracts.values() if c.store_id == b.id]
        keep: list[Contract] = []
        for c in live:
            if c.status == "QUEUED" and c.submitted < t:
                sup = bot.world.suppliers.get(c.supplier_id)
                self.last_fail[c.supplier_id] = t
                if t - c.submitted == 1:
                    self.premium[c.supplier_id] += s.premium_step
                no_future = self.plan_last(c, last_tick) < t + 2
                if s.queue_patience:
                    # Cancelling a queued contract always forfeits the penalty share of
                    # its whole cost; waiting only shifts deliveries (equal offers are
                    # served first come, first served). Give up only when it can no
                    # longer deliver anything useful.
                    stuck = sup is None or no_future
                elif s.queue_max_wait > 0:
                    stuck = t - c.submitted >= s.queue_max_wait or sup is None or no_future
                else:
                    stuck = t - c.submitted >= 2 or sup is None or sup.headroom < c.q or no_future
                if stuck:
                    acts.cancels[c.id] = "not activated"
                    continue
            keep.append(c)
        sched = self.schedule(keep, t, last_tick)

        options, d_use = self.supply_options(t, last_tick)
        supply_cost = options[0][1] if options else math.inf
        plan_cost = supply_cost if math.isfinite(supply_cost) else bot.expected_unit_cost()
        p_ref = b.pu if b.pu is not None else (res + plan_cost) / 2

        # Unconstrained optimum: the price and volume we want to supply for.
        rv = self.rating_value(zones, r, t, d, res, plan_cost, p_ref, False)
        unc = self.problem_cls(zones, rules, d, res, r, rv, stock=None, unit_cost=plan_cost)
        pu, qu, _ = unc.best()
        if qu >= 0.95 * b.shelf:
            rv = self.rating_value(zones, r, t, d, res, plan_cost, pu, True)
            unc.rating_value = rv
            pu, qu, _ = unc.best()
        guarded = self.cash_guarded(rv, min(qu, b.shelf), plan_cost, d_use, cash)
        if guarded != rv:
            rv = unc.rating_value = guarded
            pu, qu, _ = unc.best()
        b.pu, b.qu = pu, min(qu, b.shelf)

        stock_next = min(b.shelf, b.inventory + sched.get(t + 1, 0))
        v = self.leftover_value(b, t, last_tick, supply_cost, zones, d, res, stock_next, sched)
        keep_cap = max(0, b.shelf - sched.get(t + 2, 0))

        def problem(stock: int) -> PriceProblem:
            return self.problem_cls(zones, rules, d, res, r, rv, stock=stock,
                                    leftover_value=v, keep_cap=keep_cap)

        # Cancel trick: a contract's last delivery costs keep_fraction * (1 + queue delay)
        # ticks of its price in lost refund. Take the refund unless those units earn more.
        for c in keep:
            if (c.status == "ACTIVE" and c.end_tick == t + 1 and c.end_tick <= last_tick
                    and self.plan_last(c, last_tick) == t):
                refund_now = contract_refund(c.price, c.q, c.duration, c.start_tick, c.end_tick,
                                             t, rules.cancel_penalty_percent)
                with_it = min(b.shelf, stock_next + c.q)
                gain = problem(with_it).solve()[0] - problem(stock_next).solve()[0]
                if refund_now > gain:
                    acts.cancels[c.id] = f"skip last delivery, refund {refund_now:,} > {gain:,.0f}"
                else:
                    stock_next = with_it
                    sched[t + 1] += c.q

        # Price for the next tick, given the stock that will actually be there.
        prob = problem(stock_next)
        offset = 0
        if (s.explore and len(self.calib.obs) >= 2 and self.calib.price_spread() < 3
                and t < 0.4 * last_tick and stock_next > 0):
            offset = 2 if t % 2 == 0 else -2
        p1, sold1, w1 = prob.best(offset)
        if p1 != b.current_price:
            acts.prices.append((b, p1))
        b.last.update({"next_price": p1, "next_stock": stock_next, "next_sold": sold1,
                       "next_willing": w1, "pu": pu, "qu": qu, "d": d, "R": res})

        # Restock: fill the gap at t+2, the first tick a new contract can serve.
        if not options or self.contract_limit_hit or b.qu <= 0 or plan_cost >= pu:
            return cash
        deliveries, _ = contract_plan(d_use, t, last_tick, s.cancel_trick, rules.keep_fraction)
        if deliveries <= 0:
            return cash
        carry = max(0, stock_next - sold1)
        inflow = sched.get(t + 2, 0)
        target = s.safety_stock * b.qu
        q = b.qu - inflow + (target - carry) / max(1, deliveries)
        q = min(q, b.shelf - inflow - carry, b.shelf - inflow)
        q = int(round(q))
        if q < max(3, 0.04 * b.qu):
            return cash
        return self.buy(b, q, t, last_tick, d_use, options, pu, acts, cash)

    def buy(self, b: StoreBook, q: int, t: int, last_tick: int, d_use: int, options, price_ref: int,
            acts: Actions, cash: float) -> float:
        s, keep = self.bot.settings, self.bot.rules.keep_fraction
        remaining = q
        for offered, uc, sup in options:
            if remaining < 3:
                break
            if uc >= price_ref - 0.5:
                break
            free = self.free_capacity(sup)
            take = min(remaining, free)
            if take < 3:
                continue
            duration = d_use
            while duration > 3 and take * offered * duration > cash:
                duration -= 1
            if take * offered * duration > cash:
                take = int(cash // (offered * duration))
            if take < 3 or unit_cost(offered, duration, t, last_tick, s.cancel_trick, keep) >= price_ref - 0.5:
                continue
            acts.contracts.append((sup.id, b, take, offered, duration))
            self.reserved[sup.id] += take
            cash -= take * offered * duration
            remaining -= take
        return cash

    # ------------------------------------------------------------ execution
    def execute(self, acts: Actions, t: int) -> None:
        bot = self.bot
        for cid, reason in acts.cancels.items():
            try:
                bot.api.cancel_contract(cid)
                log.info("t=%d cancel contract %d (%s)", t, cid, reason)
            except ApiError as e:
                log.warning("cancel %d failed: %s", cid, e)
        for b, price in acts.prices:
            try:
                bot.api.set_price(b.id, price)
                b.current_price = price
                b.prices.append((time.time(), price))
                del b.prices[:-20]
            except ApiError as e:
                log.warning("price %s on %s failed: %s", price, b.name, e)
        for sup_id, b, q, offered, duration in acts.contracts:
            self.submit(sup_id, b, q, offered, duration, t)

    def submit(self, sup_id: int, b: StoreBook, q: int, offered: int, duration: int, t: int) -> None:
        bot = self.bot
        sup = bot.world.suppliers[sup_id]
        try:
            bot.api.submit_contract(sup_id, b.id, q, offered, duration)
            bot.balance -= q * offered * duration
            log.info("t=%d contract %s -> %s: %d/tick @%d x%d ticks (cost %s)", t, sup.name, b.name,
                     q, offered, duration, f"{q * offered * duration:,}")
        except ApiError as e:
            m = re.search(r"limit of (\d+) ticks", e.message or "")
            if m and int(m.group(1)) < duration:
                self.dmax = int(m.group(1))
                bot.on_contract_cap(self.dmax)
                if self.dmax >= 2:
                    self.submit(sup_id, b, q, offered, self.dmax, t)
                return
            if e.code == "CONTRACT_LIMIT":
                self.contract_limit_hit = True
            if "Insufficient balance" in (e.message or ""):
                bot.request_refresh()
            log.warning("contract %s -> %s (%d @%d x%d) rejected: %s", sup.name, b.name, q,
                        offered, duration, e)

    def log_tick(self, t: int) -> None:
        bot = self.bot
        parts = []
        for b in self.books.values():
            last = b.last
            n_live = sum(1 for c in self.contracts.values() if c.store_id == b.id)
            price = last.get("next_price")
            shown = "block" if price == BLOCK_PRICE else price
            parts.append(f"{b.name[:18]}: sold={last.get('sold', '-')} inv={b.inventory} "
                         f"r={b.rating:.3f} next p={shown} stock={last.get('next_stock')} "
                         f"want={last.get('qu')} rivals~{b.po_est or 0:.1f} contracts={n_live}")
        d, res = self.calib.estimate()
        log.info("t=%d cash=%s score=%s rank=%s d=%.2f R=%.1f | %s", t, f"{bot.balance:,}",
                 f"{bot.score:,}", bot.rank, d, res, " | ".join(parts))

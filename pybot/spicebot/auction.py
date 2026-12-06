"""Auction phase: value every outpost, then bid up to a cap that depends on the
store's value, our cash reserve for stock, and how urgently we need a store
(a team with no store at the end is classified DNQ)."""
from __future__ import annotations

import hashlib
import logging
import math
import re
import statistics
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .api import ApiError
from .model import demand_fraction, jround, willing_units

if TYPE_CHECKING:
    from .bot import Bot

log = logging.getLogger("spicebot.auction")


@dataclass
class Round:
    id: int
    store_name: str
    shelf: int = 0
    high: int = 0
    leader: str | None = None
    ends_at: float = 0.0  # server epoch seconds
    status: str = "OPEN"
    zone_names: list[str] = field(default_factory=list)
    win_outcome: str | None = None
    my_bid: int = 0
    opening_attempted: bool = False


class AuctionManager:
    def __init__(self, bot: "Bot"):
        self.bot = bot
        self.reset()

    def reset(self) -> None:
        self.rounds: dict[int, Round] = {}
        self.next_allowed = 0.0
        self.value_cache: dict[int, tuple[float, float]] = {}
        self.zone_prior: dict[int, float] = {}
        self.announced_caps: dict[int, int] = {}
        self.closed_ratios: list[float] = []  # closing price / our value, per closed round

    # ------------------------------------------------------------ settings
    @property
    def settings(self) -> dict:
        return self.bot.world.auction_settings or {}

    def max_stores(self) -> int:
        return int(self.settings.get("maxStoresPerTeam") or 2)

    def cooldown_s(self) -> float:
        return (self.settings.get("bidCooldownMs") or 500) / 1000.0

    def round_duration_s(self) -> float:
        return float(self.settings.get("roundDurationSeconds") or 10)

    def safety_s(self) -> float:
        bot = self.bot
        if bot.settings.auction_sniping:
            # Cover the full clock error and a complete RTT, including server work.
            return (bot.settings.bid_safety_ms / 1000.0 + bot.api.rtt
                    + bot.clock.uncertainty)
        return (bot.settings.bid_safety_ms / 1000.0 + bot.api.rtt
                + min(0.6, bot.clock.uncertainty * 0.5))

    # ------------------------------------------------------------ events
    def on_event(self, ev: dict, t_recv: float) -> None:
        bot = self.bot
        rid = int(ev["roundId"])
        r = self.rounds.get(rid)
        first = r is None
        if first:
            r = self.rounds[rid] = Round(rid, ev.get("storeName") or "?")
        old_metadata = (r.shelf, tuple(r.zone_names))
        r.store_name = ev.get("storeName") or r.store_name
        r.shelf = int(ev.get("shelfCapacity") or r.shelf)
        r.ends_at = (ev.get("endsAtEpochMs") or 0) / 1000.0
        r.zone_names = list(ev.get("zoneNames") or r.zone_names)
        high = int(ev.get("currentHighBid") or 0)
        # Our own accepted bid can be newer than a broadcast snapshot.
        if high >= r.high:
            r.high = high
            r.leader = ev.get("currentLeader")
        bot.world.note_store_zones(r.store_name, r.zone_names, r.shelf)
        sid = bot.world.store_by_name.get(r.store_name)
        if sid is not None and (not bot.settings.auction_sniping
                                or old_metadata != (r.shelf, tuple(r.zone_names))):
            self.value_cache.pop(sid, None)
        if first and ev.get("status") == "OPEN" and r.ends_at > 0:
            bot.clock.observe_lower_bound(r.ends_at - self.round_duration_s(), t_recv)
        status = ev.get("status") or "OPEN"
        if status == "CLOSED" and r.status != "CLOSED":
            r.status = "CLOSED"
            r.win_outcome = ev.get("winOutcome")
            if sid is not None:
                v = self.store_value(sid)[0]
                if v > 0:
                    self.closed_ratios.append(r.high / v)
            self.value_cache.clear()
            self.zone_prior.clear()
            bot.on_round_closed(r)
        elif status == "OPEN" and r.status != "CLOSED":
            r.status = "OPEN"
            if first:
                self._announce(r)

    def _announce(self, r: Round) -> None:
        sid = self.bot.world.store_by_name.get(r.store_name)
        if sid is None:
            return
        value, units = self.store_value(sid)
        cap = self.cap_for(r)
        self.announced_caps[r.id] = cap
        log.info("round %d open: %s (shelf %d, zones %s) value~%s units/tick~%.0f cap=%s",
                 r.id, r.store_name, r.shelf, ",".join(r.zone_names), f"{value:,.0f}", units, f"{cap:,}")

    def all_closed(self) -> bool:
        total = len(self.bot.world.stores)
        closed = sum(1 for r in self.rounds.values() if r.status == "CLOSED")
        return total > 0 and closed >= total

    def open_rounds(self) -> list[Round]:
        return [r for r in self.rounds.values() if r.status == "OPEN"]

    # ------------------------------------------------------------ valuation
    def _closed_store_ids(self) -> set[int]:
        ids = set()
        for r in self.rounds.values():
            if r.status == "CLOSED":
                sid = self.bot.world.store_by_name.get(r.store_name)
                if sid is not None:
                    ids.add(sid)
        return ids

    def other_slots(self) -> int:
        """Total remaining store slots across all rival teams."""
        bot = self.bot
        w = bot.world
        teams = len(w.participants) or (bot.settings.expected_teams or 10)
        max_s = self.max_stores()
        if w.participants:
            owned_by: dict[str, int] = {}
            for st in w.stores.values():
                if st.owner:
                    owned_by[st.owner] = owned_by.get(st.owner, 0) + 1
            return sum(max(0, max_s - owned_by.get(t, 0)) for t in w.participants
                       if t != bot.team_name)
        return (teams - 1) * max_s

    def scarcity(self) -> float:
        """Store slots rivals can still fill per store still to be auctioned.
        Below 1 there are more stores than rival demand: we can be picky."""
        closed = self._closed_store_ids()
        remaining = max(1, len(self.bot.world.stores) - len(closed))
        return self.other_slots() / remaining

    def others_fraction(self) -> float:
        """Probability that another store we have not seen closed ends up owned."""
        return min(1.0, 0.9 * self.scarcity())

    def expected_others(self, zone_id: int, exclude: int, f: float) -> float:
        w = self.bot.world
        zone = w.zones[zone_id]
        closed = self._closed_store_ids()
        total = 0.0
        for sid in zone.store_ids:
            if sid == exclude:
                continue
            st = w.stores[sid]
            if st.owner:
                total += 1.0
            elif sid not in closed:
                total += f
        if not w.membership_complete:
            known = len(zone.store_ids | {exclude})
            total += max(0.0, w.expected_store_count(zone_id) - known) * f
        return total

    def average_shelf(self) -> float:
        shelves = [x.shelf for x in self.bot.world.stores.values() if x.shelf]
        return sum(shelves) / len(shelves) if shelves else 350.0

    def store_value(self, store_id: int) -> tuple[float, float]:
        """(estimated profit over the game, expected units sold per tick)."""
        if store_id not in self.value_cache:
            st = self.bot.world.stores[store_id]
            self.value_cache[store_id] = self._value(set(st.zone_ids), st.shelf or self.average_shelf(),
                                                     store_id)
        return self.value_cache[store_id]

    def _value(self, zone_ids: set[int], shelf: float, store_id: int | None) -> tuple[float, float]:
        bot = self.bot
        w, s = bot.world, bot.settings
        d = s.demand_per_customer
        res = s.elasticity_k * w.average_supplier_price()
        cost = bot.expected_unit_cost()
        f = self.others_fraction()
        zone_customers: list[int] = []
        contested = False
        if zone_ids:
            for zid in zone_ids:
                others = self.expected_others(zid, store_id if store_id is not None else -1, f)
                contested |= others > 0.25
                zone_customers.append(jround(w.zones[zid].population / (1.0 + others)))
        else:  # membership unknown yet: an average zone
            pops = [z.population for z in w.zones.values()] or [300]
            counts = [w.expected_store_count(z) for z in w.zones] or [3.0]
            others = (sum(counts) / len(counts) - 1) * f
            contested = others > 0.25
            zone_customers.append(jround(sum(pops) / len(pops) / (1.0 + others)))
        best_profit, best_units = 0.0, 0.0
        for p in range(max(1, int(cost) + 1), int(math.ceil(res)) + 1):
            frac = demand_fraction(p, res)
            units = min(shelf, sum(willing_units(c, d, frac) for c in zone_customers))
            profit = (p - cost) * units
            if profit > best_profit:
                best_profit, best_units = profit, units
        haircut = s.value_haircut if contested else 1.0
        ticks = max(0, bot.T - 2)
        return best_profit * haircut * ticks, float(best_units)

    def future_threshold(self, store_id: int, slots: int, remaining_after: int) -> float | None:
        """Value we can expect from the slots-th best store still to be auctioned.
        Exact when the map is known; otherwise estimated from the stores seen so
        far plus one hypothetical store per zone."""
        if remaining_after <= slots:
            return None
        w = self.bot.world
        seen = {x.store_name for x in self.rounds.values()}
        unseen = [st for st in w.stores.values() if st.name not in seen and st.id != store_id]
        if not unseen:
            return None
        known = [self.store_value(st.id)[0] for st in unseen if st.zone_ids]
        alt_scale = self.bot.settings.alt_rank_scale
        if len(known) == len(unseen):
            known.sort(reverse=True)
            shift = round(alt_scale * self.other_slots()) if alt_scale > 0 else 0
            idx = min(len(known) - 1, max(0, slots - 1 + shift))
            return known[idx]
        sample = known + [self.store_value(w.store_by_name[n])[0] for n in seen if n in w.store_by_name]
        shelf = self.average_shelf()
        for zid in w.zones:
            if zid not in self.zone_prior:
                self.zone_prior[zid] = self._value({zid}, shelf, None)[0]
            sample.append(self.zone_prior[zid])
        if not sample:
            return None
        sample.sort()
        effective_slots = slots + (alt_scale * self.other_slots() if alt_scale > 0 else 0.0)
        q = max(0.0, 1.0 - effective_slots / (remaining_after + 1.0))
        return sample[min(len(sample) - 1, int(q * len(sample)))]

    def price_ratio(self) -> float:
        """Typical closing price as a share of our own value of the store (a 0.15
        prior counts as one observation)."""
        return min(1.0, max(0.0, statistics.median(self.closed_ratios + [0.15])))

    def shaded_cap(self, value: float, alt_value: float) -> float:
        """Opportunity cost: a later store worth alt_value is expected to close at
        rho * alt_value (rho learned from the rounds closed so far), so winning this
        one is worth only value minus the surplus we would get from that one."""
        rho = self.price_ratio()
        p_alt = min(1.0, 1.0 / max(1e-6, self.scarcity()))
        surplus = p_alt * (1.0 - rho) * alt_value
        return max(0.0, value - self.bot.settings.shade_factor * surplus)

    def reserve_for(self, store_ids: list[int]) -> float:
        """Cash to keep for the first stock contracts of these stores."""
        bot = self.bot
        cheap = bot.world.cheapest_supplier_price()
        d_first = max(3, min(bot.dmax_estimate(), 5))
        total = 0.0
        for sid in store_ids:
            _, units = self.store_value(sid)
            total += units * 1.15 * cheap * d_first * 1.05
        return (total + 1500.0) * bot.settings.reserve_scale

    def cap_for(self, r: Round) -> int:
        cap = self._regular_cap_for(r)
        if cap > 0:
            return cap
        pickup = self._uncontested_pickup_cap(r)
        if pickup > 0:
            return pickup
        bot = self.bot
        if (not bot.settings.first_store_fallback or bot.my_stores
                or r.high > 0 or r.leader):
            return cap
        if any(other.leader == bot.team_name for other in self.open_rounds()):
            return cap
        w = bot.world
        sid = w.store_by_name.get(r.store_name)
        if sid is None:
            return cap
        total = len(w.stores)
        remaining_after = max(0, total - len({round_.store_name for round_ in self.rounds.values()}))
        owners = {store.owner for store in w.stores.values() if store.owner}
        if w.participants:
            unqualified = sum(team not in owners for team in w.participants)
        else:
            unqualified = max(1, (bot.settings.expected_teams or 10) - len(owners))
        pressure = (remaining_after <= max(2, int(0.12 * total))
                    or remaining_after + 1 <= 2 * unqualified)
        if not pressure:
            return cap
        minimum = int(self.settings.get("minBid") or 1)
        maximum = int(self.settings.get("maxBid") or 1_000_000)
        value, _ = self.store_value(sid)
        budget = bot.balance - self.reserve_for([sid])
        if value > minimum and budget >= minimum and maximum >= minimum:
            return minimum
        return cap

    def _uncontested_pickup_cap(self, r: Round) -> int:
        """Bid minBid in the snipe window on an uncontested profitable store when
        shading/selectivity zeroed out our cap and better stores are scarce."""
        bot = self.bot
        s = bot.settings
        if not s.uncontested_pickup or r.high > 0 or r.leader:
            return 0
        if r.ends_at > 0 and (r.ends_at - bot.clock.server_now()) > self.snipe_target_s(r):
            return 0
        w = bot.world
        sid = w.store_by_name.get(r.store_name)
        if sid is None:
            return 0
        owned = list(bot.my_stores)
        slots = self.max_stores() - len(owned)
        leading = [x for x in self.open_rounds() if x.leader == bot.team_name and x.id != r.id]
        free_slots = slots - len(leading)
        if free_slots <= 0:
            return 0
        minimum = int(self.settings.get("minBid") or 1)
        maximum = int(self.settings.get("maxBid") or 1_000_000)
        value, _ = self.store_value(sid)
        leading_ids = [w.store_by_name[x.store_name] for x in leading if x.store_name in w.store_by_name]
        cash = bot.balance - sum(x.high for x in leading)
        budget = cash - self.reserve_for(owned + leading_ids + [sid])
        if owned and s.min_budget_frac > 0:
            budget = max(budget, s.min_budget_frac * cash)
        if value <= minimum or budget < minimum or maximum < minimum:
            return 0
        seen = {x.store_name for x in self.rounds.values()}
        remaining_after = max(0, len(w.stores) - len(seen))
        if remaining_after <= 0:
            return minimum
        unseen = [st for st in w.stores.values() if st.name not in seen and st.id != sid]
        better_remaining = sum(1 for st in unseen if st.zone_ids and self.store_value(st.id)[0] > value)
        if better_remaining < self.other_slots() + free_slots:
            return minimum
        return 0

    def _regular_cap_for(self, r: Round) -> int:
        bot = self.bot
        w, s = bot.world, bot.settings
        sid = w.store_by_name.get(r.store_name)
        if sid is None:
            return 0
        owned = list(bot.my_stores)
        slots = self.max_stores() - len(owned)
        if slots <= 0:
            return 0
        value, _ = self.store_value(sid)
        leading = [x for x in self.open_rounds() if x.leader == bot.team_name and x.id != r.id]
        leading_ids = [w.store_by_name[x.store_name] for x in leading if x.store_name in w.store_by_name]
        total = max(1, len(w.stores))
        seen = {x.store_name for x in self.rounds.values()}
        remaining_after = max(0, total - len(seen))

        need_store = not owned and not leading
        urgent = need_store and remaining_after <= max(2, int(0.12 * total))
        if need_store:
            progress = 1.0 - remaining_after / total
            alpha = s.base_aggression + (s.first_store_aggression - s.base_aggression) * progress ** 1.5
            if urgent:
                alpha = max(alpha, s.first_store_aggression)
        else:
            alpha = s.second_store_aggression
        # A slot is worth keeping for a better store if better ones are likely to come.
        free_slots = slots - len(leading)
        threshold = self.future_threshold(sid, max(1, free_slots), remaining_after)
        if threshold and value < threshold and not urgent:
            ratio = value / threshold
            if self.scarcity() < 1.0 and ratio < s.skip_ratio:
                return 0  # rivals cannot absorb the remaining stores: wait for a better one
            alpha *= ratio ** 2
        cap = alpha * value
        if s.shade_bids and threshold and not urgent:
            cap = min(cap, self.shaded_cap(value, threshold))
        cash = bot.balance - sum(x.high for x in leading)
        budget = cash - self.reserve_for(owned + leading_ids + [sid])
        if owned and s.min_budget_frac > 0:
            budget = max(budget, s.min_budget_frac * cash)  # a cheap extra store still pays
        if not owned and not leading and remaining_after == 0:
            cap = max(cap, 0.9 * budget)  # last chance: a store at almost any price beats DNQ
        max_bid = int(self.settings.get("maxBid") or 1_000_000)
        return int(max(0, min(cap, budget, max_bid)))

    # ------------------------------------------------------------ bidding
    def snipe_target_s(self, r: Round) -> float:
        # Stable across processes and seeds; disperse identical teammates over 60ms.
        key = f"{self.bot.team_name}:{r.id}".encode()
        jitter = int.from_bytes(hashlib.blake2s(key, digest_size=2).digest(), "big") % 61
        return self.safety_s() + (max(0, self.bot.settings.snipe_lead_ms) + jitter) / 1000.0

    def sniper_amount(self, r: Round, cap: int, time_left: float) -> int | None:
        minimum = int(self.settings.get("minBid") or 1)
        target = self.snipe_target_s(r)
        if time_left > target:
            # A rejected opening also spends the cooldown. Do not retry it or start
            # an escalation that exposes our cap and blocks the final counterbid.
            room = target + self.cooldown_s() + self.bot.api.rtt + 0.05
            if not r.opening_attempted and not r.high and not r.leader and time_left > room:
                return minimum if minimum <= cap else None
            return None
        f0 = min(1.0, max(0.0, self.bot.settings.snipe_cap_fraction))
        f1 = min(1.0, max(0.0, self.bot.settings.snipe_end_fraction))
        fraction = f0
        if f1 > f0:
            total = max(1, len(self.bot.world.stores))
            remaining_after = max(0, total - len({x.store_name for x in self.rounds.values()}))
            slots = max(1, self.max_stores() - len(self.bot.my_stores))
            if remaining_after <= slots:
                u = 1.0
            else:
                progress_u = max(0.0, (0.5 - remaining_after / total) / 0.5)
                scarcity_u = min(1.0, max(0.0, self.scarcity() - 0.6) / 0.6)
                contention_u = 0.7 if cap > 0 and r.high >= 0.3 * cap else 0.0
                u = min(1.0, max(progress_u, scarcity_u, contention_u))
            fraction = f0 + (f1 - f0) * u
        amount = max(minimum, r.high + max(1, math.ceil((cap - r.high) * fraction)))
        return min(amount, cap, int(self.bot.balance)) if cap > r.high and cap >= minimum else None

    def next_amount(self, r: Round, cap: int, time_left: float) -> int | None:
        if self.bot.settings.auction_sniping:
            return self.sniper_amount(r, cap, time_left)
        min_bid = int(self.settings.get("minBid") or 1)
        snipe = self.bot.settings.snipe_window_s
        if r.high <= 0 and not r.leader:
            amount = max(min_bid, int(cap * (0.08 if time_left > snipe else 0.5)))
            if self.bot.settings.shade_bids and time_left > snipe:
                # open near the prices rounds actually close at, not at a share of our cap
                sid = self.bot.world.store_by_name.get(r.store_name)
                value = self.store_value(sid)[0] if sid is not None else 0.0
                amount = max(min_bid, min(amount, int(2 * self.price_ratio() * value)))
        else:
            min_inc = max(1, int(0.02 * r.high), int(0.004 * cap))
            frac = 0.06 if time_left > 5.0 else (0.15 if time_left > snipe else 0.45)
            amount = r.high + max(min_inc, int((cap - r.high) * frac))
        amount = min(amount, cap, int(self.bot.balance))
        if amount <= r.high or amount < min_bid:
            return None
        return amount

    def step(self) -> None:
        bot = self.bot
        if bot.phase != "AUCTION" or time.time() < self.next_allowed:
            return
        rounds = self.open_rounds()
        if not rounds:
            return
        slots = self.max_stores() - len(bot.my_stores)
        if slots <= 0:
            return
        leading = [r for r in rounds if r.leader == bot.team_name]
        if len(leading) >= slots:
            return
        now = bot.clock.server_now()
        safety = self.safety_s()
        best: tuple[float, Round, int] | None = None
        for r in rounds:
            if r.leader == bot.team_name:
                continue
            time_left = r.ends_at - now
            if time_left < safety:
                continue
            cap = self.cap_for(r)
            if cap <= r.high:
                continue
            amount = self.next_amount(r, cap, time_left)
            if amount is None:
                continue
            score = (cap - r.high) - 0.001 * time_left
            if best is None or score > best[0]:
                best = (score, r, amount)
        if best is not None:
            self.place(best[1], best[2])

    def place(self, r: Round, amount: int) -> None:
        bot = self.bot
        r.opening_attempted = True
        self.next_allowed = time.time() + self.cooldown_s() + 0.03
        try:
            bot.api.bid(r.id, amount)
        except ApiError as e:
            if bot.settings.auction_sniping:
                # The limiter timestamps server admission, which can occur well
                # after our send time when requests queue at the server.
                self.next_allowed = time.time() + self.cooldown_s() + 0.02
            code = e.code or ""
            if e.status == 429:
                self.next_allowed = time.time() + (e.retry_after_ms or 500) / 1000.0 + 0.02
            elif code == "BID_TOO_LOW":
                m = re.search(r"(\d+)\s*$", e.message or "")
                if m:
                    r.high = max(r.high, int(m.group(1)))
                    r.leader = None
            elif code == "ALREADY_LEADING":
                r.leader = bot.team_name
            elif code in ("ROUND_CLOSED", "ROUND_EXPIRED", "NO_OPEN_ROUND", "WRONG_ROUND"):
                r.status = "CLOSING"
            elif code in ("STORE_LIMIT_REACHED", "INSUFFICIENT_FUNDS", "WRONG_PHASE", "GAME_RESET"):
                bot.request_refresh()
            log.info("bid %s on %s rejected: %s %s", f"{amount:,}", r.store_name, e.status, code or e.message)
            return
        if bot.settings.auction_sniping:
            self.next_allowed = time.time() + self.cooldown_s() + 0.02
        r.high = amount
        r.leader = bot.team_name
        r.my_bid = amount
        left = r.ends_at - bot.clock.server_now()
        log.info("bid %s on %s (%.1fs left)", f"{amount:,}", r.store_name, left)

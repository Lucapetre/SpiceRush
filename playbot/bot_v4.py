#!/usr/bin/env python3
"""V4: sustainable profit, portfolio surplus, coordinated prices and tick inference."""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import combinations
import math
import re
import time

if __package__:
    from .bot_v3 import OptimalStrategy
    from .strategy_common import (LOG, Deferred, Economics, GameReset, Json, PricePlan, RequestError,
                                  StoreValue, World, allocate_stock, demand_pools, economics, main,
                                  projected_stock, willing_demand)
else:
    from bot_v3 import OptimalStrategy
    from strategy_common import (LOG, Deferred, Economics, GameReset, Json, PricePlan, RequestError,
                                 StoreValue, World, allocate_stock, demand_pools, economics, main,
                                 projected_stock, willing_demand)


MAX_GAME_TICKS = 100_000  # GameInitRequest's validated upper bound.
PROBE_DURATION = 2_147_483_647  # Valid int, necessarily above the server's duration limit.


def infer_tick_bounds(limit: int, fraction: float) -> tuple[int, int]:
    """Invert the actual floor/clamp rule, including the ambiguous limit=1 case.

    This is conditional on the configured fraction. It cannot discover an
    unknown fraction or recover an exact game length from a rounded limit.
    """
    if limit < 1 or not 0 < fraction <= 1:
        raise ValueError("Invalid duration limit or fraction")

    def first_at_least(target: int) -> int:
        low, high = 1, MAX_GAME_TICKS + 1
        while low < high:
            tick = (low + high) // 2
            duration = max(1, min(tick, math.floor(tick * fraction)))
            if duration >= target:
                high = tick
            else:
                low = tick + 1
        return low

    low, high = first_at_least(limit), min(MAX_GAME_TICKS, first_at_least(limit + 1) - 1)
    if low > high:
        raise ValueError("Observed contract limit is inconsistent with --duration-fraction")
    return low, high


@dataclass(frozen=True)
class OutpostValue(StoreValue):
    adjusted_demand: float
    average_competitors: float
    beta: float
    price: float
    sales: float
    unit_cost: float

    @property
    def intrinsic_value(self) -> float:
        return self.profit


@dataclass(frozen=True)
class PortfolioValue:
    positions: dict[int, OutpostValue]

    @property
    def profit(self) -> float:
        return sum(value.profit for value in self.positions.values())

    @property
    def reserve(self) -> float:
        return sum(value.reserve for value in self.positions.values())


def connected_groups(world: World, ids: set[int], *, controlled_only: bool = False) -> list[set[int]]:
    """One price for connected portfolio stores; never assume unknown membership is a monopoly."""
    groups = [{store_id} for store_id in sorted(ids)]
    for zone in world.zones.values():
        members = {s["id"] for s in world.zone_stores(zone, owned_only=False)}
        shared = members & ids
        if len(shared) < 2 or (controlled_only and not members <= ids):
            continue
        touching = [group for group in groups if group & shared]
        merged = set().union(*touching)
        groups = [group for group in groups if not group & shared] + [merged]
    return groups


def best_common_price(reserve: float, cost: float, demand: dict[int, float],
                      capacities: dict[int, float], contested: bool) -> float:
    """Continuous piecewise optimum, including shelf-clearing monopoly prices."""
    if cost >= reserve:
        return reserve
    optimum = (reserve + cost) / 2
    if contested:
        return optimum
    # Between clearing-price breakpoints, the derivative of the portfolio
    # profit is linear. Include its root as well as each segment boundary.
    breaks = sorted({optimum, reserve, *(max(optimum, reserve * (1 - capacities[s] / volume))
                                        for s, volume in demand.items() if volume > 0)})
    candidates = set(breaks)
    for low, high in zip(breaks, breaks[1:]):
        midpoint = (low + high) / 2
        constrained = sum(capacities[s] for s, volume in demand.items()
                          if volume * (1 - midpoint / reserve) > capacities[s])
        elastic = sum(volume for s, volume in demand.items()
                      if volume * (1 - midpoint / reserve) <= capacities[s])
        if elastic > 0:
            candidates.add(max(low, min(high, optimum + constrained * reserve / (2 * elastic))))
    return max(candidates, key=lambda price: (
        sum(min(capacities[s], volume * max(0, 1 - price / reserve)) * (price - cost)
            for s, volume in demand.items()), price))


def evaluate_portfolio(world: World, ids: set[int], eco: Economics) -> PortfolioValue:
    """Monetary value before acquisition costs; shared zones/capacity counted once."""
    if not ids:
        return PortfolioValue({})
    alpha = min(1.0, world.rules.playing_ticks / 400)
    demand = {store_id: 0.0 for store_id in ids}
    pressure = {store_id: 0.0 for store_id in ids}
    for zone in world.zones.values():
        members = {s["id"] for s in world.zone_stores(zone, owned_only=False)}
        selected = members & ids
        if not selected:
            continue
        count = len(members)
        external = count - len(selected)
        # Two own stores cannot each dominate the other at 4.5 versus 2.5.
        share = (1 - alpha) / count + alpha * 4.5 / (4.5 * len(selected) + 2.5 * external)
        contribution = zone["population"] * share * world.rules.demand_per_customer
        for store_id in selected:
            demand[store_id] += contribution
            pressure[store_id] += contribution * (1 + external)
    average = {s: pressure[s] / demand[s] if demand[s] else 1.0 for s in ids}
    beta = {s: 1 / (1 + 0.08 * (average[s] - 1)) for s in ids}
    groups = connected_groups(world, ids)
    capacities = {s: float(world.stores[s]["shelfCapacity"]) for s in ids}
    available = sorted(((s["pricePerUnit"], max(0, s["capacityPerTick"] - s.get("usedCapacity", 0)))
                        for s in world.suppliers), key=lambda item: item[0])
    supply_capacity = sum(qty for _, qty in available)
    cost = eco.effective_cost

    def prices_for(unit_cost: float) -> dict[int, float]:
        result = {}
        for group in groups:
            price = best_common_price(eco.reserve_price, unit_cost, {s: demand[s] for s in group},
                                      capacities, any(average[s] > 1 + 1e-9 for s in group))
            result.update({s: price for s in group})
        return result

    # Cheap supply is finite. Estimate the blended cost of the sustainable
    # portfolio throughput rather than promising every store the cheapest unit.
    for _ in range(6):
        prices = prices_for(cost)
        sales = {s: min(capacities[s], demand[s] * max(0, 1 - prices[s] / eco.reserve_price)) for s in ids}
        total = sum(sales.values())
        if total > supply_capacity and total > 0:
            capacities = {s: min(capacities[s], sales[s] * supply_capacity / total) for s in ids}
            continue
        if total <= 0 or world.rules.duration <= 1:
            break
        remaining, expense = total, 0.0
        for price, quantity in available:
            take = min(remaining, quantity)
            expense += take * price
            remaining -= take
            if remaining <= 1e-9:
                break
        new_cost = expense / total * world.rules.duration / (world.rules.duration - 1)
        if abs(new_cost - cost) < 1e-6:
            cost = new_cost
            break
        cost = new_cost
    prices = prices_for(cost)
    horizon = max(0, world.rules.playing_ticks - 3)
    result = {}
    for s in ids:
        sales = min(capacities[s], demand[s] * max(0, 1 - prices[s] / eco.reserve_price))
        profit = sales * max(0, prices[s] - cost) * beta[s] * horizon if math.isfinite(cost) else 0.0
        # Unused shelf space needs no upfront financing. Reserve actual planned
        # throughput across two cycles, including the original 25% cash buffer.
        reserve = sales * (cost * (world.rules.duration - 1) if math.isfinite(cost) else 0) * 1.25
        max_bid = max(0, min(math.floor(0.45 * profit), math.floor(
            world.settings.get("startingBalance", world.balance) - reserve)))
        result[s] = OutpostValue(profit, reserve, max_bid, demand[s], average[s], beta[s], prices[s], sales, cost)
    return PortfolioValue(result)


@dataclass(frozen=True)
class BidChoice:
    auction: Json
    store_id: int
    amount: int
    ceiling: int
    surplus: float
    portfolio: frozenset[int]


class PortfolioStrategy(OptimalStrategy):
    supports_auto_ticks = True
    automatic_ticks = True

    def reset(self) -> None:
        super().reset()
        self.valuation_key: tuple | None = None
        self.portfolios: dict[frozenset[int], PortfolioValue] = {}
        self.rankings: list[int] = []
        self.probe_done = False
        self.probe_uncertain = False
        self.probe_supplier: int | None = None
        self.tick_bounds: tuple[int, int] | None = None
        self.observed_limit: int | None = None
        self.operating_plans: dict[int, PricePlan] = {}
        self.forecast_plans: dict[int, PricePlan] = {}
        self.trial_prices: dict[int, int] = {}

    def portfolio(self, world: World, ids: set[int]) -> PortfolioValue:
        key = frozenset(ids)
        if key not in self.portfolios:
            self.portfolios[key] = evaluate_portfolio(world, ids, economics(world))
        return self.portfolios[key]

    def prepare(self, world: World) -> None:
        if not world.suppliers or not world.stores:
            return
        key = (world.rules, tuple(sorted(world.settings.items())),
               tuple((s["id"], s["pricePerUnit"], s["capacityPerTick"], s.get("usedCapacity", 0)) for s in world.suppliers),
               tuple((s["id"], s["shelfCapacity"], s.get("owner")) for s in world.stores.values()),
               tuple((z["id"], z["name"], z["population"]) for z in world.zones.values()),
               tuple((s, tuple(sorted(names))) for s, names in sorted(world.memberships.items())))
        if self.valuation_key == key:
            return
        self.valuation_key = key
        self.portfolios.clear()
        self.values = {s: self.portfolio(world, {s}).positions[s] for s in world.stores}
        self.rankings = sorted(self.values, key=lambda s: self.values[s].profit, reverse=True)
        # Default two-store games get a complete pair analysis already in LOBBY.
        if world.phase == "LOBBY" and world.settings.get("maxStoresPerTeam", 2) >= 2:
            for pair in combinations(world.stores, 2):
                self.portfolio(world, set(pair))
        LOG.debug("V4 intrinsic ranking: %s", [(world.stores[s]["name"], round(self.values[s].profit)) for s in self.rankings])

    def ranked_bids(self, world: World, due: list[Json]) -> list[BidChoice]:
        rounds = {}
        for auction in world.auctions.values():
            store = self.auction_store(world, auction)
            if store:
                rounds[store["id"]] = auction
        self.prepare(world)
        owned = {s["id"] for s in world.owned()}
        leading = {s for s, a in rounds.items() if a.get("currentLeader") == world.team}
        mandatory = owned | leading
        slots = world.settings.get("maxStoresPerTeam", 2)
        if len(mandatory) >= slots:
            return []
        min_bid = world.settings.get("minBid", 1)

        def purchase_price(s: int) -> int:
            auction = rounds.get(s, {})
            high = auction.get("currentHighBid", 0)
            return high if s in leading else max(min_bid, high + 1)

        committed = sum(purchase_price(s) for s in leading)
        baseline = self.portfolio(world, mandatory).profit
        available = {s for s, store in world.stores.items()
                     if not store.get("owner") and (s not in self.auctioned or s in rounds)} - mandatory
        choices = []
        for auction in due:
            store = self.auction_store(world, auction)
            if not store or store["id"] not in available:
                continue
            s = store["id"]
            amount = purchase_price(s)
            immediate = mandatory | {s}
            value = self.portfolio(world, immediate)
            marginal = max(0.0, value.profit - baseline)
            ceiling = max(0, min(math.floor(self.bid_fraction * marginal),
                math.floor(world.balance - committed - value.reserve), world.settings.get("maxBid", 1_000_000)))
            if amount > ceiling or amount <= self.bid_amounts.get(auction["roundId"], 0):
                continue
            # One-step pair lookahead; speculative partner benefits never raise
            # the bid ceiling above the value of stores actually secured.
            options = [immediate]
            if len(immediate) < slots:
                options += [immediate | {partner} for partner in available - {s}]
            best_surplus, best_portfolio = -math.inf, immediate
            for ids in options:
                portfolio = self.portfolio(world, ids)
                acquisition = sum(purchase_price(i) for i in ids - owned)
                if acquisition + portfolio.reserve > world.balance:
                    continue
                surplus = portfolio.profit - baseline - acquisition
                if surplus > best_surplus:
                    best_surplus, best_portfolio = surplus, ids
            if best_surplus > 0:
                choices.append(BidChoice(auction, s, amount, ceiling, best_surplus, frozenset(best_portfolio)))
        return sorted(choices, key=lambda c: (c.surplus, self.values[c.store_id].profit - c.amount, -c.amount), reverse=True)

    def auction(self, world: World, now_ms: float | None = None, now: float | None = None) -> None:
        if world.phase != "AUCTION" or not world.suppliers:
            return
        self.defend_new_stores(world)
        now_ms = time.time() * 1000 if now_ms is None else now_ms
        now = time.monotonic() if now is None else now
        if now - self.last_bid_at < world.settings.get("bidCooldownMs", 500) / 1000:
            return
        for auction in world.auctions.values():
            self.auction_store(world, auction)  # Apply all disclosed memberships before valuation.
        due = [a for a in world.auctions.values() if a.get("status") != "CLOSED"
               and a.get("currentLeader") != world.team
               and self.client.latency_ms + 25 < a.get("endsAtEpochMs", 0) - now_ms
               and self.bid_window(world, a, a.get("endsAtEpochMs", 0) - now_ms)]
        choices = self.ranked_bids(world, due)
        if not choices:
            return
        choice = choices[0]
        self.last_bid_at = now
        if self.action("POST", "/auction/bid", {"roundId": choice.auction["roundId"], "amount": choice.amount}):
            self.bid_amounts[choice.auction["roundId"]] = choice.amount
            choice.auction.update(currentHighBid=choice.amount, currentLeader=world.team)
            LOG.info("V4 bid store=%s amount=%s ceiling=%s portfolioSurplus=%.0f portfolio=%s",
                     world.stores[choice.store_id]["name"], choice.amount, choice.ceiling,
                     choice.surplus, sorted(choice.portfolio))

    def discover_duration(self, world: World) -> bool:
        if self.probe_done:
            return not self.probe_uncertain
        if world.phase != "PLAYING" or not world.owned() or not world.suppliers:
            return False
        supplier = min(world.suppliers, key=lambda s: s["pricePerUnit"])
        self.probe_supplier = supplier["id"]
        try:
            self.client.request("POST", "/contracts", {"supplierId": supplier["id"],
                "storeId": world.owned()[0]["id"], "quantityPerTick": 1,
                "offeredPrice": supplier["pricePerUnit"], "durationTicks": PROBE_DURATION})
        except GameReset:
            raise
        except Deferred:
            return False
        except RequestError as error:
            match = re.search(r"Contract duration must not exceed the limit of (\d+) ticks", str(error))
            if error.status == 400 and match:
                limit = int(match[1])
                if not 1 <= limit <= MAX_GAME_TICKS:
                    LOG.error("Invalid contract limit in probe response: %s", limit)
                    self.probe_done, self.probe_uncertain = True, True
                    return False
                self.observed_limit = limit
                try:
                    self.tick_bounds = infer_tick_bounds(limit, world.rules.duration_fraction)
                except ValueError as invalid:
                    LOG.error("Cannot infer game length: %s; supply --playing-ticks and the actual fraction", invalid)
                    self.probe_done, self.probe_uncertain = True, True
                    return False
                low, high = self.tick_bounds
                world.rules = replace(world.rules, playing_ticks=max(low, world.tick + 1), contract_duration_limit=limit)
                self.probe_done = True
                self.valuation_key = None
                LOG.info("Contract limit=%s; playingTicks in [%s, %s] assuming fraction=%s; using conservative horizon=%s",
                         limit, low, high, world.rules.duration_fraction, world.rules.playing_ticks)
                return True
            # Do not silently reinterpret an ownership, phase, or balance error
            # as a duration. Retry only after another complete game frame.
            LOG.warning("Duration probe unavailable: %s", error)
            return False
        # The checked server cannot accept this duration. If its contract API
        # changes, stop new orders and reconcile/cancel any unexpected probe.
        self.probe_done, self.probe_uncertain = True, True
        LOG.error("Duration probe unexpectedly accepted; pausing supply until it is reconciled")
        return False

    def rival_price(self, rival: Json, zone_id: int, eco: Economics) -> float:
        if rival["id"] in self.trial_prices:
            return self.trial_prices[rival["id"]]
        return super().rival_price(rival, zone_id, eco)

    def optimise_group(self, world: World, ids: set[int], eco: Economics, *, forecast: bool = False) -> dict[int, PricePlan]:
        contexts = {}
        ticks_left = world.rules.playing_ticks - (world.tick + 1)
        for s in ids:
            store = world.stores[s]
            stock = store["shelfCapacity"] if forecast else projected_stock(world, store)
            pools = demand_pools(world, store)
            active = [c for c in world.contracts if c["storeId"] == s and c["status"] == "ACTIVE"]
            qty = sum(c["quantityPerTick"] for c in active)
            floor = sum(c["quantityPerTick"] * c["offeredPrice"] * c["durationTicks"] /
                        max(1, c["endTick"] - c["startTick"]) for c in active) / qty if qty else eco.effective_cost
            if ticks_left <= 4 or not math.isfinite(floor):
                floor = eco.minimum
            target = min(store["shelfCapacity"], sum(willing_demand(pools, eco.optimal_price, eco.reserve_price).values()))
            profit = self.profits.get(s, target * max(0, eco.optimal_price - floor))
            rating_value = profit * ticks_left * 0.35 if ticks_left > 4 else 0.0
            if store["rating"] >= world.rules.max_rating - 0.05:
                rating_value *= 0.2
            contexts[s] = stock, pools, floor, rating_value
        if eco.minimum > eco.reserve_price:
            return {s: PricePlan(math.ceil(eco.reserve_price), stock, {z: 0 for z in pools})
                    for s, (stock, pools, _, _) in contexts.items()}
        best_score, best = -math.inf, {}
        try:
            for price in range(eco.minimum, math.ceil(eco.reserve_price) + 1):
                self.trial_prices = {s: price for s in ids}
                plans, score = {}, 0.0
                for s, (stock, pools, floor, rating_value) in contexts.items():
                    willing = willing_demand(pools, price, eco.reserve_price)
                    sold = allocate_stock(stock, willing)
                    delta = self.rating_delta(world, world.stores[s], price, willing, sold, eco)
                    plans[s] = PricePlan(price, stock, sold, delta)
                    score += sum(sold.values()) * (price - floor) + delta * rating_value
                if score >= best_score:
                    best_score, best = score, plans
        finally:
            self.trial_prices.clear()
        return best

    def supply_target(self, world: World, store: Json, eco: Economics) -> tuple[int, int]:
        if store["id"] not in self.forecast_plans:
            owned = {s["id"] for s in world.owned()}
            for group in connected_groups(world, owned, controlled_only=True):
                self.forecast_plans.update(self.optimise_group(world, group, eco, forecast=True))
        plan = self.forecast_plans[store["id"]]
        return sum(plan.sold.values()), plan.price

    def audit(self, world: World, eco: Economics) -> None:
        super().audit(world, eco)
        self.forecast_plans.clear()  # Cancellations may have changed replacement costs.

    def plan_price(self, world: World, store: Json, eco: Economics) -> PricePlan:
        if store["id"] not in self.operating_plans:
            owned = {s["id"] for s in world.owned()}
            for group in connected_groups(world, owned, controlled_only=True):
                ready = {s for s in group if projected_stock(world, world.stores[s]) > 0}
                for s in group - ready:
                    pools = demand_pools(world, world.stores[s])
                    self.operating_plans[s] = PricePlan(math.ceil(eco.reserve_price), 0, {z: 0 for z in pools})
                if ready:
                    self.operating_plans.update(self.optimise_group(world, ready, eco))
        return self.operating_plans[store["id"]]

    def trade(self, world: World) -> None:
        if world.phase != "PLAYING" or not world.suppliers:
            return
        self.operating_plans.clear()
        self.forecast_plans.clear()
        if self.automatic_ticks and not self.discover_duration(world):
            if self.probe_uncertain:
                for contract in list(world.contracts):
                    if contract["durationTicks"] == PROBE_DURATION and contract["supplierId"] == self.probe_supplier:
                        self.cancel(world, contract)
            return
        if self.tick_bounds:
            # A PLAYING tick proves the final FINISHED tick is still ahead.
            # Beyond the inferred lower bound, keep liquidation conservative.
            low, high = self.tick_bounds
            if world.tick >= high:
                LOG.error("Live tick contradicts inferred horizon; provide exact --playing-ticks")
                self.probe_uncertain = True
                return
            world.rules = replace(world.rules, playing_ticks=max(low, world.tick + 1))
        super().trade(world)


if __name__ == "__main__":
    raise SystemExit(main(PortfolioStrategy, "V4"))

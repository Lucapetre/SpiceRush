#!/usr/bin/env python3
"""V3: discrete multi-zone optimization, adaptive supply and auction allocation."""

from __future__ import annotations

import math
from statistics import median

if __package__:
    from .bot_v2 import CompetitiveStrategy
    from .strategy_common import (Economics, Json, PricePlan, StoreValue, World, allocate_stock,
                                  demand_pools, main, projected_stock, willing_demand)
else:
    from bot_v2 import CompetitiveStrategy
    from strategy_common import (Economics, Json, PricePlan, StoreValue, World, allocate_stock,
                                 demand_pools, main, projected_stock, willing_demand)


class OptimalStrategy(CompetitiveStrategy):
    def reset(self) -> None:
        super().reset()
        self.markups: dict[int, int] = {}
        self.outcomes: set[tuple[int, int]] = set()
        self.activated: set[int] = set()
        self.zone_averages: dict[int, float] = {}
        self.predictions: dict[int, tuple[int, float, PricePlan]] = {}
        self.profits: dict[int, float] = {}

    def bid_ceiling(self, world: World, store: Json, values: dict[int, StoreValue]) -> float:
        ceiling = super().bid_ceiling(world, store, values)
        value = values[store["id"]]
        slots = max(1, world.settings.get("maxStoresPerTeam", 2) - len(world.owned()))
        ranked = sorted((v.profit for v in values.values()), reverse=True)
        top_threshold = ranked[max(0, math.ceil(len(ranked) * 0.2) - 1)]
        reserve = value.reserve + sum(values[s["id"]].reserve for s in world.owned())
        if slots > 1 and value.profit < top_threshold:
            ceiling = min(ceiling, (world.balance - reserve) / slots * 1.2)
        # A concurrent batch is identified from the open rounds when the public
        # endpoint omits auctionStrategy. Attempts still respect the team-wide
        # cooldown: literally simultaneous bids would be rejected by the server.
        parallel = world.settings.get("auctionStrategy") == "ZONE_PARALLEL" or len(world.auctions) > 1
        if not parallel:
            remaining = [v.profit for store_id, v in values.items()
                         if store_id not in self.auctioned and not world.stores[store_id].get("owner")]
            if remaining and value.profit < median(remaining):
                ceiling *= 0.7
        return max(0.0, ceiling)

    def offered_price(self, supplier: Json) -> int:
        return supplier["pricePerUnit"] + self.markups.get(supplier["id"], 0)

    def bid_window(self, world: World, auction: Json, remaining_ms: float) -> bool:
        if self.is_opening_bid(world, auction):
            return True
        eligible = sum(a.get("currentLeader") != world.team for a in world.auctions.values())
        if eligible <= 1:
            return super().bid_window(world, auction, remaining_ms)
        # Reserve enough time for each attempt under the global bid cooldown.
        # The final attempt still has the ordinary sniping margin.
        duration_ms = world.settings.get("roundDurationSeconds", 10) * 1000
        window = max(1000, self.client.latency_ms + 600) + (eligible - 1) * world.settings.get("bidCooldownMs", 500)
        return remaining_ms <= min(duration_ms, window)

    def update_markups(self, world: World) -> None:
        global_demand = sum(z["population"] for z in world.zones.values()) * world.rules.demand_per_customer * 0.5
        capacity = sum(s["capacityPerTick"] for s in world.suppliers)
        for supplier in world.suppliers:
            self.markups.setdefault(supplier["id"], int(global_demand >= capacity * 0.85))
        for contract in world.contracts:
            contract_id, supplier_id = contract["contractId"], contract["supplierId"]
            submitted = contract.get("submittedTick", contract["endTick"] - contract["durationTicks"])
            if contract["status"] == "QUEUED" and world.tick > submitted:
                outcome = (contract_id, world.tick)
                if outcome not in self.outcomes:
                    self.markups[supplier_id] = self.markups.get(supplier_id, 0) + 2
                    self.outcomes.add(outcome)
            elif contract["status"] == "ACTIVE" and contract_id not in self.activated:
                if contract.get("startTick") == submitted + 1:
                    self.markups[supplier_id] = max(0, self.markups.get(supplier_id, 0) - 1)
                self.activated.add(contract_id)

    def audit(self, world: World, eco: Economics) -> None:
        self.update_markups(world)
        self.adapt_zone_averages(world, eco)
        super().audit(world, eco)
        for contract in list(world.contracts):
            if contract["status"] != "ACTIVE" or world.tick != contract["endTick"] - 1:
                continue
            store = world.stores.get(contract["storeId"])
            if not store:
                continue
            target, expected_price = self.supply_target(world, store, eco)
            covered = projected_stock(world, store, exclude=contract["contractId"]) >= target
            # Calculate the actual refund rather than assuming startTick was
            # submittedTick + 1: delayed activation changes the arbitrage value.
            remaining = max(0, contract["durationTicks"] - (world.tick - contract["startTick"]))
            last_delivery_cost = (1 - world.rules.cancel_penalty) * remaining * contract["offeredPrice"]
            if covered or last_delivery_cost > expected_price:
                self.cancel(world, contract)

    def adapt_zone_averages(self, world: World, eco: Economics) -> None:
        for store in world.owned():
            previous = self.predictions.pop(store["id"], None)
            if previous is None:
                continue
            tick, rating, plan = previous
            if world.tick != tick + 1 or rating <= world.rules.min_rating or rating >= world.rules.max_rating:
                continue
            predicted_rating = max(world.rules.min_rating, min(world.rules.max_rating, rating + plan.delta))
            residual = store["rating"] - predicted_rating
            for zone_id, sold in plan.sold.items():
                zone = world.zones[zone_id]
                rivals = [s for s in world.zone_stores(zone) if s["id"] != store["id"]]
                if sold <= 0 or not rivals or all(s.get("pricing") is not None for s in rivals):
                    continue
                old = self.zone_averages.get(zone_id, eco.reserve_price * 0.5)
                self.zone_averages[zone_id] = max(eco.minimum, min(eco.reserve_price,
                    old + residual / max(world.rules.rating_scale, 1e-9) * old * 0.25))

    def rival_price(self, rival: Json, zone_id: int, eco: Economics) -> float:
        for price in rival.get("pricing") or []:
            if price["productCategory"] == eco.category and price["qualityTier"] == eco.quality:
                return price["price"]
        if rival.get("pricing") is not None:
            return 0.0  # Publicly visible missing pricing sells at zero.
        return self.zone_averages.get(zone_id, math.floor(eco.reserve_price * 0.5 + 0.5))

    def rating_delta(self, world: World, store: Json, price: int, willing: dict[int, int],
                     sold: dict[int, int], eco: Economics) -> float:
        total_sold, demand = sum(sold.values()), sum(willing.values())
        if demand <= 0:
            return 0.0
        gap = total_sold / demand - world.rules.fulfillment_target
        delta = gap * (world.rules.fulfillment_reward if gap >= 0 else world.rules.stockout_penalty)
        if total_sold <= 0:
            return delta
        for zone_id, units in sold.items():
            if units <= 0:
                continue
            zone = world.zones[zone_id]
            rivals = [s for s in world.zone_stores(zone) if s["id"] != store["id"]]
            value, volume = price * units, units
            competing_sales = False
            for rival in rivals:
                rival_price = self.rival_price(rival, zone_id, eco)
                rival_pools = demand_pools(world, rival)
                rival_demand = willing_demand(rival_pools, rival_price, eco.reserve_price)
                # Public inventory is not exposed by /game/state. Quantities are
                # estimated from visible demand; own stores have exact stock.
                if rival.get("owner") == world.team:
                    rival_sales = allocate_stock(projected_stock(world, rival), rival_demand).get(zone_id, 0)
                else:
                    rival_sales = rival_demand.get(zone_id, 0)
                if rival_sales > 0:
                    competing_sales = True
                    value += rival_price * rival_sales
                    volume += rival_sales
            if competing_sales and value > 0:
                average = value / volume
                delta += units / total_sold * (average - price) / average * world.rules.rating_scale
        return delta

    def plan_price(self, world: World, store: Json, eco: Economics) -> PricePlan:
        stock = projected_stock(world, store)
        pools = demand_pools(world, store)
        if stock <= 0 or eco.minimum > eco.reserve_price:
            return PricePlan(math.ceil(eco.reserve_price), stock, {zone: 0 for zone in pools})
        ticks_left = world.rules.playing_ticks - (world.tick + 1)
        active = [c for c in world.contracts if c["storeId"] == store["id"] and c["status"] == "ACTIVE"]
        quantity = sum(c["quantityPerTick"] for c in active)
        floor = sum(c["quantityPerTick"] * c["offeredPrice"] * c["durationTicks"] /
                    max(1, c["endTick"] - c["startTick"]) for c in active) / quantity if quantity else eco.effective_cost
        if ticks_left <= 4 or not math.isfinite(floor):
            floor = eco.minimum
        theoretical_sales = min(store["shelfCapacity"], sum(willing_demand(pools, eco.optimal_price, eco.reserve_price).values()))
        average_profit = self.profits.get(store["id"], theoretical_sales * max(0, eco.optimal_price - floor))
        rating_value = average_profit * ticks_left * 0.35 if ticks_left > 4 else 0.0
        if store["rating"] >= world.rules.max_rating - 0.05:
            rating_value *= 0.2
        best_score, best = -math.inf, None
        for price in range(eco.minimum, math.ceil(eco.reserve_price) + 1):
            willing = willing_demand(pools, price, eco.reserve_price)
            sold = allocate_stock(stock, willing)
            delta = self.rating_delta(world, store, price, willing, sold, eco)
            gain = sum(sold.values()) * (price - floor)
            score = gain + delta * rating_value
            if score >= best_score:  # Stable equal-score preference: higher price.
                best_score, best = score, PricePlan(price, stock, sold, delta)
        assert best is not None
        return best

    def trade(self, world: World) -> None:
        if world.phase != "PLAYING":
            return
        super().trade(world)
        # Save only successfully applied decisions for next tick's feedback.
        for store in world.owned():
            plan = self.applied_plans.get(store["id"])
            if plan is not None:
                self.predictions[store["id"]] = (world.tick, store["rating"], plan)
                # Revenue less expected wholesale replacement cost is a smooth
                # estimate when private per-store financials are unavailable.
                minimum = min(s["pricePerUnit"] for s in world.suppliers)
                profit = sum(plan.sold.values()) * max(0, plan.price - minimum)
                self.profits[store["id"]] = 0.8 * self.profits.get(store["id"], profit) + 0.2 * profit


if __name__ == "__main__":
    raise SystemExit(main(OptimalStrategy, "V3"))

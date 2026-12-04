#!/usr/bin/env python3
"""V2: sniping, queued-contract rescue, empty-shelf defense and endgame."""

from __future__ import annotations

import math

if __package__:
    from .strategy_common import (BaseStrategy, Economics, Json, PricePlan, World, allocate_stock,
                                  cancellation_refund, demand_pools, economics, main, net_unit_cost,
                                  projected_stock, value_store, willing_demand)
else:
    from strategy_common import (BaseStrategy, Economics, Json, PricePlan, World, allocate_stock,
                                 cancellation_refund, demand_pools, economics, main, net_unit_cost,
                                 projected_stock, value_store, willing_demand)


class CompetitiveStrategy(BaseStrategy):
    bid_fraction = 0.45
    split_orders = True

    def reset(self) -> None:
        super().reset()
        self.value_groups: dict[int, str] = {}
        self.loss_streak = 0
        self.closed_bids: dict[int, tuple[int, str | None]] = {}
        self.resolved_bids: set[int] = set()
        self.bid_increments: dict[tuple[int, int, int], int] = {}

    def group_outposts(self) -> None:
        ranked = sorted((value.profit for value in self.values.values() if value.profit > 0), reverse=True)
        fraction = self.auction_policy.opening_top_fraction
        top = ranked[math.ceil(len(ranked) * fraction) - 1] if ranked and fraction else math.inf
        middle = ranked[math.ceil(len(ranked) * max(0.6, fraction)) - 1] if ranked else math.inf
        self.value_groups = {s: "high" if value.profit > 0 and value.profit >= top else
                            "medium" if value.profit > 0 and value.profit >= middle else "low"
                            for s, value in self.values.items()}

    def prepare(self, world: World) -> None:
        if world.suppliers and world.stores:
            eco = economics(world)
            self.values = {s: value_store(world, store, eco, self.bid_fraction) for s, store in world.stores.items()}
            self.group_outposts()

    def is_opening_bid(self, world: World, auction: Json) -> bool:
        store = self.auction_store(world, auction)
        return bool(self.auction_policy.opening_bid and store and self.value_groups.get(store["id"]) == "high"
                    and auction.get("currentHighBid", 0) == 0 and auction["roundId"] not in self.bid_amounts)

    def bid_amount(self, world: World, auction: Json, ceiling: float) -> int | None:
        cap = math.floor(ceiling)
        minimum = world.settings.get("minBid", 1)
        high = auction.get("currentHighBid", 0)
        if self.is_opening_bid(world, auction):
            amount = min(cap, max(minimum, self.auction_policy.opening_bid))
            return amount if amount >= max(minimum, self.auction_policy.min_increment) and amount > high else None
        policy = self.auction_policy
        extra = max(0, self.loss_streak - policy.loss_threshold + 1) * policy.loss_step
        if max(minimum, high + policy.min_increment + extra) > cap:
            return None
        # A stable quote for a given observed high bid prevents each polling
        # pass from rerolling its way around the intended random increment.
        key = (auction["roundId"], high, self.loss_streak)
        if key not in self.bid_increments:
            self.bid_increments[key] = self.auction_rng.randint(policy.min_increment, policy.max_increment) + extra
        return min(cap, max(minimum, high + self.bid_increments[key]))

    def auction_closed(self, auction: Json, store_id: int) -> None:
        super().auction_closed(auction, store_id)
        round_id = auction["roundId"]
        if round_id in self.bid_amounts and round_id not in self.resolved_bids:
            self.closed_bids[round_id] = (store_id, auction.get("winOutcome"))

    def confirm_auctions(self, world: World) -> None:
        for round_id, (store_id, outcome) in list(self.closed_bids.items()):
            store = world.stores.get(store_id)
            if store is None:
                continue
            owner = store.get("owner")
            if owner is None and world.phase == "AUCTION" and outcome not in {"NO_BIDS", "NO_WINNER"}:
                continue  # The close event can precede committed ownership.
            self.loss_streak = 0 if owner == world.team else self.loss_streak + 1
            self.resolved_bids.add(round_id)
            del self.closed_bids[round_id]

    def bid_window(self, world: World, auction: Json, remaining_ms: float) -> bool:
        if self.is_opening_bid(world, auction):
            return True
        duration_ms = world.settings.get("roundDurationSeconds", 10) * 1000
        window = 800 if duration_ms <= 3000 else max(1000, self.client.latency_ms + 600)
        return remaining_ms <= window

    def cancel(self, world: World, contract: Json) -> bool:
        if not self.action("DELETE", f"/contracts/{contract['contractId']}"):
            return False
        world.balance += cancellation_refund(contract, world.tick, world.rules)
        world.contracts = [c for c in world.contracts if c["contractId"] != contract["contractId"]]
        if contract["status"] == "ACTIVE":
            for supplier in world.suppliers:
                if supplier["id"] == contract["supplierId"]:
                    supplier["usedCapacity"] = max(0, supplier.get("usedCapacity", 0) - contract["quantityPerTick"])
        return True

    def audit(self, world: World, eco: Economics) -> None:
        for contract in list(world.contracts):
            if contract["status"] != "QUEUED":
                continue
            if contract["endTick"] <= world.tick + 1:
                self.cancel(world, contract)
                continue
            # submittedTick is not part of ContractsEvent; endTick is fixed at
            # submission, so it can be recovered exactly even after reconnects.
            submitted = contract.get("submittedTick", contract["endTick"] - contract["durationTicks"])
            deliveries = min(contract["endTick"], world.rules.playing_ticks) - (world.tick + 1)
            store = world.stores.get(contract["storeId"])
            expected_price = self.supply_target(world, store, eco)[1] if store else eco.optimal_price
            if world.tick > submitted and (deliveries <= 0 or
                    contract["offeredPrice"] * contract["durationTicks"] / deliveries > expected_price * 0.95):
                self.cancel(world, contract)

    def profitable(self, world: World, offer: int, expected_price: int, eco: Economics) -> bool:
        return net_unit_cost(offer, world.rules.duration, world.tick, world.rules) < expected_price * 0.9

    def plan_price(self, world: World, store: Json, eco: Economics) -> PricePlan:
        stock = projected_stock(world, store)
        pools = demand_pools(world, store)
        if stock <= 0 or eco.minimum > eco.reserve_price:
            return PricePlan(math.ceil(eco.reserve_price), stock, {zone: 0 for zone in pools})
        if world.rules.playing_ticks - (world.tick + 1) > 4:
            return super().plan_price(world, store, eco)
        # Inventory still on the shelf at FINISHED is worth minSupplierPrice.
        candidates = []
        for price in range(eco.minimum, math.ceil(eco.reserve_price) + 1):
            sold = allocate_stock(stock, willing_demand(pools, price, eco.reserve_price))
            candidates.append((sum(sold.values()) * (price - eco.minimum), price, sold))
        _, price, sold = max(candidates, key=lambda entry: (entry[0], entry[1]))
        return PricePlan(price, stock, sold)


if __name__ == "__main__":
    raise SystemExit(main(CompetitiveStrategy, "V2"))

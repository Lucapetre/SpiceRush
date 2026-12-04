#!/usr/bin/env python3
"""V2: sniping, queued-contract rescue, empty-shelf defense and endgame."""

from __future__ import annotations

import math

if __package__:
    from .strategy_common import (BaseStrategy, Economics, Json, PricePlan, World, allocate_stock,
                                  cancellation_refund, demand_pools, main, net_unit_cost,
                                  projected_stock, willing_demand)
else:
    from strategy_common import (BaseStrategy, Economics, Json, PricePlan, World, allocate_stock,
                                 cancellation_refund, demand_pools, main, net_unit_cost,
                                 projected_stock, willing_demand)


class CompetitiveStrategy(BaseStrategy):
    bid_fraction = 0.45
    split_orders = True

    def bid_window(self, world: World, auction: Json, remaining_ms: float) -> bool:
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

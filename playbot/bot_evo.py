#!/usr/bin/env python3
"""Evolvable Spice Rush bot supporting parameterized genomes and generation upgrades."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from itertools import combinations
import json
import logging
import math
from pathlib import Path
import signal
import time
from urllib.parse import urlsplit

if __package__:
    from .bot_v1 import SurvivalStrategy
    from .bot_v2 import CompetitiveStrategy
    from .bot_v3 import OptimalStrategy
    from .bot_v4 import (
        PROBE_DURATION,
        BidChoice,
        OutpostValue,
        PortfolioStrategy,
        PortfolioValue,
        best_common_price,
        connected_groups,
        evaluate_portfolio,
    )
    from .strategy_common import (
        LIVE,
        BaseStrategy,
        Economics,
        GameClient,
        Json,
        PricePlan,
        Rules,
        Runner,
        StoreValue,
        World,
        allocate_stock,
        cancellation_refund,
        demand_pools,
        economics,
        game_round,
        incoming,
        inventory,
        net_unit_cost,
        projected_stock,
        willing_demand,
    )
else:
    from bot_v1 import SurvivalStrategy
    from bot_v2 import CompetitiveStrategy
    from bot_v3 import OptimalStrategy
    from bot_v4 import (
        PROBE_DURATION,
        BidChoice,
        OutpostValue,
        PortfolioStrategy,
        PortfolioValue,
        best_common_price,
        connected_groups,
        evaluate_portfolio,
    )
    from strategy_common import (
        LIVE,
        BaseStrategy,
        Economics,
        GameClient,
        Json,
        PricePlan,
        Rules,
        Runner,
        StoreValue,
        World,
        allocate_stock,
        cancellation_refund,
        demand_pools,
        economics,
        game_round,
        incoming,
        inventory,
        net_unit_cost,
        projected_stock,
        willing_demand,
    )

LOG = logging.getLogger("playbot.evo")


@dataclass(frozen=True)
class Genome:
    """Strategy genome configuring auction, supply, pricing, and endgame heuristics."""

    name: str = "Evo-Default"
    family: str = "evo"  # "v1", "v2", "v3", "v4", "evo"
    bid_fraction: float = 0.45
    reserve_mult: float = 1.25
    snipe_window_ms: int = 800  # 0 = always open; >0 = remaining_ms <= snipe_window_ms
    jump_bid_ratio: float = 0.0  # fraction of remaining ceiling headroom to jump above high bid
    open_jump_ratio: float = 0.0  # fraction of ceiling to jump even on opening bid
    selective_floor_quantile: float = 0.0  # 0..1: skip early uncontested mediocre stores below quantile
    monopoly_bid_bonus: float = 1.0  # multiplier for monopoly/low-competition positions
    rating_weight: float = 0.35
    monopoly_zero_rating: bool = False  # Gen 3+/4+: rating has 0 value in pure monopoly zones
    smart_rival_prior: bool = False  # Gen 4+: equilibrium prior for unknown rival prices
    proactive_markup: bool = False  # Gen 3+: preemptive supplier offer markup from scarcity
    markup_aggression: float = 0.5  # 0..1 scaling for preemptive supplier bid
    shelf_buffer_ticks: float = 0.0  # Gen 3+: extra ticks of demand to keep on shelf to bridge renewals
    actual_price_target: bool = False  # Gen 3+: compute supply target at planned price, not static eco
    fast_start_supply: bool = False  # Gen 3+: submit initial contracts at tick 0 right when PLAYING starts
    max_markup_cap: int = 999  # Cap both reactive and proactive supplier premiums
    endgame_precision: bool = False  # Gen 5+: tight endgame cutoff, cancel check & drain pricing
    margin_threshold: float = 0.90  # minimum profitability cutoff (offered effective cost < price * threshold)
    capital_synergy: bool = False  # Gen 6+: supplier-bottleneck & capital-efficiency auction adjustments
    split_orders: bool = True
    contract_ticks: int = 0  # 0 = server maximum; shorter cycles release working capital in long games
    rating_horizon_ticks: int = 0  # 0 = full remaining game; optional bounded planning horizon
    buffer_stock_only: bool = False  # Build a reserve gradually rather than permanently over-ordering

    def __post_init__(self) -> None:
        if self.family not in {"v1", "v2", "v3", "v4", "evo"} or not self.name:
            raise ValueError("Invalid genome name or strategy family")
        for field in ("bid_fraction", "reserve_mult", "jump_bid_ratio", "open_jump_ratio", "selective_floor_quantile",
                      "monopoly_bid_bonus", "rating_weight", "markup_aggression", "shelf_buffer_ticks", "margin_threshold"):
            if not math.isfinite(getattr(self, field)) or getattr(self, field) < 0:
                raise ValueError(f"Invalid finite nonnegative genome field: {field}")
        if (self.bid_fraction > 1 or self.jump_bid_ratio > 1 or self.open_jump_ratio > 1
                or self.selective_floor_quantile >= 1 or self.margin_threshold > 1 or self.markup_aggression > 1
                or self.reserve_mult <= 0 or self.monopoly_bid_bonus <= 0
                or min(self.contract_ticks, self.rating_horizon_ticks, self.max_markup_cap, self.snipe_window_ms) < 0):
            raise ValueError("Genome settings exceed supported strategy bounds")


class EvoStrategy(PortfolioStrategy):
    """Configurable strategy evolving across generations on top of PortfolioStrategy."""

    supports_auto_ticks = True
    automatic_ticks = False

    def __init__(self, client: GameClient, genome: Genome) -> None:
        self.genome = genome
        super().__init__(client)
        self.bid_fraction = genome.bid_fraction
        self.split_orders = genome.split_orders

    def reset(self) -> None:
        super().reset()
        self.bid_fraction = self.genome.bid_fraction
        self.split_orders = self.genome.split_orders
        self.evo_portfolios: dict[frozenset[int], PortfolioValue] = {}
        self.last_supplier_scarcity: float = 0.0

    # --- Valuation & Auction Logic ---

    def _eval_portfolio(self, world: World, ids: set[int], eco: Economics) -> PortfolioValue:
        if not ids:
            return PortfolioValue({})

        # Custom portfolio valuation with tuned working-capital reserve & monopoly/bottleneck awareness
        alpha = min(1.0, world.rules.playing_ticks / 400)
        demand = {store_id: 0.0 for store_id in ids}
        pressure = {store_id: 0.0 for store_id in ids}
        is_monopoly_store = {store_id: True for store_id in ids}

        for zone in world.zones.values():
            members = {s["id"] for s in world.zone_stores(zone, owned_only=False)}
            selected = members & ids
            if not selected:
                continue
            count = len(members)
            external = count - len(selected)
            if external > 0:
                for store_id in selected:
                    is_monopoly_store[store_id] = False
            share = (1 - alpha) / count + alpha * 4.5 / (4.5 * len(selected) + 2.5 * external)
            contribution = zone["population"] * share * world.rules.demand_per_customer
            for store_id in selected:
                demand[store_id] += contribution
                pressure[store_id] += contribution * (1 + external)

        average = {s: pressure[s] / demand[s] if demand[s] else 1.0 for s in ids}
        beta = {s: 1 / (1 + 0.08 * (average[s] - 1)) for s in ids}
        groups = connected_groups(world, ids)
        capacities = {s: float(world.stores[s]["shelfCapacity"]) for s in ids}
        available = sorted(
            ((s["pricePerUnit"], max(0, s["capacityPerTick"] - s.get("usedCapacity", 0))) for s in world.suppliers),
            key=lambda item: item[0],
        )
        supply_capacity = sum(qty for _, qty in available)
        cost = eco.effective_cost

        def prices_for(unit_cost: float) -> dict[int, float]:
            result = {}
            for group in groups:
                price = best_common_price(
                    eco.reserve_price,
                    unit_cost,
                    {s: demand[s] for s in group},
                    capacities,
                    any(average[s] > 1 + 1e-9 for s in group),
                )
                result.update({s: price for s in group})
            return result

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

        # If capital_synergy is active and global supplier capacity is tight relative to total demand,
        # account for expected supplier markup competition in effective cost.
        if self.genome.capital_synergy and supply_capacity > 0:
            global_dem = sum(z["population"] for z in world.zones.values()) * world.rules.demand_per_customer * 0.45
            if global_dem > supply_capacity:
                scarcity_markup = min(4.0, (global_dem / supply_capacity - 1.0) * 3.0)
                cost = cost + scarcity_markup

        prices = prices_for(cost)
        horizon = max(0, world.rules.playing_ticks - 3)
        result = {}
        for s in ids:
            sales = min(capacities[s], demand[s] * max(0, 1 - prices[s] / eco.reserve_price))
            profit = sales * max(0, prices[s] - cost) * beta[s] * horizon if math.isfinite(cost) else 0.0
            if is_monopoly_store[s]:
                profit *= self.genome.monopoly_bid_bonus
            reserve = sales * (cost * (world.rules.duration - 1) if math.isfinite(cost) else 0) * self.genome.reserve_mult
            max_bid = max(
                0,
                min(
                    math.floor(self.genome.bid_fraction * profit),
                    math.floor(world.settings.get("startingBalance", world.balance) - reserve),
                ),
            )
            result[s] = OutpostValue(profit, reserve, max_bid, demand[s], average[s], beta[s], prices[s], sales, cost)
        return PortfolioValue(result)

    def portfolio(self, world: World, ids: set[int]) -> PortfolioValue:
        key = frozenset(ids)
        if key not in self.evo_portfolios:
            self.evo_portfolios[key] = self._eval_portfolio(world, ids, economics(world))
        return self.evo_portfolios[key]

    def prepare(self, world: World) -> None:
        if not world.suppliers or not world.stores:
            return
        self._use_contract_cycle(world)
        key = (
            world.rules,
            tuple(sorted(world.settings.items())),
            tuple((s["id"], s["pricePerUnit"], s["capacityPerTick"], s.get("usedCapacity", 0)) for s in world.suppliers),
            tuple((s["id"], s["shelfCapacity"], s.get("owner")) for s in world.stores.values()),
            tuple((z["id"], z["name"], z["population"]) for z in world.zones.values()),
            tuple((s, tuple(sorted(names))) for s, names in sorted(world.memberships.items())),
        )
        if self.valuation_key == key:
            return
        self.valuation_key = key
        self.evo_portfolios.clear()
        self.portfolios.clear()
        self.values = {s: self.portfolio(world, {s}).positions[s] for s in world.stores}
        self.group_outposts()
        self.rankings = sorted(self.values, key=lambda s: self.values[s].profit, reverse=True)
        if world.phase == "LOBBY" and world.settings.get("maxStoresPerTeam", 2) >= 2:
            for pair in combinations(world.stores, 2):
                self.portfolio(world, set(pair))

    def bid_window(self, world: World, auction: Json, remaining_ms: float) -> bool:
        if self.is_opening_bid(world, auction):
            return True
        if self.genome.snipe_window_ms <= 0:
            return True
        duration_ms = world.settings.get("roundDurationSeconds", 10) * 1000
        eligible = sum(a.get("currentLeader") != world.team for a in world.auctions.values())
        extra = max(0, eligible - 1) * world.settings.get("bidCooldownMs", 500)
        window = min(duration_ms, max(self.genome.snipe_window_ms, int(self.client.latency_ms + 450)) + extra)
        return remaining_ms <= window

    def auction(self, world: World, now_ms: float | None = None, now: float | None = None) -> None:
        if world.phase != "AUCTION" or not world.suppliers:
            return
        self.defend_new_stores(world)
        now_ms = time.time() * 1000 if now_ms is None else now_ms
        now = time.monotonic() if now is None else now
        if now - self.last_bid_at < world.settings.get("bidCooldownMs", 500) / 1000:
            return
        for auction in world.auctions.values():
            self.auction_store(world, auction)
        self.prepare(world)
        due = [
            a
            for a in world.auctions.values()
            if a.get("status") != "CLOSED"
            and a.get("currentLeader") != world.team
            and self.client.latency_ms + 25 < a.get("endsAtEpochMs", 0) - now_ms
            and self.bid_window(world, a, a.get("endsAtEpochMs", 0) - now_ms)
        ]
        choices = self.ranked_bids(world, due)
        if not choices:
            return
        choice = choices[0]

        # Selective store filtering: don't burn a store slot early on weak stores when
        # many unauctioned high-value stores remain.
        if self.genome.selective_floor_quantile > 0 and self.rankings:
            remaining_unauctioned = [
                s for s in self.rankings
                if s not in self.auctioned and not world.stores[s].get("owner")
            ]
            if len(remaining_unauctioned) > 8:
                vals = sorted(self.values[s].profit for s in remaining_unauctioned)
                cutoff_idx = min(len(vals) - 1, int(len(vals) * self.genome.selective_floor_quantile))
                if self.values[choice.store_id].profit < vals[cutoff_idx]:
                    return

        # Jump bidding: step forward decisively in fast rounds rather than +1 ping-ponging.
        bid_amount = choice.amount
        has_leader = bool(choice.auction.get("currentLeader"))
        remaining_ms = choice.auction.get("endsAtEpochMs", 0) - now_ms
        cooldown_ms = world.settings.get("bidCooldownMs", 500)
        if choice.ceiling > bid_amount:
            if not has_leader and self.genome.open_jump_ratio > 0:
                jump = math.floor((choice.ceiling - bid_amount) * self.genome.open_jump_ratio)
                if jump > 0:
                    bid_amount = min(choice.ceiling, bid_amount + jump)
            elif self.genome.jump_bid_ratio > 0 and (has_leader or remaining_ms <= cooldown_ms * 2.5):
                headroom = choice.ceiling - bid_amount
                jump = math.floor(headroom * self.genome.jump_bid_ratio)
                if jump > 0:
                    bid_amount = min(choice.ceiling, bid_amount + jump)

        self.last_bid_at = now
        if self.action("POST", "/auction/bid", {"roundId": choice.auction["roundId"], "amount": bid_amount}):
            self.bid_amounts[choice.auction["roundId"]] = bid_amount
            choice.auction.update(currentHighBid=bid_amount, currentLeader=world.team)
            LOG.info(
                "[%s] Bid store=%s amount=%s ceiling=%s surplus=%.0f",
                self.genome.name,
                world.stores[choice.store_id]["name"],
                bid_amount,
                choice.ceiling,
                choice.surplus,
            )

    # --- Pricing & Rating Logic ---

    def _is_pure_monopoly(self, world: World, store: Json) -> bool:
        for zone in world.zones.values():
            if not world.in_zone(store["id"], zone):
                continue
            rivals = [s for s in world.zone_stores(zone) if s.get("owner") != world.team]
            if rivals:
                return False
        return True

    def rival_price(self, rival: Json, zone_id: int, eco: Economics) -> float:
        if rival["id"] in self.trial_prices:
            return self.trial_prices[rival["id"]]
        for price in rival.get("pricing") or []:
            if price["productCategory"] == eco.category and price["qualityTier"] == eco.quality:
                return price["price"]
        if rival.get("pricing") is not None:
            return 0.0
        if self.genome.smart_rival_prior:
            default_prior = game_round((eco.reserve_price + eco.effective_cost) / 2) if math.isfinite(eco.effective_cost) else eco.optimal_price
            return self.zone_averages.get(zone_id, default_prior)
        return self.zone_averages.get(zone_id, math.floor(eco.reserve_price * 0.5 + 0.5))

    def _rating_value_for_store(self, world: World, store: Json, eco: Economics, floor: float, ticks_left: int) -> float:
        if ticks_left <= 4:
            return 0.0
        if self.genome.monopoly_zero_rating and self._is_pure_monopoly(world, store):
            return 0.0
        pools = demand_pools(world, store)
        theoretical_sales = min(
            store["shelfCapacity"],
            sum(willing_demand(pools, eco.optimal_price, eco.reserve_price).values()),
        )
        average_profit = self.profits.get(store["id"], theoretical_sales * max(0, eco.optimal_price - floor))
        horizon = min(ticks_left, self.genome.rating_horizon_ticks) if self.genome.rating_horizon_ticks > 0 else ticks_left
        rating_value = average_profit * horizon * self.genome.rating_weight
        if store["rating"] >= world.rules.max_rating - 0.05:
            rating_value *= 0.2
        return rating_value

    def plan_price(self, world: World, store: Json, eco: Economics) -> PricePlan:
        if store["id"] not in self.operating_plans:
            owned = {s["id"] for s in world.owned()}
            group = next(
                group for group in connected_groups(world, owned, controlled_only=True) if store["id"] in group
            )
            if len(group) == 1:
                self.operating_plans[store["id"]] = self._plan_single_store(world, store, eco)
            else:
                ready = {s for s in group if projected_stock(world, world.stores[s]) > 0}
                for s in group - ready:
                    pools = demand_pools(world, world.stores[s])
                    self.operating_plans[s] = PricePlan(math.ceil(eco.reserve_price), 0, {z: 0 for z in pools})
                if ready:
                    self.operating_plans.update(self._optimise_group(world, ready, eco))
        return self.operating_plans[store["id"]]

    def _plan_single_store(self, world: World, store: Json, eco: Economics) -> PricePlan:
        stock = projected_stock(world, store)
        pools = demand_pools(world, store)
        if stock <= 0 or eco.minimum > eco.reserve_price:
            return PricePlan(math.ceil(eco.reserve_price), stock, {zone: 0 for zone in pools})

        ticks_left = world.rules.playing_ticks - (world.tick + 1)
        active = [c for c in world.contracts if c["storeId"] == store["id"] and c["status"] == "ACTIVE"]
        quantity = sum(c["quantityPerTick"] for c in active)
        floor = (
            sum(
                c["quantityPerTick"] * c["offeredPrice"] * c["durationTicks"] / max(1, c["endTick"] - c["startTick"])
                for c in active
            )
            / quantity
            if quantity
            else eco.effective_cost
        )
        # Endgame liquidation: in final ticks (<= 4 or <= duration-1), marginal selling value only needs
        # to beat liquidation floor (min supplier price) unless we still have active renewal decisions.
        endgame_window = 4 if not self.genome.endgame_precision else max(2, world.rules.duration - 1)
        if ticks_left <= endgame_window or not math.isfinite(floor):
            floor = eco.minimum

        rating_value = self._rating_value_for_store(world, store, eco, floor, ticks_left)
        best_score, best = -math.inf, None
        for price in range(eco.minimum, math.ceil(eco.reserve_price) + 1):
            willing = willing_demand(pools, price, eco.reserve_price)
            sold = allocate_stock(stock, willing)
            delta = self.rating_delta(world, store, price, willing, sold, eco)
            gain = sum(sold.values()) * (price - floor)
            score = gain + delta * rating_value
            if score >= best_score:
                best_score, best = score, PricePlan(price, stock, sold, delta)
        assert best is not None
        return best

    def _optimise_group(self, world: World, ids: set[int], eco: Economics) -> dict[int, PricePlan]:
        contexts = {}
        ticks_left = world.rules.playing_ticks - (world.tick + 1)
        endgame_window = 4 if not self.genome.endgame_precision else max(2, world.rules.duration - 1)
        for s in ids:
            store = world.stores[s]
            stock = projected_stock(world, store)
            pools = demand_pools(world, store)
            active = [c for c in world.contracts if c["storeId"] == s and c["status"] == "ACTIVE"]
            qty = sum(c["quantityPerTick"] for c in active)
            floor = (
                sum(
                    c["quantityPerTick"] * c["offeredPrice"] * c["durationTicks"] / max(1, c["endTick"] - c["startTick"])
                    for c in active
                )
                / qty
                if qty
                else eco.effective_cost
            )
            if ticks_left <= endgame_window or not math.isfinite(floor):
                floor = eco.minimum
            rating_value = self._rating_value_for_store(world, store, eco, floor, ticks_left)
            contexts[s] = stock, pools, floor, rating_value

        if eco.minimum > eco.reserve_price:
            return {
                s: PricePlan(math.ceil(eco.reserve_price), stock, {z: 0 for z in pools})
                for s, (stock, pools, _, _) in contexts.items()
            }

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

    # --- Supply & Contract Logic ---

    def _use_contract_cycle(self, world: World) -> None:
        if self.genome.contract_ticks <= 0:
            return
        maximum = self.observed_limit or max(1, min(world.rules.playing_ticks, math.floor(world.rules.playing_ticks * world.rules.duration_fraction)))
        desired = min(maximum, self.genome.contract_ticks)
        if world.rules.contract_duration_limit != desired:
            world.rules = replace(world.rules, contract_duration_limit=desired)

    def update_markups(self, world: World) -> None:
        """Apply the genome's cap to inherited reactive supplier premiums."""
        super().update_markups(world)
        for supplier_id in self.markups:
            self.markups[supplier_id] = min(self.genome.max_markup_cap, self.markups[supplier_id])

    def _compute_proactive_markups(self, world: World, eco: Economics) -> None:
        if not self.genome.proactive_markup:
            self.update_markups(world)
            return

        sorted_sups = sorted(world.suppliers, key=lambda s: (s["pricePerUnit"], s["id"]))
        total_demand = sum(z["population"] for z in world.zones.values()) * world.rules.demand_per_customer * 0.55
        total_cap = sum(s["capacityPerTick"] for s in sorted_sups)
        scarcity = total_demand / max(1, total_cap)

        for idx, supplier in enumerate(sorted_sups):
            sid = supplier["id"]
            if sid not in self.markups:
                next_price = sorted_sups[idx + 1]["pricePerUnit"] if idx + 1 < len(sorted_sups) else int(eco.optimal_price * 0.65)
                gap = max(0, next_price - supplier["pricePerUnit"])
                if scarcity >= 0.90:
                    # Bid part of the gap to next supplier upfront so we win queue activation on tick 1.
                    initial = max(1, math.floor(gap * self.genome.markup_aggression))
                elif scarcity >= 0.70:
                    initial = 1 if gap >= 2 else 0
                else:
                    initial = 0
                self.markups[sid] = min(self.genome.max_markup_cap, initial)

        # Still adapt dynamically from actual queue outcomes, capped to prevent runaway wars
        for contract in world.contracts:
            contract_id, supplier_id = contract["contractId"], contract["supplierId"]
            submitted = contract.get("submittedTick", contract["endTick"] - contract["durationTicks"])
            if contract["status"] == "QUEUED" and world.tick > submitted:
                outcome = (contract_id, world.tick)
                if outcome not in self.outcomes:
                    self.markups[supplier_id] = min(
                        self.genome.max_markup_cap,
                        self.markups.get(supplier_id, 0) + 2,
                    )
                    self.outcomes.add(outcome)
            elif contract["status"] == "ACTIVE" and contract_id not in self.activated:
                if contract.get("startTick") == submitted + 1:
                    self.markups[supplier_id] = max(0, self.markups.get(supplier_id, 0) - 1)
                self.activated.add(contract_id)

    def supply_target(self, world: World, store: Json, eco: Economics) -> tuple[int, int]:
        pools = demand_pools(world, store)
        if not self.genome.actual_price_target:
            ref_price = eco.optimal_price
        else:
            # Use the applied operating price, or the portfolio estimate while empty.
            plan = self.applied_plans.get(store["id"])
            if plan is not None and plan.stock > 0:
                ref_price = plan.price
            elif store["id"] in self.values:
                ref_price = max(eco.minimum, min(math.ceil(eco.reserve_price), round(self.values[store["id"]].price)))
            else:
                ref_price = eco.optimal_price

        base_demand = sum(willing_demand(pools, ref_price, eco.reserve_price).values())
        ticks_left = world.rules.playing_ticks - (world.tick + 1)

        # Bridge buffer prevents 1-tick stockout when an ACTIVE contract expires before renewal activates,
        # but decays to 0 in endgame so we don't sit on leftover inventory.
        if self.genome.endgame_precision and ticks_left <= world.rules.duration + 1:
            buffer = 0.0
        else:
            buffer = self.genome.shelf_buffer_ticks
        target = min(store["shelfCapacity"], round(base_demand * (1.0 + buffer)))
        if self.genome.buffer_stock_only:
            # Buffer is an inventory goal, not extra demand on every delivery.
            # Amortize any shortfall over a contract's useful delivery ticks.
            residual = max(0, projected_stock(world, store) - base_demand)
            goal = min(max(0, store["shelfCapacity"] - base_demand), base_demand * buffer)
            refill = math.ceil(max(0, goal - residual) / max(1, world.rules.duration - 1))
            target = min(store["shelfCapacity"], base_demand + refill)
        return target, ref_price

    def profitable(self, world: World, offer: int, expected_price: int, eco: Economics) -> bool:
        net = net_unit_cost(offer, world.rules.duration, world.tick, world.rules)
        if self.genome.endgame_precision:
            # In endgame, also ensure net cost beats expected liquidation/sale blend
            remaining = world.rules.playing_ticks - (world.tick + 1)
            if remaining < 2:
                return False
            return net < expected_price * self.genome.margin_threshold
        return net < expected_price * self.genome.margin_threshold

    def audit(self, world: World, eco: Economics) -> None:
        self._compute_proactive_markups(world, eco)
        self.adapt_zone_averages(world, eco)

        # Base V2 queued audit
        for contract in list(world.contracts):
            if contract["status"] != "QUEUED":
                continue
            if contract["endTick"] <= world.tick + 1:
                self.cancel(world, contract)
                continue
            submitted = contract.get("submittedTick", contract["endTick"] - contract["durationTicks"])
            deliveries = min(contract["endTick"], world.rules.playing_ticks) - (world.tick + 1)
            store = world.stores.get(contract["storeId"])
            expected_price = self.supply_target(world, store, eco)[1] if store else eco.optimal_price
            if world.tick > submitted and (
                deliveries <= 0
                or contract["offeredPrice"] * contract["durationTicks"] / deliveries > expected_price * 0.95
            ):
                self.cancel(world, contract)

        # V3/Gen-5 active endTick-1 audit
        for contract in list(world.contracts):
            if contract["status"] != "ACTIVE" or world.tick != contract["endTick"] - 1:
                continue
            store = world.stores.get(contract["storeId"])
            if not store:
                continue
            target, expected_price = self.supply_target(world, store, eco)
            covered = projected_stock(world, store, exclude=contract["contractId"]) >= target
            remaining = max(0, contract["durationTicks"] - (world.tick - contract["startTick"]))
            last_delivery_cost = (1 - world.rules.cancel_penalty) * remaining * contract["offeredPrice"]
            if self.genome.endgame_precision:
                # Account for whether this final delivery actually sells at expected_price or stays unsold (worth eco.minimum)
                pools = demand_pools(world, store)
                willing_total = sum(willing_demand(pools, expected_price, eco.reserve_price).values())
                proj_without = projected_stock(world, store, exclude=contract["contractId"])
                marginal_value = expected_price if proj_without < willing_total else eco.minimum
                if covered or last_delivery_cost >= marginal_value:
                    self.cancel(world, contract)
            elif covered or last_delivery_cost > expected_price:
                self.cancel(world, contract)

    def trade(self, world: World) -> None:
        if world.phase != "PLAYING" or not world.suppliers:
            return
        if self.automatic_ticks and not self.discover_duration(world):
            if self.probe_uncertain:
                for contract in list(world.contracts):
                    if contract["durationTicks"] == PROBE_DURATION and contract["supplierId"] == self.probe_supplier:
                        self.cancel(world, contract)
            return
        if self.tick_bounds:
            low, high = self.tick_bounds
            if world.tick >= high:
                self.probe_uncertain = True
                LOG.error("Live tick contradicts inferred horizon; supply exact --playing-ticks")
                return
            world.rules = replace(world.rules, playing_ticks=max(low, world.tick + 1))
        self._use_contract_cycle(world)
        self.operating_plans.clear()
        eco = economics(world)
        self.defend_new_stores(world)
        self.audit(world, eco)
        plans = {}
        self.applied_plans = plans
        for store in world.owned():
            plan = self.plan_price(world, store, eco)
            if self.set_price(store, plan.price, eco):
                plans[store["id"]] = plan
                self.predictions[store["id"]] = (world.tick, store["rating"], plan)
                minimum = min(s["pricePerUnit"] for s in world.suppliers)
                profit = sum(plan.sold.values()) * max(0, plan.price - minimum)
                self.profits[store["id"]] = 0.8 * self.profits.get(store["id"], profit) + 0.2 * profit

        if world.tick >= world.rules.playing_ticks - 1 or world.rules.duration <= 1:
            return

        alive = [c for c in world.contracts if c["status"] in LIVE]
        count = len(alive)
        pending: dict[int, int] = {}
        for contract in alive:
            if contract["status"] == "QUEUED":
                sid = contract["supplierId"]
                pending[sid] = pending.get(sid, 0) + contract["quantityPerTick"]
        free = {
            s["id"]: max(0, s["capacityPerTick"] - s.get("usedCapacity", 0) - pending.get(s["id"], 0))
            for s in world.suppliers
        }

        for store in world.owned():
            plan = plans.get(store["id"])
            if plan is None:
                continue
            target, forecast_price = self.supply_target(world, store, eco)
            if inventory(store) > 1.5 * target and self.genome.shelf_buffer_ticks <= 0.1:
                continue
            stock_after = max(0, plan.stock - sum(plan.sold.values()))
            secured = incoming(world, store["id"], world.tick + 2, queued=True)
            needed = max(0, min(store["shelfCapacity"] - stock_after - secured, target - secured))
            expected_price = forecast_price if plan.stock == 0 else min(forecast_price, plan.price)
            for supplier in sorted(world.suppliers, key=lambda s: (self.offered_price(s), s["id"])):
                if needed <= 0 or count >= min(256, world.rules.max_contracts):
                    break
                offer = self.offered_price(supplier)
                if not self.profitable(world, offer, expected_price, eco):
                    continue
                qty = min(needed, free[supplier["id"]], world.balance // (offer * world.rules.duration))
                if qty <= 0:
                    continue
                if not self.action(
                    "POST",
                    "/contracts",
                    {
                        "supplierId": supplier["id"],
                        "storeId": store["id"],
                        "quantityPerTick": qty,
                        "offeredPrice": offer,
                        "durationTicks": world.rules.duration,
                    },
                ):
                    return
                world.balance -= offer * qty * world.rules.duration
                free[supplier["id"]] -= qty
                needed -= qty
                count += 1
                LOG.info(
                    "[%s] Order store=%s supplier=%s qty=%s dur=%s offer=%s",
                    self.genome.name,
                    store["name"],
                    supplier["name"],
                    qty,
                    world.rules.duration,
                    offer,
                )
                if not self.split_orders:
                    break


def build_strategy(client: GameClient, genome: Genome) -> BaseStrategy:
    """Instantiate the requested bot family with genome overrides."""
    if genome.family == "v1":
        strat = SurvivalStrategy(client)
        strat.bid_fraction = genome.bid_fraction
        return strat
    if genome.family == "v2":
        strat = CompetitiveStrategy(client)
        strat.bid_fraction = genome.bid_fraction
        return strat
    if genome.family == "v3":
        strat = OptimalStrategy(client)
        strat.bid_fraction = genome.bid_fraction
        return strat
    if genome.family == "v4":
        strat = PortfolioStrategy(client)
        strat.bid_fraction = genome.bid_fraction
        return strat
    return EvoStrategy(client, genome)


class EvoRunner(Runner):
    """Extends Runner to allow immediate tick-0 contracting when PLAYING starts."""

    def __init__(self, client: GameClient, strategy: BaseStrategy, rules: Rules, map_data: Json | None = None, fast_start: bool = False) -> None:
        super().__init__(client, strategy, rules, map_data)
        self.fast_start = fast_start

    def refresh(self) -> None:
        super().refresh()
        if self.fast_start and self.world.phase == "PLAYING" and self.world.tick == 0 and self.traded_tick < 0:
            self.traded_tick = 0
            self.strategy.trade(self.world)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="SpiceRush evolvable strategy runner",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--server", default="http://localhost:8080")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--playing-ticks", type=int, help="Exact playing horizon; Evo/V4 can infer it when omitted")
    parser.add_argument("--auction-ticks", type=int, default=500, help="Provisional horizon for the target 500-tick contest")
    parser.add_argument("--duration-fraction", type=float, default=0.1)
    parser.add_argument("--genome-json", required=True, help="JSON string or path to genome config")
    parser.add_argument("--map-data", type=Path)
    parser.add_argument("--log-level", choices=("debug", "info", "error"), default="info")
    args = parser.parse_args(argv)

    server = urlsplit(args.server)
    if server.scheme not in {"http", "https"} or not server.netloc:
        parser.error("--server must be an HTTP(S) base URL")

    logging.basicConfig(level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(message)s")
    raw_genome = args.genome_json.strip()
    if raw_genome.startswith("{"):
        genome_dict = json.loads(raw_genome)
    else:
        genome_dict = json.loads(Path(raw_genome).read_text(encoding="utf-8"))
    genome = Genome(**genome_dict)
    if args.playing_ticks is None and genome.family not in {"evo", "v4"}:
        parser.error("--playing-ticks is required for baseline V1–V3 families")
    if (args.playing_ticks is not None and not 1 <= args.playing_ticks <= 100000) or not 1 <= args.auction_ticks <= 100000:
        parser.error("Playing and provisional horizons must be in [1, 100000]")
    if not math.isfinite(args.duration_fraction) or not 0 < args.duration_fraction <= 1:
        parser.error("--duration-fraction must be in (0, 1]")

    rules = Rules(playing_ticks=args.playing_ticks or args.auction_ticks, duration_fraction=args.duration_fraction)
    client = GameClient(args.server, args.api_key)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: client.stopped.set())

    map_data = json.loads(args.map_data.read_text()) if args.map_data else None
    strategy = build_strategy(client, genome)
    strategy.automatic_ticks = args.playing_ticks is None
    LOG.info("Starting %s (family=%s, bid_fraction=%.2f)", genome.name, genome.family, genome.bid_fraction)
    return EvoRunner(client, strategy, rules, map_data, fast_start=genome.fast_start_supply).run()


if __name__ == "__main__":
    raise SystemExit(main())

"""V4 mathematical valuations, portfolio decisions and bounded duration discovery."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot_v4 import (PROBE_DURATION, PortfolioStrategy, best_common_price, connected_groups,
                    evaluate_portfolio, infer_tick_bounds)
from bot_v3 import OptimalStrategy
from strategy_common import Deferred, GameReset, RequestError, Rules, World, economics, parse_args
from test_strategy_variants import RecordingClient, SUPPLIER


def map_world(zones, capacities, ticks=50, phase="LOBBY"):
    """zones: [(name, population, [store IDs])], all memberships disclosed."""
    world = World("Beta", 100000, Rules(ticks), phase=phase,
                  suppliers=[{**deepcopy(SUPPLIER), "capacityPerTick": 100000}],
                  settings={"startingBalance": 100000, "minBid": 1, "maxBid": 1000000,
                            "maxStoresPerTeam": 2, "bidCooldownMs": 500, "roundDurationSeconds": 10})
    world.stores = {s: {"id": s, "name": f"Outpost {s}", "shelfCapacity": capacity, "owner": None,
                        "rating": 3.0, "inventory": [], "pricing": []} for s, capacity in capacities.items()}
    world.memberships = {s: set() for s in capacities}
    for zone_id, (name, population, members) in enumerate(zones, 1):
        world.zones[zone_id] = {"id": zone_id, "name": name, "population": population}
        for s in members:
            world.memberships[s].add(name)
    return world


def auction(s, high=0, leader=None):
    return {"roundId": s, "storeName": f"Outpost {s}", "currentHighBid": high,
            "currentLeader": leader, "endsAtEpochMs": 10000, "status": "OPEN"}


class ValuationTests(unittest.TestCase):
    def test_demand_limited_monopoly_matches_closed_form_profit(self):
        world = map_world([("Solo", 100, [1])], {1: 100})
        eco = economics(world)
        value = evaluate_portfolio(world, {1}, eco).positions[1]
        expected_tick_profit = 150 * (54 - 22.5) ** 2 / (4 * 54)
        self.assertAlmostEqual(value.profit, expected_tick_profit * 47)
        self.assertAlmostEqual(value.price, (54 + 22.5) / 2)
        self.assertEqual(value.beta, 1)

    def test_shelf_limited_monopoly_raises_price_to_clear_exact_capacity(self):
        world = map_world([("Solo", 100, [1])], {1: 5})
        value = evaluate_portfolio(world, {1}, economics(world)).positions[1]
        self.assertAlmostEqual(value.price, 54 * (1 - 5 / 150))
        self.assertAlmostEqual(value.sales, 5)
        self.assertAlmostEqual(value.profit, 5 * (value.price - 22.5) * 47)

    def test_competition_caps_price_and_applies_demand_weighted_pressure(self):
        world = map_world([("Quiet", 20, [1]), ("Crowded", 100, [1, 2, 3, 4, 5])],
                          {1: 5, 2: 100, 3: 100, 4: 100, 5: 100})
        value = evaluate_portfolio(world, {1}, economics(world)).positions[1]
        alpha = 50 / 400
        crowded_share = (1 - alpha) / 5 + alpha * 4.5 / (4.5 + 2.5 * 4)
        quiet, crowded = 20 * 1.5, 100 * crowded_share * 1.5
        average = (quiet + crowded * 5) / (quiet + crowded)
        self.assertAlmostEqual(value.adjusted_demand, quiet + crowded)
        self.assertAlmostEqual(value.average_competitors, average)
        self.assertAlmostEqual(value.beta, 1 / (1 + 0.08 * (average - 1)))
        self.assertAlmostEqual(value.price, 38.25)

    def test_long_game_changes_best_position_from_monopoly_to_growth_capacity(self):
        world = map_world([("Solo", 100, [1]), ("Growth", 400, [2, 3, 4, 5, 6])],
                          {1: 20, 2: 100, 3: 100, 4: 100, 5: 100, 6: 100})
        short = {s: evaluate_portfolio(world, {s}, economics(world)).profit for s in (1, 2)}
        self.assertGreater(short[1], short[2])
        world.rules = replace(world.rules, playing_ticks=1800)
        long = {s: evaluate_portfolio(world, {s}, economics(world)).profit for s in (1, 2)}
        self.assertGreater(long[2], long[1])

    def test_unused_shelf_capacity_does_not_inflate_value_or_working_capital(self):
        world = map_world([("Solo", 10, [1])], {1: 100})
        normal = evaluate_portfolio(world, {1}, economics(world)).positions[1]
        world.stores[1]["shelfCapacity"] = 10000
        oversized = evaluate_portfolio(world, {1}, economics(world)).positions[1]
        self.assertAlmostEqual(normal.profit, oversized.profit)
        self.assertAlmostEqual(normal.reserve, oversized.reserve)
        self.assertAlmostEqual(normal.reserve, normal.sales * 18 * 5 * 1.25)

    def test_complete_duopoly_unlocks_common_high_price_without_double_counting_population(self):
        world = map_world([("Duopoly", 200, [1, 2])], {1: 5, 2: 5})
        eco = economics(world)
        isolated = sum(evaluate_portfolio(world, {s}, eco).profit for s in (1, 2))
        pair = evaluate_portfolio(world, {1, 2}, eco)
        self.assertGreater(pair.profit, isolated)
        self.assertEqual(pair.positions[1].price, pair.positions[2].price)
        self.assertGreater(pair.positions[1].price, eco.optimal_price)
        self.assertEqual(pair.positions[1].beta, 1)
        self.assertAlmostEqual(sum(v.adjusted_demand for v in pair.positions.values()), 200 * 1.5)

    def test_shared_nonexclusive_zones_account_for_portfolio_cannibalization(self):
        world = map_world([("Shared", 400, [1, 2, 3, 4])], {s: 100 for s in range(1, 5)}, ticks=1800)
        eco = economics(world)
        singles = sum(evaluate_portfolio(world, {s}, eco).positions[s].adjusted_demand for s in (1, 2))
        paired = evaluate_portfolio(world, {1, 2}, eco)
        self.assertLess(sum(v.adjusted_demand for v in paired.positions.values()), singles)
        self.assertTrue(all(v.beta < 1 for v in paired.positions.values()))

    def test_separate_zones_preserve_additive_values(self):
        world = map_world([("North", 100, [1]), ("South", 100, [2])], {1: 100, 2: 100})
        eco = economics(world)
        self.assertAlmostEqual(evaluate_portfolio(world, {1, 2}, eco).profit,
                               evaluate_portfolio(world, {1}, eco).profit + evaluate_portfolio(world, {2}, eco).profit)

    def test_shared_supplier_capacity_is_not_promised_twice(self):
        world = map_world([("North", 100, [1]), ("South", 100, [2])], {1: 100, 2: 100})
        world.suppliers[0]["capacityPerTick"] = 5
        pair = evaluate_portfolio(world, {1, 2}, economics(world))
        self.assertLessEqual(sum(v.sales for v in pair.positions.values()), 5 + 1e-8)
        world.suppliers[0]["usedCapacity"] = 5
        empty = evaluate_portfolio(world, {1, 2}, economics(world))
        self.assertEqual(empty.profit, 0)

    def test_cost_curve_includes_more_expensive_supplier_and_activation(self):
        world = map_world([("Solo", 100, [1])], {1: 100})
        world.suppliers[0]["capacityPerTick"] = 1
        world.suppliers.append({**world.suppliers[0], "id": 8, "pricePerUnit": 24, "capacityPerTick": 100})
        value = evaluate_portfolio(world, {1}, economics(world)).positions[1]
        self.assertGreater(value.unit_cost, 18 * 5 / 4)
        self.assertLessEqual(value.unit_cost, 24 * 5 / 4)

    def test_no_delivery_duration_and_no_margin_have_zero_intrinsic_value(self):
        world = map_world([("Solo", 100, [1])], {1: 100}, ticks=5)
        self.assertEqual(evaluate_portfolio(world, {1}, economics(world)).profit, 0)
        world.rules = replace(world.rules, playing_ticks=50, elasticity=0.5)
        self.assertEqual(evaluate_portfolio(world, {1}, economics(world)).profit, 0)

    def test_piecewise_common_price_is_at_least_as_good_as_either_clearing_breakpoint(self):
        demand, capacity = {1: 150.0, 2: 60.0}, {1: 5.0, 2: 10.0}
        price = best_common_price(54, 22.5, demand, capacity, False)
        def profit(p):
            return sum(min(capacity[s], volume * (1 - p / 54)) * (p - 22.5) for s, volume in demand.items())
        for candidate in (38.25, 54 * (1 - 5 / 150), 54 * (1 - 10 / 60)):
            self.assertGreaterEqual(profit(price) + 1e-9, profit(candidate))


class AuctionTests(unittest.TestCase):
    def setUp(self):
        self.client = RecordingClient()
        self.strategy = PortfolioStrategy(self.client)
        self.strategy.automatic_ticks = False

    def test_lobby_ranks_singles_and_pairs_before_bidding(self):
        world = map_world([("North", 100, [1]), ("South", 120, [2])], {1: 100, 2: 100})
        self.strategy.prepare(world)
        self.assertEqual(self.strategy.rankings[0], 2)
        self.assertIn(frozenset({1, 2}), self.strategy.portfolios)
        self.assertEqual(self.client.calls, [])

    def test_lower_rank_with_greater_net_surplus_wins(self):
        world = map_world([("Large", 120, [1]), ("Affordable", 100, [2])], {1: 100, 2: 100}, phase="AUCTION")
        world.settings["maxStoresPerTeam"] = 1
        intrinsic = evaluate_portfolio(world, {1}, economics(world)).profit
        world.auctions = {1: auction(1, high=math.floor(intrinsic * 0.4)), 2: auction(2)}
        self.strategy.auction(world, now_ms=9500, now=0)
        self.assertEqual(self.client.calls[-1][2]["roundId"], 2)
        self.assertTrue(2 <= self.client.calls[-1][2]["amount"] <= 10)

    def test_owned_partner_synergy_beats_better_standalone_position(self):
        world = map_world([("Duopoly", 200, [1, 2]), ("Alternative", 15, [3])], {1: 5, 2: 5, 3: 100}, phase="AUCTION")
        world.stores[1]["owner"] = "Beta"
        world.auctions = {2: auction(2), 3: auction(3)}
        self.strategy.prepare(world)
        self.assertGreater(self.strategy.values[3].profit, self.strategy.values[2].profit)
        choices = self.strategy.ranked_bids(world, list(world.auctions.values()))
        self.assertEqual(choices[0].store_id, 2)
        self.assertEqual(choices[0].portfolio, frozenset({1, 2}))

    def test_future_partner_does_not_raise_current_bid_ceiling(self):
        world = map_world([("Duopoly", 200, [1, 2])], {1: 5, 2: 5}, phase="AUCTION")
        world.auctions = {1: auction(1)}
        choices = self.strategy.ranked_bids(world, list(world.auctions.values()))
        solo = self.strategy.values[1].profit
        self.assertLessEqual(choices[0].ceiling, math.floor(0.45 * solo))
        self.assertEqual(choices[0].portfolio, frozenset({1, 2}))

    def test_pending_leading_bid_reserves_plan_budget_and_slots(self):
        world = map_world([("North", 100, [1]), ("South", 100, [2])], {1: 100, 2: 100}, phase="AUCTION")
        world.auctions = {1: auction(1, high=99999, leader="Beta"), 2: auction(2)}
        self.assertEqual(self.strategy.ranked_bids(world, [world.auctions[2]]), [])
        world.auctions[1]["currentHighBid"] = 1
        world.settings["maxStoresPerTeam"] = 1
        self.assertEqual(self.strategy.ranked_bids(world, [world.auctions[2]]), [])

    def test_war_price_is_rejected_and_team_cooldown_is_respected(self):
        world = map_world([("North", 100, [1]), ("South", 100, [2])], {1: 100, 2: 100}, phase="AUCTION")
        self.strategy.prepare(world)
        world.auctions = {1: auction(1, high=int(self.strategy.values[1].profit * 0.9)), 2: auction(2)}
        self.strategy.auction(world, now_ms=9500, now=0)
        self.assertEqual(self.client.calls[-1][2]["roundId"], 2)
        before = len(self.client.calls)
        self.strategy.auction(world, now_ms=9700, now=0.2)
        self.assertEqual(len(self.client.calls), before)


class CoordinatedPricingTests(unittest.TestCase):
    def setUp(self):
        self.client = RecordingClient()
        self.strategy = PortfolioStrategy(self.client)
        self.strategy.automatic_ticks = False

    def test_controlled_duopoly_uses_identical_high_prices(self):
        world = map_world([("Duopoly", 200, [1, 2])], {1: 5, 2: 5}, phase="PLAYING")
        world.tick = 2
        for store in world.stores.values():
            store.update(owner="Beta", inventory=[{"quantity": 5}])
        eco = economics(world)
        plans = [self.strategy.plan_price(world, world.stores[s], eco) for s in (1, 2)]
        self.assertEqual(plans[0].price, plans[1].price)
        self.assertGreater(plans[0].price, eco.optimal_price)
        # Integer pricing can leave six willing units against five on the
        # shelf. The remaining delta must come entirely from fulfillment,
        # with no price-comparison penalty between the controlled stores.
        for plan in plans:
            willing = math.floor(150 * (1 - plan.price / 54) + 0.5)
            fulfillment = (sum(plan.sold.values()) / willing - 0.8) * 0.02
            self.assertAlmostEqual(plan.delta, fulfillment)
            self.assertGreaterEqual(plan.delta, 0)

    def test_empty_partner_keeps_reservation_price_without_stopping_funded_partner(self):
        world = map_world([("Duopoly", 200, [1, 2])], {1: 5, 2: 5}, phase="PLAYING")
        for store in world.stores.values():
            store["owner"] = "Beta"
        world.stores[1]["inventory"] = [{"quantity": 5}]
        eco = economics(world)
        funded = self.strategy.plan_price(world, world.stores[1], eco)
        empty = self.strategy.plan_price(world, world.stores[2], eco)
        self.assertGreater(sum(funded.sold.values()), 0)
        self.assertEqual(empty.price, math.ceil(eco.reserve_price))

    def test_procurement_keeps_stable_v3_targets_for_controlled_outposts(self):
        world = map_world([("Duopoly", 200, [1, 2])], {1: 5, 2: 100}, phase="PLAYING")
        world.tick = 1
        for store in world.stores.values():
            store["owner"] = "Beta"
        eco = economics(world)
        small_qty, small_price = self.strategy.supply_target(world, world.stores[1], eco)
        large_qty, large_price = self.strategy.supply_target(world, world.stores[2], eco)
        self.assertEqual(small_price, large_price)
        self.assertLessEqual(small_qty, 5)
        self.assertLess(large_qty, 100)
        self.assertGreater(large_qty, 0)
        self.strategy.trade(world)
        ordered = [body for _, path, body in self.client.calls if path == "/contracts"]
        self.assertEqual({o["storeId"]: o["quantityPerTick"] for o in ordered}, {1: small_qty, 2: large_qty})

    def test_unknown_membership_is_not_treated_as_full_control(self):
        world = map_world([("Zone", 100, [1, 2])], {1: 100, 2: 100, 3: 100})
        del world.memberships[3]
        self.assertEqual(len(connected_groups(world, {1, 2}, controlled_only=True)), 2)

    def test_ordinary_second_store_uses_the_first_stores_just_applied_price(self):
        world = map_world([("Contested", 200, [1, 2, 3])], {1: 100, 2: 100, 3: 100}, phase="PLAYING")
        world.tick = 1
        for s, quantity in ((1, 10), (2, 50)):
            world.stores[s].update(owner="Beta", inventory=[{"quantity": quantity}], pricing=[{
                "productCategory": "PRODUCE", "qualityTier": "STANDARD", "price": 54}])
        world.stores[3].update(owner="Rival", pricing=None)
        eco = economics(world)
        first = self.strategy.plan_price(world, world.stores[1], eco)
        self.strategy.set_price(world.stores[1], first.price, eco)
        expected = OptimalStrategy(self.client).plan_price(world, world.stores[2], eco)
        self.assertEqual(self.strategy.plan_price(world, world.stores[2], eco), expected)

    def test_supply_forecast_does_not_prepay_stock_to_chase_speculative_rating(self):
        world = map_world([("Contested", 200, [1, 2])], {1: 400, 2: 400}, phase="PLAYING")
        world.tick = 1
        world.stores[1]["owner"] = "Beta"
        world.stores[2].update(owner="Rival", pricing=None)
        eco = economics(world)
        quantity, price = self.strategy.supply_target(world, world.stores[1], eco)
        gain = quantity * (price - eco.effective_cost)
        baseline_quantity, baseline_price = OptimalStrategy(self.client).supply_target(world, world.stores[1], eco)
        baseline_margin = baseline_quantity * (baseline_price - eco.effective_cost)
        self.assertGreaterEqual(gain, baseline_margin)
        self.assertEqual((quantity, price), (baseline_quantity, baseline_price))

    def test_expensive_delayed_contract_does_not_shrink_profitable_replacement_orders(self):
        world = map_world([("Contested", 200, [1, 2])], {1: 400, 2: 400}, phase="PLAYING")
        world.tick = 3
        world.stores[1]["owner"] = "Beta"
        world.stores[2].update(owner="Rival", pricing=None)
        eco = economics(world)
        normal_target = self.strategy.supply_target(world, world.stores[1], eco)
        world.contracts = [{"contractId": 1, "supplierId": 7, "storeId": 1, "status": "ACTIVE",
                            "offeredPrice": 18, "quantityPerTick": 1, "durationTicks": 5,
                            "startTick": 3, "endTick": 6}]
        self.assertEqual(self.strategy.supply_target(world, world.stores[1], eco), normal_target)

    def test_new_endgame_stock_uses_a_profitable_v3_sale_reference(self):
        world = map_world([("Solo", 100, [1])], {1: 400}, phase="PLAYING")
        world.tick = 48
        world.stores[1]["owner"] = "Beta"
        eco = economics(world)
        quantity, price = self.strategy.supply_target(world, world.stores[1], eco)
        self.assertGreater(quantity, 0)
        self.assertEqual(price, eco.optimal_price)
        self.assertTrue(self.strategy.profitable(world, 18, price, eco))
        self.assertFalse(self.strategy.profitable(world, 24, price, eco))

    def test_last_profitable_delivery_is_kept_when_new_contracts_cannot_deliver(self):
        world = map_world([("Solo", 100, [1])], {1: 400}, phase="PLAYING")
        world.tick = 49
        world.stores[1]["owner"] = "Beta"
        world.contracts = [{"contractId": 1, "supplierId": 7, "storeId": 1, "status": "ACTIVE",
                            "offeredPrice": 18, "quantityPerTick": 20, "durationTicks": 5,
                            "startTick": 46, "endTick": 50}]
        self.strategy.audit(world, economics(world))
        self.assertEqual(len(world.contracts), 1)


class ProbeClient(RecordingClient):
    def __init__(self, response=None):
        super().__init__()
        self.response = response or RequestError(400, "HTTP_ERROR", "Contract duration must not exceed the limit of 5 ticks")

    def request(self, method, path, body=None):
        self.calls.append((method, path, deepcopy(body)))
        if path == "/contracts" and body["durationTicks"] == PROBE_DURATION:
            raise self.response


class DurationDiscoveryTests(unittest.TestCase):
    def world(self):
        world = map_world([("Solo", 100, [1])], {1: 100}, ticks=500, phase="PLAYING")
        world.tick = 1
        world.stores[1]["owner"] = "Beta"
        return world

    def test_floor_inversion_returns_range_and_respects_one_tick_clamp(self):
        self.assertEqual(infer_tick_bounds(5, 0.1), (50, 59))
        self.assertEqual(infer_tick_bounds(1, 0.1), (1, 19))
        self.assertEqual(infer_tick_bounds(5, 1), (5, 5))
        self.assertEqual(infer_tick_bounds(18, 0.3), (60, 63))
        with self.assertRaises(ValueError):
            infer_tick_bounds(10001, 0.1)

    def test_safe_probe_learns_duration_once_without_debiting_cash(self):
        client = ProbeClient()
        strategy, world = PortfolioStrategy(client), self.world()
        self.assertTrue(strategy.discover_duration(world))
        self.assertEqual(strategy.tick_bounds, (50, 59))
        self.assertEqual(world.rules.playing_ticks, 50)
        self.assertEqual(world.rules.duration, 5)
        self.assertEqual(world.balance, 100000)
        self.assertEqual(world.contracts, [])
        self.assertTrue(strategy.discover_duration(world))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][2]["quantityPerTick"], 1)
        self.assertEqual(client.calls[0][2]["durationTicks"], PROBE_DURATION)

    def test_probe_needs_playing_and_real_ownership(self):
        for phase, owner in (("LOBBY", "Beta"), ("AUCTION", "Beta"), ("PLAYING", None), ("FINISHED", "Beta")):
            with self.subTest(phase=phase, owner=owner):
                client = ProbeClient()
                strategy, world = PortfolioStrategy(client), self.world()
                world.phase, world.stores[1]["owner"] = phase, owner
                self.assertFalse(strategy.discover_duration(world))
                self.assertEqual(client.calls, [])

    def test_other_errors_never_become_a_false_duration(self):
        for error in (RequestError(400, "HTTP_ERROR", "Team does not own store 1"),
                      RequestError(400, "HTTP_ERROR", "Insufficient balance: need 50000"),
                      RequestError(503, "HTTP_ERROR", "Contract duration must not exceed the limit of 5 ticks"),
                      Deferred(429, "COOLDOWN", "retry later")):
            with self.subTest(error=str(error)):
                strategy, world = PortfolioStrategy(ProbeClient(error)), self.world()
                self.assertFalse(strategy.discover_duration(world))
                self.assertIsNone(strategy.tick_bounds)
                self.assertFalse(strategy.probe_done)
                self.assertEqual(world.rules.playing_ticks, 500)

    def test_game_reset_propagates_and_clears_probe_and_portfolio_caches(self):
        strategy, world = PortfolioStrategy(ProbeClient(GameReset(409, "GAME_RESET", "reset"))), self.world()
        with self.assertRaises(GameReset):
            strategy.discover_duration(world)
        strategy = PortfolioStrategy(ProbeClient())
        strategy.discover_duration(world)
        strategy.prepare(world)
        strategy.reset()
        self.assertFalse(strategy.probe_done)
        self.assertIsNone(strategy.tick_bounds)
        self.assertEqual(strategy.portfolios, {})
        self.assertEqual(strategy.operating_plans, {})

    def test_inferred_duration_overrides_fraction_rounding_and_short_horizon(self):
        client = ProbeClient()
        strategy, world = PortfolioStrategy(client), self.world()
        strategy.trade(world)
        orders = [body for _, path, body in client.calls if path == "/contracts" and body["durationTicks"] != PROBE_DURATION]
        self.assertTrue(orders)
        self.assertTrue(all(o["durationTicks"] == 5 for o in orders))
        self.assertEqual(world.rules.playing_ticks, 50)

    def test_live_tick_extends_lower_bound_conservatively_without_claiming_exact_length(self):
        strategy, world = PortfolioStrategy(ProbeClient()), self.world()
        strategy.discover_duration(world)
        world.tick = 55
        strategy.trade(world)
        self.assertEqual(world.rules.playing_ticks, 56)
        self.assertEqual(strategy.tick_bounds, (50, 59))

    def test_v4_optional_horizon_does_not_change_v3_required_option(self):
        args = parse_args("V4", ["--api-key", "test"], allow_auto_ticks=True)
        self.assertIsNone(args.playing_ticks)
        self.assertEqual(args.auction_ticks, 50)
        exact = parse_args("V4", ["--api-key", "test", "--playing-ticks", "75"], allow_auto_ticks=True)
        self.assertEqual(exact.playing_ticks, 75)


if __name__ == "__main__":
    unittest.main()

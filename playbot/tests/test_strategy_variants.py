"""Economic regression tests and end-to-end HTTP/SSE runs for V1/V2/V3."""

from __future__ import annotations

from contextlib import redirect_stderr
from copy import deepcopy
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
import json
import math
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot_v1 import SurvivalStrategy
from bot_v2 import CompetitiveStrategy
from bot_v3 import OptimalStrategy
from strategy_common import (AuctionPolicy, Deferred, GameClient, GameReset, PricePlan, RequestError, Rules, Runner, World,
                             allocate_stock, cancellation_refund, demand_pools, economics, game_round,
                             net_unit_cost, parse_args, projected_stock, value_store, willing_demand)


SUPPLIER = {"id": 7, "name": "Cheap", "productCategory": "PRODUCE", "qualityTier": "STANDARD",
            "pricePerUnit": 18, "capacityPerTick": 100, "usedCapacity": 0}
STORE = {"id": 12, "name": "Outpost", "owner": "Beta", "rating": 3.0,
         "shelfCapacity": 100, "inventory": [], "pricing": []}
CONTRACT = {"contractId": 3, "supplierId": 7, "storeId": 12, "quantityPerTick": 10,
            "offeredPrice": 18, "durationTicks": 5, "startTick": None, "endTick": 6, "status": "QUEUED"}


class RecordingClient:
    def __init__(self):
        self.calls = []
        self.latency_ms = 50
        self.stopped = threading.Event()
        self.mutations_allowed = True
        self.fail = None

    def reset(self):
        self.mutations_allowed = True

    def request(self, method, path, body=None):
        self.calls.append((method, path, deepcopy(body)))
        if self.fail:
            raise self.fail


def make_world(tick=1, phase="PLAYING"):
    world = World("Beta", 100000, Rules(50), suppliers=[deepcopy(SUPPLIER)], phase=phase, tick=tick,
                  stores={12: deepcopy(STORE), 13: {**deepcopy(STORE), "id": 13, "name": "Rival", "owner": "Alpha"}},
                  zones={1: {"id": 1, "name": "North", "population": 40},
                         2: {"id": 2, "name": "South", "population": 40}},
                  memberships={12: {"North", "South"}, 13: {"North", "South"}},
                  settings={"startingBalance": 100000, "bidCooldownMs": 500, "maxStoresPerTeam": 2,
                            "minBid": 1, "maxBid": 1000000, "roundDurationSeconds": 10})
    return world


class EconomicTests(unittest.TestCase):
    def test_java_rounding_and_largest_remainders(self):
        self.assertEqual(game_round(2.5), 3)
        self.assertEqual(allocate_stock(5, {9: 2, 1: 2, 3: 2}), {9: 1, 1: 2, 3: 2})
        self.assertEqual(allocate_stock(100, {2: 3, 1: 7}), {2: 3, 1: 7})
        self.assertEqual(allocate_stock(5, {1: 0}), {1: 0})

    def test_dynamic_constants_and_degenerate_duration(self):
        world = make_world()
        world.suppliers.append({**SUPPLIER, "id": 8, "pricePerUnit": 24})
        eco = economics(world)
        self.assertEqual((eco.wholesale, eco.minimum, eco.reserve_price, eco.effective_cost), (21, 18, 63, 22.5))
        self.assertEqual(eco.optimal_price, 43)
        world.rules = replace(world.rules, playing_ticks=5)
        self.assertEqual(world.rules.duration, 1)
        self.assertTrue(math.isinf(economics(world).effective_cost))
        client = RecordingClient()
        SurvivalStrategy(client).trade(world)
        self.assertFalse(any(path == "/contracts" for _, path, _ in client.calls))

    def test_rating_weighted_customers_exclude_unowned_and_disqualified(self):
        world = make_world()
        world.stores[12]["rating"] = 1
        world.stores[13]["rating"] = 3
        self.assertEqual(demand_pools(world, world.stores[12]), {1: 15, 2: 15})
        world.leaderboard = [{"teamName": "Alpha", "classificationStatus": "DSQ"}]
        self.assertEqual(demand_pools(world, world.stores[12]), {1: 60, 2: 60})
        world.stores[13]["owner"] = None
        self.assertEqual(demand_pools(world, world.stores[12]), {1: 60, 2: 60})

    def test_store_value_reserves_cash_and_uses_configured_horizon(self):
        world = make_world()
        eco = economics(world)
        value = value_store(world, world.stores[12], eco, 0.35)
        self.assertEqual(value.reserve, 11250)
        self.assertLessEqual(value.max_bid, math.floor(value.profit * 0.35))
        world.settings["startingBalance"] = 10000
        self.assertEqual(value_store(world, world.stores[12], eco, 0.35).max_bid, 0)
        world.rules = replace(world.rules, playing_ticks=3)
        self.assertEqual(value_store(world, world.stores[12], economics(world), 0.35).profit, 0)

    def test_projected_stock_delivers_active_only_and_caps_shared_shelf(self):
        world = make_world()
        world.stores[12]["shelfCapacity"] = 20
        world.stores[12]["inventory"] = [{"quantity": 15}]
        world.contracts = [{**CONTRACT, "status": "ACTIVE", "startTick": 1},
                           {**CONTRACT, "contractId": 4, "quantityPerTick": 80}]
        self.assertEqual(projected_stock(world, world.stores[12]), 20)
        self.assertEqual(projected_stock(world, world.stores[12], exclude=3), 15)

    def test_endgame_net_cost_matches_specification(self):
        rules = Rules(50)
        self.assertAlmostEqual(net_unit_cost(18, 5, 48, rules), 32.4)
        self.assertAlmostEqual(net_unit_cost(24, 5, 48, rules), 43.2)
        self.assertTrue(math.isinf(net_unit_cost(18, 5, 49, rules)))
        self.assertTrue(math.isinf(net_unit_cost(18, 1, 1, rules)))

    def test_unprofitable_elasticity_preserves_stock_without_orders(self):
        world = make_world(tick=48)
        world.rules = replace(world.rules, elasticity=0.5)
        world.stores[12]["inventory"] = [{"quantity": 10}]
        for cls in (SurvivalStrategy, CompetitiveStrategy, OptimalStrategy):
            with self.subTest(strategy=cls.__name__):
                client = RecordingClient()
                strategy = cls(client)
                plan = strategy.plan_price(world, world.stores[12], economics(world))
                self.assertEqual(sum(plan.sold.values()), 0)
                strategy.trade(world)
                self.assertFalse(any(path == "/contracts" for _, path, _ in client.calls))

    def test_refund_matches_integer_penalty_and_late_activation(self):
        contract = {**CONTRACT, "offeredPrice": 19, "quantityPerTick": 1}
        self.assertEqual(cancellation_refund(contract, 5, Rules(50)), 76)
        self.assertEqual(cancellation_refund(contract, 6, Rules(50)), 0)
        contract.update(status="ACTIVE", startTick=3)
        self.assertEqual(cancellation_refund(contract, 5, Rules(50)), 46)


class StrategyTests(unittest.TestCase):
    def setUp(self):
        self.client = RecordingClient()

    def test_defensive_price_on_ownership_is_once_and_ceil_reservation(self):
        world = make_world(phase="AUCTION")
        world.suppliers.append({**SUPPLIER, "id": 8, "pricePerUnit": 19})
        strategy = SurvivalStrategy(self.client)
        strategy.defend_new_stores(world)
        strategy.defend_new_stores(world)
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(self.client.calls[0][2]["price"], 56)

    def test_versions_choose_fixed_defensive_and_optimized_prices(self):
        world = make_world()
        eco = economics(world)
        self.assertEqual(SurvivalStrategy(self.client).plan_price(world, world.stores[12], eco).price, eco.optimal_price)
        for cls in (CompetitiveStrategy, OptimalStrategy):
            with self.subTest(strategy=cls.__name__):
                self.assertEqual(cls(self.client).plan_price(world, world.stores[12], eco).price, 54)
        world.stores[12]["inventory"] = [{"quantity": 6}]
        # A rival asking the reservation price makes no competing sales, so
        # selling our positive-margin stock beats the zero-demand price.
        world.stores[13]["pricing"] = [{"productCategory": "PRODUCE", "qualityTier": "STANDARD", "price": 54}]
        plan = OptimalStrategy(self.client).plan_price(world, world.stores[12], eco)
        self.assertGreater(sum(plan.sold.values()), 0)
        self.assertGreaterEqual(plan.price, eco.minimum)

    def test_queued_emergency_and_economic_cancellation(self):
        for tick, end_tick in ((5, 6), (3, 6)):
            with self.subTest(tick=tick):
                world = make_world(tick=tick)
                world.contracts = [{**CONTRACT, "endTick": end_tick}]
                strategy = CompetitiveStrategy(self.client)
                strategy.audit(world, economics(world))
                self.assertFalse(world.contracts)
                self.assertEqual(world.balance, 100720)
        self.assertEqual([path for method, path, _ in self.client.calls if method == "DELETE"],
                         ["/contracts/3", "/contracts/3"])

    def test_queued_contract_is_not_cancelled_at_submission(self):
        world = make_world(tick=1)
        world.contracts = [deepcopy(CONTRACT)]
        CompetitiveStrategy(self.client).audit(world, economics(world))
        self.assertEqual(len(world.contracts), 1)
        self.assertEqual(self.client.calls, [])

    def test_active_arbitrage_keeps_profitable_uncovered_delivery(self):
        world = make_world(tick=5)
        world.contracts = [{**CONTRACT, "status": "ACTIVE", "startTick": 2}]
        OptimalStrategy(self.client).audit(world, economics(world))
        self.assertEqual(len(world.contracts), 1)
        world.stores[12]["inventory"] = [{"quantity": 100}]
        OptimalStrategy(self.client).audit(world, economics(world))
        self.assertFalse(world.contracts)
        self.assertEqual(self.client.calls[-1][:2], ("DELETE", "/contracts/3"))

    def test_active_arbitrage_accounts_for_delayed_activation(self):
        world = make_world(tick=5)
        world.contracts = [{**CONTRACT, "status": "ACTIVE", "startTick": 4}]
        OptimalStrategy(self.client).audit(world, economics(world))
        self.assertFalse(world.contracts)

    def test_empty_shelf_price_is_not_used_as_new_contract_sell_forecast(self):
        world = make_world(tick=48)
        world.suppliers = [{**SUPPLIER, "pricePerUnit": 24}]
        strategy = CompetitiveStrategy(self.client)
        strategy.trade(world)
        self.assertEqual(strategy.prices[12], 72)
        # Optimal selling price is 51; 43.2 < 45.9, so this is profitable.
        self.assertTrue(any(path == "/contracts" for _, path, _ in self.client.calls))
        world = make_world(tick=48)
        world.rules = replace(world.rules, elasticity=2)
        self.client.calls.clear()
        CompetitiveStrategy(self.client).trade(world)
        # At R=36 the defensive price must not hide a loss at P*=29.
        self.assertFalse(any(path == "/contracts" for _, path, _ in self.client.calls))

    def test_split_orders_respect_free_capacity_and_cash(self):
        world = make_world()
        world.suppliers[0]["capacityPerTick"] = 10
        world.suppliers.append({**SUPPLIER, "id": 8, "name": "Second", "pricePerUnit": 24})
        world.balance = 1800
        CompetitiveStrategy(self.client).trade(world)
        orders = [body for _, path, body in self.client.calls if path == "/contracts"]
        self.assertEqual([o["quantityPerTick"] for o in orders], [10, 7])
        self.assertEqual(world.balance, 60)
        self.assertTrue(all(o["durationTicks"] == 5 for o in orders))

    def test_v1_uses_only_cheapest_available_supplier(self):
        world = make_world()
        world.suppliers[0]["capacityPerTick"] = 5
        world.suppliers.append({**SUPPLIER, "id": 8, "pricePerUnit": 24})
        SurvivalStrategy(self.client).trade(world)
        orders = [body for _, path, body in self.client.calls if path == "/contracts"]
        self.assertEqual(len(orders), 1)
        self.assertEqual((orders[0]["supplierId"], orders[0]["quantityPerTick"]), (7, 5))

    def test_no_overflow_with_secured_contracts_or_surplus(self):
        world = make_world()
        world.stores[12]["shelfCapacity"] = 20
        world.stores[12]["inventory"] = [{"quantity": 10}]
        world.contracts = [{**CONTRACT, "quantityPerTick": 20, "status": "ACTIVE", "startTick": 1}]
        CompetitiveStrategy(self.client).trade(world)
        self.assertFalse(any(path == "/contracts" for _, path, _ in self.client.calls))
        self.client.calls.clear()
        world.contracts = []
        world.stores[12]["inventory"] = [{"quantity": 100}]
        CompetitiveStrategy(self.client).trade(world)
        self.assertFalse(any(path == "/contracts" for _, path, _ in self.client.calls))

    def test_expiring_contract_capacity_is_not_available_for_next_activation(self):
        world = make_world(tick=4)
        world.suppliers[0].update(capacityPerTick=10, usedCapacity=10)
        world.contracts = [{**CONTRACT, "endTick": 5, "status": "ACTIVE", "startTick": 1}]
        CompetitiveStrategy(self.client).trade(world)
        self.assertFalse(any(path == "/contracts" for _, path, _ in self.client.calls))

    def test_outstanding_queue_and_live_limit_prevent_duplicate_orders(self):
        world = make_world()
        world.suppliers[0]["capacityPerTick"] = 10
        world.contracts = [deepcopy(CONTRACT)]
        CompetitiveStrategy(self.client).trade(world)
        self.assertFalse(any(path == "/contracts" for _, path, _ in self.client.calls))
        self.client.calls.clear()
        world.rules = replace(world.rules, max_contracts=1)
        world.suppliers[0]["capacityPerTick"] = 100
        CompetitiveStrategy(self.client).trade(world)
        self.assertFalse(any(path == "/contracts" for _, path, _ in self.client.calls))

    def test_final_tick_and_finished_stop_new_contracts(self):
        for cls in (SurvivalStrategy, CompetitiveStrategy, OptimalStrategy):
            for phase, tick in (("PLAYING", 49), ("FINISHED", 50)):
                with self.subTest(strategy=cls.__name__, phase=phase):
                    self.client.calls.clear()
                    world = make_world(tick=tick, phase=phase)
                    world.contracts = [{**CONTRACT, "endTick": tick + 1}]
                    strategy = cls(self.client)
                    strategy.trade(world)
                    self.assertFalse(any(path == "/contracts" for _, path, _ in self.client.calls))
                    if phase == "FINISHED":
                        self.assertEqual(self.client.calls, [])

    def test_endgame_liquidation_uses_inventory_salvage_value(self):
        world = make_world(tick=48)
        world.stores[12]["inventory"] = [{"quantity": 100}]
        world.contracts = [{**CONTRACT, "status": "ACTIVE", "startTick": 47,
                            "offeredPrice": 100, "endTick": 50}]
        eco = economics(world)
        for cls in (CompetitiveStrategy, OptimalStrategy):
            plan = cls(self.client).plan_price(world, world.stores[12], eco)
            gains = {p: sum(allocate_stock(plan.stock, willing_demand(demand_pools(world, world.stores[12]),
                      p, eco.reserve_price)).values()) * (p - eco.minimum)
                     for p in range(eco.minimum, math.ceil(eco.reserve_price) + 1)}
            self.assertEqual(gains[plan.price], max(gains.values()))

    def test_sniping_rebids_configured_increment_after_team_cooldown(self):
        world = make_world(phase="AUCTION")
        world.stores[12]["owner"] = None
        auction = {"roundId": 9, "storeName": "Outpost", "endsAtEpochMs": 10000, "status": "OPEN",
                   "currentHighBid": 7, "zoneNames": ["North", "South"]}
        world.auctions = {9: auction}
        strategy = CompetitiveStrategy(self.client, AuctionPolicy(min_increment=4, max_increment=4, opening_bid=0))
        strategy.auction(world, now_ms=8000, now=0)
        self.assertEqual(self.client.calls, [])
        strategy.auction(world, now_ms=9100, now=1)
        self.assertEqual(self.client.calls[-1][2], {"roundId": 9, "amount": 11})
        auction.update(currentHighBid=11, currentLeader="Alpha")
        strategy.auction(world, now_ms=9300, now=1.2)
        self.assertEqual(len(self.client.calls), 1)
        strategy.auction(world, now_ms=9700, now=1.6)
        self.assertEqual(self.client.calls[-1][2]["amount"], 15)
        auction["currentLeader"] = "Beta"
        strategy.auction(world, now_ms=9800, now=2.2)
        self.assertEqual(len(self.client.calls), 2)

    def test_auction_refuses_bid_that_spends_working_capital(self):
        world = make_world(phase="AUCTION")
        world.stores[12]["owner"] = None
        world.balance = 11000
        world.auctions = {9: {"roundId": 9, "storeName": "Outpost", "endsAtEpochMs": 10000}}
        SurvivalStrategy(self.client).auction(world, now_ms=9000, now=1)
        self.assertEqual(self.client.calls, [])

    def test_parallel_auctions_prioritize_value_and_do_not_reserve_pending_slots(self):
        world = make_world(phase="AUCTION")
        world.stores[12]["owner"] = None
        world.stores[13].update(owner=None, shelfCapacity=1)
        world.settings["maxStoresPerTeam"] = 1
        world.auctions = {1: {"roundId": 1, "storeName": "Rival", "endsAtEpochMs": 10000},
                          2: {"roundId": 2, "storeName": "Outpost", "endsAtEpochMs": 10000}}
        strategy = OptimalStrategy(self.client)
        strategy.auction(world, now_ms=8600, now=0)
        self.assertEqual(self.client.calls[-1][2]["roundId"], 2)
        world.auctions[2]["currentLeader"] = "Beta"
        strategy.auction(world, now_ms=9200, now=0.6)
        self.assertEqual(self.client.calls[-1][2]["roundId"], 1)
        self.assertFalse(world.owned())

    def test_adaptive_markup_changes_once_per_outcome(self):
        world = make_world(tick=2)
        world.contracts = [deepcopy(CONTRACT)]
        strategy = OptimalStrategy(self.client)
        strategy.update_markups(world)
        self.assertEqual(strategy.markups[7], 2)
        strategy.update_markups(world)
        self.assertEqual(strategy.markups[7], 2)
        world.contracts = [{**CONTRACT, "contractId": 4, "status": "ACTIVE", "startTick": 2}]
        strategy.update_markups(world)
        self.assertEqual(strategy.markups[7], 1)
        strategy.update_markups(world)
        self.assertEqual(strategy.markups[7], 1)

    def test_local_monopoly_and_unsold_rivals_have_no_price_rating_effect(self):
        world = make_world()
        world.stores[13]["owner"] = None
        strategy = OptimalStrategy(self.client)
        eco = economics(world)
        self.assertAlmostEqual(strategy.rating_delta(world, world.stores[12], 50, {1: 5}, {1: 5}, eco), 0.004)
        world.stores[13].update(owner="Alpha", pricing=[{"productCategory": "PRODUCE", "qualityTier": "STANDARD", "price": 54}])
        self.assertAlmostEqual(strategy.rating_delta(world, world.stores[12], 50, {1: 5}, {1: 5}, eco), 0.004)

    def test_public_prices_use_sales_weighted_zone_average(self):
        world = make_world()
        world.zones = {1: world.zones[1]}
        world.stores[13]["pricing"] = [{"productCategory": "PRODUCE", "qualityTier": "STANDARD", "price": 27}]
        strategy = OptimalStrategy(self.client)
        delta = strategy.rating_delta(world, world.stores[12], 36, {1: 10}, {1: 10}, economics(world))
        # Rival sells round(30 * (1 - 27/54)) = 15 units; own store sells 10.
        average = (36 * 10 + 27 * 15) / 25
        self.assertAlmostEqual(delta, 0.004 + (average - 36) / average * 0.05)

    def test_private_zone_average_adapts_to_rating_feedback(self):
        world = make_world(tick=2)
        world.stores[13]["pricing"] = None
        world.stores[12]["rating"] = 3.02
        strategy = OptimalStrategy(self.client)
        strategy.predictions[12] = (1, 3, PricePlan(40, 10, {1: 5, 2: 5}, 0))
        strategy.adapt_zone_averages(world, economics(world))
        self.assertGreater(strategy.zone_averages[1], 27)

    def test_lost_contract_response_does_not_trigger_another_supplier_order(self):
        world = make_world()
        world.suppliers.append({**SUPPLIER, "id": 8})
        strategy = CompetitiveStrategy(self.client)
        strategy.known_owned.add(12)
        strategy.prices[12] = 54
        self.client.fail = RequestError(0, "CONNECTION", "timeout")
        strategy.trade(world)
        self.assertEqual(len([c for c in self.client.calls if c[1] == "/contracts"]), 1)


class TransportAndStateTests(unittest.TestCase):
    def test_retry_after_is_scoped_and_exact_without_sleeping_or_retries(self):
        client = GameClient("http://localhost", "secret")
        error = HTTPError("http://localhost/auction/bid", 429, "limited",
                          {"Retry-After": "2", "X-Limit-Budget": "auction_bid"}, BytesIO(b'{"code":"BID_RATE_LIMITED"}'))
        with patch("strategy_common.time.monotonic", return_value=10), patch("strategy_common.urlopen", side_effect=error) as request:
            with self.assertRaises(Deferred):
                client.request("POST", "/auction/bid", {})
            self.assertEqual(client.paused_until, {"bid": 12})
            with self.assertRaises(Deferred):
                client.request("POST", "/auction/bid", {})
            self.assertEqual(request.call_count, 1)
        with patch("strategy_common.time.monotonic", return_value=12), patch("strategy_common.urlopen", side_effect=OSError):
            with self.assertRaises(RequestError) as raised:
                client.request("POST", "/auction/bid", {})
            self.assertNotIsInstance(raised.exception, Deferred)

    def test_http_game_reset_stops_mutations_and_surfaces_reset(self):
        client = GameClient("http://localhost", "secret")
        error = HTTPError("http://localhost/contracts", 409, "reset", {}, BytesIO(b'{"code":"GAME_RESET"}'))
        with patch("strategy_common.urlopen", side_effect=error):
            with self.assertRaises(GameReset):
                client.request("POST", "/contracts", {})
        self.assertFalse(client.mutations_allowed)
        client.reset()
        self.assertTrue(client.mutations_allowed)

    def test_sse_reconnection_honors_its_retry_after_budget(self):
        client = GameClient("http://localhost", "secret")
        error = HTTPError("http://localhost/stream", 429, "limited",
                          {"Retry-After": "7", "X-Limit-Budget": "stream_reconnects"},
                          BytesIO(b'{"code":"STREAM_LIMIT"}'))
        with patch("strategy_common.time.monotonic", return_value=10), patch("bot.urlopen", side_effect=error) as request:
            with self.assertRaises(Deferred):
                client.open_stream()
            self.assertEqual(client.paused_until, {"stream": 17})
            with self.assertRaises(Deferred):
                client.open_stream()
            self.assertEqual(request.call_count, 1)

    def test_reset_during_bootstrap_retries_with_cleared_strategy_state(self):
        client = RecordingClient()
        strategy = OptimalStrategy(client)
        runner = Runner(client, strategy, Rules(50))
        strategy.markups[7] = 9

        def finish_bootstrap():
            self.assertEqual(strategy.markups, {})
            client.stopped.set()

        with patch.object(runner, "refresh", side_effect=[GameReset(409, "GAME_RESET", "reset"), None]) as refresh:
            # The second bootstrap attempt terminates normally for a game that
            # already finished, without starting an SSE worker or any actions.
            def attempt():
                if refresh.call_count == 1:
                    raise GameReset(409, "GAME_RESET", "reset")
                finish_bootstrap()
            refresh.side_effect = attempt
            self.assertEqual(runner.run(), 0)
            self.assertEqual(refresh.call_count, 2)

    def test_tick_reset_clears_all_strategy_and_world_caches(self):
        client = RecordingClient()
        strategy = OptimalStrategy(client)
        strategy.markups[7] = 5
        strategy.zone_averages[1] = 40
        strategy.prices[12] = 30
        strategy.known_owned.add(12)
        strategy.values[12] = value_store(make_world(), STORE, economics(make_world()), 0.45)
        runner = Runner(client, strategy, Rules(50))
        runner.world = make_world(tick=20)
        runner.apply("tick", {"tick": 0, "phase": "LOBBY"})
        self.assertEqual(strategy.markups, {})
        self.assertEqual(strategy.zone_averages, {})
        self.assertEqual(strategy.prices, {})
        self.assertEqual(strategy.values, {})
        self.assertEqual(runner.world.contracts, [])
        self.assertEqual(runner.world.memberships, {})
        self.assertEqual(runner.world.stores, {})

    def test_closed_auction_does_not_infer_winner_from_leading_bidder(self):
        client = RecordingClient()
        runner = Runner(client, OptimalStrategy(client), Rules(50))
        runner.world = make_world(phase="AUCTION")
        runner.world.stores[12]["owner"] = None
        runner.apply("auction", {"roundId": 1, "storeName": "Outpost", "status": "CLOSED", "currentLeader": "Beta"})
        self.assertFalse(runner.world.owned())
        self.assertEqual(runner.refresh_at, 0)

    def test_short_first_round_refreshes_balance_assigned_after_lobby(self):
        client = RecordingClient()
        for event, payload in (("tick", {"phase": "AUCTION", "tick": 0}),
                               ("auction", {"roundId": 1, "storeName": "Outpost", "status": "OPEN"})):
            with self.subTest(event=event):
                runner = Runner(client, SurvivalStrategy(client), Rules(50))
                runner.world = make_world(tick=0, phase="LOBBY")
                runner.refresh_at = time.monotonic() + 5
                runner.apply(event, payload)
                self.assertEqual(runner.refresh_at, 0)

    def test_complete_frame_requires_current_tick_market_contracts_and_zones(self):
        client = RecordingClient()
        runner = Runner(client, CompetitiveStrategy(client), Rules(50))
        runner.world = make_world()
        runner.parts = {"tick", "market", "contracts", "zone-stats"}
        runner.apply("tick", {"tick": 2, "phase": "PLAYING"})
        self.assertEqual(runner.parts, {"tick"})
        runner.apply("zone-stats", {"zones": [{"zoneId": 1, "zoneName": "North", "population": 10,
                     "stores": [{"storeId": 12, "storeName": "Outpost", "rating": 3, "ownerTeam": "Beta"}]}]})
        self.assertNotIn("North", runner.world.memberships[13])

    def test_cli_validates_custom_game_settings(self):
        args = parse_args("V3", ["--api-key", "test", "--playing-ticks", "75", "--duration-fraction", "0.2"])
        self.assertEqual(args.playing_ticks, 75)
        self.assertEqual(args.duration_fraction, 0.2)
        with redirect_stderr(StringIO()):
            for options in (["--playing-ticks", "0"], ["--playing-ticks", "50", "--elasticity", "nan"],
                            ["--playing-ticks", "50", "--duration-fraction", "0"], ["--playing-ticks", "50", "--max-contracts", "257"]):
                with self.subTest(options=options), self.assertRaises(SystemExit):
                    parse_args("V3", ["--api-key", "test", *options])


class VariantHttpIntegrationTests(unittest.TestCase):
    def test_each_executable_bids_defends_then_trades_after_a_complete_frame(self):
        for version in (1, 2, 3, 4):
            with self.subTest(version=version):
                self.run_variant(version)

    def test_v4_probes_then_uses_the_learned_contract_limit(self):
        self.run_variant(4, automatic=True)

    def run_variant(self, version, automatic=False):
        calls = []
        bid, defended, ordered, release = (threading.Event() for _ in range(4))
        game = {"phase": "LOBBY", "tick": 0, "owner": None}
        failure = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_json(self, payload, status=200):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def event(self, name, payload):
                self.wfile.write(f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode())
                self.wfile.flush()

            def do_GET(self):
                if self.path == "/suppliers":
                    self.send_json([SUPPLIER])
                elif self.path == "/teams/me":
                    self.send_json({"teamName": "Beta", "balance": 100000})
                elif self.path == "/game/state":
                    self.send_json({"phase": game["phase"], "tick": game["tick"], "mapId": 1, "gameName": "Test",
                                    "auctionSettings": make_world().settings,
                                    "stores": [{"id": 12, "name": "Outpost", "rating": 3, "owner": game["owner"], "pricing": []}],
                                    "zones": [{"id": 1, "name": "North", "population": 40}]})
                elif self.path == "/stores/12":
                    self.send_json({**STORE, "owner": game["owner"]})
                elif self.path == "/game/map":
                    self.send_json({"data": {"stores": [{"name": "Outpost", "zones": ["North"]}]}})
                elif self.path == "/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    try:
                        self.event("tick", {"phase": "LOBBY", "tick": 0})
                        game["phase"] = "AUCTION"
                        self.event("tick", {"phase": "AUCTION", "tick": 0})
                        self.event("auction", {"roundId": 1, "storeName": "Outpost", "shelfCapacity": 100,
                                   "zoneNames": ["North"], "status": "OPEN", "currentHighBid": 0,
                                   "endsAtEpochMs": int(time.time() * 1000) + 1800})
                        if not bid.wait(5):
                            failure.append("No auction bid")
                            return
                        game["owner"] = "Beta"
                        self.event("auction", {"roundId": 1, "storeName": "Outpost", "status": "CLOSED", "currentLeader": "SomeoneElse"})
                        if not defended.wait(5):
                            failure.append("No defensive pricing on actual ownership")
                            return
                        game.update(phase="PLAYING", tick=1)
                        self.event("tick", {"phase": "PLAYING", "tick": 1,
                                   "leaderboard": [{"teamName": "Beta", "balance": 100000}]})
                        self.event("zone-stats", {"zones": [{"zoneId": 1, "zoneName": "North", "population": 40,
                                   "stores": [{"storeId": 12, "storeName": "Outpost", "rating": 3, "ownerTeam": "Beta"}]}]})
                        self.event("market", {"stores": [{**STORE, "storeId": 12, "storeName": "Outpost"}]})
                        if ordered.wait(0.15):
                            failure.append("Trade ran before the contracts frame arrived")
                        self.event("contracts", {"contracts": []})
                        if not ordered.wait(5):
                            failure.append("No order after complete frame")
                        game.update(phase="FINISHED", tick=50)
                        self.event("tick", {"phase": "FINISHED", "tick": 50})
                        release.wait(5)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                else:
                    self.send_error(404)

            def write_action(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.command, self.path, self.headers.get("X-Api-Key"), payload))
                if self.path == "/contracts" and payload["durationTicks"] == 2147483647:
                    self.send_json({"error": "Contract duration must not exceed the limit of 5 ticks"}, status=400)
                    return
                self.send_json({})
                if self.path == "/auction/bid":
                    bid.set()
                elif self.path == "/stores/12/pricing" and payload["price"] == 54:
                    defended.set()
                elif self.path == "/contracts":
                    ordered.set()

            do_POST = write_action
            do_PUT = write_action

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                horizon = ["--auction-ticks", "500"] if automatic else ["--playing-ticks", "50"]
                result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / f"bot_v{version}.py"),
                                         "--server", f"http://127.0.0.1:{server.server_port}",
                                         "--api-key", "private-test-key", *horizon],
                                        capture_output=True, text=True, timeout=15)
            finally:
                release.set()
                server.shutdown()
                thread.join(timeout=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(failure, [], result.stderr)
        self.assertEqual(calls[0][1], "/auction/bid")
        self.assertEqual(calls[0][3]["amount"], 1 if version == 1 else 100)
        self.assertEqual(calls[1][1], "/stores/12/pricing")
        self.assertEqual(calls[1][3]["price"], 54)
        self.assertTrue(any(path == "/contracts" for _, path, _, _ in calls))
        self.assertTrue(all(key == "private-test-key" for _, _, key, _ in calls))
        self.assertNotIn("private-test-key", result.stderr)
        if automatic:
            orders = [body for _, path, _, body in calls if path == "/contracts"]
            self.assertEqual(sum(body["durationTicks"] == 2147483647 for body in orders), 1)
            self.assertTrue(any(body["durationTicks"] == 5 for body in orders))
            self.assertIn("playingTicks in [50, 59]", result.stderr)


if __name__ == "__main__":
    unittest.main()

"""Contest generation, auction accounting and offline simulation conformance."""

from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot_v1 import SurvivalStrategy
from bot_v3 import OptimalStrategy
from bot_v4 import PortfolioStrategy
from random_scenarios import Scenario, TOPOLOGIES, generate_scenario
from run_randomized_game import aggregate, make_lineup, summarize
from simulation import ReplayClient, Simulation
from strategy_common import RequestError, Rules


class IdleStrategy(SurvivalStrategy):
    def auction(self, world, now_ms=None, now=None):
        pass

    def defend_new_stores(self, world):
        pass

    def trade(self, world):
        pass


def small_scenario(auction="SEQUENTIAL", ticks=50):
    return Scenario(42, "fixture", [
        {"id": 1, "name": "A", "shelfCapacity": 30, "zones": ["X", "Y"]},
        {"id": 2, "name": "B", "shelfCapacity": 100, "zones": ["X"]},
        {"id": 3, "name": "C", "shelfCapacity": 100, "zones": ["X"]},
    ], [{"id": 1, "name": "X", "population": 100}, {"id": 2, "name": "Y", "population": 41}],
        [{"id": 9, "name": "S", "productCategory": "PRODUCE", "qualityTier": "STANDARD",
          "pricePerUnit": 20, "capacityPerTick": 100}], Rules(ticks), {
            "startingBalance": 100000, "roundDurationSeconds": 1, "pollIntervalMs": 100,
            "bidCooldownMs": 500, "maxStoresPerTeam": 2, "minBid": 1, "maxBid": 1_000_000},
        auction_strategy=auction)


def open_round(game, round_id, store_id, deadline=1000):
    game.auctions[round_id] = {"roundId": round_id, "storeId": store_id, "currentHighBid": 0,
                                "currentLeader": None, "endsAtEpochMs": deadline, "status": "OPEN"}
    game.bid_history[round_id] = []


def bid(game, team, round_id, amount):
    ReplayClient(game, f"Team {team}").request("POST", "/auction/bid", {"roundId": round_id, "amount": amount})


class ScenarioTests(unittest.TestCase):
    def test_seed_reproducibility_and_json_roundtrip(self):
        first = generate_scenario(123).to_dict()
        self.assertEqual(first, generate_scenario(123).to_dict())
        self.assertEqual(first, Scenario.from_dict(json.loads(json.dumps(first))).to_dict())
        self.assertNotEqual(first, generate_scenario(124).to_dict())

    def test_all_topologies_have_40_outposts_and_no_orphan_tribes(self):
        for topology in TOPOLOGIES:
            for seed in range(10):
                scenario = generate_scenario(seed, topology=topology)
                with self.subTest(topology=topology, seed=seed):
                    self.assertEqual(len(scenario.stores), 40)
                    self.assertEqual(scenario.settings["maxStoresPerTeam"], 2)
                    self.assertEqual({name for s in scenario.stores for name in s["zones"]},
                                     {z["name"] for z in scenario.zones})
                    self.assertTrue(all(s["shelfCapacity"] > 0 for s in scenario.stores))
                    if topology == "isolated":
                        self.assertEqual(len(scenario.zones), 40)
                        self.assertEqual(len({s["zones"][0] for s in scenario.stores}), 40)

    def test_single_tribe_and_40_separate_tribes(self):
        for seed in range(10):
            one = generate_scenario(seed, tribes=1)
            self.assertEqual(len(one.zones), 1)
            self.assertTrue(all(s["zones"] == [one.zones[0]["name"]] for s in one.stores))
        isolated = generate_scenario(5, topology="isolated")
        self.assertTrue(all(sum(z["name"] in s["zones"] for s in isolated.stores) == 1 for z in isolated.zones))

    def test_invalid_scenarios_are_rejected(self):
        for tribes in (0, 41):
            with self.assertRaises(ValueError):
                generate_scenario(0, tribes=tribes)
        with self.assertRaises(ValueError):
            generate_scenario(0, topology="isolated", tribes=3)
        with self.assertRaises(ValueError):
            generate_scenario(0, ticks=0)
        bad = generate_scenario(0).to_dict()
        bad["stores"][0]["zones"] = ["missing"]
        with self.assertRaises(ValueError):
            Scenario.from_dict(bad)

    def test_lineups_keep_exact_counts(self):
        self.assertEqual(make_lineup("mixed", 42).count("v3"), 10)
        self.assertEqual(make_lineup("mixed", 42).count("v4"), 10)
        for version in ("v1", "v2", "v3", "v4"):
            self.assertEqual(make_lineup("varied", 42).count(version), 5)


class AuctionTests(unittest.TestCase):
    def test_only_winner_pays_and_no_outpost_resale_value(self):
        game = Simulation(small_scenario(), [IdleStrategy] * 2)
        open_round(game, 1, 1)
        bid(game, 0, 1, 100)
        bid(game, 1, 1, 101)
        self.assertEqual(game.balance, {"Team 0": 100000, "Team 1": 100000})
        game.close_round(1)
        self.assertEqual(game.balance, {"Team 0": 100000, "Team 1": 99899})
        self.assertEqual(game.acquisition["Team 1"], 101)
        self.assertEqual(game.score()["Team 1"], 99899)

    def test_global_bid_cooldown_applies_across_rounds(self):
        game = Simulation(small_scenario(), [IdleStrategy] * 2)
        open_round(game, 1, 1)
        open_round(game, 2, 2)
        bid(game, 0, 1, 1)
        with self.assertRaises(RequestError) as error:
            bid(game, 0, 2, 1)
        self.assertEqual(error.exception.status, 429)
        game.time_ms = 500
        bid(game, 0, 2, 1)

    def test_failed_attempt_also_consumes_cooldown_and_deadline_is_exclusive(self):
        game = Simulation(small_scenario(), [IdleStrategy] * 2)
        open_round(game, 1, 1)
        with self.assertRaises(RequestError):
            bid(game, 0, 1, 0)
        with self.assertRaises(RequestError) as error:
            bid(game, 0, 1, 1)
        self.assertEqual(error.exception.status, 429)
        game.time_ms = 1000
        with self.assertRaises(RequestError):
            bid(game, 0, 1, 1)
        self.assertEqual(game.balance["Team 0"], 100000)

    def test_fallback_when_high_bidder_has_reached_quota(self):
        scenario = small_scenario()
        scenario.settings["maxStoresPerTeam"] = 1
        game = Simulation(scenario, [IdleStrategy] * 2)
        open_round(game, 1, 1)
        open_round(game, 2, 2)
        bid(game, 0, 1, 500)
        bid(game, 1, 2, 10)
        game.time_ms = 500
        bid(game, 0, 2, 20)
        game.close_round(1)
        game.close_round(2)
        self.assertEqual(game.stores[1]["owner"], "Team 0")
        self.assertEqual(game.stores[2]["owner"], "Team 1")
        self.assertEqual(game.acquisition, {"Team 0": 500, "Team 1": 10})

    def test_auctions_are_sequential_only(self):
        game = Simulation(small_scenario(), [IdleStrategy] * 2)
        self.assertEqual(sorted(len(batch) for batch in game.auction_batches()), [1, 1, 1])
        with self.assertRaises(ValueError):
            small_scenario("ZONE_PARALLEL").validate()
        with self.assertRaises(ValueError):
            generate_scenario(0, auction="zone_parallel")
        self.assertEqual(generate_scenario(0).auction_strategy, "SEQUENTIAL")

    def test_no_bids_leaves_outposts_unowned_without_rating_updates(self):
        game = Simulation(small_scenario(ticks=1), [IdleStrategy] * 2)
        outcome = game.run()
        self.assertEqual(outcome.holdings, {"Team 0": [], "Team 1": []})
        self.assertEqual(outcome.scores, {"Team 0": 100000, "Team 1": 100000})
        self.assertTrue(all(s["rating"] == 3 for s in game.stores.values()))


class TradingTests(unittest.TestCase):
    def test_shared_java_python_economic_fixtures(self):
        fixtures = json.loads((Path(__file__).parent / "fixtures" / "simulation_parity.json").read_text())
        for case in fixtures:
            game = Simulation(Scenario.from_dict(case["scenario"]), [IdleStrategy] * 2, owners=case["owners"])
            game.tick = case["tick"]
            for key, fields in case["initial_stores"].items():
                game.stores[int(key)].update(fields)
            game.contracts = [dict(contract) for contract in case["contracts"]]
            for contract in game.contracts:
                if contract["status"] == "ACTIVE":
                    game.supplier_by_id[contract["supplierId"]]["usedCapacity"] += contract["quantityPerTick"]
            for expected in case["expected"]:
                game.step()
                actual = {"tick": game.tick, "scores": game.score(), "revenue": game.revenue,
                          "stores": {str(key): {"quantity": store["quantity"], "rating": store["rating"]}
                                     for key, store in game.stores.items()},
                          "contracts": {str(c["contractId"]): {"status": c["status"], "startTick": c["startTick"]}
                                        for c in game.contracts},
                          "used_capacity": {str(s["id"]): s["usedCapacity"] for s in game.suppliers}}
                with self.subTest(case=case["name"], tick=game.tick):
                    self.assertEqual(actual, expected)

    def test_unowned_outpost_does_not_dilute_customers_and_stock_is_shared_across_zones(self):
        game = Simulation(small_scenario(), [IdleStrategy] * 2, owners=[0, 1, None])
        game.stores[1].update(price=40, quantity=25)
        game.stores[2].update(price=30, quantity=50)
        game.step()
        self.assertEqual(game.revenue, {"Team 0": 1000, "Team 1": 1140})
        self.assertEqual(game.stores[1]["quantity"], 0)
        self.assertEqual(game.stores[2]["quantity"], 12)
        self.assertLess(game.stores[1]["rating"], 3)
        self.assertGreater(game.stores[2]["rating"], 3)
        self.assertEqual(game.stores[3]["rating"], 3)

    def test_private_view_does_not_expose_rival_stock_prices_or_contracts(self):
        game = Simulation(small_scenario(), [IdleStrategy] * 2, owners=[0, 1, None])
        game.stores[2].update(price=44, quantity=31)
        world = game.view("Team 0")
        self.assertEqual(world.stores[2]["inventory"], [])
        self.assertIsNone(world.stores[2]["pricing"])
        world.stores[1]["rating"] = 5
        world.suppliers[0]["usedCapacity"] = 99
        self.assertEqual(game.stores[1]["rating"], 3)
        self.assertEqual(game.suppliers[0]["usedCapacity"], 0)

    def test_quantity_one_duration_probe_rejects_before_spending(self):
        game = Simulation(small_scenario(), [IdleStrategy] * 2, owners=[0, 1, None])
        with self.assertRaises(RequestError):
            ReplayClient(game, "Team 0").request("POST", "/contracts", {
                "supplierId": 9, "storeId": 1, "quantityPerTick": 1,
                "offeredPrice": 20, "durationTicks": 2147483647})
        self.assertEqual(game.balance["Team 0"], 100000)
        self.assertEqual(game.contracts, [])

    def test_real_v3_v4_match_is_deterministic(self):
        scenario = small_scenario(ticks=20)
        a = Simulation(scenario, [OptimalStrategy, PortfolioStrategy]).run()
        b = Simulation(scenario, [OptimalStrategy, PortfolioStrategy]).run()
        self.assertEqual(a, b)
        self.assertTrue(all(len(stores) <= 2 for stores in a.holdings.values()))
        self.assertGreater(a.bids, 0)
        self.assertGreater(sum(a.revenue.values()), 0)
        for team in a.scores:
            self.assertEqual(a.scores[team], a.cash[team] + a.inventory_value[team] + a.refund_value[team])

    def test_tick_interval_does_not_change_trading_economics(self):
        scenario = small_scenario(ticks=20)
        other = replace(scenario, tick_interval_ms=500)
        a = Simulation(scenario, [OptimalStrategy] * 2, owners=[0, 1, None]).run()
        b = Simulation(other, [OptimalStrategy] * 2, owners=[0, 1, None]).run()
        self.assertEqual(a, b)


class BenchmarkTests(unittest.TestCase):
    def test_tied_wins_are_split_and_acquisition_is_in_net_gain(self):
        game = Simulation(small_scenario(ticks=1), [IdleStrategy] * 2)
        outcome = game.run()
        run = {"summary": summarize(outcome, ["v3", "v4"], 100000)}
        stats = aggregate([run])
        self.assertEqual(stats["v3"]["win_share"], 0.5)
        self.assertEqual(stats["v4"]["mean_rank"], 1.5)
        self.assertEqual(stats["v3"]["mean_net_gain"], 0)

    def test_cli_saves_and_replays_20_player_scenario_with_event_trace(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            first = subprocess.run([sys.executable, "playbot/run_randomized_game.py", "--seed", "42",
                                    "--ticks", "1", "--topology", "isolated",
                                    "--output", str(target / "first.json"), "--save-scenarios", str(target),
                                    "--trace", str(target / "events.jsonl")], cwd=root, capture_output=True, text=True, timeout=30)
            self.assertEqual(first.returncode, 0, first.stderr)
            second = subprocess.run([sys.executable, "-m", "playbot.run_randomized_game", "--scenario",
                                     str(target / "scenario-42.json"), "--output", str(target / "second.json")],
                                    cwd=root, capture_output=True, text=True, timeout=30)
            self.assertEqual(second.returncode, 0, second.stderr)
            a = json.loads((target / "first.json").read_text())["runs"][0]
            b = json.loads((target / "second.json").read_text())["runs"][0]
            self.assertEqual(a["result"], b["result"])
            self.assertEqual(len(a["result"]["scores"]), 20)
            events = [json.loads(line) for line in (target / "events.jsonl").read_text().splitlines()]
            self.assertEqual(events[0]["event"], "scenario")
            self.assertEqual(events[-1]["event"], "finished")


if __name__ == "__main__":
    unittest.main()

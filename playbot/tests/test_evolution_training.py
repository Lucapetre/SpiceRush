"""Checkpoint compatibility, real geometric coverage and reproducible evolution."""

from dataclasses import asdict, replace
from copy import deepcopy
import json
import math
from pathlib import Path
import argparse
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot_evo import EvoStrategy, Genome, build_strategy
from continue_training import breed, fingerprint
from generations import gen4_lineup
from training_maps import build_training_map
from test_bot_v4 import map_world, auction, ProbeClient
from test_strategy_variants import RecordingClient
from strategy_common import Rules, economics, willing_demand, demand_pools
from run_evolved_bots import commands_for
from bot_trained import main as trained_main


class EvolutionTests(unittest.TestCase):
    def test_finalist_launcher_uses_twenty_distinct_saved_models_without_network_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            teams = [{"name": f"Team Player{i}", "apiKey": f"fake-private-key-{i}"} for i in range(20)]
            roster = root / "roster.json"
            roster.write_text(json.dumps({"teams": teams}))
            manifest = []
            for index, team in enumerate(teams):
                filename = f"model-{index}.json"
                (root / filename).write_text(json.dumps(asdict(Genome(name=f"Finalist-{index}", contract_ticks=index + 3))))
                manifest.append({"team": team["name"], "model": filename})
            lineup = root / "lineup.json"
            lineup.write_text(json.dumps(manifest))
            args = argparse.Namespace(server="http://localhost:8080", roster=roster, lineup=lineup, playing_ticks=1000, log_level="info")
            commands = commands_for(args)
            self.assertEqual(len(commands), 20)
            self.assertEqual(len({command[command.index("--genome-json") + 1] for _, command in commands}), 20)
            self.assertTrue(all(command[command.index("--playing-ticks") + 1] == "1000" for _, command in commands))

    def test_single_trained_bot_forwards_model_and_preserves_automatic_horizon(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.json"
            path.write_text(json.dumps(asdict(Genome(contract_ticks=10))))
            with patch("bot_trained.run_evo", return_value=0) as run:
                self.assertEqual(trained_main(["--model", str(path), "--api-key", "fake"]), 0)
            forwarded = run.call_args.args[0]
            self.assertNotIn("--playing-ticks", forwarded)
            self.assertEqual(forwarded[forwarded.index("--genome-json") + 1], str(path))

    def test_long_game_uses_short_capital_cycle_without_shortening_the_game(self):
        world = map_world([("A", 200, [1])], {1: 300}, ticks=1000, phase="PLAYING")
        world.tick = 1
        world.stores[1]["owner"] = world.team
        client = RecordingClient()
        strategy = EvoStrategy(client, Genome(contract_ticks=10, actual_price_target=True))
        strategy.prepare(world)
        self.assertEqual(world.rules.playing_ticks, 1000)
        self.assertEqual(world.rules.duration, 10)
        strategy.trade(world)
        orders = [body for _, path, body in client.calls if path == "/contracts"]
        self.assertTrue(orders)
        self.assertTrue(all(o["durationTicks"] == 10 for o in orders))
        self.assertGreaterEqual(world.balance, 0)

    def test_requested_cycle_is_clipped_to_server_limit(self):
        world = map_world([("A", 100, [1])], {1: 100}, ticks=50)
        strategy = EvoStrategy(RecordingClient(), Genome(contract_ticks=20))
        strategy.prepare(world)
        self.assertEqual(world.rules.duration, 5)
        self.assertEqual(world.rules.playing_ticks, 50)

    def test_supplier_markup_cap_applies_to_initial_and_repeated_queue_premiums(self):
        for proactive in (False, True):
            for cap in (0, 1, 3):
                with self.subTest(proactive_markup=proactive, cap=cap):
                    world = map_world([("A", 200, [1])], {1: 300}, phase="PLAYING")
                    supplier = world.suppliers[0]
                    supplier["capacityPerTick"] = 100
                    strategy = EvoStrategy(RecordingClient(), Genome(proactive_markup=proactive, max_markup_cap=cap))
                    eco = economics(world)
                    strategy._compute_proactive_markups(world, eco)
                    self.assertLessEqual(strategy.offered_price(supplier), supplier["pricePerUnit"] + cap)
                    world.contracts = [{"contractId": 1, "supplierId": supplier["id"], "status": "QUEUED",
                                        "submittedTick": 0, "endTick": 10, "durationTicks": 10}]
                    for tick in range(1, 5):
                        world.tick = tick
                        strategy._compute_proactive_markups(world, eco)
                        self.assertLessEqual(strategy.markups[supplier["id"]], cap)
                        self.assertLessEqual(strategy.offered_price(supplier), supplier["pricePerUnit"] + cap)

    def test_capped_supplier_premium_still_decays_after_immediate_activation(self):
        for proactive in (False, True):
            with self.subTest(proactive_markup=proactive):
                world = map_world([("A", 200, [1])], {1: 300}, phase="PLAYING")
                supplier_id = world.suppliers[0]["id"]
                strategy = EvoStrategy(RecordingClient(), Genome(proactive_markup=proactive, max_markup_cap=3))
                strategy.markups[supplier_id] = 3
                world.tick = 2
                world.contracts = [{"contractId": 1, "supplierId": supplier_id, "status": "ACTIVE",
                                    "submittedTick": 0, "startTick": 1, "endTick": 5, "durationTicks": 5}]
                eco = economics(world)
                strategy._compute_proactive_markups(world, eco)
                self.assertEqual(strategy.markups[supplier_id], 2)
                strategy._compute_proactive_markups(world, eco)
                self.assertEqual(strategy.markups[supplier_id], 2)

    def test_inventory_buffer_does_not_permanently_inflate_delivery_rate(self):
        world = map_world([("A", 100, [1])], {1: 300}, ticks=1000, phase="PLAYING")
        world.stores[1]["owner"] = world.team
        strategy = EvoStrategy(RecordingClient(), Genome(contract_ticks=10, actual_price_target=True,
                                 shelf_buffer_ticks=1.0, buffer_stock_only=True))
        strategy.prepare(world)
        eco = economics(world)
        target_empty, price = strategy.supply_target(world, world.stores[1], eco)
        demand = sum(willing_demand(demand_pools(world, world.stores[1]), price, eco.reserve_price).values())
        self.assertLessEqual(target_empty, demand + math.ceil(demand / 9))
        world.stores[1]["inventory"] = [{"quantity": 2 * demand}]
        target_full, _ = strategy.supply_target(world, world.stores[1], eco)
        self.assertEqual(target_full, demand)

    def test_rating_horizon_is_independent_of_total_match_length(self):
        world = map_world([("A", 100, [1])], {1: 100}, ticks=1000)
        eco = economics(world)
        bounded = EvoStrategy(RecordingClient(), Genome(rating_horizon_ticks=100))
        full = EvoStrategy(RecordingClient(), Genome())
        a = bounded._rating_value_for_store(world, world.stores[1], eco, 20, 900)
        b = full._rating_value_for_store(world, world.stores[1], eco, 20, 900)
        self.assertAlmostEqual(a * 9, b)

    def test_automatic_horizon_keeps_observed_cap_separate_from_short_cycle(self):
        world = map_world([("A", 200, [1])], {1: 300}, ticks=750, phase="PLAYING")
        world.tick = 1
        world.stores[1]["owner"] = world.team
        from strategy_common import RequestError
        client = ProbeClient(RequestError(400, "HTTP_ERROR", "Contract duration must not exceed the limit of 50 ticks"))
        strategy = EvoStrategy(client, Genome(contract_ticks=10))
        strategy.automatic_ticks = True
        strategy.trade(world)
        self.assertEqual(strategy.observed_limit, 50)
        self.assertEqual(strategy.tick_bounds, (500, 509))
        self.assertEqual(world.rules.playing_ticks, 500)
        self.assertEqual(world.rules.duration, 10)
        self.assertTrue(strategy.probe_done)

    def test_invalid_genomes_fail_before_live_requests(self):
        for kwargs in ({"contract_ticks": -1}, {"rating_horizon_ticks": -1}, {"rating_weight": float("nan")},
                       {"family": "missing"}, {"jump_bid_ratio": 1.5}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Genome(**kwargs)

    def test_imported_g4_has_20_distinct_strategies_and_runs_on_current_api(self):
        lineup = gen4_lineup()
        self.assertEqual(len(lineup), 20)
        self.assertEqual(len({fingerprint(g) for g in lineup}), 20)
        world = map_world([("A", 200, [1]), ("B", 180, [2])], {1: 150, 2: 100}, phase="AUCTION")
        world.auctions = {1: auction(1), 2: auction(2)}
        for genome in lineup:
            view = deepcopy(world)
            bot = build_strategy(RecordingClient(), genome)
            bot.prepare(view)
            bot.auction(view, now_ms=9200, now=0)
            self.assertTrue(bot.bid_amounts)

    def test_each_generation_keeps_controls_elites_and_unique_mutations(self):
        summary = {"standings": [{"genome": asdict(g), "finalScore": 300000 - index * 1000}
                                  for index, g in enumerate(gen4_lineup())]}
        for generation in range(5, 11):
            a, lineage = breed(summary, generation)
            b, _ = breed(summary, generation)
            self.assertEqual(a, b)
            self.assertEqual(len(a), 20)
            self.assertEqual(len({fingerprint(g) for g in a}), 20)
            self.assertEqual(sum(g.family == "v3" for g in a), 1)
            self.assertEqual(sum(g.family == "v4" for g in a), 1)
            self.assertEqual(len(lineage["lineage"]), 15)
            self.assertTrue(all(item["changes"] for item in lineage["lineage"]))
            if generation == 10:
                children = {item["child"] for item in lineage["lineage"]}
                self.assertEqual({g.snipe_window_ms for g in a if g.name in children},
                                 {1500, 2500, 3500, 5000, 7000})
            summary = {"standings": [{"genome": asdict(g), "finalScore": 300000 - index * 1000}
                                      for index, g in enumerate(a)]}

    def test_live_map_suite_covers_exact_single_double_and_triple_geometry(self):
        for index, kind in enumerate(("crowded", "isolated", "duopoly", "mixed-scarce", "mixed-abundant", "validation-a", "validation-b")):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                destination = Path(directory) / "map.zip"
                manifest = build_training_map(kind, 1500 + index, destination)
                source = destination.with_suffix("")
                stores = json.loads((source / "stores-geo.json").read_text())
                zones = json.loads((source / "zones-geo.json").read_text())
                economic = json.loads((source / "zones.yaml").read_text())["zones"]
                settings = json.loads((source / "generation.json").read_text())["gameConfiguration"]
                self.assertEqual(settings["playingTicks"], 500)
                self.assertEqual(settings["tickIntervalMs"], 2000)
                self.assertEqual(settings["auctionRoundDurationSeconds"], 10)
                self.assertEqual(len(stores), 40)
                bbox = json.loads((source / "outline.json").read_text())["bbox"]
                scale = 111000 * math.cos((bbox["minLat"] + bbox["maxLat"]) / 2 * math.pi / 180)
                for store in stores:
                    physical = [z["name"] for z in zones if math.hypot((store["lng"] - z["center"][0]) * scale,
                        (store["lat"] - z["center"][1]) * 111000) <= z["radiusMeters"]]
                    self.assertEqual(physical, store["zones"])
                    self.assertEqual([z["name"] for z in economic if store["name"] in z["stores"]], store["zones"])
                if kind.startswith("mixed") or kind.startswith("validation"):
                    self.assertGreater(manifest["coverage"]["triple"], 0)
                if kind == "duopoly":
                    self.assertTrue(all(len(z["stores"]) == 2 for z in economic))


if __name__ == "__main__":
    unittest.main()

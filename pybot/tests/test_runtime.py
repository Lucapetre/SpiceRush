"""Bot startup timing against the real offline match driver and delivery engine."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spicesim.engine import Engine, GameConfig, MapData
from spicesim.match import AgentSpec, run_match


class StartupTimingTests(unittest.TestCase):
    def play(self, spec):
        game_map = MapData(
            "startup-timing",
            [{"name": "Zone", "population": 100, "stores": ["Store"]}],
            [{"name": "Store", "shelfCapacity": 300}],
            [{"name": "Supplier", "pricePerUnit": 20, "capacityPerTick": 1000}],
        )
        submitted_at, sold_at = [], []
        submit_contract, play_tick = Engine.submit_contract, Engine.play_tick

        def record_contract(engine, *args, **kwargs):
            result = submit_contract(engine, *args, **kwargs)
            submitted_at.append(engine.tick)
            return result

        def record_sales(engine):
            play_tick(engine)
            if engine.teams["Team"].revenue > 0:
                sold_at.append(engine.tick)

        cfg = GameConfig(playing_ticks=10, tick_ms=1000, round_s=1, max_contract_fraction=0.5)
        with patch.object(Engine, "submit_contract", record_contract), patch.object(Engine, "play_tick", record_sales):
            run_match(game_map, cfg, [spec], seed=7)
        self.assertTrue(submitted_at, "The bot should successfully order supply")
        self.assertTrue(sold_at, "The bot should sell delivered goods")
        return submitted_at[0], sold_at[0]

    def test_evolved_fast_start_controls_first_order_and_first_sale(self):
        for enabled in (False, True):
            with self.subTest(fast_start_supply=enabled), tempfile.TemporaryDirectory() as directory:
                genome = Path(directory) / "genome.json"
                genome.write_text(json.dumps({"fast_start_supply": enabled}))
                first_order, first_sale = self.play(AgentSpec("evo", genome=str(genome), name="Team"))
                self.assertEqual(first_order, 0 if enabled else 1)
                self.assertEqual(first_sale, 2 if enabled else 3)

    def test_genome_fast_start_also_applies_to_legacy_strategy_families(self):
        with tempfile.TemporaryDirectory() as directory:
            genome = Path(directory) / "genome.json"
            genome.write_text(json.dumps({"family": "v3", "fast_start_supply": True}))
            self.assertEqual(self.play(AgentSpec("evo", genome=str(genome), name="Team")), (0, 2))

    def test_plain_legacy_bots_wait_for_first_tick(self):
        for family in ("v1", "v2", "v3", "v4"):
            with self.subTest(family=family):
                self.assertEqual(self.play(AgentSpec(family, name="Team")), (1, 3))


if __name__ == "__main__":
    unittest.main()

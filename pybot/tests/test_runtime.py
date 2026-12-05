"""Offline simulator end-to-end checks for saved spicebot models."""
import unittest
from unittest.mock import patch

from spicesim.engine import Engine, GameConfig, MapData
from spicesim.match import parse_spec, run_match


class SimulatorRuntimeTests(unittest.TestCase):
    def play(self, spec_text: str, playing_ticks: int = 12):
        game_map = MapData(
            "runtime-smoke",
            [{"name": "Zone", "population": 120, "stores": ["Store"]}],
            [{"name": "Store", "shelfCapacity": 300}],
            [{"name": "Supplier", "pricePerUnit": 20, "capacityPerTick": 1000}],
        )
        submitted_ticks, sold_ticks = [], []
        submit_contract, play_tick = Engine.submit_contract, Engine.play_tick

        def record_contract(engine, *args, **kwargs):
            result = submit_contract(engine, *args, **kwargs)
            submitted_ticks.append(engine.tick)
            return result

        def record_sales(engine):
            play_tick(engine)
            if engine.teams["Team"].revenue > 0:
                sold_ticks.append(engine.tick)

        cfg = GameConfig(playing_ticks=playing_ticks, tick_ms=1000, round_s=1, max_contract_fraction=0.5)
        spec = parse_spec(f"Team={spec_text}")
        with patch.object(Engine, "submit_contract", record_contract), patch.object(Engine, "play_tick", record_sales):
            res = run_match(game_map, cfg, [spec], seed=7)
        self.assertEqual(len(res.teams), 1)
        self.assertEqual(res.teams[0].stores, ["Store"])
        self.assertTrue(submitted_ticks, "The bot should order supply")
        self.assertTrue(sold_ticks, "The bot should sell delivered goods")
        return res, spec

    def test_final_sniper_and_final_models_run_cleanly_in_simulator(self):
        scores = {}
        for model_rel, expected_label in (
            ("models/final-sniper.json", "final-sniper"),
            ("models/final.json", "final"),
        ):
            with self.subTest(model=model_rel):
                res, spec = self.play(f"model:{model_rel}", playing_ticks=40)
                self.assertEqual(spec.label, expected_label)
                self.assertNotIn("playing_ticks", spec.overrides)
                self.assertGreater(res.teams[0].revenue, 0)
                self.assertGreater(res.teams[0].score, 0)
                scores[expected_label] = res.teams[0].score
        self.assertGreater(scores["final-sniper"], 100_000)
        self.assertGreater(scores["final-sniper"], scores["final"])


if __name__ == "__main__":
    unittest.main()

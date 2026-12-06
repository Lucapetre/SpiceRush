"""Opponents calibrated on the recorded practice games (spicesim.fieldbots)."""
import unittest

from spicebot.model import PriceProblem, Rules, ZoneView
from spicesim.engine import GameConfig, MapData
from spicesim.fieldbots import PROFILES, ScheduledPriceProblem, schedule_fraction
from spicesim.match import parse_spec, run_match


def two_zone_map() -> MapData:
    stores = [f"S{i}" for i in range(6)]
    return MapData(
        "field-smoke",
        [{"name": "North", "population": 400, "stores": stores[:4]},
         {"name": "South", "population": 400, "stores": stores[2:]}],
        [{"name": s, "shelfCapacity": 300} for s in stores],
        [{"name": "Drill", "pricePerUnit": 20, "capacityPerTick": 5000}],
    )


class FieldBotTests(unittest.TestCase):
    def test_specs(self):
        for profile in PROFILES:
            spec = parse_spec(f"field:{profile}")
            self.assertEqual((spec.kind, spec.label), ("field", f"field[{profile}]"))
        with self.assertRaises(ValueError):
            parse_spec("field:nobody")

    def test_schedule_is_flat_then_rises_to_the_end_level(self):
        self.assertEqual(schedule_fraction(100, 500, 0.5, 0.65, 0.6), 0.5)
        self.assertAlmostEqual(schedule_fraction(400, 500, 0.5, 0.65, 0.6), 0.575)
        self.assertAlmostEqual(schedule_fraction(500, 500, 0.5, 0.65, 0.6), 0.65)

    def test_scheduled_price_and_clearing_a_short_shelf(self):
        zones = [ZoneView(1, 600, 300, 3.0, 200.0, 30.0)]
        problem = type("P", (ScheduledPriceProblem,), {})
        args = (zones, Rules(), 1.5, 60.0, 3.0, 0.0)
        native = PriceProblem(*args, stock=None, unit_cost=20.0).best()
        self.assertEqual(problem(*args, stock=None, unit_cost=20.0).best(), native)  # no target: unchanged
        problem.target = 30
        self.assertEqual(problem(*args, stock=None, unit_cost=20.0).best()[0], 30)
        self.assertEqual(problem(*args, stock=1000).best()[0], 30)
        price, sold, willing = problem(*args, stock=60).best()
        self.assertGreater(price, 30)
        self.assertLessEqual(willing, 60)
        self.assertEqual(sold, willing)

    def test_match_is_deterministic(self):
        cfg = GameConfig(playing_ticks=30, tick_ms=1000, round_s=2, max_contract_fraction=0.5)
        specs = ["A=field:jump", "B=field:lastshot", "C=field:ladder", "D=field:penny", "E=field:fixed"]

        def scores():
            res = run_match(two_zone_map(), cfg, [parse_spec(s) for s in specs], seed=3)
            return {t.team: (t.score, t.paid_auction, tuple(t.stores)) for t in res.teams}

        first = scores()
        self.assertEqual(first, scores())
        self.assertTrue(any(stores for _, _, stores in first.values()))
        self.assertTrue(any(score > 100_000 for score, _, _ in first.values()))


if __name__ == "__main__":
    unittest.main()

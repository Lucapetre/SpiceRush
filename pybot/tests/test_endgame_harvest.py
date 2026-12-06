"""Tests for opt-in endgame profit-harvesting (ignoring rating defense in final ticks)."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from spicebot.config import Settings, parse_args
from spicebot.model import PriceProblem, Rules, ZoneView
from spicebot.trader import Trader

ROOT = Path(__file__).resolve().parents[1]
SNIPER_MODEL = ROOT / "models/final-sniper.json"


class EndgameHarvestTests(unittest.TestCase):
    def _trader(self, harvest_ticks: int, rating_scale: float, total_ticks: int = 500) -> Trader:
        settings = Settings(
            server="sim://",
            api_key="test",
            playing_ticks=total_ticks,
            endgame_harvest_ticks=harvest_ticks,
            endgame_rating_scale=rating_scale,
        )
        bot = SimpleNamespace(settings=settings, rules=Rules(), T=total_ticks)
        return Trader(bot)

    def test_defaults_are_neutral_and_cli_flags_override_model(self):
        default = Settings(server="sim://", api_key="test")
        self.assertEqual(default.endgame_harvest_ticks, 0)
        self.assertEqual(default.endgame_rating_scale, 0.0)

        parsed = parse_args([
            "--api-key", "test",
            "--model", str(SNIPER_MODEL),
            "--endgame-harvest-ticks", "30",
            "--endgame-rating-scale", "0.25",
        ])
        self.assertEqual(parsed.endgame_harvest_ticks, 30)
        self.assertAlmostEqual(parsed.endgame_rating_scale, 0.25)

    def test_rating_value_scales_down_only_inside_endgame_window(self):
        zones = [ZoneView(zone_id=1, population=400, customers=200, others_rating=3.0, others_units=120.0, others_price=24.0)]
        args = (zones, 3.0, 470, 1.5, 60.0, 20.0, 40.0, False)
        # At t=470 with T=500, remaining = 500 - 471 = 29 (< 30).
        base = self._trader(0, 0.0).rating_value(*args)
        self.assertGreater(base, 0.0)

        # Boundary: remaining == 30 (t=469) keeps exact baseline value.
        at_boundary = self._trader(30, 0.0).rating_value(zones, 3.0, 469, 1.5, 60.0, 20.0, 40.0, False)
        base_469 = self._trader(0, 0.0).rating_value(zones, 3.0, 469, 1.5, 60.0, 20.0, 40.0, False)
        self.assertAlmostEqual(at_boundary, base_469)

        # Inside window (t=470, remaining=29) with scale=0.0 -> 0.0
        self.assertEqual(self._trader(30, 0.0).rating_value(*args), 0.0)

        # Inside window with scale=0.25 -> 0.25 * baseline
        soft = self._trader(30, 0.25).rating_value(*args)
        self.assertAlmostEqual(soft, 0.25 * base)

    def test_harvesting_raises_price_and_immediate_profit_against_cheap_rivals(self):
        zones = [ZoneView(zone_id=1, population=500, customers=250, others_rating=3.0, others_units=180.0, others_price=22.0)]
        rules = Rules()
        prob_defend = PriceProblem(zones=zones, rules=rules, d=1.5, reservation=60.0, rating=3.0,
                                   rating_value=80_000.0, stock=400, leftover_value=20.0)
        prob_harvest = PriceProblem(zones=zones, rules=rules, d=1.5, reservation=60.0, rating=3.0,
                                    rating_value=0.0, stock=400, leftover_value=20.0)

        p_def, s_def, _ = prob_defend.best()
        p_harv, s_harv, _ = prob_harvest.best()
        self.assertGreater(p_harv, p_def)

        # Immediate monetary objective (revenue + leftover value) is strictly higher when harvesting.
        cash_def, _, _ = PriceProblem(zones=zones, rules=rules, d=1.5, reservation=60.0, rating=3.0,
                                      rating_value=0.0, stock=400, leftover_value=20.0).evaluate(p_def)
        cash_harv, _, _ = prob_harvest.evaluate(p_harv)
        self.assertGreater(cash_harv, cash_def)
        self.assertGreater(s_def, 0)
        self.assertGreater(s_harv, 0)


if __name__ == "__main__":
    unittest.main()

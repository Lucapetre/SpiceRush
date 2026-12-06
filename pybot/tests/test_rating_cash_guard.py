"""Opt-in rating_cash_guard: no giving stock away for rating while working capital is short."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from spicebot.config import Settings, parse_args
from spicebot.model import PriceProblem, Rules, ZoneView
from spicebot.trader import Trader

ROOT = Path(__file__).resolve().parents[1]
V2_MODEL = ROOT / "models/final-sniper-v2.json"
V3_MODEL = ROOT / "models/final-sniper-v3.json"


def trader(guard: float) -> Trader:
    settings = Settings(server="sim://", api_key="test", playing_ticks=500, rating_cash_guard=guard)
    return Trader(SimpleNamespace(settings=settings, rules=Rules(), T=500))


class RatingCashGuardTests(unittest.TestCase):
    def test_default_is_neutral_and_saved_models_keep_their_behaviour(self):
        self.assertEqual(Settings(server="sim://", api_key="test").rating_cash_guard, 0.0)
        self.assertEqual(parse_args(["--api-key", "t", "--model", str(V2_MODEL)]).rating_cash_guard, 0.0)
        self.assertEqual(trader(0.0).cash_guarded(5000.0, 200, 18.0, 50, 10.0), 5000.0)

    def test_v3_enables_the_guard_and_flags_override_it(self):
        v3 = parse_args(["--api-key", "t", "--model", str(V3_MODEL)])
        self.assertEqual(v3.rating_cash_guard, 0.5)
        self.assertEqual(v3.rating_discount, 0.998)
        self.assertEqual(v3.playing_ticks, 500)
        off = parse_args(["--api-key", "t", "--model", str(V3_MODEL), "--rating-cash-guard", "0"])
        self.assertEqual(off.rating_cash_guard, 0.0)

    def test_scales_in_proportion_to_the_cash_shortfall(self):
        t = trader(0.5)
        need = 0.5 * 200 * 18.0 * 50  # half of one 50-tick contract for 200 units/tick
        self.assertEqual(t.cash_guarded(5000.0, 200, 18.0, 50, need), 5000.0)
        self.assertEqual(t.cash_guarded(5000.0, 200, 18.0, 50, 2 * need), 5000.0)
        self.assertAlmostEqual(t.cash_guarded(5000.0, 200, 18.0, 50, need / 4), 1250.0)
        self.assertEqual(t.cash_guarded(5000.0, 200, 18.0, 50, -50.0), 0.0)

    def test_guard_stops_the_giveaway_price_right_after_the_auction(self):
        # A high rating_discount values rating over ~300 ticks; with a few units on the
        # shelf the solver then sells them at 1 for the rating bump and is left without
        # cash for the next contract.
        zones = [ZoneView(zone_id=1, population=600, customers=300, others_rating=6.0,
                          others_units=250.0, others_price=31.0)]
        rv = Trader.rating_value(SimpleNamespace(bot=SimpleNamespace(T=500, settings=Settings(
            server="sim://", api_key="t", rating_discount=0.998))), zones, 3.0, 2, 1.5, 60.0, 18.0, 35.0, False)

        def price(value: float) -> int:
            return PriceProblem(zones, Rules(), 1.5, 60.0, 3.0, value, stock=40, leftover_value=18.0).best()[0]

        self.assertEqual(price(rv), 1)
        guarded = trader(0.5).cash_guarded(rv, 250, 18.0, 50, cash=400.0)
        self.assertGreater(price(guarded), 30)


if __name__ == "__main__":
    unittest.main()

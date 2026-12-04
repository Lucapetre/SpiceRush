"""Checks the replicated server arithmetic against the manual's worked examples."""
import math
import unittest

from spicebot.model import (BLOCK_PRICE, DemandCalibrator, PriceProblem, Rules, ZoneView,
                            contract_plan, contract_refund, demand_fraction, jround, unit_cost,
                            willing_units, zone_customers)


class JavaRounding(unittest.TestCase):
    def test_half_up(self):
        self.assertEqual(jround(2.5), 3)
        self.assertEqual(jround(3.5), 4)
        self.assertEqual(jround(-2.5), -2)
        self.assertEqual(jround(2.4999), 2)


class ManualWorkedExample(unittest.TestCase):
    """GAME_MANUAL 'How Ratings Work': one zone of 200, two stores at 3.0, R = 60."""

    def test_demand_and_ratings(self):
        rules = Rules()
        res = 3 * 20
        cust = zone_customers(200, 3.0, 6.0, 2)
        self.assertEqual(cust, 100)
        w_a = willing_units(cust, 1.5, demand_fraction(20, res))
        w_b = willing_units(cust, 1.5, demand_fraction(40, res))
        self.assertEqual((w_a, w_b), (100, 50))
        sold_a, sold_b = 80, 50
        avg = (sold_a * 20 + sold_b * 40) / (sold_a + sold_b)
        r_a = 3.0 + rules.fulfillment_delta(w_a, sold_a) + (avg - 20) / avg * 0.05
        r_b = 3.0 + rules.fulfillment_delta(w_b, sold_b) + (avg - 40) / avg * 0.05
        self.assertAlmostEqual(r_a, 3.013889, places=6)
        self.assertAlmostEqual(r_b, 2.981778, places=6)

    def test_fulfillment_examples(self):
        rules = Rules()
        self.assertAlmostEqual(rules.fulfillment_delta(100, 100), 0.004)
        self.assertAlmostEqual(rules.fulfillment_delta(100, 90), 0.002)
        self.assertAlmostEqual(rules.fulfillment_delta(100, 80), 0.0)
        self.assertAlmostEqual(rules.fulfillment_delta(100, 50), -0.015)
        self.assertAlmostEqual(rules.fulfillment_delta(100, 0), -0.04)
        self.assertEqual(rules.fulfillment_delta(0, 0), 0.0)


class Contracts(unittest.TestCase):
    def test_manual_refund_example(self):
        # 10 units at 50 for 5 ticks, submitted after tick 10, active at 11, cancelled after 13.
        self.assertEqual(contract_refund(50, 10, 5, 11, 15, 13, 20), 1200)
        # Still queued: 80% of everything; past endTick unstarted: nothing.
        self.assertEqual(contract_refund(50, 10, 5, None, 15, 12, 20), 2000)
        self.assertEqual(contract_refund(50, 10, 5, None, 15, 15, 20), 0)

    def test_cancel_trick_economics(self):
        # D=5 inside the game: 3 deliveries, pay 5 - 1.6 = 3.4 ticks of cost.
        self.assertEqual(contract_plan(5, 10, 50, True, 0.8), (3, 5 - 1.6))
        self.assertAlmostEqual(unit_cost(18, 5, 10, 50, True, 0.8), 18 * 3.4 / 3)
        # Without the trick: 4 deliveries for 5 ticks.
        self.assertAlmostEqual(unit_cost(18, 5, 10, 50, False, 0.8), 18 * 5 / 4)
        # Ending at T+1 is the same as the trick: refund counted in the final score.
        self.assertEqual(contract_plan(5, 46, 50, True, 0.8), (3, 5 - 1.6))
        # Too late to deliver anything.
        self.assertTrue(math.isinf(unit_cost(18, 2, 49, 50, True, 0.8)))

    def test_trick_matches_server_refund(self):
        submit, dur = 10, 5
        start, end = submit + 1, submit + dur
        refund = contract_refund(18, 100, dur, start, end, end - 1, 20)
        self.assertEqual(refund, int(18 * 100 * 2 * 0.8))


class Pricing(unittest.TestCase):
    def zones(self, customers=150, others=0.0):
        return [ZoneView(1, 400, customers, others, 0.0, 30.0)]

    def test_monopoly_price_unconstrained(self):
        prob = PriceProblem(self.zones(), Rules(), 1.5, 60.0, 3.0, 0.0, stock=None, unit_cost=20.0)
        price, sold, _ = prob.best()
        self.assertIn(price, (39, 40, 41))  # (R + c) / 2 = 40
        self.assertGreater(sold, 0)

    def test_empty_shelf_blocks_sales(self):
        prob = PriceProblem(self.zones(), Rules(), 1.5, 60.0, 3.0, 1000.0, stock=0)
        self.assertEqual(prob.best()[0], BLOCK_PRICE)

    def test_scarce_stock_raises_price(self):
        rules = Rules()
        plenty = PriceProblem(self.zones(), rules, 1.5, 60.0, 3.0, 0.0, stock=500, leftover_value=20)
        scarce = PriceProblem(self.zones(), rules, 1.5, 60.0, 3.0, 0.0, stock=30, leftover_value=20)
        self.assertGreater(scarce.best()[0], plenty.best()[0])

    def test_last_tick_clears_stock(self):
        rules = Rules()
        normal = PriceProblem(self.zones(), rules, 1.5, 60.0, 3.0, 0.0, stock=200, leftover_value=22)
        final = PriceProblem(self.zones(), rules, 1.5, 60.0, 3.0, 0.0, stock=200, leftover_value=18)
        self.assertLessEqual(final.best()[0], normal.best()[0])


class Calibration(unittest.TestCase):
    def test_recovers_true_curve(self):
        true_d, true_r = 2.0, 80.0
        cal = DemandCalibrator(1.5, 60.0)
        for i in range(30):
            price = 30 + (i % 7) * 2
            customers = 100 + 10 * (i % 3)
            sold = willing_units(customers, true_d, demand_fraction(price, true_r))
            cal.add(price, customers, sold)
        d, r = cal.estimate()
        self.assertAlmostEqual(d, true_d, delta=0.15)
        self.assertAlmostEqual(r, true_r, delta=6)

    def test_prior_without_data(self):
        self.assertEqual(DemandCalibrator(1.5, 60.0).estimate(), (1.5, 60.0))


if __name__ == "__main__":
    unittest.main()

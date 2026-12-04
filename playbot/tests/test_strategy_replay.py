"""Trading regressions with identical holdings, cash and contract timing."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot_v3 import OptimalStrategy
from bot_v4 import PortfolioStrategy
from strategy_replay import Replay, ReplayClient


# Ownership from the reported eight-tribe comparison, normalized to team slots.
EIGHT_TRIBE_OWNERS = [5, 3, 4, 1, 0, 3, 2, 5, 7, 1, 2, 0, 6, 6, 4, 7]


class TradingReplayTests(unittest.TestCase):
    def test_v4_does_not_repeat_the_fixed_ownership_trading_regression(self):
        v3 = Replay([OptimalStrategy] * 8, owners=EIGHT_TRIBE_OWNERS).run()
        v4 = Replay([PortfolioStrategy] * 8, owners=EIGHT_TRIBE_OWNERS).run()
        self.assertGreaterEqual(sum(v4.scores.values()), sum(v3.scores.values()))

    def test_activation_does_not_deliver_and_contract_has_one_lost_tick(self):
        game = Replay([OptimalStrategy] * 8)
        game.step()  # Submit after tick 1.
        ReplayClient(game, "Team 0").request("POST", "/contracts", {
            "supplierId": 1, "storeId": 1, "quantityPerTick": 10,
            "offeredPrice": 18, "durationTicks": 5})
        game.step()
        self.assertEqual(game.contracts[0]["status"], "ACTIVE")
        self.assertEqual(game.stores[1]["quantity"], 0)
        for _ in range(4):
            game.step()
        self.assertEqual(game.tick, 6)
        self.assertEqual(game.stores[1]["quantity"], 40)
        self.assertEqual(game.contracts[0]["status"], "EXPIRED")
        self.assertEqual(game.balance["Team 0"], 97100)

    def test_expiring_capacity_cannot_activate_a_queue_until_the_following_tick(self):
        game = Replay([OptimalStrategy] * 8)
        game.tick = 5
        game.suppliers[0].update(capacityPerTick=10, usedCapacity=10)
        game.contracts.append({"contractId": 1, "team": "Team 0", "supplierId": 1, "storeId": 1,
                               "quantityPerTick": 10, "offeredPrice": 18, "durationTicks": 5,
                               "startTick": 2, "endTick": 6, "status": "ACTIVE"})
        ReplayClient(game, "Team 1").request("POST", "/contracts", {
            "supplierId": 1, "storeId": 2, "quantityPerTick": 10,
            "offeredPrice": 18, "durationTicks": 5})
        game.step()
        self.assertEqual(game.contracts[0]["status"], "EXPIRED")
        self.assertEqual(game.contracts[1]["status"], "QUEUED")
        game.step()
        self.assertEqual(game.contracts[1]["status"], "ACTIVE")
        self.assertEqual(game.stores[2]["quantity"], 0)
        game.step()
        self.assertEqual(game.stores[2]["quantity"], 10)


if __name__ == "__main__":
    unittest.main()

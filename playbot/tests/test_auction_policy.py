"""Random snipes, value-group opening bids and confirmed-loss escalation."""

from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot_v1 import SurvivalStrategy
from bot_v2 import CompetitiveStrategy
from bot_v3 import OptimalStrategy
from bot_v4 import PortfolioStrategy
from run_eight_bots import bot_commands, parse_args as launcher_args
from strategy_common import AuctionPolicy, RequestError, Rules, Runner, StoreValue, parse_args
from test_bot_v4 import auction, map_world
from test_strategy_variants import RecordingClient


STRATEGIES = (CompetitiveStrategy, OptimalStrategy, PortfolioStrategy)


def valued_world():
    world = map_world([(f"Zone {i}", population, [i]) for i, population in enumerate((500, 400, 300, 200, 100), 1)],
                      {i: 1000 for i in range(1, 6)}, phase="AUCTION")
    world.auctions = {i: auction(i) for i in world.stores}
    world.balance = world.settings["startingBalance"] = 1_000_000
    return world


class AuctionPolicyTests(unittest.TestCase):
    def test_all_snipers_open_high_value_outpost_early_at_100_and_obey_cooldown(self):
        for cls in STRATEGIES:
            world, client = valued_world(), RecordingClient()
            strategy = cls(client, auction_seed=42)
            strategy.auction(world, now_ms=2000, now=0)
            with self.subTest(version=cls.__name__):
                self.assertEqual(strategy.value_groups, {1: "high", 2: "medium", 3: "medium", 4: "low", 5: "low"})
                self.assertEqual(client.calls, [("POST", "/auction/bid", {"roundId": 1, "amount": 100})])
                strategy.auction(world, now_ms=2100, now=0.1)
                self.assertEqual(len(client.calls), 1)
                world.auctions = {2: auction(2)}
                strategy.auction(world, now_ms=2500, now=0.6)
                self.assertEqual(len(client.calls), 1)

    def test_opening_is_not_repeated_or_raised_early_when_someone_already_bid(self):
        for cls in STRATEGIES:
            world, client = valued_world(), RecordingClient()
            world.auctions = {1: auction(1, high=50, leader="Other")}
            strategy = cls(client)
            strategy.auction(world, now_ms=2000, now=0)
            self.assertEqual(client.calls, [])
            strategy.auction(world, now_ms=9500, now=1)
            self.assertTrue(52 <= client.calls[-1][2]["amount"] <= 60)

    def test_low_value_outposts_wait_for_sniping_and_get_random_raises(self):
        for cls in STRATEGIES:
            world, client = valued_world(), RecordingClient()
            world.auctions = {5: auction(5, high=20, leader="Other")}
            strategy = cls(client, auction_seed=7)
            strategy.auction(world, now_ms=2000, now=0)
            self.assertEqual(client.calls, [])
            strategy.auction(world, now_ms=9500, now=1)
            self.assertTrue(22 <= client.calls[-1][2]["amount"] <= 30)

    def test_random_quote_is_stable_for_same_observed_bid_and_has_variation(self):
        world = valued_world()
        strategy = CompetitiveStrategy(RecordingClient(), AuctionPolicy(opening_bid=0), auction_seed=123)
        a = world.auctions[5]
        first = strategy.bid_amount(world, a, 1000)
        self.assertEqual(first, strategy.bid_amount(world, a, 1000))
        quotes = [strategy.bid_amount(world, {**a, "roundId": i + 10}, 1000) for i in range(50)]
        self.assertTrue(all(2 <= quote <= 10 for quote in quotes))
        self.assertGreater(len(set(quotes)), 1)

    def test_raises_increase_after_two_confirmed_losses_and_win_resets_streak(self):
        world = valued_world()
        policy = AuctionPolicy(min_increment=3, max_increment=3, opening_bid=0)
        strategy = CompetitiveStrategy(RecordingClient(), policy)
        target = {**auction(5), "currentHighBid": 100}
        expected = (103, 103, 108, 113)
        for count in range(4):
            self.assertEqual(strategy.bid_amount(world, {**target, "roundId": count + 100}, 1000), expected[count])
            if count < 3:
                strategy.bid_amounts[count + 1] = 50
                world.stores[count + 1]["owner"] = "Other"
                strategy.auction_closed(auction(count + 1), count + 1)
                strategy.confirm_auctions(world)
                self.assertEqual(strategy.loss_streak, count + 1)
        strategy.bid_amounts[4] = 50
        world.stores[4]["owner"] = world.team
        strategy.auction_closed(auction(4), 4)
        strategy.confirm_auctions(world)
        self.assertEqual(strategy.loss_streak, 0)
        self.assertEqual(strategy.bid_amount(world, {**target, "roundId": 200}, 1000), 103)

    def test_close_event_does_not_infer_winner_from_leader_or_count_duplicates(self):
        world = valued_world()
        client = RecordingClient()
        strategy = OptimalStrategy(client)
        strategy.loss_streak = 2
        strategy.bid_amounts[1] = 100
        runner = Runner(client, strategy, Rules(50))
        runner.world = world
        event = {**auction(1, high=110, leader="Other"), "status": "CLOSED", "winOutcome": "FALLBACK"}
        runner.apply("auction", event)
        self.assertEqual(strategy.loss_streak, 2)
        strategy.confirm_auctions(world)  # Ownership has not reached the snapshot yet.
        self.assertEqual(strategy.loss_streak, 2)
        world.stores[1]["owner"] = world.team
        strategy.confirm_auctions(world)
        self.assertEqual(strategy.loss_streak, 0)
        runner.apply("auction", event)
        world.stores[1]["owner"] = "Other"
        strategy.confirm_auctions(world)
        self.assertEqual(strategy.loss_streak, 0)

    def test_rejected_requests_and_uncontested_skipped_rounds_do_not_count_as_losses(self):
        world, client = valued_world(), RecordingClient()
        client.fail = RequestError(400, "BID_TOO_LOW", "stale bid")
        strategy = CompetitiveStrategy(client)
        strategy.auction(world, now_ms=2000, now=0)
        strategy.auction_closed(auction(1), 1)
        world.stores[1]["owner"] = "Other"
        strategy.confirm_auctions(world)
        self.assertEqual(strategy.loss_streak, 0)
        self.assertEqual(strategy.closed_bids, {})

    def test_no_winner_counts_as_loss_after_a_successful_bid(self):
        world = valued_world()
        strategy = CompetitiveStrategy(RecordingClient())
        strategy.bid_amounts[1] = 100
        strategy.auction_closed({**auction(1), "winOutcome": "NO_WINNER"}, 1)
        strategy.confirm_auctions(world)
        self.assertEqual(strategy.loss_streak, 1)

    def test_budget_limits_cap_openings_and_random_raises_without_falling_back_to_one(self):
        world = valued_world()
        strategy = CompetitiveStrategy(RecordingClient(), AuctionPolicy(min_increment=5, max_increment=10))
        strategy.prepare(world)
        self.assertEqual(strategy.bid_amount(world, auction(1), 75), 75)
        self.assertIsNone(strategy.bid_amount(world, auction(1), 1))
        ordinary = auction(5, high=100, leader="Other")
        self.assertEqual(strategy.bid_amount(world, ordinary, 105), 105)
        self.assertIsNone(strategy.bid_amount(world, ordinary, 104))
        for cls in STRATEGIES:
            world, client = valued_world(), RecordingClient()
            world.balance = 1
            cls(client).auction(world, now_ms=9500, now=0)
            self.assertEqual(client.calls, [])

    def test_tied_values_share_the_high_group_and_zero_values_are_excluded(self):
        strategy = CompetitiveStrategy(RecordingClient())
        strategy.values = {1: StoreValue(100, 0, 100), 2: StoreValue(100, 0, 100), 3: StoreValue(0, 0, 0)}
        strategy.group_outposts()
        self.assertEqual(strategy.value_groups, {1: "high", 2: "high", 3: "low"})

    def test_reset_clears_outcomes_quotes_and_groups_but_preserves_configuration(self):
        policy = AuctionPolicy(loss_step=9)
        strategy = PortfolioStrategy(RecordingClient(), policy, auction_seed=23)
        strategy.loss_streak = 4
        strategy.closed_bids[1] = (1, None)
        strategy.resolved_bids.add(2)
        strategy.value_groups[1] = "high"
        strategy.bid_increments[(1, 0, 0)] = 9
        strategy.reset()
        self.assertEqual(strategy.auction_policy, policy)
        self.assertEqual(strategy.loss_streak, 0)
        self.assertEqual(strategy.closed_bids, {})
        self.assertEqual(strategy.resolved_bids, set())
        self.assertEqual(strategy.value_groups, {})
        self.assertEqual(strategy.bid_increments, {})

    def test_cli_validates_policy_and_launchers_forward_all_tuning_options(self):
        options = ["--snipe-min-increment", "4", "--snipe-max-increment", "12", "--snipe-loss-step", "7",
                   "--snipe-loss-threshold", "3", "--opening-bid", "110", "--opening-top-fraction", "0.25", "--auction-seed", "42"]
        args = launcher_args(options)
        with patch.dict(os.environ, {}, clear=True):
            for _, command in bot_commands(args):
                for flag, value in zip(options[::2], options[1::2]):
                    self.assertEqual(command[command.index(flag) + 1], value)
        with redirect_stderr(StringIO()):
            for bad in (["--snipe-min-increment", "1"], ["--snipe-max-increment", "1"],
                        ["--snipe-loss-step", "-1"], ["--snipe-loss-threshold", "0"],
                        ["--opening-top-fraction", "nan"], ["--opening-top-fraction", "1.1"]):
                with self.subTest(bad=bad), self.assertRaises(SystemExit):
                    parse_args("V3", ["--api-key", "test", "--playing-ticks", "50", *bad])

    def test_v1_keeps_its_original_one_unit_bids(self):
        world, client = valued_world(), RecordingClient()
        SurvivalStrategy(client).auction(world, now_ms=2000, now=0)
        self.assertEqual(client.calls[0][2]["amount"], 1)


if __name__ == "__main__":
    unittest.main()

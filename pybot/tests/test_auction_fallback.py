"""Qualification fallback safety and compatibility with frozen models."""
import json
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from spicebot.auction import AuctionManager, Round
from spicebot.config import Settings, parse_args
from spicebot.world import StoreInfo, World
from spicesim.evolve import Member, breed, initial_population, native_spec, snapshot_population, write_json
from spicesim.compare_fallback import build_population, main as comparison_main
from spicesim.tournament import TRAINING


class FallbackTests(unittest.TestCase):
    def test_comparison_accepts_four_hundred_map_rounds(self):
        with patch("spicesim.compare_fallback.run_comparison") as comparison:
            self.assertEqual(comparison_main(["--games", "400"]), 0)
            self.assertEqual(comparison.call_args.args[0].games, 400)
            comparison.reset_mock()
            for count in (0, 401):
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                    comparison_main(["--games", str(count)])
                self.assertEqual(error.exception.code, 2)
            comparison.assert_not_called()

    def manager(self, enabled=True):
        settings = Settings(server="sim://", api_key="test", first_store_fallback=enabled, shade_bids=True)
        world = World()
        world.participants = ["Me"] + [f"Other-{i}" for i in range(7)]
        world.auction_settings = {"minBid": 5, "maxBid": 1000000}
        for i in range(1, 17):
            store = StoreInfo(i, f"Store-{i}")
            if i <= 4:
                store.owner = f"Other-{i - 1}"
            world.stores[i] = store
            world.store_by_name[store.name] = i
        bot = SimpleNamespace(settings=settings, world=world, team_name="Me", balance=100000,
                              my_stores=set())
        manager = AuctionManager(bot)
        manager.rounds = {i: Round(i, f"Store-{i}", status="CLOSED" if i < 9 else "OPEN")
                          for i in range(1, 10)}
        manager.store_value = Mock(return_value=(10000, 50))
        manager.future_threshold = Mock(return_value=30000)
        manager.reserve_for = Mock(return_value=2000)
        manager.scarcity = Mock(return_value=0.5)
        return manager, manager.rounds[9]

    def test_flag_is_opt_in_and_cli_can_enable_it(self):
        self.assertFalse(Settings(server="sim://", api_key="test").first_store_fallback)
        self.assertTrue(parse_args(["--api-key", "test", "--first-store-fallback"]).first_store_fallback)
        manager, round_ = self.manager(False)
        self.assertEqual(manager.cap_for(round_), 0)

    def test_minimum_bid_bypasses_both_hard_skip_and_zero_shaded_cap(self):
        manager, round_ = self.manager()
        self.assertEqual(manager.cap_for(round_), 5)
        manager.scarcity.return_value = 1.1
        self.assertEqual(manager.cap_for(round_), 5)

    def test_does_not_chase_another_bid_or_spend_stock_reserve(self):
        for attribute, value in (("high", 1), ("leader", "Other-6")):
            manager, round_ = self.manager()
            setattr(round_, attribute, value)
            self.assertEqual(manager.cap_for(round_), 0)
        manager, round_ = self.manager()
        manager.reserve_for.return_value = 99999
        self.assertEqual(manager.cap_for(round_), 0)
        manager.reserve_for.return_value = 100001
        self.assertEqual(manager.cap_for(round_), 0)

    def test_does_not_take_a_second_store_or_another_open_assignment(self):
        manager, round_ = self.manager()
        manager.bot.my_stores.add(1)
        self.assertEqual(manager.cap_for(round_), 0)
        manager.bot.my_stores.clear()
        manager.rounds[8].status = "OPEN"
        manager.rounds[8].leader = "Me"
        self.assertEqual(manager.cap_for(round_), 0)

    def test_does_not_override_ordinary_bids_or_buy_without_pressure(self):
        manager, round_ = self.manager()
        manager.future_threshold.return_value = None
        self.assertEqual(manager.cap_for(round_), manager._regular_cap_for(round_))
        manager, round_ = self.manager()
        manager.rounds = {9: round_}  # 16 remaining outposts versus four unqualified teams
        self.assertEqual(manager.cap_for(round_), 0)

    def test_requires_profit_and_honors_the_server_maximum(self):
        manager, round_ = self.manager()
        manager.store_value.return_value = (4, 50)
        self.assertEqual(manager.cap_for(round_), 0)
        manager.store_value.return_value = (10000, 50)
        manager.bot.world.auction_settings["maxBid"] = 4
        self.assertEqual(manager.cap_for(round_), 0)

    def test_unknown_roster_uses_expected_team_count(self):
        manager, round_ = self.manager()
        manager.bot.world.participants = []
        manager.bot.settings.expected_teams = 8
        self.assertEqual(manager.cap_for(round_), 5)

    def test_training_import_and_breeding_preserve_the_optional_variant(self):
        roster = json.loads((TRAINING / "roster.json").read_text())
        source = next(row for row in roster if row.get("training_seed"))
        from spicesim.match import parse_spec
        params = {**parse_spec(source["spec"]).overrides, "base_aggression": 0.432123}
        params.pop("first_store_fallback", None)
        guarded = {**params, "first_store_fallback": True}
        # Give this fixture a slot even when the real priority seeds fill the league.
        roster.insert(0, {"name": "seed-guarded", "training_seed": True, "spec": native_spec(guarded)})
        population = initial_population(roster, 4)
        member = next(member for member in population if member.name == "seed-guarded")
        self.assertEqual(member.params, guarded)
        self.assertNotEqual(member.fingerprint, Member("old", "spice", params).fingerprint)
        table = [{"name": "seed-guarded"}] + [{"name": member.name} for member in population
                                               if member.name != "seed-guarded"]
        controls = [member for member in population if member.name in ("spice-sniper2", "evo-G10-06")]
        children = breed(population, table, controls, 2, 17)
        self.assertEqual(next(member for member in children if member.name == "seed-guarded").params, guarded)

    def test_comparison_keeps_twenty_players_four_weak_and_four_matching_pairs(self):
        population = initial_population(json.loads((TRAINING / "roster.json").read_text()), 4)
        ranked = sorted(population, key=lambda member: (member.kind != "spice",
                                                       member.name in ("spice-sniper2", "evo-G10-06")))
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            snapshot_population(population, source / "iteration-01")
            snapshot_population(population, source / "iteration-02")
            write_json(source / "progress.json", {"status": "complete"})
            write_json(source / "summary.json", {"rounds": [{"iteration": 2, "table": [
                {"name": member.name, "kind": member.kind} for member in ranked]}]})
            selected, pairs = build_population(source)
        self.assertEqual(len(selected), 20)
        self.assertEqual(sum(member.kind == "weak" for member in selected), 4)
        by_name = {member.name: member for member in selected}
        self.assertEqual(len(pairs), 4)
        for guard, base in pairs:
            self.assertEqual(by_name[guard].params, {**by_name[base].params, "first_store_fallback": True})
        self.assertTrue({"spice-sniper2", "evo-G10-06"} <= set(by_name))

    def test_regular_bid_cap_uses_actual_cash_and_server_limit(self):
        manager, round_ = self.manager(False)
        manager.store_value.return_value = (1000000, 50)
        manager.future_threshold.return_value = None
        for balance, expected in ((1500, 0), (5000, 3000), (50000, 48000), (200000, 198000)):
            manager.bot.balance = balance
            self.assertEqual(manager.cap_for(round_), expected)
        manager.bot.world.auction_settings["maxBid"] = 10000
        self.assertEqual(manager.cap_for(round_), 10000)


if __name__ == "__main__":
    unittest.main()

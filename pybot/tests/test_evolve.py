"""Training constraints, reproducibility, selection and deliberately weak bots."""
from dataclasses import asdict
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from spicesim.engine import GameConfig, MapData
from spicesim.evolve import (CONTROL_NAMES, Member, breed, initial_population, make_scenarios,
                            main, native_spec, snapshot_population, summarize)
from spicesim.maps import PRESETS, load_map
from spicesim.match import parse_spec, run_match
from spicesim.improve import make_games
from spicesim.tournament import TRAINING


class WeakbotTests(unittest.TestCase):
    def game_map(self):
        return MapData("weak-test", [{"name": "Zone", "population": 100, "stores": ["Store"]}],
                       [{"name": "Store", "shelfCapacity": 200}],
                       [{"name": "Supplier", "pricePerUnit": 20, "capacityPerTick": 100}])

    def test_idle_qualifies_for_no_store_and_allin_spends_everything_without_trading(self):
        result = run_match(self.game_map(), GameConfig(playing_ticks=20, round_s=1),
                           [parse_spec("idle=weak:idle"), parse_spec("allin=weak:allin")], seed=9)
        by_name = {team.team: team for team in result.teams}
        self.assertTrue(by_name["idle"].dnq)
        self.assertEqual(by_name["idle"].score, 100000)
        self.assertFalse(by_name["allin"].dnq)
        self.assertEqual(by_name["allin"].paid_auction, 100000)
        self.assertEqual((by_name["allin"].score, by_name["allin"].revenue), (0, 0))

    def test_random_bot_is_reproducible(self):
        def play():
            result = run_match(self.game_map(), GameConfig(playing_ticks=20, round_s=1),
                               [parse_spec("random=weak:random")], seed=19)
            return [asdict(team) for team in result.teams]
        self.assertEqual(play(), play())

    def test_unknown_weak_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_spec("weak:unknown")


class EvolutionLeagueTests(unittest.TestCase):
    def population(self):
        return initial_population(json.loads((TRAINING / "roster.json").read_text()), 4)

    def test_cli_accepts_up_to_four_hundred_games_but_rejects_out_of_range(self):
        with patch("spicesim.evolve.run_training") as training:
            for count in (50, 100, 400):
                self.assertEqual(main(["--games", str(count)]), 0)
                self.assertEqual(training.call_args.args[0].games, count)
            training.reset_mock()
            for count in (9, 401):
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                    main(["--games", str(count)])
                self.assertEqual(error.exception.code, 2)
            training.assert_not_called()

    def test_four_hundred_games_have_distinct_maps(self):
        scenarios = make_scenarios(400, 19, [500], set())
        self.assertEqual(len(scenarios), 400)
        self.assertEqual(len({game["map_spec"] for game in scenarios}), 400)

    def test_cash_levels_are_balanced_without_changing_map_or_match_seeds(self):
        original = make_scenarios(31, 19, [500], set())
        varied = make_scenarios(31, 19, [500], set(), [50000, 100000, 200000])
        counts = Counter(game["config"]["starting_balance"] for game in varied)
        self.assertEqual(set(counts), {50000, 100000, 200000})
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        self.assertEqual(varied, make_scenarios(31, 19, [500], set(), [50000, 100000, 200000]))
        for baseline, changed in zip(original, varied):
            changed["config"]["starting_balance"] = 100000
            self.assertEqual(changed, baseline)
        self.assertEqual(original, make_scenarios(31, 19, [500], set(), [100000]))

    def test_cli_accepts_cash_values_and_rejects_invalid_amounts(self):
        with patch("spicesim.evolve.run_training") as training:
            for text, expected in (("100000", [100000]), ("50000,100000,200000", [50000, 100000, 200000]),
                                   ("0", [0]), ("100000,100000", [100000])):
                self.assertEqual(main(["--starting-cash", text]), 0)
                self.assertEqual(training.call_args.args[0].starting_cash, expected)
            training.reset_mock()
            for text in ("", "-1", "10.5", "100000,", "9223372036854775808"):
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    main(["--starting-cash", text])
            training.assert_not_called()

    def test_training_and_validation_scenarios_use_only_sequential_auctions(self):
        scenarios = make_scenarios(100, 19, [500], set())
        self.assertEqual({game["config"]["auction_strategy"] for game in scenarios}, {"SEQUENTIAL"})

    def test_legacy_parameter_search_uses_only_sequential_auctions(self):
        games = make_games(100, 19, 20)
        self.assertEqual({game[-1]["auction_strategy"] for game in games}, {"SEQUENTIAL"})

    def test_training_presets_use_only_sequential_auctions(self):
        self.assertEqual({GameConfig(**preset["game"]).auction_strategy for preset in PRESETS.values()},
                         {"SEQUENTIAL"})

    def test_every_iteration_has_fresh_reproducible_maps_with_exactly_forty_outposts(self):
        seen = set()
        first = make_scenarios(16, 11, [50, 500], seen)
        second = make_scenarios(16, 12, [50, 500], seen)
        self.assertEqual(first, make_scenarios(16, 11, [50, 500], set()))
        self.assertEqual(len({game["map_spec"] for game in first + second}), 32)
        for scenario in first + second:
            game_map = load_map(scenario["map_spec"])
            self.assertEqual(len(game_map.stores), 40)
            self.assertEqual(len({store["name"] for store in game_map.stores}), 40)

    def test_seed_population_has_twenty_bots_four_weak_and_both_controls(self):
        population = self.population()
        strategic = [member for member in population if member.kind != "weak"]
        self.assertEqual(len(population), 20)
        self.assertEqual(len(strategic), 16)
        self.assertEqual(len({member.fingerprint for member in strategic}), 16)
        self.assertTrue(set(CONTROL_NAMES) <= {member.name for member in strategic})
        self.assertEqual([member.params["mode"] for member in population if member.kind == "weak"],
                         ["idle", "allin", "random", "random"])

    def test_promoted_models_are_included_even_when_the_legacy_seed_list_fills_the_population(self):
        roster = json.loads((TRAINING / "roster.json").read_text())
        promoted = [row for row in roster if row.get("training_seed")]
        self.assertGreaterEqual(len(promoted), 4)
        # Put them last, as in a registry that already contains enough old models.
        roster = [row for row in roster if not row.get("training_seed")] + promoted
        population = initial_population(roster, 4)
        by_name = {member.name: member for member in population}
        for row in promoted:
            self.assertIn(row["name"], set(by_name))
            self.assertEqual(by_name[row["name"]].fingerprint, row["source_fingerprint"])
            self.assertEqual(by_name[row["name"]].params, parse_spec(row["spec"]).overrides)
            self.assertTrue(row["name"].startswith("seed-"))
        self.assertEqual(len(population), 20)
        self.assertTrue(set(CONTROL_NAMES) <= set(by_name))

    def test_breeding_preserves_controls_weak_bots_and_unique_strategies(self):
        population = self.population()
        controls = [member for member in population if member.name in CONTROL_NAMES]
        table = [{"name": member.name} for member in population]
        children = breed(population, table, controls, 2, 17)
        self.assertEqual(children, breed(population, table, controls, 2, 17))
        self.assertEqual(len(children), 20)
        strategic = [member for member in children if member.kind != "weak"]
        self.assertEqual(len({member.fingerprint for member in strategic}), 16)
        for control in controls:
            self.assertIn(control, children)
        self.assertEqual([member for member in children if member.kind == "weak"], population[-4:])
        new = [member for member in children if member.parents]
        self.assertTrue(new)
        self.assertTrue(all(member.changes for member in new))

    def test_selection_uses_net_worth_instead_of_relative_score(self):
        population = [Member("A", "spice", {}), Member("B", "spice", {})]
        results = [{"teams": [
            {"team": "A", "score": 300000, "rank": 1, "dnq": False, "paid_auction": 100},
            {"team": "B", "score": 200000, "rank": 2, "dnq": False, "paid_auction": 200}]}]
        table = summarize(results, population)
        self.assertEqual(table[0]["name"], "A")
        self.assertEqual(table[0]["net_worth"], 300000)
        with self.assertRaises(ValueError):
            summarize([{"error": "failed match"}], population)

    def test_dnq_is_zero_fitness_and_cannot_be_offset_by_other_large_scores(self):
        population = [Member("safe", "spice", {}), Member("risky", "spice", {})]
        results = [{"teams": [
            {"team": "safe", "score": 200000, "rank": 2, "dnq": False, "paid_auction": 1},
            {"team": "risky", "score": score, "rank": 1, "dnq": dnq, "paid_auction": 0}]}
            for score, dnq in ((10000000, False), (100000, True))]
        table = summarize(results, population)
        self.assertEqual(table[0]["name"], "safe")
        self.assertEqual(table[1]["fitness"], 5000000)
        self.assertEqual(table[1]["dnq"], 1)

    def test_default_roster_keeps_fallback_pair_and_colleague_variants(self):
        roster = json.loads((TRAINING / "roster.json").read_text())
        population = initial_population(roster, 4)
        by_name = {member.name: member for member in population}
        for name in ("seed-latest-base-G10-C15-spice", "seed-latest-G10-C15-spice",
                     "seed-tuned500", "seed-tuned500-guard"):
            self.assertIn(name, set(by_name))
        base = by_name["seed-latest-base-G10-C15-spice"]
        guard = by_name["seed-latest-G10-C15-spice"]
        self.assertEqual(guard.params, {**base.params, "first_store_fallback": True})
        fixed_names = {row["name"] for row in roster if row.get("training_control")} | set(CONTROL_NAMES)
        controls = [member for member in population if member.name in fixed_names]
        table = [{"name": member.name} for member in reversed(population)]
        children = breed(population, table, controls, 2, 19)
        self.assertTrue(fixed_names <= {member.name for member in children})

    def test_training_saves_fixed_pair_comparisons_and_dnq_aware_selection(self):
        baseline_name = next(row["name"] for row in json.loads((TRAINING / "roster.json").read_text())
                             if row.get("training_control") and row.get("fallback_variant") == "baseline")
        class Pool:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def imap_unordered(self, function, assignments, **kwargs):
                for roster, scenario in assignments:
                    teams = []
                    for i, row in enumerate(roster):
                        dnq = row["name"] == baseline_name and scenario["index"] == 1
                        teams.append({"team": row["name"], "score": 100000 if dnq else 1000000 - i,
                                      "rank": i + 1, "dnq": dnq, "paid_auction": 1})
                    yield {**scenario, "teams": teams, "wall_s": 1}

        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary) / "run"
            with patch("spicesim.evolve.mp.get_context", return_value=SimpleNamespace(Pool=lambda n: Pool())), \
                    redirect_stdout(StringIO()):
                self.assertEqual(main(["--games", "10", "--iterations", "2", "--starting-cash", "50000,200000",
                                       "--out", str(out)]), 0)
            summary = json.loads((out / "summary.json").read_text())
            self.assertEqual(len(summary["manifest"]["controls"]), 4)
            self.assertEqual(len(summary["manifest"]["fallback_pairs"]), 1)
            self.assertEqual(summary["manifest"]["starting_cash"], [50000, 200000])
            for generation in (1, 2):
                comparisons = json.loads((out / f"iteration-{generation:02d}/fallback-comparison.json").read_text())
                self.assertEqual(comparisons[0]["baseline_dnq"], 1)
                self.assertEqual(comparisons[0]["candidate_dnq"], 0)
                table = summary["rounds"][generation - 1]["table"]
                dnq_counts = [row["dnq"] for row in table]
                self.assertEqual(dnq_counts, sorted(dnq_counts))
                cash_groups = summary["rounds"][generation - 1]["by_starting_cash"]
                self.assertEqual({key: value["games"] for key, value in cash_groups.items()},
                                 {"50000": 5, "200000": 5})

    def test_population_snapshots_preserve_models_and_native_settings(self):
        population = self.population()
        with tempfile.TemporaryDirectory() as directory:
            rows = snapshot_population(population, Path(directory))
            self.assertEqual(len(rows), 20)
            for row, member in zip(rows, population):
                spec = parse_spec(row["spec"])
                self.assertEqual(spec.kind, member.kind)
                if spec.kind == "evo":
                    model = json.loads(Path(spec.genome).read_text())
                    self.assertEqual(model.pop("name"), member.name)
                    self.assertEqual(model, member.params)
                elif spec.kind == "spice":
                    self.assertEqual(spec.overrides, member.params)
                    self.assertEqual(row["spec"], native_spec(member.params))


if __name__ == "__main__":
    unittest.main()

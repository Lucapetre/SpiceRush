"""Frozen validation leagues, held-out maps, paired evidence and result persistence."""
import copy
from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import asdict
from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from spicesim.evolve import Member, make_scenarios, write_json
from spicesim.validate import main, paired_comparison, read_population, validation_population


def populations():
    initial = [Member(name, "spice", {"base_aggression": i / 100}) for i, name in enumerate(
        ["spice-sniper2", "evo-G10-06"] + [f"old-{i}" for i in range(14)])]
    initial[1] = Member("evo-G10-06", "evo", {"bid_fraction": 0.4})
    initial += [Member(f"weak-{i}", "weak", {"mode": mode})
                for i, mode in enumerate(("idle", "allin", "random", "random"))]
    new = [Member(f"new-{i}", "spice", {"base_aggression": 0.5 + i / 100}) for i in range(4)]
    final = copy.deepcopy(initial[:2] + new + initial[2:12] + initial[-4:])
    first_table = [{"name": member.name, "kind": member.kind} for member in initial]
    final_table = [{"name": member.name, "kind": member.kind} for member in new + initial[:2] + initial[2:12] + initial[-4:]]
    return initial, final, first_table, final_table


def saved_session(directory):
    source = directory / "training"
    initial, final, first_table, final_table = populations()
    for generation, members in ((1, initial), (2, final)):
        # Deliberately unusable spec paths prove the frozen values are loaded.
        write_json(source / f"iteration-{generation:02d}" / "roster.json",
                   [{**asdict(member), "spec": "evo:/missing/on/this/pc.json"} for member in members])
        write_json(source / f"iteration-{generation:02d}" / "scenarios.json",
                   make_scenarios(10, 41 + generation, [2], set(), [50000, 200000]))
    write_json(source / "summary.json", {
        "manifest": {"iterations": 2, "controls": ["spice-sniper2", "evo-G10-06"],
                     "seed": 41, "tick_list": [2], "starting_cash": [50000, 200000]},
        "rounds": [{"iteration": 1, "table": first_table}, {"iteration": 2, "table": final_table}]})
    write_json(source / "progress.json", {"status": "complete"})
    return source


class ValidationTests(unittest.TestCase):
    def test_mixed_league_keeps_four_frozen_finalists_twelve_old_and_four_weak(self):
        initial, final, first_table, final_table = populations()
        before = copy.deepcopy((initial, final))
        selected, names = validation_population(initial, final, first_table, final_table,
                                                ["spice-sniper2", "evo-G10-06"], 4, "mixed")
        self.assertEqual(len(selected), 20)
        self.assertEqual(names, [f"new-{i}" for i in range(4)])
        self.assertEqual(sum(member.name.startswith("old-") for member in selected), 10)
        self.assertEqual(selected[-4:], initial[-4:])
        self.assertEqual(len({member.fingerprint for member in selected if member.kind != "weak"}), 16)
        self.assertEqual(selected[:4], final[2:6])
        selected[0].params["base_aggression"] = 999
        self.assertEqual((initial, final), before)

    def test_final_field_reuses_all_final_opponents_unchanged(self):
        initial, final, first_table, final_table = populations()
        selected, _ = validation_population(initial, final, first_table, final_table,
                                            ["spice-sniper2", "evo-G10-06"], 4, "final")
        self.assertEqual(selected, final)
        self.assertIsNot(selected[0].params, final[0].params)

    def test_paired_evidence_uses_same_match_and_can_remain_inconclusive(self):
        rows = [{"index": i, "teams": [{"team": "A", "score": 100 + delta},
                                        {"team": "B", "score": 100}]}
                for i, delta in enumerate((-20, 20, -20, 20))]
        result = paired_comparison(rows, "A", "B")
        self.assertEqual(result["mean_difference"], 0)
        self.assertEqual(result["evidence"], "inconclusive")
        self.assertEqual((result["ahead"], result["behind"]), (2, 2))
        self.assertEqual(result, paired_comparison(list(reversed(rows)), "A", "B"))
        for row in rows:
            row["teams"][0]["score"] = 150
        result = paired_comparison(rows, "A", "B")
        self.assertEqual(result["improvement_pct"], 50)
        self.assertEqual(result["ci95"], [50, 50])
        self.assertEqual(result["evidence"], "positive")

    def test_validation_excludes_training_maps_and_never_mutates_or_overwrites_training(self):
        jobs = []

        class Pool:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def imap_unordered(self, function, assignments, **kwargs):
                jobs.extend(assignments)
                for roster, scenario in reversed(assignments):
                    yield {**scenario, "teams": [
                        {"team": row["name"], "score": 200000 - i * 100,
                         "rank": i + 1, "dnq": False, "paid_auction": 100}
                        for i, row in enumerate(roster)]}

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = saved_session(root)
            original = {path: path.read_bytes() for path in source.rglob("*.json")}
            out = root / "validation"
            with patch("spicesim.validate.mp.get_context", return_value=SimpleNamespace(Pool=lambda count: Pool())), \
                    redirect_stdout(StringIO()):
                self.assertEqual(main(["--session", str(source / "summary.json"), "--games", "10",
                                       "--seed", "43", "--workers", "2", "--out", str(out)]), 0)
            self.assertEqual(original, {path: path.read_bytes() for path in source.rglob("*.json")})
            roster = read_population(out / "roster.json")
            self.assertTrue(all([row["params"] for row in assignment[0]] == [member.params for member in roster]
                                for assignment in jobs))
            excluded = {row["map_spec"] for path in source.glob("iteration-*/scenarios.json")
                        for row in json.loads(path.read_text())}
            maps = {scenario["map_spec"] for _, scenario in jobs}
            self.assertFalse(maps & excluded)
            self.assertEqual(len(maps), 10)
            self.assertEqual(Counter(scenario["config"]["starting_balance"] for _, scenario in jobs),
                             {50000: 5, 200000: 5})
            self.assertEqual({scenario["config"]["auction_strategy"] for _, scenario in jobs}, {"SEQUENTIAL"})
            self.assertEqual(len(list((out / "matches").glob("*.json"))), 10)
            summary = json.loads((out / "summary.json").read_text())
            self.assertEqual(summary["games"], 10)
            self.assertEqual(summary["manifest"]["primary_candidate"], "new-0")
            self.assertEqual(summary["manifest"]["starting_cash"], [50000, 200000])
            self.assertEqual(set(summary["groups"]["starting_balance"]), {"50000", "200000"})
            self.assertTrue(summary["comparisons"])
            self.assertEqual(sum(group["games"] for group in summary["groups"]["auction_strategy"].values()), 10)
            self.assertEqual(json.loads((out / "progress.json").read_text())["status"], "complete")

    def test_incomplete_training_is_rejected_before_creating_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = saved_session(root)
            write_json(source / "progress.json", {"status": "running"})
            with self.assertRaisesRegex(ValueError, "completed training"):
                main(["--session", str(source), "--out", str(root / "validation")])
            self.assertFalse((root / "validation").exists())

    def test_cli_accepts_two_hundred_games_and_remote_only_workers(self):
        with patch("spicesim.validate.run_validation") as validation:
            self.assertEqual(main(["--session", "unused", "--games", "200", "--listen", "0.0.0.0:8765",
                                   "--token", "test-token", "--workers", "0"]), 0)
            self.assertEqual(validation.call_args.args[0].games, 200)
            self.assertEqual(validation.call_args.args[0].workers, 0)
            for arguments in (["--games", "9"], ["--workers", "0"], ["--tick-list", ""],
                              ["--tick-list", "0"], ["--listen", "bad"], ["--assist-after", "-2"]):
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                    main(["--session", "unused", *arguments])
                self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()

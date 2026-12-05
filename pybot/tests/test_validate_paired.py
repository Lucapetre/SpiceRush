"""A validation changes only the target's strategy, preserving paired seats."""
import copy
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spicesim.evolve import Member, make_scenarios, write_json
from validate_paired import main, make_jobs, prepare, report
from spicesim import validate


def population():
    return [Member(f'old-{i}', 'spice', {'base_aggression': i / 100}) for i in range(16)] + [
        Member(f'weak-{i}', 'weak', {'mode': mode})
        for i, mode in enumerate(('idle', 'allin', 'random', 'random'))]


class PairedValidationTests(unittest.TestCase):
    def test_canonical_command_dispatches_both_modes_and_preserves_their_defaults(self):
        with patch('spicesim.validate.run_paired_validation') as paired, \
                patch('spicesim.validate.run_validation') as league:
            self.assertEqual(validate.main(['--session', 'unused', '--paired', '--baseline', 'old']), 0)
            self.assertEqual(paired.call_args.args[0].games, 300)
            self.assertEqual(paired.call_args.args[0].baseline, 'old')
            league.assert_not_called()
            self.assertEqual(validate.main(['--session', 'unused']), 0)
            self.assertEqual(league.call_args.args[0].games, 200)
            for args in (['--baseline', 'old'], ['--paired', '--field', 'final'],
                         ['--paired', '--tick-list', '50']):
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    validate.main(['--session', 'unused', *args])

    def test_only_one_slot_changes_and_every_pair_keeps_seed_names_order_cash_and_map(self):
        original = population()
        before = copy.deepcopy(original)
        candidates = [Member('new-a', 'spice', {'base_aggression': .8}),
                      Member('new-b', 'spice', {'base_aggression': .9, 'first_store_fallback': True})]
        scenarios = make_scenarios(3, 812, [500], set(), [50000, 100000, 200000])
        jobs = make_jobs(original, original[3], candidates, scenarios)
        self.assertEqual(len(jobs), 9)
        for offset in range(0, 9, 3):
            reference = jobs[offset]
            for job, candidate in zip(jobs[offset + 1:offset + 3], candidates):
                self.assertEqual(job['map'], reference['map'])
                self.assertEqual(job['scenario']['seed'], reference['scenario']['seed'])
                self.assertEqual(job['scenario']['config'], reference['scenario']['config'])
                self.assertEqual([r['name'] for r in job['roster']], [m.name for m in original])
                changed = [i for i, (a, b) in enumerate(zip(job['roster'], reference['roster'])) if a != b]
                self.assertEqual(changed, [3])
                self.assertEqual(job['roster'][3]['params'], candidate.params)
                self.assertEqual(job['scenario']['variant'], candidate.name)
        self.assertEqual(original, before)
        self.assertEqual(len({j['scenario']['index'] for j in jobs}), 9)

    def test_report_uses_same_target_and_map_even_when_results_arrive_out_of_order(self):
        baseline = Member('old', 'spice', {})
        candidate = Member('new', 'spice', {'base_aggression': .9})
        results = []
        for index in range(4):
            for variant, score in (('old', 100), ('new', 150)):
                results.append({'variant': variant, 'map_index': index,
                                'teams': [{'team': 'old', 'score': score, 'rank': 2,
                                           'dnq': False, 'paid_auction': 5},
                                          {'team': 'other', 'score': 999999, 'rank': 1,
                                           'dnq': False, 'paid_auction': 10}]})
        result = report(list(reversed(results)), baseline, [candidate])
        self.assertEqual(result['maps'], 4)
        self.assertEqual(result['matches'], 8)
        self.assertEqual(result['comparisons'][0]['ci95'], [50, 50])
        self.assertEqual(result['comparisons'][0]['improvement_pct'], 50)
        self.assertEqual(result['table'][0]['name'], 'new')
        self.assertEqual(result['table'][0]['net_worth'], 150)
        self.assertEqual(result['table'][0]['avg_rank'], 2)
        results[-1]['teams'][0]['dnq'] = True
        result = report(results, baseline, [candidate])
        self.assertEqual(result['table'][0]['name'], 'old')
        self.assertEqual(result['comparisons'][0]['candidate_dnq'], 1)
        self.assertEqual(result['comparisons'][0]['baseline_dnq'], 0)
        with self.assertRaisesRegex(ValueError, 'Incomplete paired'):
            report(results[:-1], baseline, [candidate])

    def test_source_rosters_are_frozen_and_incomplete_training_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            initial = population()
            final = copy.deepcopy(initial)
            final[5] = Member('winner', 'spice', {'base_aggression': .95})
            for iteration, members in ((1, initial), (2, final)):
                write_json(root / f'iteration-{iteration:02d}/roster.json', [vars(m) for m in members])
            write_json(root / 'summary.json', {
                'manifest': {'iterations': 2},
                'rounds': [{'iteration': 1, 'table': [{'name': m.name, 'kind': m.kind} for m in initial]},
                           {'iteration': 2, 'table': [{'name': 'winner', 'kind': 'spice'}]}]})
            write_json(root / 'progress.json', {'status': 'complete'})
            _, old, baseline, candidates = prepare(root, 1, 'old-3')
            self.assertEqual(baseline, initial[3])
            self.assertEqual(candidates, [final[5]])
            self.assertEqual(old, initial)
            with self.assertRaisesRegex(ValueError, 'Baseline must name'):
                prepare(root, 1, 'weak-0')
            write_json(root / 'progress.json', {'status': 'running'})
            with self.assertRaisesRegex(ValueError, 'completed training'):
                prepare(root, 1, 'old-3')

    def test_cli_accepts_distributed_validation_and_rejects_invalid_compute_settings(self):
        with patch('validate_paired.run_validation') as run:
            self.assertEqual(main(['--session', 'unused', '--games', '300', '--workers', '0',
                                   '--listen', '0.0.0.0:8765', '--token', 'test-token',
                                   '--starting-cash', '50000,100000,200000']), 0)
            self.assertEqual(run.call_args.args[0].starting_cash, [50000, 100000, 200000])
            for args in (['--workers', '0'], ['--games', '9'], ['--assist-after', 'nan'],
                         ['--listen', 'bad'], ['--finalists', '0']):
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    main(['--session', 'unused', *args])


if __name__ == '__main__':
    unittest.main()

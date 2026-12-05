"""Validate frozen finalists by replacing one old bot at an identical seat.

Run from pybot: python -m validate_paired --session spicesim/training/sessions/SESSION
Remote PCs use the unchanged spicesim.worker command and runtime code.
"""
from __future__ import annotations

import argparse
import copy
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import time

from spicesim.distributed import Coordinator, TOKEN_ENV, make_payload, source_manifest
from spicesim.evolve import make_scenarios, parse_starting_cash, snapshot_population, summarize, write_json
from spicesim.fitness import paired_samples, selection_key
from spicesim.compare_fallback import play
from spicesim.tournament import TRAINING
from spicesim.validate import read_population


def prepare(session, finalists, baseline_name):
    training = json.loads((session / 'summary.json').read_text())
    rounds = training['rounds']
    if (json.loads((session / 'progress.json').read_text())['status'] != 'complete'
            or len(rounds) != training['manifest']['iterations']):
        raise ValueError('Validation requires a completed training session')
    initial = read_population(session / f"iteration-{rounds[0]['iteration']:02d}/roster.json")
    final = {m.name: m for m in read_population(session / f"iteration-{rounds[-1]['iteration']:02d}/roster.json")}
    if sum(m.kind == 'weak' for m in initial) != 4:
        raise ValueError('This validation requires four weak opponents')
    ranked = [r for r in rounds[-1]['table'] if r['kind'] != 'weak']
    if not 1 <= finalists <= len(ranked):
        raise ValueError('Not enough strategic finalists')
    candidates = [final[r['name']] for r in ranked[:finalists]]
    if baseline_name is None:
        baseline_name = next(r['name'] for r in rounds[0]['table'] if r['kind'] != 'weak')
    baseline = next((m for m in initial if m.name == baseline_name and m.kind != 'weak'), None)
    if baseline is None:
        raise ValueError('Baseline must name a strategic bot in the first training iteration')
    if any(c.fingerprint == baseline.fingerprint for c in candidates):
        raise ValueError('A finalist is identical to the baseline; choose another baseline')
    return training, initial, baseline, candidates


def make_jobs(population, baseline, candidates, scenarios):
    rows = [{'name': m.name, 'kind': m.kind, 'params': m.params} for m in population]
    jobs = []
    for map_index, original in enumerate(scenarios, 1):
        # Preserve roster order AND team names: execute_payload shuffles by seed.
        for member in [baseline] + candidates:
            field = copy.deepcopy(rows)
            slot = next(row for row in field if row['name'] == baseline.name)
            slot.update(kind=member.kind, params=copy.deepcopy(member.params))
            scenario = {**original, 'index': len(jobs) + 1, 'map_index': map_index,
                        'variant': member.name, 'target': baseline.name}
            jobs.append(make_payload(field, scenario))
    return jobs


def report(results, baseline, candidates):
    grouped = {}
    for result in results:
        grouped.setdefault(result['variant'], {})[result['map_index']] = result
    reference = grouped[baseline.name]
    indices = sorted(reference)
    table, comparisons = [], []
    for member in [baseline] + candidates:
        games = grouped[member.name]
        if sorted(games) != indices:
            raise ValueError('Incomplete paired validation results')
        samples, renamed = [], []
        for index in indices:
            result = games[index]
            team = next(t for t in result['teams'] if t['team'] == baseline.name)
            samples.append(team)
            renamed.append({**result, 'teams': [{**team, 'team': member.name}]})
        table.extend(summarize(renamed, [member]))
        if member.name != baseline.name:
            original = [next(t for t in reference[i]['teams'] if t['team'] == baseline.name) for i in indices]
            comparisons.append(paired_samples(samples, original, member.name, baseline.name))
    return {'maps': len(indices), 'matches': len(results), 'table': sorted(table, key=selection_key),
            'comparisons': comparisons}


def run_validation(args):
    session = args.session.resolve()
    if session.is_file():
        session = session.parent
    training, population, baseline, candidates = prepare(session, args.finalists, args.baseline)
    cash = args.starting_cash if args.starting_cash is not None else training['manifest'].get('starting_cash', [100000])
    if args.games < len(cash):
        raise ValueError('Need at least one map per starting cash amount')
    # Avoid every saved training map, including the ancestors of these finalists.
    seen = set()
    scenario_files = set((TRAINING / 'sessions').glob('*/iteration-*/scenarios.json'))
    scenario_files.update(session.glob('iteration-*/scenarios.json'))
    for path in scenario_files:
        seen.update(int(r['map_spec'].split(':')[1]) for r in json.loads(path.read_text())
                    if r['map_spec'].startswith('tribal:'))
    excluded_maps = len(seen)
    seed = args.seed if args.seed is not None else training['manifest']['seed'] + 2000000
    scenarios = make_scenarios(args.games, seed, [500], seen, cash)
    jobs = make_jobs(population, baseline, candidates, scenarios)
    started = datetime.now(timezone.utc)
    out = (args.out or TRAINING / 'validations' / started.strftime('%Y%m%dT%H%M%SZ-paired')).resolve()
    out.mkdir(parents=True, exist_ok=False)
    snapshot_population(population, out)
    write_json(out / 'candidates.json', [vars(m) | {'fingerprint': m.fingerprint} for m in candidates])
    manifest = {'mode': 'isolated_paired_validation', 'started_at': started.isoformat(),
                'source_session': str(session), 'source_sha256': source_manifest(),
                'validation_runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                'training_summary_sha256': hashlib.sha256((session / 'summary.json').read_bytes()).hexdigest(),
                'baseline': baseline.name, 'candidates': [m.name for m in candidates],
                'primary_candidate': candidates[0].name, 'teams': 20, 'outposts': 40, 'weak_bots': 4,
                'playing_ticks': 500, 'auction_strategy': 'SEQUENTIAL', 'starting_cash': cash,
                'maps': args.games, 'total_matches': len(jobs), 'seed': seed,
                'excluded_training_maps': excluded_maps, 'workers': args.workers, 'listen': args.listen,
                'metric': 'DNQ first, then qualified net worth',
                'method': 'one fixed slot; same names, roster order, map, seed, cash and opponents; only target strategy changes',
                'ci95_method': 'paired percentile bootstrap, 4000 samples; no multiple-comparison adjustment'}
    write_json(out / 'manifest.json', manifest)
    write_json(out / 'scenarios.json', [job['scenario'] for job in jobs])
    for job in jobs[::len(candidates) + 1]:
        write_json(out / 'maps' / f"{job['scenario']['map_index']:03d}.json", job['map'])
    progress = {'status': 'running', 'completed_matches': 0, 'total_matches': len(jobs), 'pid': os.getpid()}
    write_json(out / 'progress.json', progress)
    print(f'Validation directory: {out}', flush=True)
    print(f'Baseline: {baseline.name}; finalists: {", ".join(m.name for m in candidates)}', flush=True)
    print(f'{args.games} fresh maps x {len(candidates) + 1} matches; cash {cash}; 20 players/40 outposts/4 weak/500 ticks/SEQUENTIAL', flush=True)
    results = []
    t0 = time.perf_counter()
    try:
        with ExitStack() as stack:
            coordinator = None
            if args.listen:
                host, port = args.listen.rsplit(':', 1)
                coordinator = stack.enter_context(Coordinator(host, int(port), args.token, args.lease_seconds,
                                                              args.max_attempts, args.worker_timeout,
                                                              assist_after=args.assist_after))
                print(f'Coordinator listening on {host}:{coordinator.server.server_port}', flush=True)
                if args.workers:
                    coordinator.start_local_workers(args.workers)
                outputs = coordinator.results(jobs)
            else:
                pool = stack.enter_context(mp.get_context('spawn').Pool(min(args.workers, len(jobs))))
                outputs = pool.imap_unordered(play, jobs, chunksize=1)
            for result in outputs:
                if coordinator:
                    progress['remote'] = coordinator.queue.stats()
                if result is not None:
                    write_json(out / 'matches' / f"{result['index']:04d}.json", result)
                    if 'error' in result:
                        raise ValueError(result['error'])
                    results.append(result)
                    progress['completed_matches'] = len(results)
                    print(f"Validation {len(results)}/{len(jobs)}: map {result['map_index']} {result['variant']}", flush=True)
                write_json(out / 'progress.json', progress)
            overall = report(results, baseline, candidates)
            by_cash = {str(amount): report([r for r in results if r['config']['starting_balance'] == amount], baseline, candidates)
                       for amount in sorted(set(cash))}
            write_json(out / 'summary.json', {'manifest': manifest, **overall, 'by_starting_cash': by_cash,
                                             'elapsed_s': time.perf_counter() - t0})
        progress.update(status='complete', elapsed_s=time.perf_counter() - t0)
    except BaseException as error:
        progress.update(status='interrupted' if isinstance(error, KeyboardInterrupt) else 'failed',
                        error=f'{type(error).__name__}: {error}', elapsed_s=time.perf_counter() - t0)
        raise
    finally:
        write_json(out / 'progress.json', progress)
    for comparison in overall['comparisons']:
        print(json.dumps(comparison), flush=True)
    print(f"Complete: {out / 'summary.json'}", flush=True)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session', type=Path, required=True)
    parser.add_argument('--baseline', help='old bot to replace; defaults to the first-iteration winner')
    parser.add_argument('--finalists', type=int, default=4)
    parser.add_argument('--games', type=int, default=300, help='fresh maps; each runs baseline plus every finalist')
    parser.add_argument('--starting-cash', type=parse_starting_cash, help='defaults to the training cash sweep')
    parser.add_argument('--seed', type=int)
    parser.add_argument('--workers', type=int, default=min(8, mp.cpu_count()))
    parser.add_argument('--out', type=Path)
    parser.add_argument('--listen')
    parser.add_argument('--token', default=os.environ.get(TOKEN_ENV))
    parser.add_argument('--lease-seconds', type=float, default=90)
    parser.add_argument('--max-attempts', type=int, default=3)
    parser.add_argument('--worker-timeout', type=float, default=0)
    parser.add_argument('--assist-after', type=float, default=30)
    args = parser.parse_args(argv)
    if not 10 <= args.games <= 1000 or not 1 <= args.finalists <= 14 or args.workers < 0:
        parser.error('require 10-1000 maps, 1-14 finalists and workers >= 0')
    if not args.listen and args.workers == 0:
        parser.error('--workers 0 requires --listen')
    if (not math.isfinite(args.lease_seconds) or args.lease_seconds <= 0 or args.max_attempts < 1
            or not math.isfinite(args.worker_timeout) or args.worker_timeout < 0
            or not math.isfinite(args.assist_after) or (args.assist_after < 0 and args.assist_after != -1)):
        parser.error('invalid lease, attempt, timeout or assistance settings')
    if args.listen:
        try:
            host, port = args.listen.rsplit(':', 1)
            if not host or not 0 <= int(port) <= 65535:
                raise ValueError
        except ValueError:
            parser.error('--listen must be HOST:PORT')
        if not args.token:
            parser.error('--listen requires --token or SPICERUSH_TRAINING_TOKEN')
    run_validation(args)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

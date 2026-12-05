"""Paired fallback evaluation: 20 players, 40 outposts, 4 weak bots, 500 ticks.

Each map runs once as a shared baseline and once per tested finalist with
only that bot's fallback flag enabled. Maps, opponents, names and seats match.
"""
from __future__ import annotations

import argparse
import copy
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import time

from .distributed import Coordinator, TOKEN_ENV, execute_payload, make_payload, source_manifest, validate_result
from .evolve import (CONTROL_NAMES, Member, initial_population, make_scenarios, parse_starting_cash, snapshot_population,
                     summarize, write_json)
from .fitness import paired_samples
from .tournament import TRAINING
from .validate import read_population


def build_population(session: Path) -> tuple[list[Member], list[tuple[str, str]]]:
    summary = json.loads((session / 'summary.json').read_text())
    if json.loads((session / 'progress.json').read_text())['status'] != 'complete':
        raise ValueError('Compare a completed training session')
    last = summary['rounds'][-1]
    initial = {member.name: member for member in read_population(session / 'iteration-01/roster.json')}
    final = {member.name: member for member in read_population(session / f"iteration-{last['iteration']:02d}/roster.json")}
    paired, pairs, used = [], [], set()
    for row in last['table']:
        if row['kind'] != 'spice' or row['name'] in CONTROL_NAMES:
            continue
        params = dict(final[row['name']].params)
        params.pop('first_store_fallback', None)
        base = Member('base-' + row['name'], 'spice', params, [row['name']])
        if base.fingerprint in used:
            continue
        guard = Member('guard-' + row['name'], 'spice', {**params, 'first_store_fallback': True}, [row['name']])
        paired.extend((base, guard))
        pairs.append((guard.name, base.name))
        used.update((base.fingerprint, guard.fingerprint))
        if len(pairs) == 4:
            break
    if len(pairs) != 4:
        raise ValueError('Need four distinct native finalists')
    selected = [copy.deepcopy(initial[name]) for name in CONTROL_NAMES] + paired
    used.update(member.fingerprint for member in selected)
    registry = json.loads((TRAINING / 'roster.json').read_text())
    latest = initial_population(registry, 4)
    tuned = [member for member in latest if member.name in ('seed-tuned500', 'seed-tuned500-guard')]
    extras = tuned + [initial[row['name']] for row in summary['rounds'][0]['table'] if row['kind'] != 'weak']
    for member in extras:
        if len(selected) == 16:
            break
        if member.fingerprint not in used:
            selected.append(copy.deepcopy(member))
            used.add(member.fingerprint)
    weak = [copy.deepcopy(member) for member in initial.values() if member.kind == 'weak']
    if len(selected) != 16 or len(weak) != 4:
        raise ValueError('Need 16 distinct strategic bots and four weak opponents')
    return selected + weak, pairs


def play(payload):
    result = execute_payload(payload)
    validate_result(payload, result)
    return result


def run_comparison(args) -> Path:
    session = args.session.resolve()
    population, pairs = build_population(session)
    source_manifest_data = json.loads((session / 'manifest.json').read_text())
    starting_cash = (args.starting_cash if args.starting_cash is not None
                     else source_manifest_data.get('starting_cash', [100_000]))
    if args.games < len(starting_cash):
        raise ValueError('Need at least one map per starting cash amount')
    out = (args.out or TRAINING / 'comparisons' / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-paired-fallback')).resolve()
    out.mkdir(parents=True, exist_ok=False)
    rows = snapshot_population(population, out)
    seen = set()
    for path in session.glob('iteration-*/scenarios.json'):
        seen.update(int(row['map_spec'].split(':')[1]) for row in json.loads(path.read_text()))
    maps = make_scenarios(args.games, args.seed, [500], seen, starting_cash)
    jobs = []
    for map_index, original in enumerate(maps, 1):
        original['config']['public_prices'] = False
        for target in [None] + [base for _, base in pairs]:
            scenario = {**original, 'index': len(jobs) + 1, 'map_index': map_index,
                        'variant': 'fallback' if target else 'baseline', 'target': target}
            field = copy.deepcopy(rows)
            if target:
                next(row for row in field if row['name'] == target)['params']['first_store_fallback'] = True
            jobs.append(make_payload(field, scenario))
    manifest = {'mode': 'isolated_paired_fallback', 'source_session': str(session), 'pairs': pairs,
                'source_sha256': source_manifest(), 'players': 20, 'outposts': 40, 'weak_bots': 4,
                'playing_ticks': 500, 'auction_strategy': 'SEQUENTIAL', 'seed': args.seed,
                'maps': args.games, 'total_matches': len(jobs), 'workers': args.workers,
                'starting_cash': starting_cash,
                'selection': 'DNQ first, then qualified net worth', 'remote': bool(args.listen)}
    write_json(out / 'manifest.json', manifest)
    write_json(out / 'scenarios.json', [job['scenario'] for job in jobs])
    for job in jobs:
        write_json(out / 'maps' / f"{job['scenario']['map_index']:03d}.json", job['map'])
    results = []
    start = time.perf_counter()
    print(f'Comparison: {args.games} maps x {len(pairs) + 1} matches, 20 players/40 outposts/4 weak/500 ticks', flush=True)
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
                progress = {'status': 'running', 'completed': len(results), 'total': len(jobs)}
                if coordinator:
                    progress['remote'] = coordinator.queue.stats()
                if result is not None:
                    write_json(out / 'matches' / f"{result['index']:03d}.json", result)
                    if 'error' in result:
                        raise ValueError(result['error'])
                    results.append(result)
                    progress['completed'] = len(results)
                    print(f"Comparison {len(results)}/{len(jobs)}: map {result['map_index']} {result['variant']}", flush=True)
                write_json(out / 'progress.json', progress)
            baseline = {row['map_index']: row for row in results if row['variant'] == 'baseline'}
            treatments = {(row['map_index'], row['target']): row for row in results if row['variant'] == 'fallback'}
            comparisons = []
            by_cash = {}
            for guard, base in pairs:
                a, b = [], []
                for map_index in sorted(baseline):
                    b.append(next(team for team in baseline[map_index]['teams'] if team['team'] == base))
                    a.append(next(team for team in treatments[map_index, base]['teams'] if team['team'] == base))
                comparisons.append(paired_samples(a, b, guard, base))
                for amount in sorted({row['config']['starting_balance'] for row in baseline.values()}):
                    indices = [i for i in sorted(baseline) if baseline[i]['config']['starting_balance'] == amount]
                    original = [next(t for t in baseline[i]['teams'] if t['team'] == base) for i in indices]
                    treatment = [next(t for t in treatments[i, base]['teams'] if t['team'] == base) for i in indices]
                    group = by_cash.setdefault(str(amount), {'maps': len(indices), 'comparisons': []})
                    group['comparisons'].append(paired_samples(treatment, original, guard, base))
            table = summarize(list(baseline.values()), population)
            selected = [row['name'] for row in table if row['kind'] != 'weak' and row['name'] not in CONTROL_NAMES][:4]
            write_json(out / 'summary.json', {'manifest': manifest, 'table': table, 'comparisons': comparisons,
                                              'by_starting_cash': by_cash,
                                              'selected': selected, 'elapsed_s': time.perf_counter() - start})
        write_json(out / 'progress.json', {'status': 'complete', 'completed': len(results), 'total': len(jobs)})
    except BaseException as error:
        write_json(out / 'progress.json', {'status': 'interrupted' if isinstance(error, KeyboardInterrupt) else 'failed',
                                           'completed': len(results), 'total': len(jobs),
                                           'error': f'{type(error).__name__}: {error}'})
        raise
    for comparison in comparisons:
        print(json.dumps(comparison), flush=True)
    print(f"Complete: {out / 'summary.json'}", flush=True)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session', type=Path, default=TRAINING / 'sessions/20261205T105651Z')
    parser.add_argument('--games', type=int, default=20, help='1-400 fresh maps; five full matches per map')
    parser.add_argument('--starting-cash', type=parse_starting_cash,
                        help='one amount or a comma-separated list; defaults to the training session')
    parser.add_argument('--workers', type=int, default=min(8, mp.cpu_count()))
    parser.add_argument('--seed', type=int, default=20261212)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--listen')
    parser.add_argument('--token', default=os.environ.get(TOKEN_ENV))
    parser.add_argument('--lease-seconds', type=float, default=90)
    parser.add_argument('--max-attempts', type=int, default=3)
    parser.add_argument('--worker-timeout', type=float, default=0)
    parser.add_argument('--assist-after', type=float, default=30)
    args = parser.parse_args(argv)
    if not 1 <= args.games <= 400 or args.workers < 0 or (not args.listen and args.workers == 0):
        parser.error('require 1-400 maps and positive workers, or --listen for remote-only execution')
    if args.starting_cash is not None and args.games < len(args.starting_cash):
        parser.error('--games must be at least the number of starting cash amounts')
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
    run_comparison(args)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

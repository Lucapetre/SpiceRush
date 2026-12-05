"""Evaluate frozen training finalists on fresh maps, locally or with remote workers.

    python -m spicesim.validate --session spicesim/training/sessions/SESSION --games 200
"""
from __future__ import annotations

import argparse
import copy
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import random
import statistics
import sys
import time

from .distributed import Coordinator, TOKEN_ENV, make_payload, source_manifest
from .evolve import Member, make_scenarios, parse_starting_cash, play_scenario, snapshot_population, summarize, write_json
from .maps import coverage, load_map
from .tournament import TRAINING


def read_population(path: Path) -> list[Member]:
    # Saved params are authoritative; spec paths can belong to another PC.
    rows = json.loads(path.read_text(encoding="utf-8"))
    members = [Member(row["name"], row["kind"], row["params"],
                      row.get("parents", []), row.get("changes", {})) for row in rows]
    if (len(members) != 20 or len({member.name for member in members}) != 20
            or any(member.kind not in ("spice", "evo", "weak") for member in members)
            or sum(member.kind == "weak" for member in members) > 5):
        raise ValueError(f"Invalid 20-bot population: {path}")
    return members


def validation_population(initial: list[Member], final: list[Member], first_table: list[dict],
                          final_table: list[dict], controls: list[str], finalists: int,
                          field: str) -> tuple[list[Member], list[str]]:
    ranked = [row["name"] for row in final_table if row["kind"] != "weak"]
    if not 1 <= finalists <= len(ranked) - len(controls):
        raise ValueError("finalists must leave room for the old controls")
    candidates = ranked[:finalists]
    if field == "final":
        return copy.deepcopy(final), candidates
    by_final = {member.name: member for member in final}
    by_initial = {member.name: member for member in initial}
    selected: list[Member] = []
    fingerprints, names = set(), set()

    def add(member):
        if member.name not in names and member.fingerprint not in fingerprints:
            selected.append(copy.deepcopy(member))
            fingerprints.add(member.fingerprint)
            names.add(member.name)

    for name in candidates:
        add(by_final[name])
    for name in controls:
        add(by_initial[name])
    weak = [member for member in initial if member.kind == "weak"]
    for row in first_table:
        if len(selected) >= 20 - len(weak):
            break
        if row["kind"] != "weak":
            add(by_initial[row["name"]])
    if len(selected) != 20 - len(weak):
        raise ValueError("Not enough distinct old opponents to fill the validation league")
    return selected + copy.deepcopy(weak), candidates


def paired_comparison(results: list[dict], candidate: str, baseline: str,
                      samples: int = 4000) -> dict:
    scores = [{team["team"]: team["score"] for team in result["teams"]}
              for result in sorted(results, key=lambda row: row["index"])]
    differences = [row[candidate] - row[baseline] for row in scores]
    delta = statistics.mean(differences)
    baseline_mean = statistics.mean(row[baseline] for row in scores)
    rng = random.Random(0)
    boot = sorted(statistics.mean(rng.choices(differences, k=len(differences))) for _ in range(samples))
    low, high = boot[int((samples - 1) * 0.025)], boot[int((samples - 1) * 0.975)]
    return {"candidate": candidate, "baseline": baseline, "games": len(scores),
            "mean_difference": delta,
            "improvement_pct": 100 * delta / baseline_mean if baseline_mean else None,
            "ci95": [low, high], "ahead": sum(value > 0 for value in differences),
            "behind": sum(value < 0 for value in differences),
            "ties": differences.count(0),
            "evidence": "positive" if low > 0 else "negative" if high < 0 else "inconclusive"}


def report(results: list[dict], population: list[Member], candidates: list[str], controls: list[str]) -> dict:
    pairs = list(dict.fromkeys([(candidate, control) for candidate in candidates for control in controls
                               if candidate != control]
                              + [(candidates[0], candidate) for candidate in candidates[1:]]))
    return {"games": len(results), "table": summarize(results, population),
            "comparisons": [paired_comparison(results, candidate, baseline) for candidate, baseline in pairs]}


def run_validation(args) -> Path:
    source = args.session.resolve()
    if source.is_file():
        source = source.parent
    summary_path = source / "summary.json"
    training = json.loads(summary_path.read_text(encoding="utf-8"))
    progress = json.loads((source / "progress.json").read_text(encoding="utf-8"))
    rounds = training["rounds"]
    if progress["status"] != "complete" or len(rounds) != training["manifest"]["iterations"]:
        raise ValueError("Validation requires a completed training session")
    first, last = rounds[0], rounds[-1]
    initial = read_population(source / f"iteration-{first['iteration']:02d}" / "roster.json")
    final = read_population(source / f"iteration-{last['iteration']:02d}" / "roster.json")
    controls = training["manifest"]["controls"]
    population, candidates = validation_population(initial, final, first["table"], last["table"],
                                                    controls, args.finalists, args.field)
    excluded = set()
    for round_ in rounds:
        path = source / f"iteration-{round_['iteration']:02d}" / "scenarios.json"
        excluded.update(row["map_spec"] for row in json.loads(path.read_text(encoding="utf-8")))
    seen = {int(spec.split(":")[1]) for spec in excluded if spec.startswith("tribal:")}
    ticks = ([int(value) for value in args.tick_list.split(",")] if args.tick_list
             else training["manifest"]["tick_list"])
    seed = args.seed if args.seed is not None else training["manifest"]["seed"] + 1_000_000
    starting_cash = (args.starting_cash if args.starting_cash is not None
                     else training['manifest'].get('starting_cash', [100_000]))
    scenarios = make_scenarios(args.games, seed, ticks, seen, starting_cash)
    started = datetime.now(timezone.utc)
    directory = (args.out or TRAINING / "validations" / started.strftime("%Y%m%dT%H%M%SZ")).resolve()
    directory.mkdir(parents=True, exist_ok=False)
    rows = snapshot_population(population, directory)
    manifest = {"mode": "validation", "started_at": started.isoformat(), "pid": os.getpid(),
                "python": sys.version, "source_session": str(source),
                "training_summary_sha256": hashlib.sha256(summary_path.read_bytes()).hexdigest(),
                "source_sha256": source_manifest(), "source_line_endings": "LF",
                "field": args.field, "candidates": candidates, "primary_candidate": candidates[0],
                "controls": controls, "games": args.games, "teams": 20, "outposts": 40,
                "auction_strategy": "SEQUENTIAL",
                "weak_bots": sum(member.kind == "weak" for member in population),
                "seed": seed, "tick_list": ticks, "excluded_training_maps": sorted(excluded),
                "starting_cash": starting_cash,
                "metric": "DNQ count ascending, then qualified net worth descending; raw net worth also reported",
                "ci95_method": "paired percentile bootstrap, 4000 samples; no multiple-comparison adjustment",
                "workers": args.workers,
                "remote": {"listen": args.listen, "lease_seconds": args.lease_seconds,
                           "max_attempts": args.max_attempts, "worker_timeout": args.worker_timeout,
                           "assist_after": args.assist_after}}
    write_json(directory / "manifest.json", manifest)
    write_json(directory / "scenarios.json", scenarios)
    for scenario in scenarios:
        game_map = load_map(scenario["map_spec"])
        write_json(directory / "maps" / f"{scenario['index']:03d}.json",
                   {**scenario, "map": asdict(game_map), "coverage": coverage(game_map)})
    progress = {"status": "running", "completed_matches": 0, "total_matches": args.games, "pid": os.getpid()}
    write_json(directory / "progress.json", progress)
    print(f"Validation directory: {directory}", flush=True)
    print(f"Frozen {args.field} field: {', '.join(member.name for member in population)}", flush=True)
    print(f"Primary candidate: {candidates[0]}; {args.games} new maps; ticks {ticks}", flush=True)
    results = []
    t0 = time.perf_counter()
    try:
        with ExitStack() as stack:
            coordinator = None
            if args.listen:
                host, port = args.listen.rsplit(":", 1)
                coordinator = stack.enter_context(Coordinator(host, int(port), args.token, args.lease_seconds,
                                                              args.max_attempts, args.worker_timeout,
                                                              assist_after=args.assist_after))
                print(f"Coordinator listening on {host}:{coordinator.server.server_port}", flush=True)
                if args.workers:
                    coordinator.start_local_workers(args.workers)
                outputs = coordinator.results([make_payload(rows, scenario) for scenario in scenarios])
            else:
                pool = stack.enter_context(mp.get_context("spawn").Pool(min(args.workers, args.games)))
                outputs = pool.imap_unordered(play_scenario, [(rows, scenario) for scenario in scenarios], chunksize=1)
            for result in outputs:
                if coordinator:
                    progress["remote"] = coordinator.queue.stats()
                if result is None:
                    write_json(directory / "progress.json", progress)
                    continue
                results.append(result)
                write_json(directory / "matches" / f"{result['index']:03d}.json", result)
                progress["completed_matches"] = len(results)
                write_json(directory / "progress.json", progress)
                if "error" in result:
                    raise ValueError(f"Match {result['index']} failed: {result['error']}")
                winner = result["teams"][0]
                print(f"Validation {len(results)}/{args.games} (match #{result['index']}): "
                      f"winner {winner['team']} {winner['score']:,}", flush=True)
            results.sort(key=lambda result: result["index"])
            overall = report(results, population, candidates, controls)
            groups = {}
            for key in ("auction_strategy", "public_prices", "starting_balance"):
                groups[key] = {}
                for value in sorted({result["config"][key] for result in results}):
                    subset = [result for result in results if result["config"][key] == value]
                    groups[key][str(value)] = report(subset, population, candidates, controls)
            write_json(directory / "summary.json", {"manifest": manifest, **overall,
                                                      "groups": groups, "elapsed_s": time.perf_counter() - t0})
        progress.update(status="complete", elapsed_s=time.perf_counter() - t0)
    except BaseException as error:
        progress.update(status="interrupted" if isinstance(error, KeyboardInterrupt) else "failed",
                        error=f"{type(error).__name__}: {error}", elapsed_s=time.perf_counter() - t0)
        raise
    finally:
        write_json(directory / "progress.json", progress)
    for row in overall["table"]:
        print(f"  {row['name']:24s} net worth {row['net_worth']:11,.0f} "
              f"rank {row['avg_rank']:5.2f} wins {row['wins']} DNQ {row['dnq']}/{row['games']}")
    print("Primary candidate paired comparisons (95% intervals):")
    for comparison in overall["comparisons"]:
        if comparison["candidate"] == candidates[0]:
            low, high = comparison["ci95"]
            print(f"  vs {comparison['baseline']:24s} {comparison['mean_difference']:+,.0f} "
                  f"[{low:+,.0f}, {high:+,.0f}] {comparison['evidence']}")
    print(f"Complete: {directory / 'summary.json'}", flush=True)
    return directory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--session", type=Path, required=True, help="completed training directory or its summary.json")
    parser.add_argument("--field", choices=("mixed", "final"), default="mixed",
                        help="mixed: finalists plus old opponents; final: unchanged final training population")
    parser.add_argument("--finalists", type=int, default=4, help="number of finalists fixed before validation")
    parser.add_argument("--games", type=int, default=200)
    parser.add_argument("--starting-cash", type=parse_starting_cash,
                        help="one amount or comma-separated amounts; defaults to the training session")
    parser.add_argument("--tick-list", help="comma-separated ticks; defaults to the training durations")
    parser.add_argument("--seed", type=int, help="defaults to training seed + 1000000")
    parser.add_argument("--workers", type=int, default=min(8, mp.cpu_count()))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--listen", help="serve the existing remote workers on HOST:PORT")
    parser.add_argument("--token", default=os.environ.get(TOKEN_ENV))
    parser.add_argument("--lease-seconds", type=float, default=90)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--worker-timeout", type=float, default=0)
    parser.add_argument("--assist-after", type=float, default=30)
    args = parser.parse_args(argv)
    if not 10 <= args.games <= 1000 or not 1 <= args.finalists <= 14 or args.workers < 0:
        parser.error("require 10-1000 games, 1-14 finalists and workers >= 0")
    if args.starting_cash is not None and args.games < len(args.starting_cash):
        parser.error("--games must be at least the number of starting cash amounts")
    if args.workers == 0 and not args.listen:
        parser.error("--workers 0 requires --listen and remote workers")
    if (not math.isfinite(args.lease_seconds) or args.lease_seconds <= 0 or args.max_attempts < 1
            or not math.isfinite(args.worker_timeout) or args.worker_timeout < 0):
        parser.error("lease duration and maximum attempts must be positive; worker timeout must be nonnegative")
    if not math.isfinite(args.assist_after) or (args.assist_after < 0 and args.assist_after != -1):
        parser.error("--assist-after must be nonnegative, or -1 to disable assistance")
    if args.listen:
        try:
            host, port = args.listen.rsplit(":", 1)
            if not host or not 0 <= int(port) <= 65535:
                raise ValueError
        except ValueError:
            parser.error("--listen must be HOST:PORT with port between 0 and 65535")
        if not args.token:
            parser.error(f"--listen requires --token or the {TOKEN_ENV} environment variable")
    if args.tick_list is not None:
        try:
            ticks = [int(value) for value in args.tick_list.split(",")]
            if any(not 1 <= value <= 100_000 for value in ticks):
                raise ValueError
        except ValueError:
            parser.error("--tick-list must contain integers between 1 and 100000")
    run_validation(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

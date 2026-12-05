"""Compare original and fallback finalists: 20 players, 40 outposts, 4 weak bots, 500 ticks.

python -m spicesim.compare_fallback --games 32 --workers 8
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import json
import multiprocessing as mp
from pathlib import Path
import random
import time

from .distributed import execute_payload, make_payload, source_manifest, validate_result
from .evolve import (CONTROL_NAMES, Member, make_scenarios, native_spec, snapshot_population,
                     summarize, write_json)
from .tournament import TRAINING
from .validate import paired_comparison, read_population


def build_population(session: Path) -> tuple[list[Member], list[tuple[str, str]]]:
    summary = json.loads((session / "summary.json").read_text())
    progress = json.loads((session / "progress.json").read_text())
    if progress["status"] != "complete":
        raise ValueError("Compare a completed training session")
    last = summary["rounds"][-1]
    initial = {member.name: member for member in read_population(session / "iteration-01/roster.json")}
    final = {member.name: member for member in read_population(session / f"iteration-{last['iteration']:02d}/roster.json")}
    names = [row["name"] for row in last["table"] if row["kind"] == "spice"
             and row["name"] not in CONTROL_NAMES][:4]
    if len(names) != 4:
        raise ValueError("Need four native finalists for the paired eight-player field")
    paired, pairs = [], []
    for name in names:
        params = dict(final[name].params)
        params.pop("first_store_fallback", None)
        base = Member(f"base-{name}", "spice", params, [name])
        guard = Member(f"guard-{name}", "spice", {**params, "first_store_fallback": True}, [name])
        paired.extend((base, guard))
        pairs.append((guard.name, base.name))
    fixed = [copy.deepcopy(initial[name]) for name in CONTROL_NAMES]
    extras = [copy.deepcopy(initial[name]) for name in
              ("evo-A3", "spice-shade2", "evo-mutant-B", "evo-A2", "spice-shade", "evo-G6")]
    weak = [copy.deepcopy(member) for member in initial.values() if member.kind == "weak"]
    if len(weak) != 4:
        raise ValueError("This comparison uses four original weak opponents")
    return fixed + paired + extras + weak, pairs


def play(payload):
    result = execute_payload(payload)
    validate_result(payload, result)
    return result


def run_comparison(args) -> Path:
    session = args.session.resolve()
    population, pairs = build_population(session)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = (args.out or TRAINING / "comparisons" / f"{stamp}-fallback").resolve()
    out.mkdir(parents=True, exist_ok=False)
    rows = snapshot_population(population, out)
    seen = set()
    for path in session.glob("iteration-*/scenarios.json"):
        seen.update(int(row["map_spec"].split(":")[1]) for row in json.loads(path.read_text()))
    scenarios = make_scenarios(args.games, args.seed, [500], seen)
    for scenario in scenarios:
        scenario["case"] = "tribal20"
        scenario["config"]["public_prices"] = False
    jobs = [make_payload(rows, scenario) for scenario in scenarios]
    random.Random(args.seed).shuffle(jobs)
    manifest = {"mode": "paired_strategy_comparison", "source_session": str(session),
                "source_sha256": source_manifest(), "pairs": pairs, "seed": args.seed,
                "tribal_games": args.games, "players": 20, "outposts": 40, "weak_bots": 4, "playing_ticks": 500,
                "auction_strategy": "SEQUENTIAL", "workers": args.workers,
                "selection": "top four non-control strategies by mean net worth on tribal20",
                "strategy_flag": "first_store_fallback; fixed per lineage, not mutated"}
    write_json(out / "manifest.json", manifest)
    write_json(out / "scenarios.json", scenarios)
    for payload in jobs:
        write_json(out / "maps" / f"{payload['scenario']['index']:03d}.json", payload["map"])
    total = len(jobs)
    start = time.perf_counter()
    results = []
    if args.reuse:
        prior = json.loads((args.reuse / "manifest.json").read_text())
        for path, digest in manifest["source_sha256"].items():
            if path != "pybot/spicesim/compare_fallback.py" and prior["source_sha256"].get(path) != digest:
                raise ValueError(f"Cannot reuse results after game source changed: {path}")
        old_rows = json.loads((args.reuse / "roster.json").read_text())
        if {row["name"]: row["params"] for row in old_rows} != {row["name"]: row["params"] for row in rows}:
            raise ValueError("Cannot reuse results from different models")
        pending = []
        for payload in jobs:
            path = args.reuse / "matches" / f"{payload['scenario']['index']:03d}.json"
            if path.exists():
                result = json.loads(path.read_text())
                validate_result(payload, result)
                if "error" in result:
                    raise ValueError("Cannot reuse a failed match")
                results.append(result)
                write_json(out / "matches" / path.name, result)
            else:
                pending.append(payload)
        jobs = pending
        manifest["reused_matches"] = len(results)
        manifest["reused_from"] = str(args.reuse.resolve())
        write_json(out / "manifest.json", manifest)
        print(f"Reused {len(results)} completed 20-player matches; {len(jobs)} remain", flush=True)
    try:
        with mp.get_context("spawn").Pool(args.workers) as pool:
            for result in pool.imap_unordered(play, jobs, chunksize=1):
                write_json(out / "matches" / f"{result['index']:03d}.json", result)
                if "error" in result:
                    raise ValueError(result["error"])
                results.append(result)
                write_json(out / "progress.json", {"status": "running", "completed": len(results),
                                                    "total": total, "elapsed_s": time.perf_counter() - start})
                print(f"Comparison {len(results)}/{total}: {result['case']}", flush=True)
        groups = {}
        for case, members in (("tribal20", population),):
            games = sorted((row for row in results if row["case"] == case), key=lambda row: row["index"])
            if not games:
                continue
            groups[case] = {"games": len(games), "table": summarize(games, members),
                            "comparisons": [paired_comparison(games, guard, base) for guard, base in pairs]}
        selected = [row["name"] for row in groups["tribal20"]["table"]
                    if row["kind"] != "weak" and row["name"] not in CONTROL_NAMES][:4]
        training_roster = []
        for row in rows:
            if row["kind"] == "weak":
                continue
            promoted = row["name"] in selected
            name = f"seed-selected-{row['name']}" if promoted else row["name"]
            training_roster.append({"name": name, "spec": row["spec"], "training_seed": promoted,
                                    "source_fingerprint": row["fingerprint"], "source_name": row["name"],
                                    "origin": "500-tick strategy comparison; frozen settings"})
        write_json(out / "training-roster.json", training_roster)
        write_json(out / "summary.json", {"manifest": manifest, "groups": groups, "selected": selected,
                                           "training_roster": str(out / "training-roster.json"),
                                           "elapsed_s": time.perf_counter() - start})
        write_json(out / "progress.json", {"status": "complete", "completed": len(results), "total": total})
    except BaseException as error:
        write_json(out / "progress.json", {"status": "failed", "completed": len(results),
                                            "total": total, "error": f"{type(error).__name__}: {error}"})
        raise
    for case, group in groups.items():
        print(case, flush=True)
        for comparison in group["comparisons"]:
            print(json.dumps(comparison), flush=True)
    print(f"Selected training seeds: {', '.join(selected)}", flush=True)
    print(f"Complete: {out / 'summary.json'}", flush=True)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", type=Path, default=TRAINING / "sessions/20261205T105651Z")
    parser.add_argument("--games", type=int, default=32)
    parser.add_argument("--reuse", type=Path, help="reuse completed matches from an interrupted identical comparison")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--seed", type=int, default=20261210)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if not 10 <= args.games <= 100 or args.workers < 1:
        parser.error("require 10-100 tribal games and workers >= 1")
    run_comparison(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

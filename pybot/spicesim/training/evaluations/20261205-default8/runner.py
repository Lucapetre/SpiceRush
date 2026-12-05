"""Reproduce the default-map evaluation from the pybot directory.

python spicesim/training/evaluations/20261205-default8/runner.py --out /tmp/default8-repeat
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
import json
import multiprocessing as mp
from pathlib import Path
import random
import statistics
import sys
import tempfile
import time

PYBOT = next(parent for parent in Path(__file__).resolve().parents if (parent / "spicebot").is_dir())
sys.path.insert(0, str(PYBOT))

from spicesim.distributed import source_manifest, validate_result
from spicesim.engine import GameConfig, MapData
from spicesim.evolve import Member, write_json
from spicesim.maps import coverage, load_map
from spicesim.match import AgentSpec, run_match
from spicesim.validate import paired_comparison

FINALISTS = ["G10-C10-spice", "G09-C09-spice", "G10-C09-spice", "G09-C07-spice"]
CONTROLS = ["spice-sniper2", "evo-G10-06"]
EXTRAS = ["spice-shade2", "evo-mutant-B"]
WEAK_PAIRS = [("idle", "allin"), ("idle", "random"), ("allin", "random"), ("random", "random")]


def play(job):
    scenario, roster, game_map = job
    specs = []
    with tempfile.TemporaryDirectory(prefix="default8-models-") as temporary:
        for i, row in enumerate(roster):
            if row["kind"] == "evo":
                path = Path(temporary) / f"model-{i}.json"
                path.write_text(json.dumps({**row["params"], "name": row["name"]}))
                spec = AgentSpec("evo", genome=str(path), name=row["name"])
            else:
                spec = AgentSpec(row["kind"], dict(row["params"]), name=row["name"])
            specs.append(spec)
        random.Random(scenario["seed"]).shuffle(specs)
        result = {**scenario, **run_match(MapData(**game_map), GameConfig(**scenario["config"]),
                                          specs, seed=scenario["seed"]).to_json()}
    validate_result({"scenario": scenario, "roster": roster, "map": game_map}, result)
    return result


def table(results):
    rows = []
    for name in sorted({team["team"] for result in results for team in result["teams"]}):
        games = [team for result in results for team in result["teams"] if team["team"] == name]
        scores = [game["score"] for game in games]
        rows.append({"name": name, "games": len(games), "net_worth": statistics.mean(scores),
                     "median": statistics.median(scores), "worst_score": min(scores),
                     "score_se": statistics.stdev(scores) / len(scores)**0.5,
                     "avg_rank": statistics.mean(game["rank"] for game in games),
                     "wins": sum(game["rank"] == 1 for game in games),
                     "dnq": sum(game["dnq"] for game in games),
                     "paid": statistics.mean(game["paid_auction"] for game in games),
                     "stores": statistics.mean(len(game["stores"]) for game in games)})
    return sorted(rows, key=lambda row: -row["net_worth"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(__file__).parent)
    parser.add_argument("--seeds", type=int, default=60)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    if args.seeds < 4 or args.workers < 1:
        parser.error("require at least four seeds and one worker")
    out = args.out.resolve()
    if (out / "manifest.json").exists():
        raise FileExistsError("Choose a new --out directory; results are never overwritten")
    out.mkdir(parents=True, exist_ok=True)
    source = PYBOT / "spicesim/training/sessions/20261205T105651Z"
    original = json.loads((source / "iteration-01/roster.json").read_text())
    final = json.loads((source / "iteration-10/roster.json").read_text())
    models = []
    for name in FINALISTS + CONTROLS + EXTRAS:
        source_row = next(row for row in (original if name in EXTRAS else final) if row["name"] == name)
        row = {key: source_row[key] for key in ("name", "kind", "params", "fingerprint")}
        assert Member(row["name"], row["kind"], row["params"]).fingerprint == row["fingerprint"]
        models.append(row)
    game_map = load_map("default")
    assert len(game_map.zones) == 8 and len(game_map.stores) == 24
    map_data = asdict(game_map)
    jobs = []
    for i in range(args.seeds):
        for ticks in (50, 500):
            for weak_count in (0, 1, 2):
                roster = models[:6].copy()
                if weak_count == 0:
                    roster += models[6:]
                    weak_modes = []
                elif weak_count == 1:
                    roster.append(models[6 + i % 2])
                    weak_modes = [("idle", "allin", "random")[i % 3]]
                else:
                    weak_modes = list(WEAK_PAIRS[i % len(WEAK_PAIRS)])
                roster += [{"name": f"weak-{j + 1}", "kind": "weak", "params": {"mode": mode}}
                           for j, mode in enumerate(weak_modes)]
                assert len(roster) == 8 and len({row["name"] for row in roster}) == 8
                scenario = {"index": len(jobs) + 1, "map_spec": "default", "seed": 20261208 + i,
                            "ticks": ticks, "weak_bots": weak_count, "weak_modes": weak_modes,
                            "roster_names": [row["name"] for row in roster],
                            "config": asdict(GameConfig(playing_ticks=ticks, auction_strategy="SEQUENTIAL"))}
                jobs.append((scenario, roster, map_data))
    manifest = {"started_at": datetime.now(timezone.utc).isoformat(), "mode": "fixed_model_evaluation",
                "engine": "offline simulator; no live Spring Boot matches", "map_spec": "default",
                "map_source": "game-server/src/main/resources/config", "coverage": coverage(game_map),
                "players": 8, "auction_strategy": "SEQUENTIAL", "ticks": [50, 500],
                "weak_counts": [0, 1, 2], "seeds_per_condition": args.seeds,
                "seed_base": 20261208, "workers": args.workers, "total_matches": len(jobs),
                "model_source": str(source.relative_to(PYBOT)), "finalists": FINALISTS, "controls": CONTROLS,
                "extra_opponents": EXTRAS, "weak_pairs": WEAK_PAIRS,
                "source_sha256": source_manifest(), "runner": Path(__file__).name,
                "ci95_method": "paired percentile bootstrap; unadjusted; seeds on one fixed map"}
    write_json(out / "manifest.json", manifest)
    write_json(out / "models.json", models)
    write_json(out / "map.json", map_data)
    write_json(out / "scenarios.json", [scenario for scenario, _, _ in jobs])
    print(f"Running {len(jobs)} matches; {args.workers} local processes; output {out}", flush=True)
    start = time.perf_counter()
    results = []
    try:
        with mp.get_context("spawn").Pool(args.workers) as pool:
            for result in pool.imap_unordered(play, jobs, chunksize=1):
                results.append(result)
                write_json(out / "matches" / f"{result['index']:03d}.json", result)
                write_json(out / "progress.json", {"status": "running", "completed": len(results),
                                                    "total": len(jobs), "elapsed_s": time.perf_counter() - start})
                if len(results) % 12 == 0 or len(results) == len(jobs):
                    print(f"Completed {len(results)}/{len(jobs)}; {time.perf_counter() - start:.1f}s", flush=True)
        results.sort(key=lambda result: result["index"])
        assert len(results) == len(jobs) == len({row["index"] for row in results})
        groups = []
        pairs = [(candidate, control) for candidate in FINALISTS for control in CONTROLS]
        pairs += [(FINALISTS[0], candidate) for candidate in FINALISTS[1:]]
        for ticks in (50, 500):
            for weak_count in (0, 1, 2):
                games = [row for row in results if row["ticks"] == ticks and row["weak_bots"] == weak_count]
                assert len(games) == args.seeds
                groups.append({"ticks": ticks, "weak_bots": weak_count, "games": len(games),
                               "table": table(games),
                               "weak_schedules": dict(Counter(",".join(row["weak_modes"]) or "none" for row in games)),
                               "comparisons": [paired_comparison(games, candidate, baseline)
                                               for candidate, baseline in pairs]})
        summary = {"manifest": manifest, "groups": groups, "elapsed_s": time.perf_counter() - start}
        write_json(out / "summary.json", summary)
        import csv
        with (out / "results.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["ticks", "weak_bots", *groups[0]["table"][0]])
            writer.writeheader()
            for group in groups:
                for row in group["table"]:
                    writer.writerow({"ticks": group["ticks"], "weak_bots": group["weak_bots"], **row})
        write_json(out / "progress.json", {"status": "complete", "completed": len(results),
                                            "total": len(jobs), "elapsed_s": time.perf_counter() - start})
        print(f"Complete: {out / 'summary.json'}", flush=True)
        for group in groups:
            print(f"\n{group['ticks']} ticks, {group['weak_bots']} weak bots:", flush=True)
            for row in group["table"]:
                print(f"  {row['name']:18s} {row['net_worth']:11,.0f} "
                      f"wins {row['wins']:2d}/{row['games']} DNQ {row['dnq']}", flush=True)
    except BaseException as error:
        write_json(out / "progress.json", {"status": "failed", "completed": len(results),
                                            "total": len(jobs), "error": f"{type(error).__name__}: {error}"})
        raise


if __name__ == "__main__":
    main()

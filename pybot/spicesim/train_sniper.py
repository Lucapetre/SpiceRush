"""Paired local search and untouched holdout against mixed and LAN-inspired fields.

python -m spicesim.train_sniper --generations 2 --games 12 --validation-games 40 --workers 12

Every game has 20 teams, 40 outposts, 500 playing ticks, 100000 cash per
team, and SEQUENTIAL auctions. The candidate alone changes within a pair.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import multiprocessing as mp
from pathlib import Path
import random
import statistics
from unittest.mock import patch

from spicebot.config import AUCTION_FIELDS, GAME_FIELDS, TRADING_FIELDS, Settings, load_model

from .distributed import source_manifest
from .engine import Engine, GameConfig, GameError
from .evolve import Member, native_spec, write_json
from .fitness import paired_samples
from .maps import REPO, load_map
from .match import parse_spec, run_match
from .opponents import PROFILES


ROOT = REPO / "pybot"


def build_field(baseline: dict, mode: str) -> list[dict]:
    roster = json.loads((ROOT / "spicesim/training/roster.json").read_text())
    if mode == "lan":
        rows = [{"name": f"Rival-{i:02d}-{profile}", "spec": f"rival:{profile}"}
                for i, profile in enumerate(list(PROFILES) * 2)]
        rows += [{"name": f"Native-{i}", "spec": native_spec(baseline)} for i in range(4)]
        for name in ("evo-G10-06", "evo-A3", "evo-G6", "spice-sniper2", "spice-shade2"):
            rows.append(next(row for row in roster if row["name"] == name))
    else:
        rows = roster[:19]
    if len(rows) != 19:
        raise ValueError("a field must contain 19 opponents")
    # Freeze absolute genome paths so the run is independent of working directory.
    rows = [dict(row) for row in rows]
    for row in rows:
        spec = parse_spec(row["spec"])
        if spec.kind == "evo" and spec.genome:
            row["spec"] = "evo:" + str((ROOT / spec.genome).resolve())
    return rows


def scenarios(count: int, seed: int, excluded: set[int], field_mode: str) -> list[dict]:
    rng = random.Random(seed)
    rows = []
    for i in range(count):
        map_seed = rng.randrange(10**9)
        while map_seed in excluded:
            map_seed = rng.randrange(10**9)
        excluded.add(map_seed)
        # Fast rounds reproduce games 2/3; long rounds reproduce game 1.
        rows.append({"index": i + 1, "map_spec": f"tribal:{map_seed}:40",
                     "seed": rng.randrange(10**9), "slot": rng.randrange(20),
                     "latency_ms": (20, 50, 90)[i % 3], "field_mode": field_mode,
                     "config": asdict(GameConfig(playing_ticks=500, round_s=3 if i % 2 == 0 else 10,
                                                  public_prices=i % 5 == 0))})
    return rows


def play_job(job: dict) -> dict:
    specs = [parse_spec(row["spec"]) for row in job["field"]]
    for spec, row in zip(specs, job["field"]):
        spec.name = row["name"]
    candidate = parse_spec(native_spec(job["params"]))
    candidate.name = "CANDIDATE"
    scenario = job["scenario"]
    specs.insert(scenario["slot"], candidate)
    metrics = {"attempts": 0, "accepted": 0, "too_low": 0, "rate_limited": 0,
               "expired": 0, "counterbids": 0, "late_counterbids": 0}
    original = Engine.place_bid

    def measured(engine, team, rid, amount, now_ms):
        ours = team == "CANDIDATE"
        round_ = next((r for r in engine.rounds if r.id == rid), None)
        previous = round_.high() if round_ else None
        if ours:
            metrics["attempts"] += 1
        try:
            result = original(engine, team, rid, amount, now_ms)
        except GameError as error:
            if ours:
                key = {"BID_TOO_LOW": "too_low", "BID_RATE_LIMITED": "rate_limited",
                       "ROUND_EXPIRED": "expired"}.get(error.code)
                if key:
                    metrics[key] += 1
            raise
        if ours:
            metrics["accepted"] += 1
            if previous and previous.team != team:
                metrics["counterbids"] += 1
                if round_.end_ms - now_ms < 500:
                    metrics["late_counterbids"] += 1
        return result

    with patch.object(Engine, "place_bid", measured):
        result = run_match(load_map(scenario["map_spec"]), GameConfig(**scenario["config"]), specs,
                           seed=scenario["seed"], latency_ms=scenario["latency_ms"])
    me = next(team for team in result.teams if team.team == "CANDIDATE")
    return {"candidate": job["name"], "scenario": scenario, "score": me.score, "dnq": me.dnq,
            "rank": me.rank, "paid": me.paid_auction, "stores": len(me.stores),
            "metrics": metrics, "match": result.to_json()}


def evaluate(candidates, fields, games, directory, workers):
    write_json(directory / "candidates.json", candidates)
    write_json(directory / "scenarios.json", games)
    jobs = [{"name": name, "params": params, "field": fields[game["field_mode"]], "scenario": game}
            for name, params in candidates.items() for game in games]
    output = {name: [] for name in candidates}
    with mp.get_context("spawn").Pool(workers) as pool:
        for n, result in enumerate(pool.imap_unordered(play_job, jobs), 1):
            output[result["candidate"]].append(result)
            write_json(directory / "matches" / f"{result['candidate']}-{result['scenario']['index']:03d}.json", result)
            write_json(directory / "progress.json", {"complete": n, "total": len(jobs)})
            if n % 6 == 0 or n == len(jobs):
                print(f"{directory.name}: {n}/{len(jobs)} complete", flush=True)
    for rows in output.values():
        rows.sort(key=lambda row: row["scenario"]["index"])
    table = []
    for name, rows in output.items():
        table.append({"name": name, "games": len(rows), "dnq": sum(r["dnq"] for r in rows),
                      "score": statistics.mean(r["score"] for r in rows),
                      "qualified_score": statistics.mean(0 if r["dnq"] else r["score"] for r in rows),
                      "rank": statistics.mean(r["rank"] for r in rows),
                      "paid": statistics.mean(r["paid"] for r in rows),
                      "stores": statistics.mean(r["stores"] for r in rows),
                      "metrics": {key: sum(r["metrics"][key] for r in rows) for key in rows[0]["metrics"]},
                      "paired": paired_samples(rows, output["baseline"], name, "baseline")})
    table.sort(key=lambda row: (row["dnq"], -row["qualified_score"], row["rank"]))
    write_json(directory / "summary.json", table)
    print(json.dumps([{key: row[key] for key in ("name", "dnq", "score", "rank")} for row in table], indent=2), flush=True)
    return table, output


def initial_candidates(baseline):
    variants = {
        "sniper-full": {"snipe_lead_ms": 120, "snipe_cap_fraction": 1.0},
        "sniper-shaded": {"snipe_lead_ms": 120, "snipe_cap_fraction": 0.6},
        "sniper-small": {"snipe_lead_ms": 120, "snipe_cap_fraction": 0.2},
        "sniper-early": {"snipe_lead_ms": 250, "snipe_cap_fraction": 1.0},
        "sniper-fast": {"snipe_lead_ms": 60, "snipe_cap_fraction": 1.0},
        "sniper-guard": {"snipe_lead_ms": 120, "snipe_cap_fraction": 1.0,
                         "first_store_fallback": True, "shade_factor": 0.45},
    }
    return {"baseline": baseline, **{name: {**baseline, "auction_sniping": True,
                                            "bid_safety_ms": 40, **params}
                                     for name, params in variants.items()}}


def export_profile(session: Path, destination: Path) -> dict:
    """Export the frozen finalist and its completed holdout evidence."""
    summary = json.loads((session / "summary.json").read_text())
    params = summary["settings"]
    defaults = Settings(server="sim://", api_key="export")
    settings = {name: getattr(defaults, name) for name in GAME_FIELDS + AUCTION_FIELDS + TRADING_FIELDS
                if name not in params}
    profile = {
        "name": "spice-lan-sniper", "kind": "spice", "params": params, "settings": settings,
        "source": {"session": session.name, "winner": summary["winner"],
                   "fingerprint": Member("spice-lan-sniper", "spice", params).fingerprint},
        "validation": {mode: {key: next(row for row in table if row["name"] == "challenger")[key]
                              for key in ("games", "dnq", "score", "rank", "paid", "stores", "metrics", "paired")}
                       for mode, table in summary["validation"].items()},
    }
    write_json(destination, profile)
    return profile


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, default=ROOT / "models/final.json")
    parser.add_argument("--generations", type=int, default=2)
    parser.add_argument("--games", type=int, default=12)
    parser.add_argument("--validation-games", type=int, default=40, help="per field, on fresh maps")
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--seed", type=int, default=2026120507)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--export", type=Path, help="export the frozen finalist with validation evidence")
    args = parser.parse_args(argv)
    if min(args.generations, args.games, args.validation_games, args.workers) < 1:
        parser.error("counts must be positive")
    directory = (args.out or ROOT / "spicesim/training/sessions" /
                 (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-sniper")).resolve()
    directory.mkdir(parents=True, exist_ok=False)
    baseline = load_model(args.parent)
    fields = {mode: build_field(baseline, mode) for mode in ("lan", "mixed")}
    excluded = set()
    for path in (ROOT / "spicesim/training").glob("**/scenarios.json"):
        for row in json.loads(path.read_text()):
            if row.get("map_spec", "").startswith("tribal:"):
                excluded.add(int(row["map_spec"].split(":")[1]))
    write_json(directory / "manifest.json", {"parent": str(args.parent.resolve()), "baseline": baseline,
                                               "fields": fields, "source_sha256": source_manifest(),
                                               "args": {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
                                               "excluded_map_seeds": len(excluded)})
    candidates = initial_candidates(baseline)
    rng = random.Random(args.seed)
    winner = "sniper-full"
    print(f"Session: {directory}", flush=True)
    for generation in range(1, args.generations + 1):
        if generation > 1:
            parent = candidates[winner]
            candidates = {"baseline": baseline, "incumbent": parent}
            for i in range(4):
                candidates[f"child-{i + 1}"] = {
                    **parent, "shade_factor": rng.choice([0.3, 0.45, 0.594, 0.75]),
                    "first_store_fallback": rng.choice([False, True]),
                    "second_store_aggression": rng.choice([0.2, 0.327, 0.5]),
                    "snipe_lead_ms": rng.choice([60, 120, 200]),
                }
        games = scenarios(args.games, args.seed + generation, excluded, "lan")
        table, _ = evaluate(candidates, fields, games, directory / f"search-{generation:02d}", args.workers)
        winner = next(row["name"] for row in table if row["name"] != "baseline")
        write_json(directory / "best-settings.json", candidates[winner])
    frozen = {"baseline": baseline, "challenger": candidates[winner]}
    write_json(directory / "frozen-finalists.json", frozen)
    validation = {}
    for i, mode in enumerate(("lan", "mixed")):
        games = scenarios(args.validation_games, args.seed + 1000 + i, excluded, mode)
        table, _ = evaluate(frozen, fields, games, directory / f"holdout-{mode}", args.workers)
        validation[mode] = table
    write_json(directory / "summary.json", {"winner": winner, "settings": frozen["challenger"],
                                             "validation": validation})
    if args.export:
        export_profile(directory, args.export)
    print(f"Complete: {directory / 'summary.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

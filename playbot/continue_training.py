#!/usr/bin/env python3
"""Continue Ivan's G4 checkpoint with measured live-server evolution."""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import random
from statistics import mean
from tempfile import TemporaryDirectory

if __package__:
    from .arena_manager import RESULTS_DIR, REPO_ROOT, run_live_match, upload_map
    from .bot_evo import Genome
    from .training_maps import build_training_map
else:
    from arena_manager import RESULTS_DIR, REPO_ROOT, run_live_match, upload_map
    from bot_evo import Genome
    from training_maps import build_training_map


FEATURES = {
    5: ("auction-discipline", {"bid_fraction": [0.35, 0.42, 0.50, 0.58, 0.65],
        "reserve_mult": [0.75, 0.85, 0.95, 1.1], "snipe_window_ms": [900, 1100, 1400, 1700],
        "jump_bid_ratio": [0.0, 0.02, 0.04, 0.08, 0.12], "open_jump_ratio": [0.0, 0.01, 0.03],
        "selective_floor_quantile": [0.0, 0.15, 0.25, 0.40]}),
    6: ("supply-and-buffer", {"shelf_buffer_ticks": [0.0, 0.25, 0.50, 0.75, 1.0, 1.25],
        "max_markup_cap": [2, 4, 6, 8, 12], "markup_aggression": [0.2, 0.4, 0.6, 0.8],
        "margin_threshold": [0.86, 0.90, 0.94, 0.98], "proactive_markup": [True, False],
        "actual_price_target": [True, False], "fast_start_supply": [True, False], "contract_ticks": [5, 8, 10, 15, 20]}),
    7: ("pricing-and-rating", {"rating_weight": [0.0, 0.05, 0.15, 0.30, 0.50, 0.75],
        "monopoly_zero_rating": [True, False], "smart_rival_prior": [True, False],
        "monopoly_bid_bonus": [1.0, 1.1, 1.25], "shelf_buffer_ticks": [0.25, 0.5, 0.8],
        "rating_horizon_ticks": [0, 60, 120, 240], "buffer_stock_only": [True, False]}),
    8: ("endgame-and-capital", {"endgame_precision": [True, False],
        "reserve_mult": [0.70, 0.85, 1.0, 1.15], "margin_threshold": [0.86, 0.90, 0.94, 0.98],
        "shelf_buffer_ticks": [0.0, 0.3, 0.6, 0.9], "max_markup_cap": [3, 5, 7, 10],
        "capital_synergy": [True, False], "buffer_stock_only": [True, False]}),
    9: ("generalization-and-crossover", {"capital_synergy": [True, False],
        "bid_fraction": [0.35, 0.45, 0.55, 0.65], "snipe_window_ms": [1000, 1300, 1600],
        "jump_bid_ratio": [0.0, 0.01, 0.03, 0.06], "rating_weight": [0.0, 0.1, 0.25, 0.4],
        "shelf_buffer_ticks": [0.2, 0.5, 0.8, 1.0], "max_markup_cap": [3, 5, 8, 12],
        "contract_ticks": [5, 10, 15, 20, 30], "rating_horizon_ticks": [0, 100, 200, 400],
        "buffer_stock_only": [True, False]}),
    10: ("contest-timing-validation", {"snipe_window_ms": [1000, 1500, 2500, 3500, 5000, 7000],
        "jump_bid_ratio": [0.0, 0.01, 0.03, 0.05], "contract_ticks": [5, 8, 10, 15],
        "shelf_buffer_ticks": [0.0, 0.25, 0.5, 0.75], "rating_weight": [0.02, 0.05, 0.10, 0.20],
        "buffer_stock_only": [True, False]}),
}


def fingerprint(genome: Genome) -> str:
    data = asdict(genome)
    data.pop("name")
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:12]


def read_summary(generation: int) -> dict:
    name = "Continue-G4-baseline" if generation == 4 else f"Continue-G{generation}"
    return json.loads((RESULTS_DIR / name / "summary.json").read_text())


def scenario_for_plan(plan: dict) -> dict:
    """Regenerate the economic fixture without requiring ignored map source folders."""
    with TemporaryDirectory() as temporary:
        destination = Path(temporary) / "map.zip"
        build_training_map(plan["kind"], plan["seed"], destination, ticks=plan["ticks"],
                           tick_interval_ms=plan.get("tick_interval_ms", 1000),
                           auction_seconds=plan.get("auction_seconds", 2))
        return json.loads(destination.with_suffix("").joinpath("scenario.json").read_text())


def breed(summary: dict, generation: int) -> tuple[list[Genome], dict]:
    """Keep two controls, three elites, and fifteen distinct measured descendants."""
    feature, space = FEATURES[generation]
    ranked = sorted((r for r in summary["standings"] if r.get("genome", {}).get("family") == "evo" and not r.get("crashed")),
                    key=lambda r: r["finalScore"], reverse=True)
    parents = []
    seen = set()
    for row in ranked:
        genome = Genome(**row["genome"])
        if fingerprint(genome) not in seen:
            parents.append(genome)
            seen.add(fingerprint(genome))
        if len(parents) == 3:
            break
    if not parents:
        raise ValueError("No valid evolutionary parent in the completed match")
    rng = random.Random(9000 + generation)
    lineup = [Genome(name=f"G{generation}-01-V3-control", family="v3"),
              Genome(name=f"G{generation}-02-V4-control", family="v4")]
    for index, parent in enumerate(parents):
        lineup.append(replace(parent, name=f"G{generation}-{index + 3:02d}-elite"))
    used = {fingerprint(g) for g in lineup}
    lineage = []
    while len(lineup) < 20:
        parent = parents[(len(lineup) - 5) % len(parents)]
        data = asdict(parent)
        changed = {}
        donor = None
        if generation >= 9:
            donor = parents[(len(lineup) - 4) % len(parents)]
            for key in rng.sample(list(space), k=2):
                data[key] = getattr(donor, key)
        for key in rng.sample(list(space), k=min(len(space), rng.choice((2, 3, 4)))):
            value = rng.choice(space[key])
            if value != data[key]:
                changed[key] = value
            data[key] = value
        if generation == 6:
            # Long-horizon evidence must include an explicit working-capital
            # experiment; a 50/100-tick maximum contract can consume all cash.
            duration = (5, 8, 10, 15, 20)[(len(lineup) - 5) % 5]
            changed["contract_ticks"] = duration
            data["contract_ticks"] = duration
            if len(lineup) < 8:
                # V3 won the crowded match: retain cheap auction/supply habits
                # as explicit challengers, with the shorter financing cycle.
                for key, value in {"jump_bid_ratio": 0.0, "open_jump_ratio": 0.0,
                                   "shelf_buffer_ticks": 0.25, "proactive_markup": False}.items():
                    data[key] = value
                    changed[key] = value
        if generation == 7 and len(lineup) < 8:
            data["buffer_stock_only"] = True
            data["rating_horizon_ticks"] = (60, 120, 240)[len(lineup) - 5]
            changed["buffer_stock_only"] = True
            changed["rating_horizon_ticks"] = data["rating_horizon_ticks"]
        if generation == 10:
            data["snipe_window_ms"] = (1500, 2500, 3500, 5000, 7000)[(len(lineup) - 5) % 5]
        data["name"] = f"G{generation}-{len(lineup) + 1:02d}-{feature[:12]}"
        changed = {key: value for key, value in data.items() if key != "name" and value != getattr(parent, key)}
        candidate = Genome(**data)
        if not changed or fingerprint(candidate) in used:
            continue
        used.add(fingerprint(candidate))
        lineup.append(candidate)
        lineage.append({"child": candidate.name, "parent": parent.name, "donor": donor.name if donor else None, "changes": changed})
    rng.shuffle(lineup)
    return lineup, {"generation": generation, "feature": feature, "parents": [asdict(g) for g in parents], "lineage": lineage}


def metrics(summary: dict) -> dict:
    rows = summary["standings"]
    winner = max(rows, key=lambda row: row["finalScore"])
    evolvers = [row for row in rows if row.get("genome", {}).get("family") == "evo" and not row.get("crashed")]
    best_evo = max(evolvers, key=lambda row: row["finalScore"])
    controls = {row["genome"]["family"]: row["finalScore"] for row in rows if row["genome"]["family"] in {"v3", "v4"}}
    return {"game_id": summary["game_id"], "map_id": summary.get("map_id"), "winner": winner["profile"],
            "playing_ticks": summary["settings"]["playingTicks"],
            "auction_seconds": summary["settings"]["auctionRoundDurationSeconds"],
            "tick_interval_ms": summary["settings"]["tickIntervalMs"],
            "winner_score": winner["finalScore"], "best_evo": best_evo["profile"], "best_evo_score": best_evo["finalScore"],
            "controls": controls, "mean_score": mean(r["finalScore"] for r in rows),
            "awarded_outposts": sum(r["ownedStores"] for r in rows)}


def update_report() -> None:
    runs = []
    for path in sorted(RESULTS_DIR.glob("Continue-G*/summary.json"), key=lambda p: int(p.parent.name.split('-')[1][1:])):
        summary = json.loads(path.read_text())
        runs.append({"match": summary["match_name"], **metrics(summary)})
    report = {"source_branch": "ivan", "source_commit": "ab80d47", "destination_branch": "luca", "runs": runs,
              "completed_evolution_rounds": sum(r["match"] != "Continue-G4-baseline" for r in runs)}
    (RESULTS_DIR / "progress.json").write_text(json.dumps(report, indent=2) + "\n")
    text = ["# Live training continuation", "", "Source: Ivan's G4 checkpoint (`ab80d47`), continued on `luca`.", "",
            "All matches run on the real server with 20 distinct genomes. G4–G9 used 2-second auctions and 1000 ms ticks.", "",
            "G6 tests 500 ticks and G9 tests 1000 ticks. The final G10 validation restores 10-second auctions, 2000 ms ticks and 500 playing ticks.", "",
            "| Match | Game ID | Map ID | Ticks | Auction s | Tick ms | Winner | Score | V3 control | V4 control | Awarded |",
            "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|"]
    for r in runs:
        text.append(f"| {r['match']} | {r['game_id']} | {r['map_id']} | {r['playing_ticks']} | {r['auction_seconds']} | {r['tick_interval_ms']} | {r['winner']} | {r['winner_score']} | "
                    f"{r['controls'].get('v3', '—')} | {r['controls'].get('v4', '—')} | {r['awarded_outposts']}/40 |")
    text += ["", "Each result folder contains the exact lineup and server-archived scores; descendant rounds also record lineage. Raw bot logs are in `.codex/training-logs/`.",
             "Maps change between matches; absolute scores across maps are not directly comparable. Selection uses final net worth within each match.",
             "A different team slot can acquire different stores, so an individual win is evidence for further testing, not proof of universal superiority.",
             "This finite suite covers selected monopoly, duopoly, crowded, scarce/abundant supply and two-/three-tribe intersections; it cannot exhaust every possible map.", ""]
    (RESULTS_DIR / "REPORT.md").write_text("\n".join(text))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", default="http://localhost:8080")
    parser.add_argument("--secret", default="changeme-local")
    parser.add_argument("--generation", type=int, choices=range(5, 11), required=True)
    args = parser.parse_args(argv)
    previous = read_summary(args.generation - 1)
    lineup, lineage = breed(previous, args.generation)
    plan = json.loads((RESULTS_DIR / "map-plan.json").read_text())[args.generation - 5]
    archive_path = Path(plan["archive"])
    if not archive_path.is_absolute():
        archive_path = REPO_ROOT / archive_path
    map_id = upload_map(args.server, args.secret, archive_path)
    directory = RESULTS_DIR / f"Continue-G{args.generation}"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "lineage.json").write_text(json.dumps(lineage, indent=2) + "\n")
    (directory / "map.json").write_text(json.dumps({**plan, "map_id": map_id}, indent=2) + "\n")
    scenario = scenario_for_plan(plan)
    (directory / "scenario.json").write_text(json.dumps(scenario, indent=2) + "\n")
    print(f"Generation {args.generation}: {lineage['feature']}; parent={lineage['parents'][0]['name']}; map={plan['kind']}", flush=True)
    summary = run_live_match(args.server, args.secret, f"Continue-G{args.generation}", lineup,
                             map_id=map_id, playing_ticks=plan["ticks"],
                             tick_interval_ms=plan.get("tick_interval_ms", 1000), auction_seconds=plan.get("auction_seconds", 2))
    update_report()
    print(json.dumps(metrics(summary), indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

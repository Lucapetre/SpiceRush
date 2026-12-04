#!/usr/bin/env python3
"""Run seeded 20-player/40-outpost benchmarks without starting a server."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import asdict
import json
import logging
from pathlib import Path
import random
from statistics import mean
import time

if __package__:
    from .bot_v1 import SurvivalStrategy
    from .bot_v2 import CompetitiveStrategy
    from .bot_v3 import OptimalStrategy
    from .bot_v4 import PortfolioStrategy
    from .random_scenarios import Scenario, TOPOLOGIES, generate_scenario
    from .simulation import ReplayResult, Simulation
    from .strategy_common import add_auction_arguments, auction_policy_from_args
else:
    from bot_v1 import SurvivalStrategy
    from bot_v2 import CompetitiveStrategy
    from bot_v3 import OptimalStrategy
    from bot_v4 import PortfolioStrategy
    from random_scenarios import Scenario, TOPOLOGIES, generate_scenario
    from simulation import ReplayResult, Simulation
    from strategy_common import add_auction_arguments, auction_policy_from_args


STRATEGIES = {"v1": SurvivalStrategy, "v2": CompetitiveStrategy, "v3": OptimalStrategy, "v4": PortfolioStrategy}


def make_lineup(mode: str, seed: int) -> list[str]:
    if mode == "mixed":
        lineup = ["v3"] * 10 + ["v4"] * 10
    elif mode == "varied":
        lineup = [version for version in STRATEGIES for _ in range(5)]
    else:
        lineup = [mode] * 20
    random.Random(seed ^ 0xB075).shuffle(lineup)
    return lineup


def summarize(result: ReplayResult, lineup: list[str], starting_balance: int) -> dict:
    rows = []
    for index, version in enumerate(lineup):
        team = f"Team {index}"
        score = result.scores[team]
        higher = sum(other > score for other in result.scores.values())
        tied = sum(other == score for other in result.scores.values())
        rows.append({"team": team, "version": version, "score": score,
                     "net_gain": score - starting_balance, "rank": 1 + higher + (tied - 1) / 2,
                     "win_share": 1 / tied if higher == 0 else 0,
                     "outposts": result.holdings[team], "acquisition_cost": result.acquisition[team]})
    return {"players": sorted(rows, key=lambda row: (-row["score"], row["team"]))}


def aggregate(runs: list[dict]) -> dict:
    rows = [row for run in runs for row in run["summary"]["players"]]
    result = {}
    for version in sorted({row["version"] for row in rows}):
        players = [row for row in rows if row["version"] == version]
        gains = sorted(row["net_gain"] for row in players)
        result[version] = {
            "player_games": len(players), "mean_score": mean(row["score"] for row in players),
            "mean_net_gain": mean(gains), "mean_rank": mean(row["rank"] for row in players),
            "p10_net_gain": gains[int((len(gains) - 1) * 0.1)],
            "win_share": sum(row["win_share"] for row in players) / len(runs),
            "mean_outposts": mean(len(row["outposts"]) for row in players),
        }
    return result


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--games", type=int, default=1, help="Number of different maps (default: 1)")
    result.add_argument("--seed", type=int, default=42, help="First map seed; subsequent maps use seed + 1")
    result.add_argument("--mode", choices=("v3", "v4", "mixed", "varied"), default="mixed",
                        help="20 V3, 20 V4, 10 of each, or 5 each of V1–V4 (default: mixed)")
    result.add_argument("--paired", action="store_true", help="Mixed mode: replay each map with V3/V4 seats swapped")
    result.add_argument("--ticks", type=int, default=50, help="Playing ticks per game (default: 50)")
    result.add_argument("--ticks-range", type=int, nargs=2, metavar=("MIN", "MAX"),
                        help="Sample the horizon independently for each map")
    result.add_argument("--tick-interval-ms", type=int, default=2000,
                        help="Virtual playing tick interval; no real-time sleeping (default: 2000)")
    result.add_argument("--topology", choices=("random", *TOPOLOGIES), default="random")
    result.add_argument("--tribes", type=int, help="Tribe count, 1–40; isolated requires 40")
    result.add_argument("--auction", choices=("random", "sequential", "zone-parallel"), default="random")
    result.add_argument("--scenario", type=Path, help="Replay one saved scenario instead of generating maps")
    result.add_argument("--save-scenarios", type=Path, help="Directory for reproducible scenario JSON files")
    result.add_argument("--generate-only", action="store_true", help="Save scenarios without running bots")
    result.add_argument("--output", type=Path, help="Save scenarios, lineups, score breakdowns and aggregate results as JSON")
    result.add_argument("--trace", type=Path, help="Optional JSONL event log: actions, awards, activations and tick scores")
    add_auction_arguments(result)
    return result


def main(argv: list[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    if args.games < 1:
        cli.error("--games must be positive")
    if args.paired and args.mode != "mixed":
        cli.error("--paired requires --mode mixed")
    if args.generate_only and not args.save_scenarios:
        cli.error("--generate-only requires --save-scenarios")
    if args.scenario and args.games != 1:
        cli.error("--scenario replays one map; omit --games")
    if args.ticks_range and not 1 <= args.ticks_range[0] <= args.ticks_range[1] <= 100_000:
        cli.error("--ticks-range must satisfy 1 <= MIN <= MAX <= 100000")
    logging.basicConfig(level=logging.ERROR)
    try:
        auction_policy = auction_policy_from_args(args)
    except ValueError as error:
        cli.error(str(error))
    report = {"format_version": 1, "assumptions": {
        "players": 20, "outposts": 40, "products": "PRODUCE/STANDARD only",
        "horizon_known_to_bots": True, "auction_clock": "virtual, polled at scenario pollIntervalMs",
        "supplier_tie_order": "submission order", "models_network_latency": False,
        "models_general_http_limits": False, "models_cpu_deadlines": False,
    }, "auction_policy": asdict(auction_policy), "auction_seed": args.auction_seed, "runs": [], "aggregate": {}}
    try:
        loaded = Scenario.from_dict(json.loads(args.scenario.read_text(encoding="utf-8"))) if args.scenario else None
        if loaded and (len(loaded.stores) != 40 or loaded.settings["maxStoresPerTeam"] != 2):
            cli.error("Contest benchmark scenarios require 40 outposts and a two-outpost limit")
        with ExitStack() as stack:
            trace = None
            if args.trace:
                args.trace.parent.mkdir(parents=True, exist_ok=True)
                trace = stack.enter_context(args.trace.open("w", encoding="utf-8"))
            for index in range(args.games):
                seed = loaded.seed if loaded else args.seed + index
                ticks = (random.Random(seed ^ 0x71C5).randint(*args.ticks_range)
                         if args.ticks_range else args.ticks)
                scenario = loaded or generate_scenario(seed, ticks, args.topology, args.tribes,
                    args.auction.upper().replace("-", "_"), args.tick_interval_ms)
                if args.save_scenarios:
                    write_json(args.save_scenarios / f"scenario-{seed}.json", scenario.to_dict())
                if args.generate_only:
                    print(f"Saved seed={seed} topology={scenario.topology} tribes={len(scenario.zones)}", flush=True)
                    continue
                lineup = make_lineup(args.mode, seed)
                lineups = [lineup, ["v4" if version == "v3" else "v3" for version in lineup]] if args.paired else [lineup]
                for leg, versions in enumerate(lineups):
                    run_index = len(report["runs"])

                    def emit(event):
                        if trace:
                            trace.write(json.dumps({"run_index": run_index, **event}, allow_nan=False) + "\n")

                    if trace:
                        emit({"event": "scenario", "scenario": scenario.to_dict(), "lineup": versions,
                              "auction_policy": asdict(auction_policy), "auction_seed": args.auction_seed})
                    print(f"Running seed={seed} leg={leg + 1} players=20 outposts=40 tribes={len(scenario.zones)} "
                          f"topology={scenario.topology} ticks={scenario.rules.playing_ticks} "
                          f"auction={scenario.auction_strategy}", flush=True)
                    started = time.perf_counter()
                    game = Simulation(scenario, [STRATEGIES[version] for version in versions], trace=emit if trace else None,
                                      auction_policy=auction_policy, auction_seed=args.auction_seed)
                    outcome = game.run()
                    run = {"scenario": scenario.to_dict(), "lineup": versions, "leg": leg + 1,
                           "elapsed_seconds": round(time.perf_counter() - started, 3), "result": asdict(outcome),
                           "summary": summarize(outcome, versions, scenario.settings["startingBalance"])}
                    report["runs"].append(run)
                    report["aggregate"] = aggregate(report["runs"])
                    awarded = sum(len(stores) for stores in outcome.holdings.values())
                    averages = ", ".join(f"{v}: {stats['mean_score']:.0f}" for v, stats in aggregate([run]).items())
                    print(f"  {run['elapsed_seconds']:.2f}s; awarded={awarded}/40; bids={outcome.bids}; mean score {averages}", flush=True)
                    if args.output:
                        write_json(args.output, report)
                    if trace:
                        emit({"event": "finished", "result": asdict(outcome)})
                        trace.flush()
    except (OSError, ValueError, KeyError, TypeError) as error:
        cli.error(str(error))
    if report["runs"]:
        print("\nVersion  Player-games  Mean score  Mean net gain  Mean rank  Win share  Mean outposts")
        for version, stats in report["aggregate"].items():
            print(f"{version:7} {stats['player_games']:12} {stats['mean_score']:11.0f} "
                  f"{stats['mean_net_gain']:14.0f} {stats['mean_rank']:10.2f} {stats['win_share']:9.1%} "
                  f"{stats['mean_outposts']:14.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

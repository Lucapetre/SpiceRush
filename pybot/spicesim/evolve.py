"""Evolve a 20-bot league on 10-400 fresh, 40-outpost maps per generation.

    python -m spicesim.evolve --iterations 3 --games 16 --tick-list 500 --workers 8

Every game evaluates the entire population. Four deliberately poor opponents
remain fixed; strategic bots evolve while the native and evolved controls stay.
Selection minimizes DNQ first, then maximizes qualified final net worth.
"""
from __future__ import annotations

import argparse
import copy
from contextlib import ExitStack, nullcontext
from dataclasses import asdict, dataclass, field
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

from spicebot.config import Settings

from .engine import GameConfig
from .fitness import paired_comparison, selection_key
from .distributed import Coordinator, TOKEN_ENV, execute_payload, make_payload, source_manifest
from .improve import GENOME_SPACE, SPICE_SPACE, mutate
from .maps import REPO, coverage, load_map
from .match import parse_spec
from .runtime import _import_playbot
from .tournament import TRAINING

SEED_NAMES = (
    "spice-sniper2", "evo-G10-06", "evo-mutant-B", "spice-shade2", "spice-shade", "evo-G6",
    "evo-A3", "evo-A2", "spice-sniper", "evo-G4", "evo-G9",
    "evo-G10-15", "evo-G10-07", "evo-G10-04", "spice", "delta",
)
CONTROL_NAMES = SEED_NAMES[:2]
NATIVE_SPACE = {**SPICE_SPACE, "shade_bids": [True, False]}


@dataclass
class Member:
    name: str
    kind: str
    params: dict
    parents: list[str] = field(default_factory=list)
    changes: dict = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        value = json.dumps([self.kind, self.params], sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(value.encode()).hexdigest()


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def native_spec(params: dict) -> str:
    return "spice:" + ",".join(f"{key}={json.dumps(value)}" for key, value in sorted(params.items()))


def initial_population(roster: list[dict], weak_bots: int) -> list[Member]:
    if not 0 <= weak_bots <= 5:
        raise ValueError("weak_bots must be between zero and five")
    _import_playbot()
    from bot_evo import Genome

    defaults = Settings(server="sim://", api_key="training")
    by_name = {row["name"]: row for row in roster}
    priority = (list(CONTROL_NAMES) + [row["name"] for row in roster if row.get("training_control")]
                + [row["name"] for row in roster if row.get("training_seed")])
    names = list(dict.fromkeys(priority + list(SEED_NAMES) + list(by_name)))
    strategic = []
    for name in names:
        if name not in by_name:
            continue
        spec = parse_spec(by_name[name]["spec"])
        if spec.kind == "spice":
            params = {key: getattr(defaults, key) for key in NATIVE_SPACE}
            params.update(spec.overrides)
        elif spec.kind == "evo":
            path = Path(spec.genome) if spec.genome else REPO / "playbot/trained_models/champion.json"
            if not path.is_absolute():
                path = REPO / "pybot" / path
            data = json.loads(path.read_text())
            params = asdict(Genome(**{key: value for key, value in data.items() if key in Genome.__dataclass_fields__}))
            params.pop("name")
        else:
            continue
        member = Member(name, spec.kind, params)
        if all(member.fingerprint != other.fingerprint for other in strategic):
            strategic.append(member)
        if len(strategic) == 20 - weak_bots:
            break
    if len(strategic) != 20 - weak_bots:
        raise ValueError("roster does not contain enough distinct strategic bots")
    if not set(CONTROL_NAMES) <= {member.name for member in strategic}:
        raise ValueError(f"roster must contain controls {CONTROL_NAMES}")
    modes = ["idle", "allin", "random", "random", "random"]
    return strategic + [Member(f"weak-{i + 1}-{modes[i]}", "weak", {"mode": modes[i]}) for i in range(weak_bots)]


def snapshot_population(population: list[Member], directory: Path) -> list[dict]:
    rows = []
    for i, member in enumerate(population):
        if member.kind == "evo":
            path = directory / "models" / f"{i + 1:02d}-{member.name}.json"
            write_json(path, {**member.params, "name": member.name})
            spec = f"evo:{path.resolve()}"
        elif member.kind == "spice":
            spec = native_spec(member.params)
        else:
            spec = f"weak:{member.params['mode']}"
        rows.append({**asdict(member), "fingerprint": member.fingerprint, "spec": spec})
    write_json(directory / "roster.json", rows)
    return rows


def parse_starting_cash(text: str) -> list[int]:
    try:
        values = list(dict.fromkeys(int(value) for value in text.split(",")))
    except ValueError as error:
        raise argparse.ArgumentTypeError("starting cash must be comma-separated integers") from error
    if not values or any(value < 0 or value > 2**63 - 1 for value in values):
        raise argparse.ArgumentTypeError("starting cash must be between 0 and 9223372036854775807")
    return values


def make_scenarios(n: int, seed: int, ticks: list[int], seen: set[int],
                   starting_cash: list[int] | None = None) -> list[dict]:
    amounts = starting_cash if starting_cash is not None else [100_000]
    if (not amounts or any(type(value) is not int or not 0 <= value <= 2**63 - 1 for value in amounts)
            or 0 < n < len(amounts)):
        raise ValueError("need valid starting cash amounts and at least one match per amount")
    cash_schedule = [amounts[i % len(amounts)] for i in range(n)]
    # Cash assignment does not perturb existing map, auction or visibility seeds.
    random.Random(f"{seed}:starting-cash").shuffle(cash_schedule)
    rng = random.Random(seed)
    scenarios = []
    for i in range(n):
        map_seed = rng.randrange(10**9)
        while map_seed in seen:
            map_seed = rng.randrange(10**9)
        seen.add(map_seed)
        playing_ticks = rng.choice(ticks)
        # Preserve the map/seed sequence of saved runs after removing mode randomization.
        rng.random()
        cfg = GameConfig(playing_ticks=playing_ticks, auction_strategy="SEQUENTIAL",
                         starting_balance=cash_schedule[i],
                         public_prices=rng.random() < 0.2)
        scenarios.append({"index": i + 1, "map_spec": f"tribal:{map_seed}:40",
                          "seed": rng.randrange(10**9), "config": asdict(cfg)})
    return scenarios


def play_scenario(args) -> dict:
    roster, scenario = args
    try:
        return execute_payload(make_payload(roster, scenario))
    except Exception as error:  # noqa: BLE001
        return {**scenario, "error": f"{type(error).__name__}: {error}"}


def summarize(results: list[dict], population: list[Member]) -> list[dict]:
    if any("error" in result for result in results):
        raise ValueError("cannot select models from incomplete or failed matches")
    rows = []
    for member in population:
        games = [next(team for team in result["teams"] if team["team"] == member.name) for result in results]
        scores = [game["score"] for game in games]
        qualified_scores = [game["score"] if not game["dnq"] else 0 for game in games]
        rows.append({"name": member.name, "kind": member.kind, "fingerprint": member.fingerprint,
                     "games": len(games), "net_worth": statistics.mean(scores),
                     "fitness": statistics.mean(qualified_scores),
                     "score_se": statistics.stdev(scores) / len(scores)**0.5 if len(scores) > 1 else 0,
                     "worst_score": min(scores), "avg_rank": statistics.mean(game["rank"] for game in games),
                     "dnq": sum(game["dnq"] for game in games),
                     "wins": sum(game["rank"] == 1 for game in games),
                     "paid": statistics.mean(game["paid_auction"] for game in games)})
    return sorted(rows, key=selection_key)


def summarize_by_starting_cash(results: list[dict], population: list[Member]) -> dict:
    groups = {}
    for amount in sorted({result["config"]["starting_balance"] for result in results}):
        games = [result for result in results if result["config"]["starting_balance"] == amount]
        groups[str(amount)] = {"games": len(games), "table": summarize(games, population)}
    return groups


def breed(population: list[Member], table: list[dict], controls: list[Member], generation: int, seed: int) -> list[Member]:
    rng = random.Random(seed)
    by_name = {member.name: member for member in population}
    ranked = [by_name[row["name"]] for row in table if by_name[row["name"]].kind != "weak"]
    weak = [member for member in population if member.kind == "weak"]
    selected, fingerprints = [], set()
    for member in controls + ranked[:4]:
        if member.fingerprint not in fingerprints:
            selected.append(copy.deepcopy(member))
            fingerprints.add(member.fingerprint)
    attempts = 0
    while len(selected) < 20 - len(weak):
        attempts += 1
        if attempts > 1000:
            raise RuntimeError("could not generate enough distinct children")
        pool = ranked[:8]
        parent = rng.choices(pool, weights=list(range(len(pool), 0, -1)))[0]
        params = dict(parent.params)
        parents = [parent.name]
        mates = [member for member in ranked if member.kind == parent.kind and member.name != parent.name]
        if mates and rng.random() < 0.5:
            mate = rng.choice(mates)
            parents.append(mate.name)
            params = {key: mate.params.get(key, value) if rng.random() < 0.5 else value
                      for key, value in params.items()}
        space = GENOME_SPACE if parent.kind == "evo" else NATIVE_SPACE
        params = mutate(params, space, rng, rng.randint(1, 3))
        changes = {key: {"before": parent.params.get(key), "after": value}
                   for key, value in params.items() if parent.params.get(key) != value}
        child = Member(f"G{generation:02d}-C{len(selected) + 1:02d}-{parent.kind}", parent.kind, params, parents, changes)
        if not changes or child.fingerprint in fingerprints:
            continue
        selected.append(child)
        fingerprints.add(child.fingerprint)
    return selected + copy.deepcopy(weak)


def run_training(args) -> Path:
    started = datetime.now(timezone.utc)
    directory = (args.out or TRAINING / "sessions" / started.strftime("%Y%m%dT%H%M%SZ")).resolve()
    directory.mkdir(parents=True, exist_ok=False)
    ticks = [int(value) for value in args.tick_list.split(",")]
    roster = json.loads(args.roster.read_text())
    population = initial_population(roster, args.weak_bots)
    control_names = list(dict.fromkeys(list(CONTROL_NAMES)
                         + [row["name"] for row in roster if row.get("training_control")]))
    controls = [copy.deepcopy(member) for member in population if member.name in control_names]
    if len(controls) != len(control_names):
        raise ValueError("All fixed controls must be present in the starting population")
    fallback_pairs = {}
    for row in roster:
        if row.get("fallback_pair") and row["name"] in control_names:
            fallback_pairs.setdefault(row["fallback_pair"], {})[row["fallback_variant"]] = row["name"]
    fallback_pairs = [pair for pair in fallback_pairs.values() if {"baseline", "fallback"} <= pair.keys()]
    manifest = {"started_at": started.isoformat(), "pid": os.getpid(), "python": sys.version,
                "iterations": args.iterations, "games_per_iteration": args.games, "teams": 20,
                "outposts": 40, "weak_bots": args.weak_bots, "tick_list": ticks, "seed": args.seed,
                "starting_cash": args.starting_cash, "cash_assignment": "balanced across matches in each iteration",
                "auction_strategy": "SEQUENTIAL",
                "seed_models": [row["name"] for row in roster if row.get("training_seed")
                                and any(member.name == row["name"] for member in population)],
                "workers": args.workers, "selection": "DNQ count ascending, then qualified net worth descending",
                "dnq_penalty": "DNQ contributes zero fitness and takes priority over net worth",
                "controls": control_names, "fallback_pairs": fallback_pairs, "source_roster": roster,
                "source_sha256": source_manifest(), "source_line_endings": "LF",
                "remote": {"listen": args.listen, "lease_seconds": args.lease_seconds,
                           "max_attempts": args.max_attempts, "worker_timeout": args.worker_timeout,
                           "assist_after": args.assist_after}}
    write_json(directory / "manifest.json", manifest)
    progress = {"status": "running", "iteration": 0, "completed_matches": 0,
                "total_matches": args.iterations * args.games, "pid": os.getpid()}
    write_json(directory / "progress.json", progress)
    print(f"Training directory: {directory}", flush=True)
    print(f"{args.iterations} iterations x {args.games} maps; 20 bots, 40 outposts, "
          f"{args.weak_bots} weak; ticks {ticks}; cash {args.starting_cash}; auctions SEQUENTIAL", flush=True)
    print(f"Starting models: {', '.join(member.name for member in population)}", flush=True)
    seen, rounds = set(), []
    t0 = time.perf_counter()
    stack = ExitStack()
    try:
        coordinator = None
        if args.listen:
            host, port = args.listen.rsplit(":", 1)
            coordinator = stack.enter_context(Coordinator(host, int(port), args.token, args.lease_seconds,
                                                          args.max_attempts, args.worker_timeout,
                                                          assist_after=args.assist_after))
            print(f"Coordinator listening on {host}:{coordinator.server.server_port}; waiting for workers", flush=True)
            if args.workers:
                coordinator.start_local_workers(args.workers)
        for generation in range(1, args.iterations + 1):
            round_dir = directory / f"iteration-{generation:02d}"
            rows = snapshot_population(population, round_dir)
            scenarios = make_scenarios(args.games, args.seed + generation * 1009, ticks, seen, args.starting_cash)
            for scenario in scenarios:
                game_map = load_map(scenario["map_spec"])
                write_json(round_dir / "maps" / f"{scenario['index']:02d}.json",
                           {**scenario, "map": asdict(game_map), "coverage": coverage(game_map)})
            write_json(round_dir / "scenarios.json", scenarios)
            progress.update(iteration=generation, completed_in_iteration=0)
            write_json(directory / "progress.json", progress)
            results = []
            manager = (nullcontext(coordinator.results([make_payload(rows, scenario) for scenario in scenarios]))
                       if coordinator else mp.get_context("spawn").Pool(min(args.workers, args.games)))
            with manager as executor:
                outputs = executor if coordinator else executor.imap_unordered(
                    play_scenario, [(rows, scenario) for scenario in scenarios], chunksize=1)
                for result in outputs:
                    if coordinator:
                        progress["remote"] = coordinator.queue.stats()
                    if result is None:
                        write_json(directory / "progress.json", progress)
                        continue
                    results.append(result)
                    write_json(round_dir / "matches" / f"{result['index']:02d}.json", result)
                    progress["completed_matches"] += 1
                    progress["completed_in_iteration"] = len(results)
                    write_json(directory / "progress.json", progress)
                    if "error" in result:
                        print(f"G{generation:02d} {len(results)}/{args.games}: ERROR {result['error']}", flush=True)
                    else:
                        winner = result["teams"][0]
                        print(f"G{generation:02d} {len(results)}/{args.games}: {result['map_spec']}, "
                              f"winner {winner['team']} {winner['score']:,}; {result['wall_s']:.1f}s", flush=True)
            results.sort(key=lambda result: result["index"])
            table = summarize(results, population)
            write_json(round_dir / "summary.json", table)
            comparisons = [{**paired_comparison(results, pair["fallback"], pair["baseline"]),
                            "method": "same-game tracking; use compare_fallback for isolated A/B"}
                           for pair in fallback_pairs]
            if comparisons:
                write_json(round_dir / "fallback-comparison.json", comparisons)
            cash_groups = summarize_by_starting_cash(results, population)
            for amount, group in cash_groups.items():
                games = [result for result in results if result["config"]["starting_balance"] == int(amount)]
                group["fallback_comparisons"] = [paired_comparison(games, pair["fallback"], pair["baseline"])
                                                   for pair in fallback_pairs]
            write_json(round_dir / "by-starting-cash.json", cash_groups)
            rounds.append({"iteration": generation, "table": table, "fallback_comparisons": comparisons,
                           "by_starting_cash": cash_groups})
            best_row = next(row for row in table if row["kind"] != "weak")
            best = next(member for member in population if member.name == best_row["name"])
            write_json(directory / "best.json", {**asdict(best), "metrics": best_row, "iteration": generation})
            if best.kind == "evo":
                write_json(directory / "best-genome.json", {**best.params, "name": best.name})
                (directory / "best-settings.json").unlink(missing_ok=True)
            else:
                write_json(directory / "best-settings.json", best.params)
                (directory / "best-genome.json").unlink(missing_ok=True)
            write_json(directory / "summary.json", {"manifest": manifest, "rounds": rounds,
                                                      "best": best_row, "elapsed_s": time.perf_counter() - t0})
            print(f"G{generation:02d} selection:", flush=True)
            for row in table[:8]:
                print(f"  {row['name']:24s} net worth {row['net_worth']:11,.0f} "
                      f"rank {row['avg_rank']:5.2f} DNQ {row['dnq']}/{row['games']}", flush=True)
            if generation < args.iterations:
                population = breed(population, table, controls, generation + 1, args.seed + generation)
        progress.update(status="complete", elapsed_s=time.perf_counter() - t0)
    except BaseException as error:
        progress.update(status="interrupted" if isinstance(error, KeyboardInterrupt) else "failed",
                        error=f"{type(error).__name__}: {error}", elapsed_s=time.perf_counter() - t0)
        raise
    finally:
        try:
            stack.close()
        finally:
            write_json(directory / "progress.json", progress)
    print(f"Complete: {directory / 'summary.json'}", flush=True)
    return directory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--roster", type=Path, default=TRAINING / "roster.json")
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--games", type=int, default=16)
    parser.add_argument("--starting-cash", type=parse_starting_cash, default=[100_000],
                        help="cash per team, or comma-separated amounts balanced across matches")
    parser.add_argument("--weak-bots", type=int, default=4)
    parser.add_argument("--tick-list", default="500")
    parser.add_argument("--workers", type=int, default=min(8, mp.cpu_count()))
    parser.add_argument("--seed", type=int, default=20261205)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--listen", help="serve remote workers on HOST:PORT, e.g. 0.0.0.0:8765")
    parser.add_argument("--token", default=os.environ.get(TOKEN_ENV), help=f"shared worker token or {TOKEN_ENV}")
    parser.add_argument("--lease-seconds", type=float, default=90)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--worker-timeout", type=float, default=0, help="fail after this many seconds without worker contact; 0 waits indefinitely")
    parser.add_argument("--assist-after", type=float, default=30, help="idle workers help matches older than this many seconds; -1 disables assistance")
    args = parser.parse_args(argv)
    if args.iterations < 1 or not 10 <= args.games <= 400 or not 0 <= args.weak_bots <= 5 or args.workers < 0:
        parser.error("require iterations >= 1, 10-400 games, 0-5 weak bots and workers >= 0")
    if args.games < len(args.starting_cash):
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
    try:
        ticks = [int(value) for value in args.tick_list.split(",")]
        if not ticks or any(not 1 <= value <= 100_000 for value in ticks):
            raise ValueError
    except ValueError:
        parser.error("--tick-list must contain integers between 1 and 100000")
    if any(value != 500 for value in ticks):
        parser.error("competition training requires 500 playing ticks")
    run_training(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

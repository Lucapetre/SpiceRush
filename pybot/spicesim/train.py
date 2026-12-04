"""Train and compare bot settings offline, many games in parallel.

Compare named configurations on the same set of games (same maps, opponents
and seeds for every candidate, so differences come from the settings):

    python3 -m spicesim.train compare spice spice:value_haircut=0.6 --games 40

Search the spicebot settings (random search, then the best candidates are
re-tested on more games):

    python3 -m spicesim.train search --budget 60 --games 24

Each game puts ONE candidate into a field of opponents drawn from --opponents
(colleagues' evolved champion, V4, V3, plus baseline spicebots by default), on
a map drawn from --maps. Reported per candidate: mean score, mean score
relative to the field's median, win rate, mean rank percentile and DNQ rate.
"""
from __future__ import annotations

import argparse
import json
import math
import multiprocessing as mp
import random
import statistics
import sys
import time
from dataclasses import dataclass

from .engine import GameConfig
from .maps import available_maps, load_map
from .match import AgentSpec, add_game_args, parse_spec, run_match

DEFAULT_OPPONENTS = "evo:4,v4:2,v3:2,spice:3,v2:1"
DEFAULT_MAPS = "default,random-forty-outposts-seed-42,four-tribes-sixteen-outposts,eight-tribes-sixteen-outposts," \
               "one-tribe-sixteen-outposts,random"
DEFAULT_TEAMS = "6,8,12,16,20"

# Search space: (low, high, kind) for spicebot Settings fields.
SPACE = {
    "base_aggression": (0.25, 0.9, float),
    "first_store_aggression": (0.5, 1.0, float),
    "second_store_aggression": (0.2, 0.9, float),
    "value_haircut": (0.4, 1.0, float),
    "snipe_window_s": (0.8, 3.0, float),
    "safety_stock": (0.0, 0.35, float),
    "preferred_duration": (3, 20, int),
    "rating_discount": (0.85, 0.995, float),
}


@dataclass
class Scenario:
    map_spec: str
    teams: int
    ticks: int
    opponents: list[str]
    seed: int
    slot: int


def make_scenarios(n: int, seed: int, maps: list[str], teams: list[int], ticks: list[int],
                   pool: list[tuple[str, float]]) -> list[Scenario]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        m = maps[i % len(maps)]
        if m == "random":
            m = f"random:{rng.randrange(10**6)}"
        n_teams = rng.choice(teams)
        specs, weights = zip(*pool)
        opp = rng.choices(specs, weights=weights, k=n_teams - 1)
        out.append(Scenario(m, n_teams, rng.choice(ticks), list(opp), rng.randrange(10**9),
                            rng.randrange(n_teams)))
    return out


def _run_one(args) -> dict:
    cand_spec, sc, base_cfg = args
    cfg = GameConfig(**base_cfg)
    cfg.playing_ticks = sc.ticks
    specs = [parse_spec(s) for s in sc.opponents]
    cand = parse_spec(cand_spec)
    cand.name = "CANDIDATE"
    specs.insert(sc.slot, cand)
    for i, s in enumerate(specs):
        if s.name is None:
            s.name = f"T{i + 1:02d}-{s.label}"[:40]
    try:
        res = run_match(load_map(sc.map_spec), cfg, specs, seed=sc.seed)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}", "map": sc.map_spec}
    scores = [t.score for t in res.teams]
    me = next(t for t in res.teams if t.team == "CANDIDATE")
    field = [t.score for t in res.teams if t.team != "CANDIDATE"]
    return {"score": me.score, "rank": me.rank, "teams": len(res.teams), "dnq": me.dnq,
            "rel": me.score / max(1.0, statistics.median(field)), "win": me.rank == 1,
            "best_other": max(field), "map": sc.map_spec, "paid": me.paid_auction,
            "stores": len(me.stores), "mean_all": statistics.mean(scores)}


def evaluate(cands: list[str], scenarios: list[Scenario], base_cfg: dict, workers: int,
             progress: bool = True) -> dict[str, list[dict]]:
    jobs = [(c, sc, base_cfg) for c in cands for sc in scenarios]
    out: dict[str, list[dict]] = {c: [] for c in cands}
    t0 = time.time()
    with mp.get_context("fork").Pool(workers) as pool:
        for k, r in enumerate(pool.imap(_run_one, jobs, chunksize=1)):
            out[jobs[k][0]].append(r)
            if progress and (k + 1) % max(1, len(jobs) // 10) == 0:
                print(f"  {k + 1}/{len(jobs)} games ({time.time() - t0:.0f}s)", file=sys.stderr, flush=True)
    return out


def summarize(results: list[dict]) -> dict:
    ok = [r for r in results if "error" not in r]
    errors = len(results) - len(ok)
    if not ok:
        return {"games": 0, "errors": errors}
    rel = [r["rel"] for r in ok]
    return {
        "games": len(ok), "errors": errors,
        "score": statistics.mean(r["score"] for r in ok),
        "rel": statistics.mean(rel),
        "rel_se": statistics.stdev(rel) / math.sqrt(len(rel)) if len(rel) > 1 else 0.0,
        "win": sum(r["win"] for r in ok) / len(ok),
        "pct": statistics.mean(1 - (r["rank"] - 1) / max(1, r["teams"] - 1) for r in ok),
        "dnq": sum(r["dnq"] for r in ok) / len(ok),
        "paid": statistics.mean(r["paid"] for r in ok),
        "stores": statistics.mean(r["stores"] for r in ok),
    }


def print_table(rows: list[tuple[str, dict]]) -> None:
    print(f"{'candidate':58s} {'games':>5} {'score':>9} {'vs median':>12} {'win%':>5} {'rank%':>6} "
          f"{'DNQ%':>5} {'paid':>7} {'stores':>6}")
    for name, s in rows:
        if not s.get("games"):
            print(f"{name[:58]:58s} no results ({s.get('errors')} errors)")
            continue
        print(f"{name[:58]:58s} {s['games']:5d} {s['score']:9,.0f} {s['rel']:7.3f}±{s['rel_se']:.3f} "
              f"{100 * s['win']:5.1f} {100 * s['pct']:6.1f} {100 * s['dnq']:5.1f} {s['paid']:7,.0f} "
              f"{s['stores']:6.2f}")


def parse_pool(text: str) -> list[tuple[str, float]]:
    pool = []
    for part in text.split(","):
        spec, _, w = part.strip().rpartition(":") if part.count(":") and part.rsplit(":", 1)[1].replace(
            ".", "", 1).isdigit() else (part.strip(), "", "1")
        pool.append((spec, float(w)))
    return pool


def sample_config(rng: random.Random, base: dict) -> dict:
    cfg = dict(base)
    for k, (lo, hi, kind) in SPACE.items():
        if rng.random() < 0.6:
            v = rng.uniform(lo, hi)
            cfg[k] = int(round(v)) if kind is int else round(v, 3)
    return cfg


def spec_of(cfg: dict) -> str:
    if not cfg:
        return "spice"
    return "spice:" + ",".join(f"{k}={v}" for k, v in sorted(cfg.items()))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="spicesim.train", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("compare", "search"):
        s = sub.add_parser(name)
        if name == "compare":
            s.add_argument("candidates", nargs="+")
        else:
            s.add_argument("--budget", type=int, default=40, help="random configurations to try")
            s.add_argument("--finalists", type=int, default=5)
            s.add_argument("--base", default="", help="starting overrides, e.g. value_haircut=0.6")
        s.add_argument("--games", type=int, default=24, help="games per candidate")
        s.add_argument("--opponents", default=DEFAULT_OPPONENTS, help="pool spec:weight,...")
        s.add_argument("--maps", default=DEFAULT_MAPS, help="comma list; 'all' = every map; 'random' = new random map")
        s.add_argument("--teams", default=DEFAULT_TEAMS)
        s.add_argument("--tick-list", default="50")
        s.add_argument("--seed", type=int, default=7)
        s.add_argument("--workers", type=int, default=max(1, mp.cpu_count() - 1))
        s.add_argument("--out", default=None, help="write results JSON here")
        add_game_args(s)
    a = p.parse_args(argv)

    maps = available_maps() + ["random"] if a.maps == "all" else a.maps.split(",")
    pool = parse_pool(a.opponents)
    base_cfg = dict(tick_ms=a.tick_ms, round_s=a.round_s, starting_balance=a.balance,
                    public_prices=a.public_prices, expose_queued=a.expose_queued, auction_strategy=a.auction,
                    max_contract_fraction=a.contract_fraction)
    teams = [int(x) for x in a.teams.split(",")]
    ticks = [int(x) for x in a.tick_list.split(",")]
    scenarios = make_scenarios(a.games, a.seed, maps, teams, ticks, pool)
    print(f"{len(scenarios)} games per candidate on {len(set(s.map_spec for s in scenarios))} maps, "
          f"{min(teams)}-{max(teams)} teams, opponents {a.opponents}, {a.workers} workers", file=sys.stderr)

    if a.cmd == "compare":
        res = evaluate(a.candidates, scenarios, base_cfg, a.workers)
        rows = sorted(((c, summarize(r)) for c, r in res.items()), key=lambda x: -x[1].get("rel", 0))
        print_table(rows)
        for c, r in res.items():
            for x in r:
                if "error" in x:
                    print(f"error ({c}): {x['error']} on {x['map']}", file=sys.stderr)
                    break
        if a.out:
            json.dump({c: r for c, r in res.items()}, open(a.out, "w"), indent=1)
        return 0

    rng = random.Random(a.seed + 1)
    base = {}
    for part in filter(None, a.base.split(",")):
        k, _, v = part.partition("=")
        base[k] = json.loads(v) if v[:1].isdigit() or v[:1] == "-" else v
    cands = [spec_of(base)] + [spec_of(sample_config(rng, base)) for _ in range(a.budget)]
    cands = list(dict.fromkeys(cands))
    res = evaluate(cands, scenarios, base_cfg, a.workers)
    rows = sorted(((c, summarize(r)) for c, r in res.items()), key=lambda x: -x[1].get("rel", 0))
    print("\n=== round 1 ===")
    print_table(rows[:15])
    finalists = [c for c, _ in rows[:a.finalists]]
    if spec_of(base) not in finalists:
        finalists.append(spec_of(base))
    more = make_scenarios(a.games * 2, a.seed + 99, maps, teams, ticks, pool)
    res2 = evaluate(finalists, more, base_cfg, a.workers)
    rows2 = sorted(((c, summarize(r + res[c])) for c, r in res2.items()), key=lambda x: -x[1].get("rel", 0))
    print("\n=== finalists (all games) ===")
    print_table(rows2)
    best = rows2[0][0]
    print(f"\nbest: {best}")
    if a.out:
        json.dump({"round1": {c: summarize(r) for c, r in res.items()},
                   "final": dict(rows2), "best": best}, open(a.out, "w"), indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())

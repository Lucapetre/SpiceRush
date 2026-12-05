"""Improve one roster bot by local search, judged in full 20-team games.

Each candidate (a mutation of the parent) takes the parent's place against the
other roster bots, on random tribal maps that are not the round maps. All
candidates and the parent play the same games, so the comparison is paired.

Fitness per game is the score relative to the field's median, and 0 for a game
without a store: the server ranks a team that is DNQ in any round below every
team that is not, whatever its score.

    python3 -m spicesim.improve --parent evo-mutant-A --budget 24 --games 16
    python3 -m spicesim.improve --parent delta --candidates "spice:..." "spice:..."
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
from pathlib import Path

from .engine import GameConfig
from .match import parse_spec, run_match
from .maps import load_map
from .tournament import TRAINING

GENOME_SPACE = {
    "bid_fraction": (0.15, 0.7), "reserve_mult": (0.6, 1.5), "snipe_window_ms": (500, 7000),
    "jump_bid_ratio": (0.0, 0.1), "open_jump_ratio": (0.0, 0.05), "selective_floor_quantile": (0.0, 0.6),
    "monopoly_bid_bonus": (0.8, 1.6), "rating_weight": (0.0, 0.8), "markup_aggression": (0.0, 1.0),
    "shelf_buffer_ticks": (0.0, 2.0), "margin_threshold": (0.8, 1.0),
    "max_markup_cap": [3, 5, 6, 8, 999], "contract_ticks": [0, 5, 8, 10, 15], "rating_horizon_ticks": [0, 10, 20],
    "monopoly_zero_rating": [True, False], "smart_rival_prior": [True, False], "proactive_markup": [True, False],
    "actual_price_target": [True, False], "fast_start_supply": [True, False], "endgame_precision": [True, False],
    "capital_synergy": [True, False], "split_orders": [True, False], "buffer_stock_only": [True, False],
}

SPICE_SPACE = {
    "base_aggression": (0.2, 0.9), "first_store_aggression": (0.5, 1.0), "second_store_aggression": (0.15, 0.9),
    "value_haircut": (0.4, 1.0), "snipe_window_s": (0.8, 3.0), "safety_stock": (0.0, 0.35),
    "preferred_duration": [5, 8, 12, 20, 30, 50], "rating_discount": (0.85, 0.995), "premium_step": [1, 2, 3, 5],
    "shade_factor": (0.3, 1.2), "min_budget_frac": (0.0, 0.3), "queue_patience": [True, False],
}


def mutate(base: dict, space: dict, rng: random.Random, n: int) -> dict:
    out = dict(base)
    for k in rng.sample(sorted(space), n):
        dom = space[k]
        if isinstance(dom, list):
            out[k] = rng.choice([v for v in dom if v != base.get(k)] or dom)
        else:
            lo, hi = dom
            cur = base.get(k, (lo + hi) / 2)
            v = cur + rng.gauss(0, 0.3 * (hi - lo))
            v = min(hi, max(lo, v))
            out[k] = int(round(v)) if isinstance(lo, int) and isinstance(hi, int) else round(v, 3)
    return out


def _game(args) -> dict:
    cand_spec, field, map_spec, seed, slot, game = args
    specs = []
    for r in field:
        sp = parse_spec(r["spec"])
        sp.name = r["name"]
        specs.append(sp)
    c = parse_spec(cand_spec)
    c.name = "CANDIDATE"
    specs.insert(slot, c)
    try:
        res = run_match(load_map(map_spec), GameConfig(**game), specs, seed=seed)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}
    med = statistics.median(t.score for t in res.teams)
    me = next(t for t in res.teams if t.team == "CANDIDATE")
    rel = me.score / max(1, med)
    return {"rel": rel, "fit": 0.0 if me.dnq else rel, "rank": me.rank, "score": me.score, "dnq": me.dnq,
            "paid": me.paid_auction, "map": map_spec, "game": game}


def evaluate(cands: list[str], field: list[dict], games: list[tuple], workers: int) -> dict[str, list[dict]]:
    jobs = [(c, field, m, s, slot, g) for c in cands for (m, s, slot, g) in games]
    out: dict[str, list[dict]] = {c: [] for c in cands}
    with mp.get_context("fork").Pool(workers) as pool:
        for k, r in enumerate(pool.imap(_game, jobs, chunksize=1)):
            out[jobs[k][0]].append(r)
    return out


def make_games(n: int, seed: int, teams: int) -> list[tuple]:
    rng = random.Random(seed)
    games = []
    for i in range(n):
        ticks = rng.choice([40, 50, 50, 60, 80])
        # Preserve the map/seed sequence of saved runs after removing mode randomization.
        rng.random()
        game = {"playing_ticks": ticks,
                "auction_strategy": "SEQUENTIAL",
                "public_prices": rng.random() < 0.2,
                "starting_balance": rng.choice([80_000, 100_000, 100_000, 120_000])}
        games.append((f"tribal:{rng.randrange(10**6)}", rng.randrange(10**9), rng.randrange(teams), game))
    return games


def stats(rows: list[dict]) -> dict:
    ok = [r for r in rows if "error" not in r]
    fit = [r["fit"] for r in ok]
    return {"n": len(ok), "errors": len(rows) - len(ok), "fit": statistics.mean(fit) if fit else 0,
            "rel": statistics.mean(r["rel"] for r in ok) if ok else 0,
            "se": statistics.stdev(fit) / math.sqrt(len(fit)) if len(fit) > 1 else 0,
            "rank": statistics.mean(r["rank"] for r in ok) if ok else 0,
            "dnq": sum(r["dnq"] for r in ok), "paid": statistics.mean(r["paid"] for r in ok) if ok else 0}


def paired(a: list[dict], b: list[dict]) -> tuple[float, float]:
    """Mean and standard error of (a - b) in fitness over the same games."""
    d = [x["fit"] - y["fit"] for x, y in zip(a, b) if "error" not in x and "error" not in y]
    if len(d) < 2:
        return 0.0, 0.0
    return statistics.mean(d), statistics.stdev(d) / math.sqrt(len(d))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="spicesim.improve", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--roster", default=str(TRAINING / "roster.json"))
    p.add_argument("--parent", required=True)
    p.add_argument("--candidates", nargs="*", default=[], help="explicit candidate specs (in addition to mutations)")
    p.add_argument("--budget", type=int, default=0, help="random mutations of the parent")
    p.add_argument("--mutations", type=int, default=3, help="fields changed per mutation")
    p.add_argument("--games", type=int, default=16)
    p.add_argument("--finalists", type=int, default=3)
    p.add_argument("--final-games", type=int, default=32)
    p.add_argument("--seed", type=int, default=11)
    p.add_argument("--workers", type=int, default=max(1, mp.cpu_count() - 1))
    p.add_argument("--save-as", default=None, help="name for the winning model")
    p.add_argument("--mates", default="", help="comma list of roster evo bots to cross with the parent")
    p.add_argument("--crosses", type=int, default=0, help="crossover children (parent x a mate, then 1 mutation)")
    a = p.parse_args(argv)
    roster = json.loads(Path(a.roster).read_text())
    parent = next(r for r in roster if r["name"] == a.parent)
    field = [r for r in roster if r["name"] != a.parent]
    rng = random.Random(a.seed)
    t0 = time.time()

    cands = [parent["spec"]] + a.candidates
    genome_base = None
    if a.budget:
        sp = parse_spec(parent["spec"])
        if sp.kind == "evo":
            genome_base = json.loads(Path(sp.genome).read_text())
            for i in range(a.budget):
                g = mutate(genome_base, GENOME_SPACE, rng, a.mutations)
                g["name"] = f"{a.parent}-m{i}"
                path = TRAINING / "candidates" / f"{a.parent}-m{i}.json"
                path.parent.mkdir(exist_ok=True)
                path.write_text(json.dumps(g, indent=1))
                cands.append(f"evo:{path}")
            mates = [m for m in a.mates.split(",") if m]
            for i in range(a.crosses if mates else 0):
                mate = next(r for r in roster if r["name"] == mates[i % len(mates)])
                mg = json.loads(Path(parse_spec(mate["spec"]).genome).read_text())
                g = {k: (mg.get(k, v) if rng.random() < 0.5 and k not in ("name", "family") else v)
                     for k, v in genome_base.items()}
                g = mutate(g, GENOME_SPACE, rng, 1)
                g["name"] = f"{a.parent}-x{i}-{mate['name']}"
                path = TRAINING / "candidates" / f"{g['name']}.json"
                path.write_text(json.dumps(g, indent=1))
                cands.append(f"evo:{path}")
        elif sp.kind == "spice":
            for _ in range(a.budget):
                o = mutate(sp.overrides, SPICE_SPACE, rng, a.mutations)
                cands.append("spice:" + ",".join(f"{k}={v}" for k, v in sorted(o.items())))
    cands = list(dict.fromkeys(cands))
    games = make_games(a.games, a.seed, len(roster))
    print(f"{len(cands)} candidates x {len(games)} games of {len(roster)} teams", file=sys.stderr)
    res = evaluate(cands, field, games, a.workers)
    base = res[parent["spec"]]
    ranked = sorted(cands, key=lambda c: -stats(res[c])["fit"])
    print(f"\n=== search ({time.time() - t0:.0f}s) ===")
    for c in ranked[:10]:
        s = stats(res[c])
        d, se = paired(res[c], base)
        tag = " (parent)" if c == parent["spec"] else ""
        print(f"fit {s['fit']:.3f}±{s['se']:.3f}  vs parent {d:+.3f}±{se:.3f}  rel {s['rel']:.3f}  rank {s['rank']:5.2f}  "
              f"DNQ {s['dnq']}  paid {s['paid']:8,.0f}  {c}{tag}")
    finalists = [c for c in ranked if c != parent["spec"]][:a.finalists]
    if not finalists:
        return 0
    games2 = make_games(a.final_games, a.seed + 1000, len(roster))
    res2 = evaluate([parent["spec"]] + finalists, field, games2, a.workers)
    print(f"\n=== confirmation on {len(games2)} new games ({time.time() - t0:.0f}s) ===")
    best, best_d = None, -1.0
    for c in finalists:
        allc, allp = res[c] + res2[c], base + res2[parent["spec"]]
        d, se = paired(allc, allp)
        d2, se2 = paired(res2[c], res2[parent["spec"]])
        s = stats(allc)
        print(f"overall vs parent {d:+.3f}±{se:.3f} (new games only {d2:+.3f}±{se2:.3f})  fit {s['fit']:.3f} "
              f"rank {s['rank']:.2f} DNQ {s['dnq']}  {c}")
        if d2 > 0 and d > best_d:
            best, best_d = c, d
    sp_parent = stats(base + res2[parent["spec"]])
    print(f"parent: fit {sp_parent['fit']:.3f} rank {sp_parent['rank']:.2f} DNQ {sp_parent['dnq']}  {parent['spec']}")
    log = {"parent": parent, "search": {c: res[c] for c in cands},
           "confirm": {c: res2[c] for c in res2}, "best": best}
    out = TRAINING / f"improve-{a.save_as or a.parent}.json"
    out.write_text(json.dumps(log, indent=1))
    print(f"log: {out}")
    if best is None:
        print("no candidate beat the parent on the confirmation games")
        return 0
    print(f"\nbest: {best}  ({best_d:+.3f} fitness per game vs parent)")
    if a.save_as and best.startswith("evo:"):
        g = json.loads(Path(best[4:]).read_text())
        g["name"] = a.save_as
        dest = Path(__file__).resolve().parent / "models" / f"{a.save_as}.json"
        dest.write_text(json.dumps(g, indent=1))
        print(f"saved {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

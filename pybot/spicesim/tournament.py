"""Training tournament: every roster bot is one team (20 teams), the same map
is played with several seeds (auction order and tie-breaks differ), and the
bots are ranked.

    python3 -m spicesim.tournament --roster spicesim/training/roster.json --preset R1-echilibru --seeds 4

Results are written to spicesim/training/<preset>.json.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import statistics
import sys
import time
from pathlib import Path

from .engine import GameConfig
from .maps import PRESETS, coverage, load_map
from .match import parse_spec, run_match

TRAINING = Path(__file__).resolve().parent / "training"


def _play(args):
    roster, preset, seed, game = args
    cfg = GameConfig(**game)
    specs = []
    for r in roster:
        sp = parse_spec(r["spec"])
        sp.name = r["name"]
        specs.append(sp)
    m = load_map(preset)
    tribes_of = {}
    for z in m.zones:
        for s in z["stores"]:
            tribes_of[s] = tribes_of.get(s, 0) + 1
    res = run_match(m, cfg, specs, seed=seed)
    med = statistics.median(t.score for t in res.teams)
    return [{"name": t.team, "rank": t.rank, "score": t.score, "rel": t.score / max(1, med),
             "revenue": t.revenue, "paid": t.paid_auction, "stores": len(t.stores), "dnq": t.dnq,
             "store_tribes": [tribes_of.get(s, 0) for s in t.stores], "cash": t.balance,
             "seed": seed, "wall": res.wall_s} for t in res.teams]


def run_round(roster: list[dict], preset: str, seeds: list[int], workers: int) -> dict:
    game = dict(PRESETS[preset]["game"]) if preset in PRESETS else {"playing_ticks": 50}
    jobs = [(roster, preset, s, game) for s in seeds]
    with mp.get_context("fork").Pool(min(workers, len(jobs))) as pool:
        per_seed = pool.map(_play, jobs)
    start = GameConfig(**game).starting_balance
    agg: dict[str, dict] = {}
    for rows in per_seed:
        for r in rows:
            a = agg.setdefault(r["name"], {"rank": [], "score": [], "rel": [], "paid": [], "stores": [],
                                           "dnq": 0, "wins": 0, "revenue": [], "tribes": [],
                                           "dnq_seeds": set()})
            a["rank"].append(r["rank"])
            a["score"].append(r["score"])
            a["rel"].append(r["rel"])
            a["paid"].append(r["paid"])
            a["stores"].append(r["stores"])
            a["revenue"].append(r["revenue"])
            a["tribes"] += r["store_tribes"]
            if r["dnq"]:
                a["dnq_seeds"].add(len(a["rel"]) - 1)
            a["dnq"] += r["dnq"]
            a["wins"] += r["rank"] == 1
    table = []
    for name, a in agg.items():
        profit = statistics.mean(a["score"]) - start
        table.append({
            "name": name, "avg_rank": statistics.mean(a["rank"]), "ranks": a["rank"],
            "score": statistics.mean(a["score"]), "rel": statistics.mean(a["rel"]),
            "fit": statistics.mean(r * (k not in a["dnq_seeds"]) for k, r in enumerate(a["rel"])),
            "wins": a["wins"], "dnq": a["dnq"], "paid": statistics.mean(a["paid"]),
            "stores": statistics.mean(a["stores"]), "revenue": statistics.mean(a["revenue"]),
            "roi": profit / start, "profit_per_paid": profit / max(1.0, statistics.mean(a["paid"]) + start * 0.05),
            "tribes_held": {k: a["tribes"].count(k) for k in sorted(set(a["tribes"]))},
        })
    # As the server's classification: any DNQ ranks below every team without one.
    table.sort(key=lambda x: (x["dnq"], -x["rel"], x["avg_rank"]))
    return {"preset": preset, "seeds": seeds, "game": game, "coverage": coverage(load_map(preset)),
            "table": table}


def print_round(res: dict, roster: list[dict]) -> None:
    origin = {r["name"]: r.get("origin", "") for r in roster}
    cov = res["coverage"]
    print(f"\n=== {res['preset']}: {cov['tribes']} triburi, {cov['outposts']} outposturi "
          f"(dupa nr. de triburi: {cov['by_tribes']}), oferta/cerere {cov['supply_vs_demand']}, "
          f"{res['game']} ; seed-uri {res['seeds']}")
    print(f"{'#':>2} {'bot':16s} {'loc med':>7} {'locuri':>16} {'scor mediu':>11} {'vs med':>6} {'ROI':>6} "
          f"{'castig':>6} {'DNQ':>3} {'platit':>8} {'mag':>4}  {'outposturi (nr. triburi: cate)':30s}")
    for i, r in enumerate(res["table"]):
        print(f"{i + 1:2d} {r['name'][:16]:16s} {r['avg_rank']:7.2f} {str(r['ranks']):>16} {r['score']:11,.0f} "
              f"{r['rel']:6.2f} {r['roi']:6.2f} {r['wins']:6d} {r['dnq']:3d} {r['paid']:8,.0f} "
              f"{r['stores']:4.1f}  {r['tribes_held']}  {origin.get(r['name'], '')[:38]}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="spicesim.tournament", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--roster", default=str(TRAINING / "roster.json"))
    p.add_argument("--preset", required=True, help=f"one of {', '.join(PRESETS)} (or any map spec)")
    p.add_argument("--seeds", type=int, default=4)
    p.add_argument("--seed-base", type=int, default=1)
    p.add_argument("--workers", type=int, default=max(1, mp.cpu_count() - 1))
    a = p.parse_args(argv)
    roster = json.loads(Path(a.roster).read_text())
    t0 = time.time()
    res = run_round(roster, a.preset, list(range(a.seed_base, a.seed_base + a.seeds)), a.workers)
    res["roster"] = roster
    print_round(res, roster)
    TRAINING.mkdir(exist_ok=True)
    out = TRAINING / f"{a.preset}.json"
    out.write_text(json.dumps(res, indent=1))
    print(f"\n{time.time() - t0:.0f}s; rezultate in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

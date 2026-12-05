"""Isolated auction ablations. Does not modify bot or training source files."""
import copy
from dataclasses import asdict
import inspect
import json
import multiprocessing as mp
from pathlib import Path
import random
import statistics
import sys
import textwrap

PYBOT = next(parent for parent in Path(__file__).resolve().parents if (parent / "spicebot").is_dir())
sys.path.insert(0, str(PYBOT))
from spicebot.auction import AuctionManager
from spicesim.distributed import source_manifest
from spicesim.engine import GameConfig
from spicesim.evolve import write_json
from spicesim.maps import load_map
from spicesim.match import AgentSpec, run_match

ORIGINAL_CAP = AuctionManager.cap_for


def qualified_guard(manager, need_store, remaining_after, total):
    if not need_store:
        return False
    w = manager.bot.world
    owned = {store.owner for store in w.stores.values() if store.owner}
    unqualified = sum(team not in owned for team in w.participants)
    return remaining_after <= max(2, int(0.12 * total)) or remaining_after + 1 <= 2 * unqualified


def cap_policy(mode):
    source = textwrap.dedent(inspect.getsource(ORIGINAL_CAP))
    if mode == "no_hard_skip":
        source = source.replace("if self.scarcity() < 1.0 and ratio < 0.9:", "if False:")
    elif mode == "qualification_guard":
        source = source.replace("urgent = need_store and remaining_after <= max(2, int(0.12 * total))",
                                "urgent = qualified_guard(self, need_store, remaining_after, total)")
    namespace = dict(ORIGINAL_CAP.__globals__, qualified_guard=qualified_guard)
    exec(compile(source, "<isolated auction policy>", "exec"), namespace)
    base = namespace["cap_for"]
    if mode != "cheap_guard":
        return base

    def cheap_guard(manager, round_):
        cap = base(manager, round_)
        bot = manager.bot
        if cap > 0 or bot.my_stores or round_.high or round_.leader:
            return cap
        w = bot.world
        remaining_after = len(w.stores) - len({r.store_name for r in manager.rounds.values()})
        if not qualified_guard(manager, True, remaining_after, len(w.stores)):
            return cap
        sid = w.store_by_name.get(round_.store_name)
        minimum = int(manager.settings.get("minBid") or 1)
        if (sid is not None and manager.store_value(sid)[0] > minimum
                and bot.balance - manager.reserve_for([sid]) >= minimum):
            return minimum
        return cap
    return cheap_guard


def play(job):
    case, seed, mode, params = job
    AuctionManager.cap_for = cap_policy(mode)
    players = 8 if case == "default8" else 20
    map_spec = "default" if players == 8 else f"tribal:{20261231 + seed}:40"
    specs = [AgentSpec("spice", dict(params), name=f"Clone-{i:02d}") for i in range(players)]
    result = run_match(load_map(map_spec), GameConfig(playing_ticks=50, auction_strategy="SEQUENTIAL"),
                       specs, seed=seed)
    return {"case": case, "seed": seed, "policy": mode, "map_spec": map_spec,
            "players": players, **result.to_json()}


def trace_actual(models, saved):
    """Record cap decisions for the real eight-competitor DNQ, not a clone match."""
    import importlib.util
    from spicebot.bot import Bot
    path = PYBOT / "spicesim/training/evaluations/20261205-default8/runner.py"
    spec = importlib.util.spec_from_file_location("default8_runner", path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    trace = {}
    original_close = Bot.on_round_closed

    def cap(manager, round_):
        result = ORIGINAL_CAP(manager, round_)
        if manager.bot.team_name != "G10-C10-spice":
            return result
        sid = manager.bot.world.store_by_name.get(round_.store_name)
        if sid is None:
            return result
        w = manager.bot.world
        remaining_after = len(w.stores) - len({r.store_name for r in manager.rounds.values()})
        threshold = manager.future_threshold(sid, max(1, manager.max_stores() - len(manager.bot.my_stores)), remaining_after)
        value = manager.store_value(sid)[0]
        urgent = not manager.bot.my_stores and remaining_after <= max(2, int(0.12 * len(w.stores)))
        reason = "positive cap"
        if result == 0:
            if threshold and value < 0.9 * threshold and not urgent and manager.scarcity() < 1:
                reason = "hard skip"
            elif threshold and not urgent and manager.shaded_cap(value, threshold) <= 0:
                reason = "opportunity-cost shading zero"
            else:
                reason = "other zero cap"
        row = trace.setdefault(round_.id, {"round": round_.id, "store": round_.store_name, "max_cap": 0})
        row.update(value=value, threshold=threshold, scarcity=manager.scarcity(),
                   remaining_after=remaining_after, urgent=urgent, last_cap=result, reason=reason)
        row["max_cap"] = max(row["max_cap"], result)
        return result

    def close(bot, round_):
        original_close(bot, round_)
        if bot.team_name == "G10-C10-spice":
            row = trace.setdefault(round_.id, {"round": round_.id, "store": round_.store_name})
            row.update(high=round_.high, leader=round_.leader, my_bid=round_.my_bid,
                       outcome=round_.win_outcome, cash=bot.balance)

    AuctionManager.cap_for = cap
    Bot.on_round_closed = close
    try:
        scenario = {key: value for key, value in saved.items() if key not in ("map", "wall_s", "teams")}
        result = runner.play((scenario, models, asdict(load_map("default"))))
        assert [(t["team"], t["score"]) for t in result["teams"]] == [(t["team"], t["score"]) for t in saved["teams"]]
    finally:
        AuctionManager.cap_for = ORIGINAL_CAP
        Bot.on_round_closed = original_close
    return sorted(trace.values(), key=lambda row: row["round"])


def main():
    out = Path(__file__).parent
    cheap_only = "--cheap-only" in sys.argv
    summary_path = out / ("cheap_guard_summary.json" if cheap_only else "summary.json")
    if summary_path.exists():
        raise FileExistsError("Existing analysis")
    previous = PYBOT / "spicesim/training/evaluations/20261205-default8"
    models = json.loads((previous / "models.json").read_text())
    params = models[0]["params"]
    saved = json.loads((previous / "matches/133.json").read_text())
    if not cheap_only:
        write_json(out / "actual_dnq_trace.json", trace_actual(models, saved))
    modes = ["cheap_guard"] if cheap_only else ["baseline", "no_hard_skip", "qualification_guard"]
    jobs = [(case, seed, mode, params) for seed in range(1001, 1013)
            for case in ("default8", "tribal20") for mode in modes]
    results = []
    with mp.get_context("spawn").Pool(8) as pool:
        for result in pool.imap_unordered(play, jobs, chunksize=1):
            results.append(result)
            write_json(out / "matches" / f"{result['case']}-{result['seed']}-{result['policy']}.json", result)
            if len(results) % 12 == 0:
                print(f"Completed {len(results)}/{len(jobs)} stress matches", flush=True)
    groups = []
    for case in ("default8", "tribal20"):
        for mode in modes:
            games = [row for row in results if row["case"] == case and row["policy"] == mode]
            teams = [team for game in games for team in game["teams"]]
            groups.append({"case": case, "policy": mode, "matches": len(games), "team_games": len(teams),
                           "dnq": sum(team["dnq"] for team in teams),
                           "games_with_dnq": sum(any(t["dnq"] for t in game["teams"]) for game in games),
                           "mean_net_worth": statistics.mean(team["score"] for team in teams),
                           "mean_auction_paid": statistics.mean(team["paid_auction"] for team in teams)})
    summary = {"experiment": "8 or 20 identical G10-C10 policies; 12 seeds per case; 50 ticks; sequential",
               "purpose": "synchronization stress test, not a representative league or model search",
               "prototype": "qualification urgency if remaining current+future outposts <= 2 * zero-store teams",
               "source_sha256": source_manifest(), "frozen_params": params, "groups": groups}
    write_json(summary_path, summary)
    for row in groups:
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()

"""Measure repeated auction-event evaluation without HTTP or simulated time."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import time

from spicebot.bot import Bot
from spicebot.config import Settings, load_model

from .engine import Engine, GameConfig
from .maps import REPO, load_map


def benchmark(profile: Path, repeats: int = 2000) -> dict:
    settings = load_model(profile)
    engine = Engine(GameConfig(playing_ticks=500), load_map("tribal:1002847:40"), ["Us", "Other"], 7)
    engine.start_auction(round(time.time() * 1000))
    result = {"repeats": repeats, "units": "microseconds", "map": "tribal:1002847:40",
              "scope": "auction event plus economic cap; excludes HTTP and network delay"}
    for enabled in (False, True):
        bot = Bot(Settings(server="sim://", api_key="benchmark", **settings))
        bot.settings.auction_sniping = enabled
        bot.team_name, bot.phase, bot.balance = "Us", "AUCTION", 100000
        bot.world.load_state(engine.game_state("Us"), "Us")
        bot.world.load_suppliers(engine.suppliers_view())
        event = engine._auction_event(engine.open_rounds()[0], "OPEN")
        bot.auction.on_event(event, time.time())
        round_ = bot.auction.open_rounds()[0]
        bot.auction.cap_for(round_)
        samples = []
        for i in range(repeats):
            event["currentHighBid"], event["currentLeader"] = i, "Other"
            start = time.perf_counter_ns()
            bot.auction.on_event(event, time.time())
            bot.auction.cap_for(round_)
            samples.append((time.perf_counter_ns() - start) / 1000)
        result["sniper" if enabled else "legacy"] = {
            "median": statistics.median(samples), "p95": sorted(samples)[int(0.95 * (repeats - 1))]}
    result["median_speedup"] = result["legacy"]["median"] / result["sniper"]["median"]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=REPO / "pybot/models/final.json")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    result = benchmark(args.profile)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Extract accepted lead changes and bot rejections from a captured LAN match.

python -m spicesim.analyze_auctions --server-log ../game-server.log \
    --bot-logs logs/final-bots-20261205-202812-et0fq6vh --out auction-analysis.json
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re


def seconds(timestamp: str) -> float:
    hours, minutes, remainder = timestamp.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(remainder)


def analyze(server_log: Path, bot_logs: Path) -> dict:
    bids, closes, caps = defaultdict(list), {}, defaultdict(list)
    bots, round_ids = {}, set()
    for path in sorted(bot_logs.glob("bot-*.log")):
        text = path.read_text(encoding="utf-8")
        for rid, cap in re.findall(r"round (\d+) open: .* cap=([\d,]+)", text):
            caps[int(rid)].append(int(cap.replace(",", "")))
            round_ids.add(int(rid))
        ticks = re.findall(r"spicebot.trade: t=(\d+)", text)
        bots[path.name] = {
            "accepted_bids": len(re.findall(r"spicebot.auction: bid .*\(.*s left\)", text)),
            "rejections": dict(Counter(re.findall(r"rejected: \d+ (\S+)", text))),
            "stores_won": text.count("*** WON ***"),
            "last_playing_tick": int(ticks[-1]) if ticks else None,
        }
    if not round_ids:
        raise ValueError("bot logs contain no auction rounds")
    for line in server_log.read_text(encoding="utf-8").splitlines():
        match = re.search(r"^(\S+) \[game=(\d+) .*?team=(\S+) request=", line)
        if not match:
            continue
        timestamp, game, team = match.groups()
        bid = re.search(r"bid placed: round=(\d+) amount=(\d+)", line)
        if bid and int(bid[1]) in round_ids:
            bids[int(bid[1])].append({"time": timestamp, "game": int(game),
                                      "team": team, "amount": int(bid[2])})
        close = re.search(r"auction round (\d+) closing: store=(.*?) winner=(\S+) bid=(\d+)", line)
        if close and int(close[1]) in round_ids:
            closes[int(close[1])] = {"time": timestamp, "store": close[2],
                                      "winner": close[3], "amount": int(close[4])}
    transitions = []
    for rid, rows in bids.items():
        for before, after in zip(rows, rows[1:]):
            if before["team"].startswith("OurTeam") and after["team"].startswith("RivalTeam"):
                transitions.append({"round": rid, "our_bid": before, "rival_bid": after,
                                    "initial_max_our_cap": max(caps[rid]),
                                    "above_initial_caps": after["amount"] > max(caps[rid]),
                                    "close": closes.get(rid)})
    wins = Counter(row["winner"].split("-")[0] for row in closes.values())
    final_delays = defaultdict(list)
    for rid, close in closes.items():
        if bids[rid]:
            last = bids[rid][-1]
            final_delays[last["team"].split("-")[0]].append(
                round(seconds(close["time"]) - seconds(last["time"]), 3))
    return {"server_log": str(server_log.resolve()), "bot_logs": str(bot_logs.resolve()),
            "rounds": len(round_ids), "wins": dict(wins), "bots": bots,
            "accepted_bids": dict(Counter(b["team"].split("-")[0] for rows in bids.values() for b in rows)),
            "rival_overtakes": transitions,
            "our_responses_after_rival_bid": sum(a["team"].startswith("RivalTeam")
                                                   and b["team"].startswith("OurTeam")
                                                   for rows in bids.values() for a, b in zip(rows, rows[1:])),
            "last_accepted_bid_seconds_before_close": dict(final_delays),
            "limitations": ["Closure logs can lag the actual deadline by one server poll.",
                              "Announced opening caps can change with newly discovered map data.",
                              "Opponent private strategy and exact send times are unknown."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-log", type=Path, required=True)
    parser.add_argument("--bot-logs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    result = analyze(args.server_log, args.bot_logs)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{len(result['rival_overtakes'])} rival overtakes; "
          f"{sum(row['above_initial_caps'] for row in result['rival_overtakes'])} above opening caps; "
          f"{result['our_responses_after_rival_bid']} accepted responses")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

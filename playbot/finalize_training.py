#!/usr/bin/env python3
"""Export measured finalists, per-player metrics and the live-training report."""

from __future__ import annotations

import csv
from dataclasses import asdict
import json
from pathlib import Path
import re

if __package__:
    from .arena_manager import RESULTS_DIR, REPO_ROOT
    from .bot_evo import Genome
    from .continue_training import fingerprint, update_report
else:
    from arena_manager import RESULTS_DIR, REPO_ROOT
    from bot_evo import Genome
    from continue_training import fingerprint, update_report


def enrich(summary: dict) -> None:
    for row in summary["standings"]:
        path = REPO_ROOT / ".codex" / "training-logs" / summary["match_name"] / (row["teamName"].replace(" ", "_") + ".log")
        if not path.exists():
            # Private logs are intentionally untracked; retain archived metrics
            # when regenerating exports from a clean checkout.
            row.setdefault("genome_id", fingerprint(Genome(**row["genome"])))
            continue
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        bids = {}
        for line in text.splitlines():
            found = re.search(r"Bid round=\d+ amount=(\d+) store=(.+)$", line)
            if found:
                bids[found[2]] = int(found[1])
            found = re.search(r"\bbid store=(.*?) amount=(\d+)", line, re.IGNORECASE)
            if found:
                bids[found[1]] = int(found[2])
        owned = [s["storeName"] for s in summary["stores"] if s["ownerTeamName"] == row["teamName"]]
        cost = sum(bids.get(name, 0) for name in owned)
        initial = summary["settings"]["startingBalance"]
        row.update(auction_cost=cost, auction_cost_complete=all(name in bids for name in owned),
                   net_gain=row["finalScore"] - initial,
                   net_supply_spend=initial + row["totalRevenue"] - row["balance"] - cost,
                   gain_per_outpost=(row["finalScore"] - initial) / len(owned) if owned else None,
                   request_errors=len(re.findall(r"HTTP [45]\d\d", text)),
                   crashed="Traceback (most recent call last)" in text,
                   genome_id=fingerprint(Genome(**row["genome"])))


def finalize(require_complete: bool = True) -> dict:
    paths = sorted(RESULTS_DIR.glob("Continue-G*/summary.json"), key=lambda p: int(p.parent.name.split('-')[1][1:]))
    summaries = [json.loads(path.read_text()) for path in paths]
    if require_complete and len(summaries) < 6:
        raise ValueError("Five evolution rounds plus the G4 baseline must finish before final selection")
    if not summaries:
        raise ValueError("No completed training match is available")
    final = summaries[-1]
    if require_complete and not (final["settings"]["playingTicks"] == 500
                                 and final["settings"]["tickIntervalMs"] == 2000
                                 and final["settings"]["auctionRoundDurationSeconds"] == 10):
        raise ValueError("The final 500-tick/2000ms/10-second auction validation is incomplete")
    for path, summary in zip(paths, summaries):
        enrich(summary)
        path.write_text(json.dumps(summary, indent=2) + "\n")
    model_dir = Path(__file__).resolve().parent / "trained_models"
    (model_dir / "round-winners").mkdir(parents=True, exist_ok=True)
    for summary in summaries:
        winner = max((r for r in summary["standings"] if not r["crashed"]), key=lambda r: r["finalScore"])
        generation = summary["match_name"].split("-")[1].lower()
        (model_dir / "round-winners" / f"{generation}.json").write_text(json.dumps(asdict(Genome(**winner["genome"])), indent=2) + "\n")
    long = [s for s in summaries if s["settings"]["playingTicks"] >= 500]
    if not long:
        raise ValueError("At least one long-horizon match is required")
    final = long[-1]
    champion = max((r for r in final["standings"] if not r["crashed"]), key=lambda r: r["finalScore"])
    champion_genome = asdict(Genome(**champion["genome"]))
    (model_dir / "champion.json").write_text(json.dumps(champion_genome, indent=2) + "\n")
    directory = model_dir / "finalists" / final["match_name"]
    directory.mkdir(parents=True, exist_ok=True)
    manifest = []
    for index, row in enumerate(final["standings"], 1):
        filename = f"{index:02d}-{row['profile']}.json"
        (directory / filename).write_text(json.dumps(asdict(Genome(**row["genome"])), indent=2) + "\n")
        manifest.append({"team": row["teamName"], "profile": row["profile"], "model": (directory / filename).relative_to(model_dir).as_posix(),
                         "score": row["finalScore"], "genome_id": row["genome_id"]})
    (model_dir / "lineup.json").write_text(json.dumps(manifest, indent=2) + "\n")
    selection = {"status": "complete" if require_complete else "training-in-progress",
                 "source_checkpoint": "ivan@ab80d47", "branch": "luca", "matches": len(summaries),
                 "evolution_rounds": max(0, len(summaries) - 1), "game_id": final["game_id"],
                 "ticks": final["settings"]["playingTicks"], "profile": champion["profile"],
                 "tick_interval_ms": final["settings"]["tickIntervalMs"],
                 "auction_seconds": final["settings"]["auctionRoundDurationSeconds"],
                 "score": champion["finalScore"], "net_gain": champion["net_gain"],
                 "genome_id": champion["genome_id"],
                 "selection_rule": "Highest non-crashed final net worth in the latest long-horizon server match",
                 "limitations": "Different maps and auction allocations; a win is not proof of universal superiority."}
    (model_dir / "selection.json").write_text(json.dumps(selection, indent=2) + "\n")
    with (RESULTS_DIR / "player-results.csv").open("w", newline="", encoding="utf-8") as file:
        fields = ["match", "game_id", "ticks", "team", "profile", "family", "genome_id", "rank", "score", "net_gain",
                  "outposts", "auction_cost", "auction_cost_complete", "net_supply_spend", "revenue", "request_errors", "crashed"]
        writer = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for summary in summaries:
            for row in summary["standings"]:
                writer.writerow(dict(zip(fields, [summary["match_name"], summary["game_id"], summary["settings"]["playingTicks"],
                    row["teamName"], row["profile"], row["genome"]["family"], row["genome_id"], row["rank"], row["finalScore"],
                    row["net_gain"], row["ownedStores"], row["auction_cost"], row["auction_cost_complete"], row["net_supply_spend"],
                    row["totalRevenue"], row["request_errors"], row["crashed"]])))
    update_report()
    report_path = RESULTS_DIR / "REPORT.md"
    report = report_path.read_text()
    report += (f"\n## Selected long-horizon profile\n\n**{champion['profile']}**, game **{final['game_id']}**, "
               f"**{final['settings']['playingTicks']} ticks**: score **{champion['finalScore']:,}**, "
               f"net gain **{champion['net_gain']:,}**, {champion['ownedStores']} outposts.\n\n"
               "The [champion model](../../trained_models/champion.json) and [20-model lineup](../../trained_models/lineup.json) "
               "can be run with the standalone trained bot or finalist launcher. "
               "[player-results.csv](player-results.csv) contains all player evaluations.\n\n"
               "Auction-cost estimates use the owner's last accepted bid for each awarded store; the completeness flag checks log coverage. "
               "A fallback to an earlier bid can make this estimate differ from the actual payment. Raw server scores remain the fitness measure.\n\n"
               "## Iterations\n\n"
               "1. G5: auction discipline, selection thresholds and working-capital reservation.\n"
               "2. G6: shorter contract cycles, supply markups and replenishment targets; 500-tick evaluation.\n"
               "3. G7: price/rating planning and inventory-only buffering on duopolies.\n"
               "4. G8: endgame liquidation, supplier scarcity and capital use with triple intersections.\n"
               "5. G9: recombination and mutations of the best measured parents; 1000-tick mixed-map evaluation.\n")
    report += "6. G10: restored contest timing, wider sniping windows and a fresh mixed-intersection map; 500 ticks at 2000 ms, 10-second auctions.\n"
    report += ("\n## Descendants versus retained parents\n\n"
               "Both groups compete in the same live match. Store assignments and opponent interactions still vary. "
               "A retained parent can win a generation; evolution does not guarantee a monotonic improvement.\n\n"
               "| Match | Best retained parent | Best new descendant | Descendant advantage |\n"
               "|---|---:|---:|---:|\n")
    for summary in summaries:
        rows = [r for r in summary["standings"] if r["genome"]["family"] == "evo" and not r["crashed"]]
        parents = [r for r in rows if r["profile"].endswith("-elite")]
        children = [r for r in rows if not r["profile"].endswith("-elite")]
        if parents and children:
            parent_score = max(r["finalScore"] for r in parents)
            child_score = max(r["finalScore"] for r in children)
            report += f"| {summary['match_name']} | {parent_score:,} | {child_score:,} | {(child_score / parent_score - 1):+.1%} |\n"
    report += ("\nG5's crowded-map winner was the V3 control. G6 introduced explicit short contract cycles after that result; "
               "the winning 500-tick candidate used 8-tick contracts. G8 retained the previous pricing/rating parent. "
               "G9's 1000-tick winner also used 8-tick contracts, no jump bidding and no proactive supplier markup. "
               "A markup cap is inactive when proactive markup is disabled, so it cannot explain that win.\n")
    report += "\n## Final match controls\n\n| Profile | Final score | Outposts |\n|---|---:|---:|\n"
    for row in final["standings"]:
        if row is champion or row["genome"]["family"] in {"v3", "v4"}:
            report += f"| {row['profile']} | {row['finalScore']:,} | {row['ownedStores']} |\n"
    report += ("\nA control without outposts measures an auction failure, not its trading policy. "
               "The selected profile is the best observed under this final map, lineup and timing, not a universal optimum.\n")
    report += ("\n## Changed maps\n\nEvery map has 40 outposts. Single/double/triple counts refer to geometric tribe membership; "
               "the duopoly map has two outposts per tribe.\n\n"
               "| Round | Map archive | Tribes | Single | Double | Triple | Supply factor |\n"
               "|---|---|---:|---:|---:|---:|---:|\n")
    for generation, plan in enumerate(json.loads((RESULTS_DIR / "map-plan.json").read_text()), 5):
        coverage = plan["coverage"]
        report += (f"| G{generation} | [{plan['kind']}](maps/{Path(plan['archive']).name}) | {plan['tribes']} | "
                   f"{coverage['single']} | {coverage['double']} | {coverage['triple']} | {plan['supply_factor']} |\n")
    report_path.write_text(report)
    return selection


if __name__ == "__main__":
    print(json.dumps(finalize(), indent=2))

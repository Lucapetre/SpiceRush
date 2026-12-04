#!/usr/bin/env python3
"""Live server arena helper: setup 20 teams + 40-outpost map, run live matches, record results."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import mimetypes
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PLAYBOT_DIR = Path(__file__).resolve().parent
REPO_ROOT = PLAYBOT_DIR.parent
ROSTER_PATH = REPO_ROOT / ".codex" / "twenty-bots.json"
DEFAULT_MAP_ZIP = REPO_ROOT / "maps" / "random-forty-outposts-seed-42.zip"
RESULTS_DIR = PLAYBOT_DIR / "training_runs" / "continuation"

SEEDED_KEYS = {
    "Team Alpha": "alpha-key-0000000100000000000000",
    "Team Beta": "beta-key-00000000200000000000000",
    "Team Gamma": "gamma-key-0000000300000000000000",
    "Team Delta": "delta-key-0000000400000000000000",
    "Team Epsilon": "epsilon-key-00000050000000000000",
    "Team Zeta": "zeta-key-00000006000000000000000",
    "Team Eta": "eta-key-000000007000000000000000",
    "Team Theta": "theta-key-0000000800000000000000",
}

EXTRA_TEAM_NAMES = [
    "Team Iota",
    "Team Kappa",
    "Team Lambda",
    "Team Mu",
    "Team Nu",
    "Team Xi",
    "Team Omicron",
    "Team Pi",
    "Team Rho",
    "Team Sigma",
    "Team Tau",
    "Team Upsilon",
]


def admin_request(server: str, secret: str, method: str, path: str, body: dict | None = None) -> object:
    headers = {"X-Admin-Secret": secret, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(server.rstrip("/") + path, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=15) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc


def upload_map(server: str, secret: str, zip_path: Path) -> int:
    from zipfile import ZipFile
    with ZipFile(zip_path) as archive:
        wanted = json.loads(archive.read("map.yaml"))["name"]
    maps = admin_request(server, secret, "GET", "/admin/maps")
    for m in maps:
        if wanted == m["name"]:
            return int(m["id"])

    boundary = f"----SpiceRushBoundary{uuid.uuid4().hex}"
    content = zip_path.read_bytes()
    ctype = mimetypes.guess_type(str(zip_path))[0] or "application/zip"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{zip_path.name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")

    req = Request(
        server.rstrip("/") + "/admin/map/upload",
        data=body,
        headers={
            "X-Admin-Secret": secret,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=20) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return int(res["mapId"])
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"POST /admin/map/upload -> HTTP {exc.code}: {detail}") from exc


def ensure_twenty_teams(server: str, secret: str) -> list[dict]:
    existing = {t["name"]: t for t in admin_request(server, secret, "GET", "/admin/teams")}
    roster_by_name: dict[str, dict] = {}
    if ROSTER_PATH.exists():
        saved = json.loads(ROSTER_PATH.read_text(encoding="utf-8"))
        for item in saved.get("teams", []):
            roster_by_name[item["name"]] = item

    for name, key in SEEDED_KEYS.items():
        if name in existing:
            roster_by_name[name] = {"id": existing[name]["id"], "name": name, "apiKey": key}

    missing = [name for name in EXTRA_TEAM_NAMES if name not in existing]
    if missing:
        created = admin_request(server, secret, "POST", "/admin/teams/named-bulk", {"names": missing})
        for item in created:
            roster_by_name[item["name"]] = {
                "id": item["id"],
                "name": item["name"],
                "apiKey": item["apiKey"],
            }

    ordered_names = list(SEEDED_KEYS.keys()) + EXTRA_TEAM_NAMES
    teams = []
    for name in ordered_names:
        if name not in roster_by_name or not roster_by_name[name].get("apiKey"):
            raise RuntimeError(f"Missing saved credential for {name}; refusing to reset an existing key")
        else:
            roster_by_name[name]["id"] = existing.get(name, roster_by_name[name])["id"]
        teams.append(roster_by_name[name])

    ROSTER_PATH.parent.mkdir(parents=True, exist_ok=True)
    ROSTER_PATH.write_text(json.dumps({"server": server, "teams": teams}, indent=2) + "\n", encoding="utf-8")
    ROSTER_PATH.chmod(0o600)
    return teams


def setup_only(server: str, secret: str) -> tuple[int, list[dict]]:
    map_id = upload_map(server, secret, DEFAULT_MAP_ZIP)
    teams = ensure_twenty_teams(server, secret)
    print(f"Ready: mapId={map_id}, teams={len(teams)}, roster={ROSTER_PATH}", flush=True)
    return map_id, teams


def run_live_match(
    server: str,
    secret: str,
    match_name: str,
    genomes: list,
    *,
    playing_ticks: int = 500,
    tick_interval_ms: int = 2000,
    auction_seconds: int = 10,
    starting_balance: int = 100_000,
    map_id: int | None = None,
    teams: list[dict] | None = None,
) -> dict:
    if len(genomes) != 20:
        raise ValueError(f"Expected 20 genomes, got {len(genomes)}")

    if map_id is None:
        map_id = upload_map(server, secret, DEFAULT_MAP_ZIP)
    if teams is None:
        teams = ensure_twenty_teams(server, secret)
    team_ids = [t["id"] for t in teams]

    status = admin_request(server, secret, "GET", "/admin/status")
    if status.get("phase") in {"AUCTION", "PLAYING"}:
        raise RuntimeError("Another live match is running; refusing to reset it")

    init_resp = admin_request(
        server,
        secret,
        "POST",
        "/admin/game/init",
        {
            "name": match_name,
            "competitionLabel": "Intensive-Training-20",
            "tickIntervalMs": tick_interval_ms,
            "playingTicks": playing_ticks,
            "auctionRoundDurationSeconds": auction_seconds,
            "startingBalance": starting_balance,
            "participatingTeamIds": team_ids,
            "mapId": map_id,
            "auctionStrategy": "SEQUENTIAL",
        },
    )
    game_id = int(init_resp["gameId"])
    admin_request(server, secret, "POST", f"/admin/game/{game_id}/publish")
    print(f"Published game id={game_id} ({match_name}): auction={auction_seconds}s/outpost, tick={tick_interval_ms}ms, playingTicks={playing_ticks}", flush=True)
    print(f"Spectate at: {server}/player/index.html (Spectator key: spectator00000000000000000000000)", flush=True)

    match_dir = RESULTS_DIR / match_name
    logs_dir = REPO_ROOT / ".codex" / "training-logs" / match_name
    logs_dir.mkdir(parents=True, exist_ok=True)
    match_dir.mkdir(parents=True, exist_ok=True)
    (match_dir / "lineup.json").write_text(json.dumps([
        {"team": t["name"], "team_id": t["id"], "genome": asdict(g)} for t, g in zip(teams, genomes)
    ], indent=2) + "\n", encoding="utf-8")
    (match_dir / "sources.json").write_text(json.dumps({
        filename: hashlib.sha256((PLAYBOT_DIR / filename).read_bytes()).hexdigest()
        for filename in ("bot_evo.py", "strategy_common.py", "bot_v2.py", "bot_v3.py", "bot_v4.py")
    }, indent=2) + "\n", encoding="utf-8")

    processes: list[tuple[dict, dict, subprocess.Popen, object]] = []
    try:
        for team, genome in zip(teams, genomes):
            g_dict = asdict(genome)
            log_file = (logs_dir / f"{team['name'].replace(' ', '_')}.log").open("w", encoding="utf-8")
            cmd = [
                sys.executable,
                "-u",
                str(PLAYBOT_DIR / "bot_evo.py"),
                "--server",
                server,
                "--api-key",
                team["apiKey"],
                "--playing-ticks",
                str(playing_ticks),
                "--genome-json",
                json.dumps(g_dict),
                "--log-level",
                "info",
            ]
            proc = subprocess.Popen(cmd, stdout=log_file, stderr=subprocess.STDOUT, text=True)
            processes.append((team, g_dict, proc, log_file))

        # Wait for all 20 teams to connect via SSE in the lobby
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            failed = [(team["name"], proc.returncode) for team, _, proc, _ in processes if proc.poll() is not None]
            if failed:
                raise RuntimeError(f"Bots exited before the match: {failed}; see {logs_dir}")
            lobby = admin_request(server, secret, "GET", "/admin/lobby")
            connected = sum(1 for t in lobby.get("teams", []) if t.get("connected") and t["id"] in team_ids)
            if connected >= 20:
                print("All 20 bots connected (ready)!", flush=True)
                break
            time.sleep(0.5)
        else:
            lobby = admin_request(server, secret, "GET", "/admin/lobby")
            connected = sum(1 for t in lobby.get("teams", []) if t.get("connected"))
            raise RuntimeError(f"Only {connected}/20 bots connected; auction was not started")

        admin_request(server, secret, "POST", f"/admin/game/{game_id}/start-auction")
        print(f"Auction started for game {game_id}!", flush=True)

        last_reported = None
        finished_by = time.monotonic() + 40 * auction_seconds + playing_ticks * tick_interval_ms / 1000 + 180
        while True:
            g_status = admin_request(server, secret, "GET", f"/admin/game/{game_id}/status")
            phase = g_status.get("status")
            tick = g_status.get("currentTick")
            if phase in {"AUCTION", "PLAYING"}:
                live = admin_request(server, secret, "GET", "/admin/status")
                if live.get("gameId") != game_id:
                    raise RuntimeError("Another game became active during training")
                tick = live.get("tick", tick)
            state_tag = (phase, tick // 10 if phase == "PLAYING" else 0)
            if state_tag != last_reported:
                print(f"  [{match_name}] status={phase} tick={tick}/{playing_ticks}", flush=True)
                last_reported = state_tag
            if phase in ("FINISHED", "CANCELLED"):
                break
            if time.monotonic() > finished_by:
                raise RuntimeError(f"Live match {game_id} exceeded its expected duration; leaving it available on server")
            time.sleep(1.0)

        # Give child bots a brief window to receive FINISHED and exit cleanly
        if phase != "FINISHED":
            raise RuntimeError(f"Match {game_id} was cancelled; it is not a completed training evaluation")
        exit_deadline = time.monotonic() + 6
        for _, _, proc, _ in processes:
            remaining = max(0.0, exit_deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                proc.terminate()

        results = admin_request(server, secret, "GET", f"/admin/game/{game_id}/results")
        genome_by_team = {t["name"]: g for t, g in zip(teams, genomes)}

        print(f"\n=== RESULTS: {match_name} (gameId={game_id}) ===", flush=True)
        print(f"{'Rank':>4}  {'Team':<14} {'Bot Profile':<28} {'Score':>8} {'Balance':>8} {'Revenue':>8} {'InvVal':>7} {'RefVal':>7} {'Stores':>6}")
        enriched_standings = []
        for row in results["standings"]:
            g = genome_by_team.get(row["teamName"])
            profile_name = g.name if g else "Unknown"
            bids = {}
            log_path = logs_dir / f"{row['teamName'].replace(' ', '_')}.log"
            log_text = log_path.read_text(encoding="utf-8")
            for line in log_text.splitlines():
                normal = re.search(r"Bid round=\d+ amount=(\d+) store=(.+)$", line)
                if normal:
                    bids[normal[2]] = int(normal[1])
                evolved = re.search(r"\bbid store=(.*?) amount=(\d+)", line, re.IGNORECASE)
                if evolved:
                    bids[evolved[1]] = int(evolved[2])
            owned = [s["storeName"] for s in results["stores"] if s["ownerTeamName"] == row["teamName"]]
            auction_cost = sum(bids.get(name, 0) for name in owned)
            enriched_standings.append({**row, "profile": profile_name, "genome": asdict(g) if g else None,
                "auction_cost": auction_cost, "auction_cost_complete": all(name in bids for name in owned),
                "net_gain": row["finalScore"] - starting_balance,
                "net_supply_spend": starting_balance + row["totalRevenue"] - row["balance"] - auction_cost,
                "gain_per_outpost": (row["finalScore"] - starting_balance) / row["ownedStores"] if row["ownedStores"] else None,
                "request_errors": len(re.findall(r"HTTP [45]\d\d", log_text)),
                "crashed": "Traceback (most recent call last)" in log_text})
            print(
                f"{row['rank']:>4}  {row['teamName']:<14} {profile_name:<28} "
                f"{row['finalScore']:>8} {row['balance']:>8} {row['totalRevenue']:>8} "
                f"{row['inventoryValue']:>7} {row['contractRefundValue']:>7} {row['ownedStores']:>6}"
            )

        summary = {
            "match_name": match_name,
            "game_id": game_id,
            "map_id": map_id,
            "settings": {
                "tickIntervalMs": tick_interval_ms,
                "auctionRoundDurationSeconds": auction_seconds,
                "playingTicks": playing_ticks,
                "startingBalance": starting_balance,
            },
            "standings": enriched_standings,
            "stores": results["stores"],
            "suppliers": results["suppliers"],
        }
        (match_dir / "raw-results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        (match_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        return summary
    finally:
        for _, _, proc, log_file in processes:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
            log_file.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--server", default="http://localhost:8080")
    p.add_argument("--secret", default="changeme-local")
    p.add_argument("--setup-only", action="store_true")
    p.add_argument("--run-gen", type=int, choices=range(1, 5), help="Run imported checkpoint N (1..4); use continue_training.py for evolution")
    p.add_argument("--match-name", default=None)
    args = p.parse_args()
    if args.setup_only:
        setup_only(args.server, args.secret)
    elif args.run_gen is not None:
        if __package__:
            from . import generations
        else:
            import generations
        fn = getattr(generations, f"gen{args.run_gen}_lineup")
        name = args.match_name or f"Match-{args.run_gen}-Gen{args.run_gen}"
        run_live_match(args.server, args.secret, name, fn())

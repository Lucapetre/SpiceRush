#!/usr/bin/env python3
"""Start a LAN-accessible SpiceRush game server for two teams (up to 10 bots each, 20 max)."""

from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime, timezone
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
import uuid
from zipfile import ZipFile

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
GAME_SERVER_DIR = REPO_ROOT / "game-server"
DEFAULT_STATE_DIR = SCRIPT_DIR / ".state"
SPECTATOR_KEY = "spectator00000000000000000000000"

# Bypass any HTTP(S)_PROXY env vars when talking to the local server.
_NO_PROXY_OPENER = build_opener(ProxyHandler({}))


def is_loopback_bind(bind: str) -> bool:
    low = bind.strip().lower()
    if low in {"localhost", "::1", "[::1]"}:
        return True
    try:
        return ipaddress.ip_address(low.strip("[]")).is_loopback
    except ValueError:
        return False


def ensure_port_available(bind: str, port: int) -> None:
    """Fail fast if another process is already listening on the target port."""
    probe_hosts = ["127.0.0.1"]
    if bind not in {"0.0.0.0", "::", "*"} and not is_loopback_bind(bind):
        probe_hosts.append(bind.strip("[]"))

    for host in probe_hosts:
        try:
            with socket.create_connection((host, port), timeout=0.3):
                raise RuntimeError(f"Port {port} is already in use (connection accepted on {host}:{port}).")
        except OSError:
            pass

    bind_host = "0.0.0.0" if bind.strip() in {"", "*"} else bind.strip("[]")
    try:
        infos = socket.getaddrinfo(bind_host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        infos = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (bind_host, port))]

    family, socktype, proto, _, sockaddr = infos[0]
    with socket.socket(family, socktype, proto) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(sockaddr)
        except OSError as exc:
            raise RuntimeError(f"Port {port} on {bind_host} is already in use ({exc}).") from exc


def detect_lan_ip() -> str:
    """Best-effort detection of the host's LAN IPv4 address."""
    for target in (("8.8.8.8", 80), ("192.0.2.1", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(target)
            ip = sock.getsockname()[0]
            if ip and not ipaddress.ip_address(ip).is_loopback:
                return ip
        except OSError:
            pass
        finally:
            sock.close()

    try:
        out = subprocess.check_output(["hostname", "-I"], text=True, stderr=subprocess.DEVNULL, timeout=2)
        for token in out.split():
            try:
                addr = ipaddress.ip_address(token)
                if addr.version == 4 and not addr.is_loopback and not addr.is_link_local:
                    return token
            except ValueError:
                continue
    except (OSError, subprocess.SubprocessError):
        pass

    return "<YOUR_LAN_IP>"


def http_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict | None = None,
    timeout: float = 15.0,
) -> tuple[int, object]:
    req_headers = {"Accept": "application/json", **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=req_headers, method=method)
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read()
            if not raw:
                return resp.status, None
            text = raw.decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(text)
            except json.JSONDecodeError:
                return resp.status, text
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {url} -> HTTP {exc.code}: {detail}") from exc


def admin_request(server: str, secret: str, method: str, path: str, body: dict | None = None) -> object:
    _, payload = http_json(
        server.rstrip("/") + path,
        method=method,
        headers={"X-Admin-Secret": secret},
        body=body,
    )
    return payload


def read_map_name(zip_path: Path) -> str:
    """Read map name from map.yaml inside a map ZIP (supports JSON or plain YAML)."""
    with ZipFile(zip_path) as archive:
        raw = archive.read("map.yaml").decode("utf-8").strip()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("name"), str) and parsed["name"].strip():
            return parsed["name"].strip()
    except json.JSONDecodeError:
        pass

    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.match(r'^name\s*:\s*(.+?)\s*$', stripped)
        if match:
            val = match.group(1).strip()
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                val = val[1:-1]
            if val.strip():
                return val.strip()
    raise ValueError(f"Could not read map name from {zip_path}:map.yaml")


def upload_map(server: str, secret: str, zip_path: Path) -> int:
    wanted = read_map_name(zip_path)
    maps = admin_request(server, secret, "GET", "/admin/maps") or []
    for item in maps:
        if item.get("name") == wanted:
            return int(item["id"])

    boundary = f"----SpiceRushLanBoundary{uuid.uuid4().hex}"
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
        with _NO_PROXY_OPENER.open(req, timeout=30) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            return int(res["mapId"])
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"POST /admin/map/upload -> HTTP {exc.code}: {detail}") from exc


def tail_lines(path: Path, count: int = 40) -> str:
    if not path.exists():
        return "(server.log does not exist)"
    lines = deque(maxlen=count)
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            lines.append(line.rstrip("\n"))
    return "\n".join(lines)


def write_secure_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def start_spring_boot(
    bind: str,
    port: int,
    secret: str,
    log_path: Path,
    verbose: bool,
    offline: bool,
) -> tuple[subprocess.Popen[str], threading.Thread | None, object]:
    spring_args = (
        f"--server.address={bind} "
        f"--server.port={port} "
        f"--management.server.port={port} "
        f"--admin.secret={secret} "
        "--spring.devtools.restart.enabled=false "
        "--spring.devtools.livereload.enabled=false"
    )
    cmd = ["mvn"]
    if offline:
        cmd.append("-o")
    cmd.extend([
        "spring-boot:run",
        "-Dspring-boot.run.profiles=local",
        f"-Dspring-boot.run.arguments={spring_args}",
    ])

    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = log_path.open("w", encoding="utf-8")

    popen_kwargs: dict = {
        "cwd": str(GAME_SERVER_DIR),
        "text": True,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True

    if verbose:
        popen_kwargs["stdout"] = subprocess.PIPE
        popen_kwargs["stderr"] = subprocess.STDOUT
        proc = subprocess.Popen(cmd, **popen_kwargs)

        def _tee() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    log_file.write(line)
                    log_file.flush()
                    sys.stdout.write(f"[server] {line}")
                    sys.stdout.flush()
            except ValueError:
                pass

        tee_thread = threading.Thread(target=_tee, name="server-log-tee", daemon=True)
        tee_thread.start()
        return proc, tee_thread, log_file

    popen_kwargs["stdout"] = log_file
    popen_kwargs["stderr"] = subprocess.STDOUT
    proc = subprocess.Popen(cmd, **popen_kwargs)
    return proc, None, log_file


def stop_process_group(proc: subprocess.Popen[str], timeout_s: float = 8.0) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
    except ProcessLookupError:
        return

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.1)

    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


def wait_for_health(local_url: str, proc: subprocess.Popen[str], log_path: Path, timeout_s: float = 120.0) -> None:
    health_url = local_url.rstrip("/") + "/health"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            raise RuntimeError(
                f"Game server exited prematurely with code {rc}.\n"
                f"Last 40 lines of {log_path}:\n{tail_lines(log_path, 40)}"
            )
        try:
            status, body = http_json(health_url, timeout=2.0)
            if status == 200 and (
                (isinstance(body, dict) and body.get("status") == "UP")
                or (isinstance(body, str) and "UP" in body)
            ):
                return
        except (OSError, URLError, RuntimeError):
            pass
        time.sleep(0.5)

    raise RuntimeError(
        f"Timed out after {timeout_s:.0f}s waiting for {health_url}.\n"
        f"Last 40 lines of {log_path}:\n{tail_lines(log_path, 40)}"
    )


def create_and_publish_game(
    local_url: str,
    secret: str,
    *,
    match_name: str,
    competition_label: str,
    tick_ms: int,
    playing_ticks: int,
    auction_seconds: int,
    starting_balance: int,
    participating_team_ids: list[int],
    map_id: int,
) -> int:
    init_resp = admin_request(
        local_url,
        secret,
        "POST",
        "/admin/game/init",
        {
            "name": match_name,
            "competitionLabel": competition_label,
            "tickIntervalMs": tick_ms,
            "playingTicks": playing_ticks,
            "auctionRoundDurationSeconds": auction_seconds,
            "startingBalance": starting_balance,
            "participatingTeamIds": participating_team_ids,
            "mapId": map_id,
            "auctionStrategy": "SEQUENTIAL",
        },
    )
    game_id = int(init_resp["gameId"])
    admin_request(local_url, secret, "POST", f"/admin/game/{game_id}/publish")
    return game_id


def format_results(
    results: dict,
    team_a_name: str,
    team_a_ids: set[int],
    team_b_name: str,
    team_b_ids: set[int],
) -> str:
    standings = results.get("standings") or []
    if not standings:
        return "No standings available yet."

    lines = [
        "",
        f"=== Match Results ({len(standings)} teams) ===",
        f"{'Rank':>4}  {'Team':<18} {'Side':<12} {'Status':<6} {'Score':>10} {'Balance':>10} {'Stores':>6}",
        "-" * 74,
    ]
    groups: dict[str, list[dict]] = {team_a_name: [], team_b_name: []}
    for row in standings:
        tid = int(row["teamId"])
        if tid in team_a_ids:
            side = team_a_name
            groups[team_a_name].append(row)
        elif tid in team_b_ids:
            side = team_b_name
            groups[team_b_name].append(row)
        else:
            side = "Other"
        cls = row.get("classificationStatus") or "OK"
        lines.append(
            f"{row['rank']:>4}  {row['teamName']:<18} {side:<12} {cls:<6} "
            f"{row['finalScore']:>10,} {row['balance']:>10,} {row['ownedStores']:>6}"
        )

    lines.append("")
    lines.append("=== Team Summary ===")
    for side in (team_a_name, team_b_name):
        rows = groups[side]
        if not rows:
            continue
        scores = [int(r["finalScore"]) for r in rows]
        qualified = sum(1 for r in rows if int(r["ownedStores"]) > 0 and r.get("classificationStatus") != "DSQ")
        dnq_dns = len(rows) - qualified
        mean_score = sum(scores) / len(scores)
        best_score = max(scores)
        best_rank = min(int(r["rank"]) for r in rows)
        lines.append(
            f"  {side:<14}: bots={len(rows):2d}, qualified={qualified:2d}, dnq/dns={dnq_dns:2d}, "
            f"best_rank=#{best_rank}, best_score={best_score:,}, mean_score={mean_score:,.1f}"
        )
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--bind", default="0.0.0.0", help="Network address for Spring Boot to bind to")
    parser.add_argument("--port", type=int, default=8080, help="TCP port to listen on (1024-65535)")
    parser.add_argument("--advertise-ip", default=None, help="Explicit LAN IPv4/host shown in keys and URLs")
    parser.add_argument("--admin-secret", default=None, help="Admin secret (auto-generated if omitted)")
    parser.add_argument("--team-a-name", default="OurTeam", help="Prefix for our team's bots")
    parser.add_argument("--team-b-name", default="RivalTeam", help="Prefix for the rival team's bots")
    parser.add_argument("--team-a-bots", type=int, default=10, help="Number of bot slots for our team (1-10)")
    parser.add_argument("--team-b-bots", type=int, default=10, help="Number of bot slots for rival team (1-10)")
    parser.add_argument(
        "--map",
        type=Path,
        default=None,
        help="Optional map ZIP file to upload (uses built-in Default map if omitted)",
    )
    parser.add_argument("--playing-ticks", type=int, default=500, help="Playing ticks per match")
    parser.add_argument("--tick-ms", type=int, default=2000, help="Milliseconds per playing tick")
    parser.add_argument("--auction-seconds", type=int, default=10, help="Seconds per sequential auction round")
    parser.add_argument("--starting-balance", type=int, default=100_000, help="Starting cash per bot")
    parser.add_argument("--match-name", default="LAN Match 1", help="Initial game name")
    parser.add_argument("--competition-label", default="LAN-Match", help="Competition label grouping matches")
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR, help="Directory for keys and server.log")
    parser.add_argument("--auto-start", action="store_true", help="Auto-start auction once all bots are connected")
    parser.add_argument("--no-interactive", action="store_true", help="Disable stdin command prompt")
    parser.add_argument("--verbose", action="store_true", help="Mirror Spring Boot logs to stdout")
    parser.add_argument("--offline", action="store_true", help="Pass -o (offline mode) to Maven")

    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535:
        parser.error("--port must be in [1024, 65535]")
    if not 1 <= args.team_a_bots <= 10:
        parser.error("--team-a-bots must be in [1, 10]")
    if not 1 <= args.team_b_bots <= 10:
        parser.error("--team-b-bots must be in [1, 10]")
    if not 1 <= args.playing_ticks <= 100_000:
        parser.error("--playing-ticks must be in [1, 100000]")
    if not 500 <= args.tick_ms <= 60_000:
        parser.error("--tick-ms must be in [500, 60000]")
    if not 1 <= args.auction_seconds <= 600:
        parser.error("--auction-seconds must be in [1, 600]")
    if not 1 <= args.starting_balance <= 10_000_000:
        parser.error("--starting-balance must be in [1, 10000000]")

    for flag, val in (("--team-a-name", args.team_a_name), ("--team-b-name", args.team_b_name)):
        cleaned = val.strip()
        if not cleaned or len(cleaned) > 30:
            parser.error(f"{flag} must be non-blank and at most 30 characters")
        if cleaned.casefold() == "spectator":
            parser.error(f"{flag} cannot be 'Spectator'")
    args.team_a_name = args.team_a_name.strip()
    args.team_b_name = args.team_b_name.strip()
    if args.team_a_name.casefold() == args.team_b_name.casefold():
        parser.error("--team-a-name and --team-b-name must be distinct")

    if args.map is not None and not args.map.is_file():
        parser.error(f"Map file not found: {args.map}")

    if args.admin_secret is not None:
        if not args.admin_secret or any(ch.isspace() for ch in args.admin_secret):
            parser.error("--admin-secret must be non-empty and contain no whitespace")
    else:
        args.admin_secret = secrets.token_hex(16)

    return args


class LanController:
    def __init__(
        self,
        *,
        local_url: str,
        lan_url: str,
        secret: str,
        map_id: int,
        game_id: int,
        args: argparse.Namespace,
        team_a: list[dict],
        team_b: list[dict],
        proc: subprocess.Popen[str],
    ) -> None:
        self.local_url = local_url
        self.lan_url = lan_url
        self.secret = secret
        self.map_id = map_id
        self.game_id = game_id
        self.args = args
        self.team_a = team_a
        self.team_b = team_b
        self.team_a_ids = {int(t["id"]) for t in team_a}
        self.team_b_ids = {int(t["id"]) for t in team_b}
        self.all_team_ids = [int(t["id"]) for t in team_a + team_b]
        self.proc = proc
        self.match_counter = 1
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.last_connected_tuple: tuple[int, int] | None = None
        self.last_phase: str | None = None
        self.auto_started_games: set[int] = set()
        self.results_printed_games: set[int] = set()

    def lobby_counts(self) -> tuple[str, list[str], list[str], list[str], list[str]]:
        lobby = admin_request(self.local_url, self.secret, "GET", "/admin/lobby")
        phase = str(lobby.get("phase", "UNKNOWN"))
        by_id = {int(t["id"]): t for t in lobby.get("teams", [])}
        a_conn, a_miss = [], []
        for t in self.team_a:
            row = by_id.get(int(t["id"]), {})
            (a_conn if row.get("connected") else a_miss).append(t["name"])
        b_conn, b_miss = [], []
        for t in self.team_b:
            row = by_id.get(int(t["id"]), {})
            (b_conn if row.get("connected") else b_miss).append(t["name"])
        return phase, a_conn, a_miss, b_conn, b_miss

    def poll_once(self) -> None:
        if self.proc.poll() is not None:
            print(f"\n[ERROR] Game server process exited (code {self.proc.returncode}).", flush=True)
            self.stop_event.set()
            return

        with self.lock:
            gid = self.game_id

        phase, a_conn, _, b_conn, _ = self.lobby_counts()
        g_status = admin_request(self.local_url, self.secret, "GET", f"/admin/game/{gid}/status")
        game_phase = str(g_status.get("status", phase))
        tick = g_status.get("currentTick")

        conn_tuple = (len(a_conn), len(b_conn))
        total_expected = len(self.team_a) + len(self.team_b)
        total_conn = conn_tuple[0] + conn_tuple[1]
        if conn_tuple != self.last_connected_tuple:
            self.last_connected_tuple = conn_tuple
            print(
                f"\n[Lobby] {self.args.team_a_name}: {conn_tuple[0]}/{len(self.team_a)}, "
                f"{self.args.team_b_name}: {conn_tuple[1]}/{len(self.team_b)} "
                f"(total {total_conn}/{total_expected})",
                flush=True,
            )

        if game_phase != self.last_phase:
            self.last_phase = game_phase
            print(f"\n[Game #{gid}] Phase -> {game_phase} (tick={tick})", flush=True)

        if (
            self.args.auto_start
            and phase == "LOBBY"
            and game_phase == "CREATED"
            and total_conn == total_expected
            and gid not in self.auto_started_games
        ):
            self.auto_started_games.add(gid)
            print(f"\n[Auto-start] All {total_expected} bots connected! Starting auction for game #{gid}...", flush=True)
            admin_request(self.local_url, self.secret, "POST", f"/admin/game/{gid}/start-auction")

        if game_phase == "FINISHED" and gid not in self.results_printed_games:
            results = admin_request(self.local_url, self.secret, "GET", f"/admin/game/{gid}/results")
            if results and results.get("resultsAvailable", True):
                self.results_printed_games.add(gid)
                print(
                    format_results(
                        results,
                        self.args.team_a_name,
                        self.team_a_ids,
                        self.args.team_b_name,
                        self.team_b_ids,
                    ),
                    flush=True,
                )

    def monitor_loop(self) -> None:
        while not self.stop_event.wait(1.5):
            try:
                self.poll_once()
            except Exception as exc:  # noqa: BLE001
                if not self.stop_event.is_set():
                    print(f"\n[Monitor] Warning: {exc}", flush=True)

    def print_status(self) -> None:
        with self.lock:
            gid = self.game_id
        phase, a_conn, a_miss, b_conn, b_miss = self.lobby_counts()
        g_status = admin_request(self.local_url, self.secret, "GET", f"/admin/game/{gid}/status")
        live = admin_request(self.local_url, self.secret, "GET", "/admin/status")
        print(
            f"Game #{gid} ({g_status.get('name')}): gameStatus={g_status.get('status')} "
            f"livePhase={phase} tick={live.get('tick')}/{self.args.playing_ticks} "
            f"SSE={live.get('sseConnections')}"
        )
        print(f"  {self.args.team_a_name}: {len(a_conn)}/{len(self.team_a)} connected"
              + (f" (waiting: {', '.join(a_miss)})" if a_miss else " (all ready)"))
        print(f"  {self.args.team_b_name}: {len(b_conn)}/{len(self.team_b)} connected"
              + (f" (waiting: {', '.join(b_miss)})" if b_miss else " (all ready)"))

    def start_auction(self, force: bool = False) -> None:
        with self.lock:
            gid = self.game_id
        phase, a_conn, _, b_conn, _ = self.lobby_counts()
        total_conn = len(a_conn) + len(b_conn)
        total_expected = len(self.team_a) + len(self.team_b)
        if phase != "LOBBY":
            print(f"Cannot start auction: current server phase is {phase} (expected LOBBY).")
            return
        if total_conn < total_expected and not force:
            print(
                f"Warning: only {total_conn}/{total_expected} bots are connected "
                f"({self.args.team_a_name}: {len(a_conn)}/{len(self.team_a)}, "
                f"{self.args.team_b_name}: {len(b_conn)}/{len(self.team_b)})."
            )
            print("Run 'start!' to start anyway, or wait for all bots to connect.")
            return
        admin_request(self.local_url, self.secret, "POST", f"/admin/game/{gid}/start-auction")
        print(f"Auction started for game #{gid}!")

    def print_results(self) -> None:
        with self.lock:
            gid = self.game_id
        results = admin_request(self.local_url, self.secret, "GET", f"/admin/game/{gid}/results")
        if not results or results.get("resultsAvailable") is False:
            print(f"Results are not available yet for game #{gid} (finish or cancel the match first).")
            return
        print(
            format_results(
                results,
                self.args.team_a_name,
                self.team_a_ids,
                self.args.team_b_name,
                self.team_b_ids,
            )
        )

    def new_match(self, custom_name: str | None = None) -> None:
        with self.lock:
            cur_gid = self.game_id
        g_status = admin_request(self.local_url, self.secret, "GET", f"/admin/game/{cur_gid}/status")
        if g_status.get("status") in {"AUCTION", "PLAYING"}:
            print(f"Game #{cur_gid} is currently {g_status.get('status')}. Run 'cancel' first or wait until FINISHED.")
            return
        self.match_counter += 1
        name = custom_name.strip() if custom_name and custom_name.strip() else f"LAN Match {self.match_counter}"
        new_gid = create_and_publish_game(
            self.local_url,
            self.secret,
            match_name=name,
            competition_label=self.args.competition_label,
            tick_ms=self.args.tick_ms,
            playing_ticks=self.args.playing_ticks,
            auction_seconds=self.args.auction_seconds,
            starting_balance=self.args.starting_balance,
            participating_team_ids=self.all_team_ids,
            map_id=self.map_id,
        )
        with self.lock:
            self.game_id = new_gid
            self.last_phase = None
            self.last_connected_tuple = None
        print(f"Published new game #{new_gid} ({name}) with the SAME API keys! Lobby is open.")

    def cancel_match(self) -> None:
        with self.lock:
            gid = self.game_id
        admin_request(self.local_url, self.secret, "POST", f"/admin/game/{gid}/cancel")
        print(f"Cancelled game #{gid}.")


def print_banner(
    *,
    lan_url: str,
    bind: str,
    port: int,
    secret: str,
    map_id: int,
    map_name: str,
    game_id: int,
    args: argparse.Namespace,
    team_a: list[dict],
    team_b: list[dict],
    team_a_file: Path,
    team_b_file: Path,
) -> None:
    print("=" * 76)
    print("  SPICERUSH LAN SERVER READY")
    print("=" * 76)
    print(f"  Listening on     : {bind}:{port}")
    print(f"  LAN URL (bots)   : {lan_url}")
    print(f"  Player Console   : {lan_url}/player/index.html")
    print(f"  Spectator Key    : {SPECTATOR_KEY}")
    print(f"  Admin Lobby      : {lan_url}/admin/lobby.html")
    print(f"  Admin Secret     : {secret}")
    print(f"  Map              : {map_name} (mapId={map_id})")
    print(f"  Game             : #{game_id} ({args.match_name}) | SEQUENTIAL | {args.playing_ticks} ticks")
    print(f"  Tick / Auction   : {args.tick_ms} ms / {args.auction_seconds} s | Balance: {args.starting_balance:,}")
    print("-" * 76)
    print(f"  Our keys file    : {team_a_file}")
    print(f"  Rival keys file  : {team_b_file}   <-- send ONLY this file to the other team")
    print("-" * 76)
    print(f"  {args.team_a_name} ({len(team_a)} bots):")
    for t in team_a:
        print(f"    {t['name']:<16}  {t['apiKey']}")
    print(f"  {args.team_b_name} ({len(team_b)} bots):")
    for t in team_b:
        print(f"    {t['name']:<16}  {t['apiKey']}")
    print("=" * 76)
    print("Commands: status | start | start! | results | new [name] | cancel | help | quit")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if is_loopback_bind(args.bind):
        print(f"[WARNING] --bind {args.bind} is loopback; other WiFi devices will NOT be able to connect!", file=sys.stderr)

    lan_ip = args.advertise_ip.strip() if args.advertise_ip else detect_lan_ip()
    local_url = f"http://127.0.0.1:{args.port}"
    lan_url = f"http://{lan_ip}:{args.port}"
    state_dir = args.state_dir.resolve()
    log_path = state_dir / "server.log"

    try:
        ensure_port_available(args.bind, args.port)
    except RuntimeError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        print(
            f"Probabil a ramas un server Java pornit dintr-o rulare anterioara.\n"
            f"Opreste-l cu:\n"
            f"  fuser -k {args.port}/tcp   # sau: pkill -f RetailSimApplication\n"
            f"Sau porneste pe alt port cu: --port {args.port + 1 if args.port < 65535 else 8090}",
            file=sys.stderr,
        )
        return 1

    print(f"Starting game-server on {args.bind}:{args.port} (log: {log_path})...", flush=True)
    proc, _tee, log_file = start_spring_boot(
        bind=args.bind,
        port=args.port,
        secret=args.admin_secret,
        log_path=log_path,
        verbose=args.verbose,
        offline=args.offline,
    )

    stopping = threading.Event()

    def _handle_sigint(_signum: int, _frame: object) -> None:
        stopping.set()
        raise KeyboardInterrupt

    def _handle_term(_signum: int, _frame: object) -> None:
        stopping.set()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _handle_sigint)
    signal.signal(signal.SIGTERM, _handle_term)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _handle_term)

    try:
        wait_for_health(local_url, proc, log_path, timeout_s=120.0)
        if stopping.is_set():
            return 0

        if args.map is not None:
            map_name = read_map_name(args.map)
            map_id = upload_map(local_url, args.admin_secret, args.map)
        else:
            maps = admin_request(local_url, args.admin_secret, "GET", "/admin/maps") or []
            if not maps:
                raise RuntimeError("Server has no built-in maps available; pass --map <archive.zip>.")
            selected = next((m for m in maps if m.get("name") == "Default"), maps[0])
            map_id = int(selected["id"])
            map_name = str(selected.get("name") or "Default")

        team_a_names = [f"{args.team_a_name}-{i:02d}" for i in range(1, args.team_a_bots + 1)]
        team_b_names = [f"{args.team_b_name}-{i:02d}" for i in range(1, args.team_b_bots + 1)]
        created_a = admin_request(local_url, args.admin_secret, "POST", "/admin/teams/named-bulk", {"names": team_a_names})
        created_b = admin_request(local_url, args.admin_secret, "POST", "/admin/teams/named-bulk", {"names": team_b_names})

        team_a = [{"id": int(t["id"]), "name": t["name"], "apiKey": t["apiKey"]} for t in created_a]
        team_b = [{"id": int(t["id"]), "name": t["name"], "apiKey": t["apiKey"]} for t in created_b]
        all_ids = [t["id"] for t in team_a + team_b]

        game_id = create_and_publish_game(
            local_url,
            args.admin_secret,
            match_name=args.match_name,
            competition_label=args.competition_label,
            tick_ms=args.tick_ms,
            playing_ticks=args.playing_ticks,
            auction_seconds=args.auction_seconds,
            starting_balance=args.starting_balance,
            participating_team_ids=all_ids,
            map_id=map_id,
        )

        match_settings = {
            "playingTicks": args.playing_ticks,
            "tickIntervalMs": args.tick_ms,
            "auctionRoundDurationSeconds": args.auction_seconds,
            "startingBalance": args.starting_balance,
            "auctionStrategy": "SEQUENTIAL",
            "maxStoresPerTeam": 2,
            "maxContractDurationFraction": 0.1,
        }
        generated_at = datetime.now(timezone.utc).isoformat()
        team_a_file = state_dir / "team-a-keys.json"
        team_b_file = state_dir / "team-b-keys.json"
        host_info_file = state_dir / "host-info.json"

        write_secure_json(team_a_file, {
            "server": lan_url,
            "spectatorKey": SPECTATOR_KEY,
            "teamGroup": args.team_a_name,
            "generatedAt": generated_at,
            "matchSettings": match_settings,
            "teams": team_a,
        })
        write_secure_json(team_b_file, {
            "server": lan_url,
            "spectatorKey": SPECTATOR_KEY,
            "teamGroup": args.team_b_name,
            "generatedAt": generated_at,
            "matchSettings": match_settings,
            "teams": team_b,
        })
        write_secure_json(host_info_file, {
            "bind": args.bind,
            "port": args.port,
            "localUrl": local_url,
            "lanUrl": lan_url,
            "adminSecret": args.admin_secret,
            "spectatorKey": SPECTATOR_KEY,
            "mapId": map_id,
            "mapName": map_name,
            "gameId": game_id,
            "generatedAt": generated_at,
            "matchSettings": match_settings,
            "teamA": {"name": args.team_a_name, "teams": team_a},
            "teamB": {"name": args.team_b_name, "teams": team_b},
        })

        print_banner(
            lan_url=lan_url,
            bind=args.bind,
            port=args.port,
            secret=args.admin_secret,
            map_id=map_id,
            map_name=map_name,
            game_id=game_id,
            args=args,
            team_a=team_a,
            team_b=team_b,
            team_a_file=team_a_file,
            team_b_file=team_b_file,
        )

        controller = LanController(
            local_url=local_url,
            lan_url=lan_url,
            secret=args.admin_secret,
            map_id=map_id,
            game_id=game_id,
            args=args,
            team_a=team_a,
            team_b=team_b,
            proc=proc,
        )
        monitor = threading.Thread(target=controller.monitor_loop, name="lan-monitor", daemon=True)
        monitor.start()

        interactive = (not args.no_interactive) and sys.stdin.isatty()
        if not interactive:
            while not stopping.is_set() and not controller.stop_event.is_set():
                stopping.wait(0.5)
        else:
            while not stopping.is_set() and not controller.stop_event.is_set():
                try:
                    raw = input("lan> ").strip()
                except EOFError:
                    break
                if not raw:
                    continue
                parts = raw.split(maxsplit=1)
                cmd = parts[0].lower()
                rest = parts[1] if len(parts) > 1 else None
                try:
                    if cmd in {"status", "s"}:
                        controller.print_status()
                    elif cmd == "start":
                        controller.start_auction(force=False)
                    elif cmd == "start!":
                        controller.start_auction(force=True)
                    elif cmd in {"results", "r"}:
                        controller.print_results()
                    elif cmd == "new":
                        controller.new_match(rest)
                    elif cmd == "cancel":
                        controller.cancel_match()
                    elif cmd in {"help", "h", "?"}:
                        print("Commands: status | start | start! | results | new [name] | cancel | quit")
                    elif cmd in {"quit", "q", "exit"}:
                        break
                    else:
                        print(f"Unknown command '{cmd}'. Type 'help' for options.")
                except Exception as exc:  # noqa: BLE001
                    print(f"Error: {exc}")

        controller.stop_event.set()
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        stopping.set()
        print("\nShutting down LAN game server...", flush=True)
        stop_process_group(proc)
        log_file.close()


if __name__ == "__main__":
    raise SystemExit(main())

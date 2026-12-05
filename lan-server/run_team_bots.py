#!/usr/bin/env python3
"""Launch up to 10 bots from a generated LAN keys JSON file (e.g. team-a-keys.json)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
PYBOT_DIR = REPO_ROOT / "pybot"
PLAYBOT_DIR = REPO_ROOT / "playbot"
DEFAULT_KEYS = SCRIPT_DIR / ".state" / "team-a-keys.json"

RECOMMENDED_SPICEBOT_FLAGS = [
    "--base-aggression", "0.35",
    "--second-store-aggression", "0.15",
    "--snipe-window-s", "2.314",
    "--shade-bids",
    "--min-budget-frac", "0.1",
    "--skip-ratio", "0",
    "--reserve-scale", "0.3",
    "--preferred-duration", "50",
]


def parse_args(argv: list[str] | None = None) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--keys",
        type=Path,
        default=DEFAULT_KEYS,
        help="Path to team-a-keys.json or team-b-keys.json produced by lan_server.py",
    )
    parser.add_argument(
        "--server",
        default=None,
        help="Override server URL from the keys file (e.g. http://192.168.1.10:8080)",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=None,
        help="Number of bots to launch (1..10; defaults to all entries in the keys file)",
    )
    parser.add_argument(
        "--bot",
        choices=("spicebot", "playbot-v4", "playbot-v3", "playbot-ref"),
        default="spicebot",
        help="Bot implementation to launch",
    )
    parser.add_argument(
        "--preset",
        choices=("recommended", "default"),
        default="recommended",
        help="Strategy preset for spicebot (recommended = 500-tick tuned flags)",
    )
    parser.add_argument(
        "--playing-ticks",
        type=int,
        default=None,
        help="Override playingTicks (defaults to matchSettings.playingTicks or 500)",
    )
    parser.add_argument(
        "--persist",
        action="store_true",
        help="Keep spicebot running across FINISHED -> new match",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
        help="Bot log level",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=None,
        help="Optional directory to also write per-bot log files",
    )

    args, extra = parser.parse_known_args(argv)
    if extra and extra[0] == "--":
        extra = extra[1:]
    if not args.keys.is_file():
        parser.error(f"Keys file not found: {args.keys}")
    return args, extra


def build_command(
    *,
    bot_kind: str,
    server: str,
    api_key: str,
    playing_ticks: int,
    preset: str,
    persist: bool,
    log_level: str,
    extra: list[str],
) -> tuple[list[str], dict[str, str]]:
    env = os.environ.copy()
    if bot_kind == "spicebot":
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{PYBOT_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(PYBOT_DIR)
        cmd = [
            sys.executable, "-u", "-m", "spicebot",
            "--server", server,
            "--api-key", api_key,
            "--playing-ticks", str(playing_ticks),
            "--log-level", log_level,
        ]
        if preset == "recommended":
            cmd.extend(RECOMMENDED_SPICEBOT_FLAGS)
        if persist:
            cmd.append("--persist")
        cmd.extend(extra)
        return cmd, env

    playbot_level = "info" if log_level == "WARNING" else log_level.lower()
    if bot_kind in {"playbot-v4", "playbot-v3"}:
        script = PLAYBOT_DIR / ("bot_v4.py" if bot_kind == "playbot-v4" else "bot_v3.py")
        cmd = [
            sys.executable, "-u", str(script),
            "--server", server,
            "--api-key", api_key,
            "--playing-ticks", str(playing_ticks),
            "--log-level", playbot_level,
            *extra,
        ]
        return cmd, env

    # playbot-ref
    contract_dur = max(1, playing_ticks // 10)
    cmd = [
        sys.executable, "-u", str(PLAYBOT_DIR / "bot.py"),
        "--server", server,
        "--api-key", api_key,
        "--contract-dur", str(contract_dur),
        "--log-level", playbot_level,
        *extra,
    ]
    return cmd, env


def stream_output(name: str, proc: subprocess.Popen[str], log_fh: object | None, lock: threading.Lock) -> None:
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            if log_fh is not None:
                log_fh.write(line)
                log_fh.flush()
            with lock:
                sys.stdout.write(f"[{name}] {line}")
                sys.stdout.flush()
    except ValueError:
        pass
    finally:
        if log_fh is not None:
            log_fh.close()


def main(argv: list[str] | None = None) -> int:
    args, extra = parse_args(argv)
    data = json.loads(args.keys.read_text(encoding="utf-8"))
    teams = data.get("teams") if isinstance(data, dict) else data
    if not isinstance(teams, list) or not teams:
        print("Keys file contains no teams.", file=sys.stderr)
        return 1
    if len(teams) > 10:
        print(f"Refusing to launch {len(teams)} bots: maximum is 10 per team.", file=sys.stderr)
        return 1

    count = args.count if args.count is not None else len(teams)
    if not 1 <= count <= len(teams):
        print(f"--count must be between 1 and {len(teams)}.", file=sys.stderr)
        return 1
    selected = teams[:count]

    server = (args.server or (data.get("server") if isinstance(data, dict) else None) or "").strip()
    if not server:
        print("Server URL missing in keys file; pass --server http://IP:PORT.", file=sys.stderr)
        return 1

    playing_ticks = args.playing_ticks
    if playing_ticks is None and isinstance(data, dict):
        playing_ticks = data.get("matchSettings", {}).get("playingTicks")
    if playing_ticks is None:
        playing_ticks = 500

    if args.log_dir is not None:
        args.log_dir.mkdir(parents=True, exist_ok=True)

    print(
        f"Launching {len(selected)} bot(s) ({args.bot}, preset={args.preset}, playingTicks={playing_ticks}) -> {server}",
        flush=True,
    )

    stop_event = threading.Event()

    def _on_signal(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    procs: list[tuple[str, subprocess.Popen[str]]] = []
    threads: list[threading.Thread] = []
    print_lock = threading.Lock()

    try:
        for entry in selected:
            name = str(entry["name"])
            api_key = str(entry["apiKey"])
            cmd, env = build_command(
                bot_kind=args.bot,
                server=server,
                api_key=api_key,
                playing_ticks=int(playing_ticks),
                preset=args.preset,
                persist=args.persist,
                log_level=args.log_level,
                extra=extra,
            )
            log_fh = None
            if args.log_dir is not None:
                safe = name.replace(" ", "_").replace("/", "_")
                log_fh = (args.log_dir / f"{safe}.log").open("w", encoding="utf-8")
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
            )
            procs.append((name, proc))
            th = threading.Thread(target=stream_output, args=(name, proc, log_fh, print_lock), daemon=True)
            th.start()
            threads.append(th)

        while procs and not stop_event.is_set():
            alive = [(name, p) for name, p in procs if p.poll() is None]
            if not alive:
                break
            stop_event.wait(0.3)

        if stop_event.is_set():
            print("\nStopping all bots...", flush=True)
            for _, p in procs:
                if p.poll() is None:
                    p.terminate()
            for _, p in procs:
                if p.poll() is None:
                    try:
                        p.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        p.kill()
        else:
            for th in threads:
                th.join(timeout=2)

        failed = [(name, p.returncode) for name, p in procs if p.returncode not in (0, None, -signal.SIGTERM, -signal.SIGINT)]
        if failed:
            print(f"Bots exited with non-zero status: {failed}", file=sys.stderr)
            return 1
        return 0
    finally:
        for _, p in procs:
            if p.poll() is None:
                p.kill()


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Connect Alpha–Zeta as V3, V3, V4, V4, V3, V4 to an already running server."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

if __package__:
    from .strategy_common import add_auction_arguments, auction_policy_from_args
else:
    from strategy_common import add_auction_arguments, auction_policy_from_args


@dataclass(frozen=True)
class BotSpec:
    team: str
    version: int
    default_key: str


# Documented local-profile credentials. Environment overrides support other servers.
BOTS = (
    BotSpec("Alpha", 3, "alpha-key-0000000100000000000000"),
    BotSpec("Beta", 3, "beta-key-00000000200000000000000"),
    BotSpec("Gamma", 4, "gamma-key-0000000300000000000000"),
    BotSpec("Delta", 4, "delta-key-0000000400000000000000"),
    BotSpec("Epsilon", 3, "epsilon-key-00000050000000000000"),
    BotSpec("Zeta", 4, "zeta-key-00000006000000000000000"),
)
BOT_DIR = Path(__file__).resolve().parent
OUTPUT_LOCK = threading.Lock()


def report(message: str) -> None:
    with OUTPUT_LOCK:
        print(message, flush=True)


def bot_commands(args: argparse.Namespace, bots: tuple[BotSpec, ...] | None = None) -> list[tuple[BotSpec, list[str]]]:
    commands = []
    keys = set()
    for spec in BOTS if bots is None else bots:
        variable = f"{spec.team.upper()}_API_KEY"
        key = os.environ.get(variable, spec.default_key).strip()
        if not key:
            raise ValueError(f"{variable} must not be empty")
        if key in keys:
            raise ValueError("Every bot must have a different API key")
        keys.add(key)
        script = BOT_DIR / f"bot_v{spec.version}.py"
        if not script.is_file():
            raise ValueError(f"Missing bot executable: {script.name}")
        tick_option = "--auction-ticks" if spec.version == 4 and getattr(args, "v4_auto_ticks", False) else "--playing-ticks"
        command = [sys.executable, "-u", str(script), "--server", args.server,
                   "--api-key", key, tick_option, str(args.playing_ticks)]
        for option in ("snipe_min_increment", "snipe_max_increment", "snipe_loss_step", "snipe_loss_threshold",
                       "opening_bid", "opening_top_fraction", "auction_seed"):
            value = getattr(args, option, None)
            if value is not None:
                command.extend(("--" + option.replace("_", "-"), str(value)))
        command.extend(("--log-level", args.log_level))
        commands.append((spec, command))
    return commands


def relay_output(spec: BotSpec, process: subprocess.Popen[str]) -> None:
    if process.stdout is None:
        return
    try:
        for line in process.stdout:
            report(f"[{spec.team} V{spec.version}] {line.rstrip()}")
    finally:
        process.stdout.close()


def stop_bots(processes: list[tuple[BotSpec, subprocess.Popen[str]]]) -> None:
    # Signal all children first, then share a single grace period across them.
    for _, process in processes:
        if process.poll() is None:
            process.terminate()
    deadline = time.monotonic() + 5
    for _, process in processes:
        try:
            process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def run_bots(commands: list[tuple[BotSpec, list[str]]], stopped: threading.Event) -> int:
    processes: list[tuple[BotSpec, subprocess.Popen[str]]] = []
    readers: list[threading.Thread] = []
    try:
        for spec, command in commands:
            if stopped.is_set():
                return 0
            report(f"Starting Team {spec.team} (V{spec.version})")
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, bufsize=1)
            processes.append((spec, process))
            reader = threading.Thread(target=relay_output, args=(spec, process), daemon=True)
            reader.start()
            readers.append(reader)
        report(f"{len(processes)} bots launched. Wait for their SSE connections, then start the auction manually. Ctrl+C stops all bots.")
        while not stopped.is_set():
            running = False
            for spec, process in processes:
                code = process.poll()
                if code is None:
                    running = True
                elif code != 0:
                    report(f"Team {spec.team} (V{spec.version}) exited with status {code}; stopping the other bots.")
                    return 1
            if not running:
                return 0
            stopped.wait(0.1)
        return 0
    except OSError as error:
        report(f"Cannot launch bots: {error}")
        return 1
    finally:
        stop_bots(processes)
        for reader in readers:
            reader.join(timeout=1)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--server", default="http://localhost:8080", help="Already running game server")
    parser.add_argument("--playing-ticks", type=int, default=50, help="Exact game length passed to all six bots")
    parser.add_argument("--log-level", choices=("debug", "info", "error"), default="info")
    add_auction_arguments(parser)
    args = parser.parse_args(argv)
    server = urlsplit(args.server)
    if server.scheme not in {"http", "https"} or not server.netloc or server.query or server.fragment:
        parser.error("--server must be an HTTP(S) base URL")
    if not 1 <= args.playing_ticks <= 100000:
        parser.error("--playing-ticks must be in [1, 100000]")
    try:
        auction_policy_from_args(args)
    except ValueError as error:
        parser.error(str(error))
    return args


def launch_bots(commands: list[tuple[BotSpec, list[str]]]) -> int:
    """Supervise a prepared roster and forward shutdown signals to all bots."""
    stopped = threading.Event()
    received_signal = 0

    def shutdown(signum: int, frame: object) -> None:
        nonlocal received_signal
        received_signal = signum
        stopped.set()

    previous_handlers = {sig: signal.signal(sig, shutdown) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        result = run_bots(commands, stopped)
        return 128 + received_signal if received_signal else result
    finally:
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        commands = bot_commands(args)
    except ValueError as error:
        report(str(error))
        return 1
    return launch_bots(commands)


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Connect twenty registered teams to a running server using saved credentials."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import signal
import threading
from urllib.parse import urlsplit

if __package__:
    from .bot import ApiError, Client
    from .run_six_bots import BotSpec, bot_commands as build_commands, launch_bots, report
    from .strategy_common import add_auction_arguments, auction_policy_from_args
else:
    from bot import ApiError, Client
    from run_six_bots import BotSpec, bot_commands as build_commands, launch_bots, report
    from strategy_common import add_auction_arguments, auction_policy_from_args


DEFAULT_ROSTER = Path(__file__).resolve().parents[1] / ".codex" / "twenty-bots.json"


def load_roster(path: Path, mode: str) -> tuple[BotSpec, ...]:
    data = json.loads(path.read_text(encoding="utf-8"))
    teams = data.get("teams") if isinstance(data, dict) else data
    if not isinstance(teams, list) or len(teams) != 20:
        raise ValueError("The credentials file must contain exactly 20 teams")
    if mode not in {"v3", "v4", "mixed"}:
        raise ValueError("Mode must be v3, v4 or mixed")
    result = []
    names, keys = set(), set()
    for index, team in enumerate(teams):
        if not isinstance(team, dict):
            raise ValueError("Each roster entry needs name and apiKey")
        name, key = team.get("name"), team.get("apiKey")
        if not isinstance(name, str) or not name.strip() or name.strip().casefold() == "spectator":
            raise ValueError("Each bot needs a nonempty player team name")
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Each bot needs an API key")
        name, key = name.strip(), key.strip()
        if name.casefold() in names or key in keys:
            raise ValueError("Bot names and API keys must be unique")
        names.add(name.casefold())
        keys.add(key)
        version = 3 + index % 2 if mode == "mixed" else int(mode[1])
        result.append(BotSpec(name.removeprefix("Team "), version, key))
    return tuple(result)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--server", default="http://localhost:8080", help="Already running game server")
    parser.add_argument("--roster", type=Path, default=DEFAULT_ROSTER, help="Private JSON file with 20 name/apiKey entries")
    parser.add_argument("--mode", choices=("v3", "v4", "mixed"), default="mixed")
    parser.add_argument("--playing-ticks", type=int, default=50, help="Actual game length; provisional for automatic V4")
    parser.add_argument("--v4-auto-ticks", action="store_true", help="Enable V4 duration discovery in PLAYING")
    parser.add_argument("--log-level", choices=("debug", "info", "error"), default="info")
    parser.add_argument("--wait-for-game", action="store_true", help="Wait while the server is FINISHED before launching bots")
    add_auction_arguments(parser)
    args = parser.parse_args(argv)
    url = urlsplit(args.server)
    if url.scheme not in {"http", "https"} or not url.netloc or url.query or url.fragment:
        parser.error("--server must be an HTTP(S) base URL")
    if not 1 <= args.playing_ticks <= 100000:
        parser.error("--playing-ticks must be in [1, 100000]")
    try:
        auction_policy_from_args(args)
    except ValueError as error:
        parser.error(str(error))
    return args


def wait_for_game(server: str, commands: list[tuple[BotSpec, list[str]]]) -> bool:
    stopped = threading.Event()
    previous = {sig: signal.signal(sig, lambda *_: stopped.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
    clients = [Client(server, command[command.index("--api-key") + 1]) for _, command in commands]
    try:
        if clients[0].game_state().get("phase") in {"LOBBY", "AUCTION", "PLAYING"}:
            return True
        with ExitStack() as streams:
            # Keep each team connected for readiness while the previous game
            # remains FINISHED. That phase sends only its initial snapshot and
            # heartbeat comments, so no policy or game mutation runs here.
            # Closing these passive streams precedes the normal bot handoff.
            for (spec, _), client in zip(commands, clients):
                if stopped.is_set():
                    return False
                streams.enter_context(client.open_stream())
                report(f"[Team {spec.team} V{spec.version}] connected; waiting for the next game")
            report("20 teams connected. Publish a game containing all 20 teams; auction start remains manual.")
            while not stopped.wait(1):
                state = clients[0].game_state()
                if state.get("phase") in {"LOBBY", "AUCTION", "PLAYING"}:
                    return True
            return False
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        commands = build_commands(args, load_roster(args.roster, args.mode))
        if args.wait_for_game:
            if not wait_for_game(args.server, commands):
                return 0
    except (OSError, ValueError, ApiError) as error:
        report(f"Cannot prepare twenty bots: {error}")
        return 1
    return launch_bots(commands)


if __name__ == "__main__":
    raise SystemExit(main())

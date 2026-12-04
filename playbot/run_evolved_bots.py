#!/usr/bin/env python3
"""Reconnect the twenty distinct saved finalists to a manually configured game."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

if __package__:
    from .bot_evo import Genome
    from .run_six_bots import BotSpec, bot_commands as standard_commands, launch_bots
    from .run_twenty_bots import DEFAULT_ROSTER, load_roster, wait_for_game
else:
    from bot_evo import Genome
    from run_six_bots import BotSpec, bot_commands as standard_commands, launch_bots
    from run_twenty_bots import DEFAULT_ROSTER, load_roster, wait_for_game


DIRECTORY = Path(__file__).resolve().parent


def commands_for(args: argparse.Namespace) -> list:
    roster = load_roster(args.roster, "mixed")
    raw = json.loads(args.roster.read_text())
    teams = raw["teams"] if isinstance(raw, dict) else raw
    manifest = json.loads(args.lineup.read_text())
    if len(manifest) != 20 or len({row["team"] for row in manifest}) != 20:
        raise ValueError("The finalist manifest needs twenty distinct teams")
    by_team = {row["team"]: row for row in manifest}
    if set(by_team) != {team["name"] for team in teams}:
        raise ValueError("Saved finalist identities do not match the private credential roster")
    result = []
    for (spec, standard), team in zip(standard_commands(args, roster), teams):
        model = args.lineup.parent / by_team[team["name"]]["model"]
        genome = Genome(**json.loads(model.read_text()))
        key = standard[standard.index("--api-key") + 1]
        version = int(genome.family[1:]) if genome.family.startswith("v") else 9
        label = BotSpec(f"{spec.team}/{genome.name}", version, key)
        command = [sys.executable, "-u", str(DIRECTORY / "bot_evo.py"), "--server", args.server,
                   "--api-key", key, "--playing-ticks", str(args.playing_ticks),
                   "--genome-json", str(model), "--log-level", args.log_level]
        result.append((label, command))
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", default="http://localhost:8080")
    parser.add_argument("--roster", type=Path, default=DEFAULT_ROSTER)
    parser.add_argument("--lineup", type=Path, default=DIRECTORY / "trained_models" / "lineup.json")
    parser.add_argument("--playing-ticks", type=int, required=True)
    parser.add_argument("--log-level", choices=("debug", "info", "error"), default="info")
    parser.add_argument("--wait-for-game", action="store_true")
    args = parser.parse_args(argv)
    server = urlsplit(args.server)
    if server.scheme not in {"http", "https"} or not server.netloc or server.query or server.fragment:
        parser.error("--server must be an HTTP(S) base URL")
    if not 1 <= args.playing_ticks <= 100000:
        parser.error("--playing-ticks must be in [1, 100000]")
    try:
        commands = commands_for(args)
        if args.wait_for_game and not wait_for_game(args.server, commands):
            return 0
        return launch_bots(commands)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())

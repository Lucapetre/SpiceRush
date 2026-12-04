#!/usr/bin/env python3
"""Connect eight bots to a running server: all V3, all V4, or four of each."""

from __future__ import annotations

import argparse
from urllib.parse import urlsplit

if __package__:
    from .run_six_bots import BOTS, BotSpec, bot_commands as build_commands, launch_bots, report
    from .strategy_common import add_auction_arguments, auction_policy_from_args
else:
    from run_six_bots import BOTS, BotSpec, bot_commands as build_commands, launch_bots, report
    from strategy_common import add_auction_arguments, auction_policy_from_args


TEAM_KEYS = tuple((spec.team, spec.default_key) for spec in BOTS) + (
    ("Eta", "eta-key-000000007000000000000000"),
    ("Theta", "theta-key-0000000800000000000000"),
)


def roster(mode: str) -> tuple[BotSpec, ...]:
    if mode not in {"v3", "v4", "mixed"}:
        raise ValueError("Mode must be v3, v4 or mixed")
    return tuple(BotSpec(team, 3 + index % 2 if mode == "mixed" else int(mode[1]), key)
                 for index, (team, key) in enumerate(TEAM_KEYS))


def bot_commands(args: argparse.Namespace) -> list[tuple[BotSpec, list[str]]]:
    return build_commands(args, roster(args.mode))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--mode", choices=("v3", "v4", "mixed"), default="mixed",
                        help="v3: eight V3; v4: eight V4; mixed: alternating V3/V4 from Alpha to Theta")
    parser.add_argument("--server", default="http://localhost:8080", help="Already running game server")
    parser.add_argument("--playing-ticks", type=int, default=50, help="Game length; provisional for V4 with --v4-auto-ticks")
    parser.add_argument("--v4-auto-ticks", action="store_true", help="Let V4 infer ticks in PLAYING; V3 keeps the supplied length")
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

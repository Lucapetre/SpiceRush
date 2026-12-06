#!/usr/bin/env python3
"""Connect our final-sniper bot to the official SpiceRush server."""
from __future__ import annotations

import argparse
from datetime import datetime
import getpass
import logging
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parent
PYBOT_DIR = REPO_ROOT / "pybot"
if str(PYBOT_DIR) not in sys.path:
    sys.path.insert(0, str(PYBOT_DIR))

from spicebot.bot import Bot  # noqa: E402
from spicebot.config import Settings, parse_args as parse_bot_args  # noqa: E402

# Schimba numele echipei aici (sau foloseste --name / SPICE_BOT_NAME):
DEFAULT_BOT_NAME = "Final-Sniper"

DEFAULT_MODEL = PYBOT_DIR / "models" / "final-sniper.json"
DEFAULT_LOG_DIR = PYBOT_DIR / "logs"


def validate_server_url(raw: str) -> str:
    server = raw.strip().rstrip("/")
    try:
        parsed = urlsplit(server)
        valid = (
            parsed.scheme in ("http", "https")
            and parsed.hostname is not None
            and not parsed.query
            and not parsed.fragment
        )
        parsed.port  # validates port range if explicitly given
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("--server must be an absolute http:// or https:// URL without query/fragment")
    return server


def validate_display_name(raw: str) -> str:
    name = raw.strip()
    if not name or len(name) > 40:
        raise ValueError("--name must be non-empty and at most 40 characters")
    return name


def configure_logging(log_level: str, log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d %(levelname)-5s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    root = logging.getLogger()
    for existing in list(root.handlers):
        existing.close()
    root.handlers.clear()
    root.setLevel(getattr(logging, log_level))

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)

    root.addHandler(stream_handler)
    root.addHandler(file_handler)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def build_bot_settings(
    argv: list[str] | None = None,
) -> tuple[Settings, argparse.Namespace]:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "-s", "--server",
        default=os.environ.get("SPICE_SERVER"),
        help="Official server URL (or set SPICE_SERVER; prompted if omitted)",
    )
    parser.add_argument(
        "-k", "--api-key",
        default=os.environ.get("SPICE_API_KEY"),
        help="Team API key (or set SPICE_API_KEY; prompted securely if omitted)",
    )
    parser.add_argument(
        "-n", "--name",
        default=os.environ.get("SPICE_BOT_NAME") or DEFAULT_BOT_NAME,
        help="Display name set in LOBBY via PUT /teams/me (max 40 chars)",
    )
    parser.add_argument(
        "--no-rename",
        action="store_true",
        help="Skip setting display name; keep organizer-assigned team name",
    )
    parser.add_argument(
        "--model",
        type=Path,
        default=DEFAULT_MODEL,
        help="Path to bot model JSON",
    )
    parser.add_argument(
        "--playing-ticks",
        type=int,
        default=None,
        help="Override playingTicks (omit to use the model default of 500)",
    )
    parser.add_argument(
        "--persist",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Stay connected across consecutive rounds after FINISHED",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
        help="Bot log verbosity",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=DEFAULT_LOG_DIR,
        help="Directory where run logs are saved",
    )

    args, extra = parser.parse_known_args(argv)
    if extra and extra[0] == "--":
        extra = extra[1:]

    if not args.model.is_file():
        parser.error(f"model file not found: {args.model}")

    server_raw = args.server if args.server is not None else input("Server URL (ex. https://...): ")
    try:
        server = validate_server_url(server_raw)
    except ValueError as err:
        parser.error(str(err))

    api_key = args.api_key if args.api_key is not None else getpass.getpass("Team API key (hidden): ")
    api_key = api_key.strip()
    if not api_key:
        parser.error("Team API key cannot be empty")

    display_name: str | None = None
    if not args.no_rename:
        try:
            display_name = validate_display_name(args.name)
        except ValueError as err:
            parser.error(str(err))

    bot_argv = [
        "--server", server,
        "--api-key", api_key,
        "--model", str(args.model.resolve()),
        "--log-level", args.log_level,
    ]
    if display_name is not None:
        bot_argv.extend(["--display-name", display_name])
    if args.playing_ticks is not None:
        bot_argv.extend(["--playing-ticks", str(args.playing_ticks)])
    if args.persist:
        bot_argv.append("--persist")
    bot_argv.extend(extra)

    settings = parse_bot_args(bot_argv)
    return settings, args


def main(argv: list[str] | None = None) -> int:
    try:
        settings, args = build_bot_settings(argv)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        return 130

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = args.log_dir.resolve() / f"official-{stamp}.log"
    configure_logging(settings.log_level, log_path)

    print("=" * 64, flush=True)
    print("  SPICERUSH OFFICIAL BOT (final-sniper)", flush=True)
    print("=" * 64, flush=True)
    print(f"  Server        : {settings.server}", flush=True)
    print(f"  Display name  : {settings.display_name or '(keep organizer name)'}", flush=True)
    print(f"  Model         : {args.model.name}", flush=True)
    print(f"  Playing ticks : {settings.playing_ticks}", flush=True)
    print(f"  Persist       : {settings.persist}", flush=True)
    print(f"  Log file      : {log_path}", flush=True)
    print("=" * 64, flush=True)

    try:
        Bot(settings).run()
    except KeyboardInterrupt:
        logging.getLogger("spicebot").info("stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Run the selected live-trained genome; defaults to automatic horizon discovery."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

if __package__:
    from .bot_evo import main as run_evo
else:
    from bot_evo import main as run_evo


DEFAULT_MODEL = Path(__file__).resolve().parent / "trained_models" / "champion.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    args, forwarded = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    if "--help" in forwarded or "-h" in forwarded:
        print("Trained bot: --model PATH selects a saved genome (default: trained_models/champion.json).\n"
              "Omit --playing-ticks for automatic Evo/V4 duration discovery, using --auction-ticks 500 provisionally.\n")
        return run_evo(["--help"])
    if not args.model.is_file():
        parser.error(f"Trained model is unavailable: {args.model}")
    if any(option.startswith("--genome-json") for option in forwarded):
        parser.error("Use --model to select a genome")
    return run_evo([*forwarded, "--genome-json", str(args.model)])


if __name__ == "__main__":
    raise SystemExit(main())

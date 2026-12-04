"""Entry point: python -m spicebot --api-key <KEY> [options]"""
from __future__ import annotations

import logging
import sys

from .bot import Bot
from .config import parse_args


def main(argv: list[str] | None = None) -> int:
    settings = parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, settings.log_level),
        format="%(asctime)s.%(msecs)03d %(levelname)-5s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    try:
        Bot(settings).run()
    except KeyboardInterrupt:
        logging.getLogger("spicebot").info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())

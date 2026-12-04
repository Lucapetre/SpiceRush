#!/usr/bin/env python3
"""V1: profit-capped auctions, fixed optimal price and simple cheap supply."""

if __package__:
    from .strategy_common import BaseStrategy, main
else:
    from strategy_common import BaseStrategy, main


class SurvivalStrategy(BaseStrategy):
    """35% profit bid ceiling; one available supplier per store and tick."""

    bid_fraction = 0.35
    split_orders = False


if __name__ == "__main__":
    raise SystemExit(main(SurvivalStrategy, "V1"))

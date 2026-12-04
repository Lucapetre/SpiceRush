"""Command-line settings.

Game settings that the server does not publish to players (game length, demand,
rating and contract parameters) default to the server defaults from the manual.
Organizers announce the real values before the competition; pass them on the
command line so the bot's formulas match the server exactly.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass


@dataclass
class Settings:
    server: str
    api_key: str
    display_name: str | None = None

    # --- game settings (organizer provided; server defaults) ---
    playing_ticks: int | None = None  # None -> infer from the contract-duration cap
    demand_per_customer: float = 1.5
    elasticity_k: float = 3.0
    fulfillment_target: float = 0.8
    fulfillment_reward_scale: float = 0.02
    stockout_penalty_scale: float = 0.05
    rating_delta_scale: float = 0.05
    min_rating: float = 0.5
    max_rating: float = 5.0
    cancel_penalty_percent: int = 20
    max_contract_fraction: float = 0.1
    expected_teams: int | None = None

    # --- auction strategy ---
    base_aggression: float = 0.55      # share of a store's estimated value we pay early on
    first_store_aggression: float = 0.9  # ... when we still own nothing late in the auction
    second_store_aggression: float = 0.5
    value_haircut: float = 0.8         # discount for price competition in contested zones
    bid_safety_ms: int = 350           # never send a bid closer than this to the deadline
    snipe_window_s: float = 1.8        # final window with large jumps

    # --- trading strategy ---
    safety_stock: float = 0.12         # stock buffer as a share of forecast sales
    preferred_duration: int = 12       # contract length when the cap allows more
    cancel_trick: bool = True          # cancel right before the last (overpriced) delivery
    rating_discount: float = 0.97      # per-tick discount on future rating benefits
    explore: bool = True               # tiny price dither to identify the demand curve

    persist: bool = False              # keep running for the next game after FINISHED
    log_level: str = "INFO"


def parse_args(argv: list[str] | None = None) -> Settings:
    p = argparse.ArgumentParser(
        prog="spicebot",
        description="Spice Rush trading bot (auction, contracts, pricing).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--server", default="http://localhost:8080")
    p.add_argument("--api-key", required=True)
    p.add_argument("--display-name", default=None)

    g = p.add_argument_group("game settings (ask the organizers)")
    g.add_argument("--playing-ticks", type=int, default=None,
                   help="PLAYING length; inferred from the contract cap when omitted")
    g.add_argument("--demand-per-customer", type=float, default=1.5)
    g.add_argument("--elasticity-k", type=float, default=3.0)
    g.add_argument("--fulfillment-target", type=float, default=0.8)
    g.add_argument("--fulfillment-reward-scale", type=float, default=0.02)
    g.add_argument("--stockout-penalty-scale", type=float, default=0.05)
    g.add_argument("--rating-delta-scale", type=float, default=0.05)
    g.add_argument("--min-rating", type=float, default=0.5)
    g.add_argument("--max-rating", type=float, default=5.0)
    g.add_argument("--cancel-penalty-percent", type=int, default=20)
    g.add_argument("--max-contract-fraction", type=float, default=0.1)
    g.add_argument("--expected-teams", type=int, default=None,
                   help="number of competing teams if the roster is not visible")

    a = p.add_argument_group("auction strategy")
    a.add_argument("--base-aggression", type=float, default=0.55)
    a.add_argument("--first-store-aggression", type=float, default=0.9)
    a.add_argument("--second-store-aggression", type=float, default=0.5)
    a.add_argument("--value-haircut", type=float, default=0.8)
    a.add_argument("--bid-safety-ms", type=int, default=350)
    a.add_argument("--snipe-window-s", type=float, default=1.8)

    t = p.add_argument_group("trading strategy")
    t.add_argument("--safety-stock", type=float, default=0.12)
    t.add_argument("--preferred-duration", type=int, default=12)
    t.add_argument("--no-cancel-trick", action="store_true")
    t.add_argument("--rating-discount", type=float, default=0.97)
    t.add_argument("--no-explore", action="store_true")

    p.add_argument("--persist", action="store_true",
                   help="stay connected and play the next game after FINISHED")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    ns = p.parse_args(argv)

    return Settings(
        server=ns.server.rstrip("/"),
        api_key=ns.api_key,
        display_name=ns.display_name,
        playing_ticks=ns.playing_ticks,
        demand_per_customer=ns.demand_per_customer,
        elasticity_k=ns.elasticity_k,
        fulfillment_target=ns.fulfillment_target,
        fulfillment_reward_scale=ns.fulfillment_reward_scale,
        stockout_penalty_scale=ns.stockout_penalty_scale,
        rating_delta_scale=ns.rating_delta_scale,
        min_rating=ns.min_rating,
        max_rating=ns.max_rating,
        cancel_penalty_percent=ns.cancel_penalty_percent,
        max_contract_fraction=ns.max_contract_fraction,
        expected_teams=ns.expected_teams,
        base_aggression=ns.base_aggression,
        first_store_aggression=ns.first_store_aggression,
        second_store_aggression=ns.second_store_aggression,
        value_haircut=ns.value_haircut,
        bid_safety_ms=ns.bid_safety_ms,
        snipe_window_s=ns.snipe_window_s,
        safety_stock=ns.safety_stock,
        preferred_duration=ns.preferred_duration,
        cancel_trick=not ns.no_cancel_trick,
        rating_discount=ns.rating_discount,
        explore=not ns.no_explore,
        persist=ns.persist,
        log_level=ns.log_level,
    )

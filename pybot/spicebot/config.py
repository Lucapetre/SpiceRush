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
    # Defaults keep the behaviour of saved models and training rosters, whose specs list only some
    # keys. The settings recommended for 500-tick games are in the README.
    base_aggression: float = 0.55      # share of a store's estimated value we pay early on
    first_store_aggression: float = 0.9  # ... when we still own nothing late in the auction
    second_store_aggression: float = 0.5
    value_haircut: float = 0.8         # discount for price competition in contested zones
    bid_safety_ms: int = 350           # never send a bid closer than this to the deadline
    snipe_window_s: float = 1.8        # final window with large jumps
    shade_bids: bool = False           # pay at most the extra profit over a cheaper later store
    shade_factor: float = 0.8          # share of that alternative's surplus subtracted from the cap
    min_budget_frac: float = 0.0       # share of cash we may bid even when the stock reserve says no
    skip_ratio: float = 0.9            # skip a store worth less than this share of a better one still to come
    reserve_scale: float = 1.0         # multiplier on the cash kept back for the first stock contracts
    first_store_fallback: bool = False  # take an uncontested cheap outpost when qualification is at risk

    # --- trading strategy ---
    safety_stock: float = 0.12         # stock buffer as a share of forecast sales
    preferred_duration: int = 12       # contract length when the cap allows more
    cancel_trick: bool = True          # cancel right before the last (overpriced) delivery
    rating_discount: float = 0.97      # per-tick discount on future rating benefits
    explore: bool = True               # tiny price dither to identify the demand curve
    queue_patience: bool = True        # keep a not-yet-activated contract while it can still deliver
    premium_step: int = 1              # supplier offer increase after a failed activation

    persist: bool = False              # keep running for the next game after FINISHED
    log_level: str = "INFO"


GAME_FIELDS = ("playing_ticks", "demand_per_customer", "elasticity_k", "fulfillment_target",
               "fulfillment_reward_scale", "stockout_penalty_scale", "rating_delta_scale", "min_rating",
               "max_rating", "cancel_penalty_percent", "max_contract_fraction", "expected_teams")
AUCTION_FIELDS = ("base_aggression", "first_store_aggression", "second_store_aggression", "value_haircut",
                  "bid_safety_ms", "snipe_window_s", "shade_bids", "shade_factor",
                  "min_budget_frac", "skip_ratio", "reserve_scale", "first_store_fallback")
TRADING_FIELDS = ("safety_stock", "preferred_duration", "cancel_trick", "rating_discount", "explore",
                  "queue_patience", "premium_step")
HELP = {
    "first_store_fallback": "when still unqualified, allow a minimum-price bid on an uncontested "
                            "profitable outpost under qualification pressure",
    "playing_ticks": "PLAYING length; inferred from the contract cap when omitted",
    "expected_teams": "number of competing teams if the roster is not visible",
    "min_budget_frac": "with a store already won, bid up to this share of cash on a further store even "
                       "when the cash reserve for stock is short (0 = never)",
    "shade_bids": "cap each bid at value minus the surplus of the best store still to come "
                  "(its expected price learned from closed rounds)",
    "skip_ratio": "while rivals cannot absorb the remaining stores, skip a store worth less than this "
                  "share of a better one still to come (0 = never skip; skipping leaves rivals that "
                  "follow the same rule fighting over the top stores)",
    "reserve_scale": "multiplier on the cash held back from bids for the first stock contracts "
                     "(below about 0.2 the bot runs short of working capital in long games)",
    "preferred_duration": "contract length when the server cap allows it; longer contracts make the "
                          "cancel trick cheaper per unit",
}


def _add_field(group, name: str) -> None:
    """One flag per Settings field, defaulting to the dataclass value: --name-with-dashes,
    or --no-name for a setting that is on by default."""
    f = Settings.__dataclass_fields__[name]
    default = f.default
    flag = "--" + name.replace("_", "-")
    if isinstance(default, bool):
        if default:
            group.add_argument("--no-" + name.replace("_", "-"), dest=name, action="store_false",
                               help=HELP.get(name, " "))
        else:
            group.add_argument(flag, dest=name, action="store_true", help=HELP.get(name, " "))
        group.set_defaults(**{name: default})
        return
    kind = {"int": int, "float": float}.get(str(f.type).split(" ")[0].replace("|", "").strip(), None)
    if kind is None:
        kind = type(default) if default is not None else int
    group.add_argument(flag, dest=name, type=kind, default=default, help=HELP.get(name, " "))


def parse_args(argv: list[str] | None = None) -> Settings:
    p = argparse.ArgumentParser(
        prog="spicebot",
        description="Spice Rush trading bot (auction, contracts, pricing).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--server", default="http://localhost:8080")
    p.add_argument("--api-key", required=True)
    p.add_argument("--display-name", default=None)
    for title, fields in (("game settings (ask the organizers)", GAME_FIELDS),
                          ("auction strategy", AUCTION_FIELDS), ("trading strategy", TRADING_FIELDS)):
        g = p.add_argument_group(title)
        for name in fields:
            _add_field(g, name)
    p.add_argument("--persist", action="store_true",
                   help="stay connected and play the next game after FINISHED")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    ns = vars(p.parse_args(argv))
    ns["server"] = ns["server"].rstrip("/")
    return Settings(**ns)

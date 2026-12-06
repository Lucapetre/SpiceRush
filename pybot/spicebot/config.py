"""Command-line settings and native model profiles.

Game settings that the server does not publish to players (game length, demand,
rating and contract parameters) default to the server defaults from the manual.
Organizers announce the real values before the competition; pass them on the
command line so the bot's formulas match the server exactly.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path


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
    auction_sniping: bool = False      # opt-in: cheap opening, then one deadline-aware counterbid
    snipe_lead_ms: int = 120           # extra time above transport/clock safety for the final bid
    snipe_cap_fraction: float = 1.0    # share of remaining economic cap used for the final jump
    uncontested_pickup: bool = False   # opt-in: bid minBid in snipe window on uncontested profitable stores
    alt_rank_scale: float = 0.0        # opt-in: shift future_threshold rank by share of rival slots
    snipe_end_fraction: float = 0.0    # opt-in: ramp snipe fraction up to this under urgency/contention

    # --- trading strategy ---
    safety_stock: float = 0.12         # stock buffer as a share of forecast sales
    preferred_duration: int = 12       # contract length when the cap allows more
    cancel_trick: bool = True          # cancel right before the last (overpriced) delivery
    rating_discount: float = 0.97      # per-tick discount on future rating benefits
    explore: bool = True               # tiny price dither to identify the demand curve
    queue_patience: bool = True        # keep a not-yet-activated contract while it can still deliver
    premium_step: int = 1              # supplier offer increase after a failed activation
    endgame_harvest_ticks: int = 0     # final ticks to harvest profit instead of defending rating (0 = off)
    endgame_rating_scale: float = 0.0  # multiplier on rating_value during endgame_harvest_ticks
    queue_max_wait: int = 0            # ticks to wait before cancelling unactivated queued contract (0 = old rule)
    rating_cash_guard: float = 0.0     # scale rating value down while cash < this many restock contracts (0 = off)

    persist: bool = False              # keep running for the next game after FINISHED
    log_level: str = "INFO"


GAME_FIELDS = ("playing_ticks", "demand_per_customer", "elasticity_k", "fulfillment_target",
               "fulfillment_reward_scale", "stockout_penalty_scale", "rating_delta_scale", "min_rating",
               "max_rating", "cancel_penalty_percent", "max_contract_fraction", "expected_teams")
AUCTION_FIELDS = ("base_aggression", "first_store_aggression", "second_store_aggression", "value_haircut",
                  "bid_safety_ms", "snipe_window_s", "shade_bids", "shade_factor",
                  "min_budget_frac", "skip_ratio", "reserve_scale", "first_store_fallback",
                  "auction_sniping", "snipe_lead_ms", "snipe_cap_fraction",
                  "uncontested_pickup", "alt_rank_scale", "snipe_end_fraction")
TRADING_FIELDS = ("safety_stock", "preferred_duration", "cancel_trick", "rating_discount", "explore",
                  "queue_patience", "premium_step", "endgame_harvest_ticks", "endgame_rating_scale",
                  "queue_max_wait", "rating_cash_guard")
HELP = {
    "auction_sniping": "open cheaply and reserve the bid cooldown for a final counterbid",
    "snipe_lead_ms": "milliseconds before the transport/clock safety boundary to send the final bid",
    "snipe_cap_fraction": "fraction of the remaining economic cap used for the final counterbid (0 to 1)",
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
    "endgame_harvest_ticks": "final ticks in which rating defense is scaled down to harvest maximum profit "
                             "(0 = off)",
    "endgame_rating_scale": "multiplier on rating_value during endgame_harvest_ticks (0.0 = ignore rating)",
    "uncontested_pickup": "bid minBid in the snipe window on uncontested profitable stores even when "
                          "selectivity/shading set cap=0",
    "alt_rank_scale": "shift future_threshold rank down by round(alt_rank_scale * other_slots) to account "
                      "for rival demand (0 = off)",
    "snipe_end_fraction": "ramp sniper jump fraction up toward this value on late or contested rounds (0 = off)",
    "queue_max_wait": "ticks to wait before cancelling an unactivated queued contract when queue_patience "
                      "is disabled (0 = legacy 2-tick / low-headroom rule)",
    "rating_cash_guard": "while free cash covers less than this many full restock contracts, scale the "
                         "value of rating down in proportion: grow working capital first, buy rating "
                         "with low prices later (0 = off)",
}


def _add_field(group, name: str) -> None:
    """Use dataclass defaults; booleans accept both --name and --no-name."""
    f = Settings.__dataclass_fields__[name]
    default = f.default
    flag = "--" + name.replace("_", "-")
    if isinstance(default, bool):
        group.add_argument(flag, action=argparse.BooleanOptionalAction, default=default,
                           help=HELP.get(name, " "))
        return
    kind = {"int": int, "float": float}.get(str(f.type).split(" ")[0].replace("|", "").strip(), None)
    if kind is None:
        kind = type(default) if default is not None else int
    group.add_argument(flag, dest=name, type=kind, default=default, help=HELP.get(name, " "))


def load_model(path: Path) -> dict:
    """Load a native training snapshot or an exported profile, without credentials.

    Profiles may freeze otherwise implicit defaults in ``settings``. The original
    ``params`` take precedence, followed by any explicit command-line options.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("model must be a JSON object")
    if "params" in data:
        if data.get("kind", "spice") != "spice":
            raise ValueError("spicebot can only load native spice models")
        params, defaults = data["params"], data.get("settings", {})
        if not isinstance(params, dict) or not isinstance(defaults, dict):
            raise ValueError("model params and settings must be JSON objects")
        values = {**defaults, **params}
    else:
        values = data
    allowed = set(GAME_FIELDS + AUCTION_FIELDS + TRADING_FIELDS)
    unknown = set(values) - allowed
    if unknown:
        raise ValueError("unknown model settings: " + ", ".join(sorted(unknown)))
    for name, value in values.items():
        default = Settings.__dataclass_fields__[name].default
        if default is None:
            valid = value is None or type(value) is int
        elif isinstance(default, bool):
            valid = type(value) is bool
        elif isinstance(default, int):
            valid = type(value) is int
        else:
            valid = type(value) in (int, float) and math.isfinite(value)
        if not valid:
            raise ValueError(f"invalid value for model setting {name}: {value!r}")
    return values


def parse_args(argv: list[str] | None = None) -> Settings:
    p = argparse.ArgumentParser(
        prog="spicebot",
        description="Spice Rush trading bot (auction, contracts, pricing).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--server", default="http://localhost:8080")
    p.add_argument("--api-key", required=True)
    p.add_argument("--display-name", default=None)
    p.add_argument("--model", type=Path, help="native model JSON or exported profile; explicit flags override it")
    for title, fields in (("game settings (ask the organizers)", GAME_FIELDS),
                          ("auction strategy", AUCTION_FIELDS), ("trading strategy", TRADING_FIELDS)):
        g = p.add_argument_group(title)
        for name in fields:
            _add_field(g, name)
    p.add_argument("--persist", action="store_true",
                   help="stay connected and play the next game after FINISHED")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = p.parse_args(argv)
    if args.model is not None:
        try:
            p.set_defaults(**load_model(args.model))
        except (OSError, ValueError) as error:
            p.error(f"cannot load model {args.model}: {error}")
        args = p.parse_args(argv)
    ns = vars(args)
    ns.pop("model")
    ns["server"] = ns["server"].rstrip("/")
    return Settings(**ns)

"""Independent auction proxies inspired by accepted bids in the LAN logs.

These are behavioural stress opponents, not reconstructions of the other
team's private code. Their trading uses the existing native trader.
"""
from __future__ import annotations

import math

from spicebot.auction import AuctionManager, Round

from .runtime import SpicebotAgent


# Final accepted rival bids in game 3 arrived 255-1002ms before round closure.
# Include a faster, unseen opponent as a stress case as well.
PROFILES = {
    "patient": {"window": 0.70, "value_fraction": 0.18, "jump": 0.8, "cash_fraction": 0.80},
    "late": {"window": 0.40, "value_fraction": 0.22, "jump": 1.0, "cash_fraction": 0.88},
    "penny": {"window": 0.65, "value_fraction": 0.14, "jump": 0.0, "cash_fraction": 0.70},
    "pressure": {"window": 1.05, "value_fraction": 0.30, "jump": 0.65, "cash_fraction": 0.92},
    "fast": {"window": 0.24, "value_fraction": 0.20, "jump": 1.0, "cash_fraction": 0.85},
}


class RivalAuction(AuctionManager):
    def __init__(self, bot, profile: str):
        self.profile = PROFILES[profile]
        super().__init__(bot)

    def cap_for(self, r: Round) -> int:
        bot, w = self.bot, self.bot.world
        sid = w.store_by_name.get(r.store_name)
        if sid is None or len(bot.my_stores) >= self.max_stores():
            return 0
        value, _ = self.store_value(sid)
        remaining = max(0, len(w.stores) - len(self.rounds))
        budget = max(0, bot.balance - self.reserve_for([*bot.my_stores, sid]))
        urgency = 1.8 if not bot.my_stores and remaining < 8 else 1.0
        cap = min(value * self.profile["value_fraction"] * urgency,
                  bot.balance * self.profile["cash_fraction"], budget)
        threshold = self.future_threshold(sid, self.max_stores() - len(bot.my_stores), remaining)
        if threshold and value < 0.65 * threshold and remaining > 5:
            # Logs also show several rival wins at exactly 1 on lesser outposts.
            cap = min(cap, int(self.settings.get("minBid") or 1))
        return int(max(0, min(cap, self.settings.get("maxBid") or 1000000)))

    def next_amount(self, r: Round, cap: int, time_left: float) -> int | None:
        if time_left > max(self.profile["window"], self.safety_s() + 0.07):
            return None
        minimum = int(self.settings.get("minBid") or 1)
        # Penny snipers reveal very little of their budget; jump snipers try to
        # end the duel in one bid. Both preserve their working capital.
        amount = max(minimum, r.high + max(1, math.ceil((cap - r.high) * self.profile["jump"])))
        return min(cap, amount) if cap > r.high and cap >= minimum else None


class RivalAgent(SpicebotAgent):
    def __init__(self, engine, team, vt, profile="patient", latency_ms=20):
        # A strong trader prevents auction wins against a weak trading policy
        # from masquerading as strategic progress.
        super().__init__(engine, team, vt, {
            "auction_sniping": True, "bid_safety_ms": 30, "reserve_scale": 0.3,
            "preferred_duration": 20, "value_haircut": 0.6, "safety_stock": 0.0,
            "queue_patience": False, "premium_step": 5, "rating_discount": 0.978,
        }, latency_ms)
        self.bot.auction = RivalAuction(self.bot, profile)

"""Opponents calibrated on the recorded practice games (SpiceRush/logs/*.zip).

Six practice games with about 20 teams each, all with SEQUENTIAL auctions and 500 ticks.
These bots copy the observed behaviour; they are not the other teams' code.

Auction styles (amounts as a share of the starting cash):

* diana   - one jump 0.14-1.1 s before close: big store 0.80-0.92, then a small store
            0.03-0.14 (Diana, Ioan, Byte M3 Pro, alpha-zeta, Octabot).
* stefan  - one bid 0.02-0.11 s before close straight to a target: big store 0.69-0.80,
            then a small store 0.15-0.25.
* ladder  - opens near the start of the round and raises 25-50 % every ~0.5 s until about
            7 s before close; sometimes one late bid (Andrei, alpha, beta, g5, the Houses).
* penny   - opens at 50 with small raises and low caps (Echipa 13/14, Q Jumper).
* fixed   - fixed round amounts 0.3-1.5 s before close (pi, gamma, phi, Mace, Bot 2/3/5).

Big two-zone stores sold for 45-95k, small ones for 1-10k. Top teams spent 75-96k:
one big store at 85-90k plus one cheap store.

Trading, the same for every style: the native trader with 50-tick contracts and the cancel
trick, but the price follows the field's path instead of the trader's own optimum. While
stock is short (capital is tight after the auction) the price rises until demand fits the
shelf, so fill stays near 1.00 as in the logs. Otherwise it is about 0.47-0.53 R until
55-70 % of the game, then rises linearly to about 0.62-0.67 R at the end. R is the
reservation price, 3 x the average supplier price. Logged teams ended with ratings of 4-5.
Teams pricing a flat ~0.65 R ended near 1-2 and far down the standings.
"""
from __future__ import annotations

import hashlib
import math
import random

from spicebot.auction import AuctionManager, Round
from spicebot.model import PriceProblem

from .runtime import SpicebotAgent

PROFILES = {
    "diana": dict(mode="jump", window=(0.14, 1.10), big=(0.80, 0.92), small=(0.03, 0.14), late_p=0.0),
    "stefan": dict(mode="jump", window=(0.02, 0.11), big=(0.69, 0.80), small=(0.15, 0.25), late_p=0.0),
    "ladder": dict(mode="ladder", window=(0.24, 0.50), big=(0.55, 0.88), small=(0.15, 0.33), late_p=0.3,
                   raise_=(1.25, 1.5), stop_s=7.0, open_=(300, 4500)),
    "penny": dict(mode="ladder", window=(0.15, 0.40), big=(0.30, 0.55), small=(0.05, 0.10), late_p=0.5,
                  raise_=(1.03, 1.10), stop_s=0.6, open_=(50, 50)),
    "fixed": dict(mode="fixed", window=(0.30, 1.50), big=(0.70, 0.76), small=(0.21, 0.26), late_p=0.0),
}

# Contract habits shared by the logged teams.
TRADE = {"preferred_duration": 50, "cancel_trick": True, "safety_stock": 0.15, "queue_patience": False,
         "premium_step": 1, "rating_discount": 0.97, "reserve_scale": 0.3, "bid_safety_ms": 10}


def _rng(*parts) -> random.Random:
    h = hashlib.blake2s(":".join(map(str, parts)).encode(), digest_size=8).digest()
    return random.Random(int.from_bytes(h, "big"))


class FieldAuction(AuctionManager):
    def __init__(self, bot, profile: str, seed: int, team: str):
        self.profile = PROFILES[profile]
        self.seed, self.team = seed, team
        rng = _rng(seed, team, "auction")
        # Each logged team bid fairly consistent amounts across rounds.
        self.big_frac = rng.uniform(*self.profile["big"])
        self.small_frac = rng.uniform(*self.profile["small"])
        super().__init__(bot)

    def is_big(self, sid: int) -> bool:
        values = sorted((self.store_value(s)[0] for s in self.bot.world.stores), reverse=True)
        if not values:
            return False
        return self.store_value(sid)[0] >= values[max(0, int(0.35 * len(values)) - 1)]

    def cap_for(self, r: Round) -> int:
        bot, w = self.bot, self.bot.world
        sid = w.store_by_name.get(r.store_name)
        if sid is None or len(bot.my_stores) >= self.max_stores():
            return 0
        start = float(self.settings.get("startingBalance") or 100_000)
        remaining = max(0, len(w.stores) - len(self.rounds))
        big = self.is_big(sid)
        if not bot.my_stores:
            frac = self.big_frac if big else (self.small_frac if remaining < 12 else 0.0)
            if remaining < 6:
                frac = max(frac, 0.6 * bot.balance / start)  # qualify at almost any price
            keep = 1500
        else:
            frac = min(self.small_frac * 2, self.big_frac) if big else self.small_frac
            keep = 3000
        cap = int(frac * start)
        if self.profile["mode"] == "fixed":
            cap = int(round(cap, -2))
        return int(max(0, min(cap, bot.balance - keep, self.settings.get("maxBid") or 1_000_000)))

    def next_amount(self, r: Round, cap: int, time_left: float) -> int | None:
        p = self.profile
        minimum = int(self.settings.get("minBid") or 1)
        if cap <= r.high or cap < minimum:
            return None
        rr = _rng(self.seed, self.team, r.id)
        late_at = rr.uniform(*p["window"])
        if p["mode"] in ("jump", "fixed"):
            return cap if time_left <= late_at else None
        late = rr.random() < p["late_p"]
        step = _rng(self.seed, self.team, r.id, r.high).uniform(*p["raise_"])
        if time_left > p["stop_s"]:
            if r.high <= 0:
                return min(cap, max(minimum, int(rr.uniform(*p["open_"]))))
            return min(cap, int(max(r.high + max(1, int(0.01 * r.high)), r.high * step)))
        if late and time_left <= late_at:
            return min(cap, int(max(r.high + 1, r.high * step)))
        return None


class ScheduledPriceProblem(PriceProblem):
    """Answers with the scheduled price (raised to clear a short shelf) when `target` is set."""
    target: int | None = None

    def solve(self):
        if self.target is None:
            return super().solve()
        price = self.target
        if self.stock is not None:
            top = max(2, int(math.ceil(self.reservation)))
            while price < top and self.evaluate(price)[2] > self.stock:
                price += 1
        val, sold, willing = self.evaluate(price)
        return val, price, sold, willing

    def best(self, explore_offset: int = 0):
        if self.target is None:
            return super().best(explore_offset)
        _, price, sold, willing = self.solve()
        return price, sold, willing


def schedule_fraction(t: int, T: int, lo: float, hi: float, knee: float) -> float:
    x = t / max(1, T)
    return lo if x < knee else lo + (hi - lo) * (x - knee) / max(1e-6, 1 - knee)


class FieldAgent(SpicebotAgent):
    kind = "field"

    def __init__(self, engine, team, vt, profile: str = "diana", latency_ms: int = 20, seed: int = 0):
        super().__init__(engine, team, vt, dict(TRADE), latency_ms)
        bot = self.bot
        bot.auction = FieldAuction(bot, profile, seed, team)
        rng = _rng(seed, team, "prices")
        self.schedule = (rng.uniform(0.47, 0.53), rng.uniform(0.62, 0.67), rng.uniform(0.55, 0.70))
        trader = bot.trader
        problem = type("TeamScheduledPriceProblem", (ScheduledPriceProblem,), {})
        trader.problem_cls = problem
        plan_store = trader.plan_store

        def scheduled_plan_store(b, t, last_tick, acts, cash):
            _, res = trader.calib.estimate()
            problem.target = max(1, int(round(schedule_fraction(t + 1, bot.T, *self.schedule) * res)))
            try:
                return plan_store(b, t, last_tick, acts, cash)
            finally:
                problem.target = None

        trader.plan_store = scheduled_plan_store

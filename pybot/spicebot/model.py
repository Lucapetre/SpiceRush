"""Game arithmetic replicated from the server, plus the economics the bot optimises.

Everything that mirrors server code says which Java method it follows
(SimulationEngine, ContractRefundCalculator). Rounding follows Java's
Math.round (half up), not Python's banker's rounding.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

# A price at or above the reservation price means zero willing demand: no
# sales, no stockout penalty and no price-comparison effect. Used whenever a
# store has nothing to sell.
BLOCK_PRICE = 1_000_000


def jround(x: float) -> int:
    """Java Math.round(double): round half up."""
    return math.floor(x + 0.5)


def demand_fraction(price: float, reservation: float) -> float:
    """SimulationEngine.simulateShopping: max(0, 1 - price / (k * wholesale))."""
    if reservation <= 0:
        return 1.0
    return max(0.0, 1.0 - price / reservation)


def zone_customers(population: int, rating: float, rating_sum: float, n_stores: int) -> int:
    """Customers a store receives from one zone."""
    if rating_sum > 0:
        return jround(population * rating / rating_sum)
    return population // max(1, n_stores)


def willing_units(customers: int, demand_per_customer: float, fraction: float) -> int:
    """round(round(customers * DEMAND_PER_CUSTOMER) * fraction)."""
    pool = jround(customers * demand_per_customer)
    return jround(pool * fraction)


@dataclass
class Rules:
    demand_per_customer: float = 1.5
    elasticity_k: float = 3.0
    fulfillment_target: float = 0.8
    fulfillment_reward_scale: float = 0.02
    stockout_penalty_scale: float = 0.05
    rating_delta_scale: float = 0.05
    min_rating: float = 0.5
    max_rating: float = 5.0
    cancel_penalty_percent: int = 20

    @property
    def keep_fraction(self) -> float:
        """Share of the remaining cost refunded on cancellation."""
        return 1.0 - self.cancel_penalty_percent / 100.0

    def fulfillment_delta(self, demanded: int, sold: int) -> float:
        """SimulationEngine.computeFulfillmentDelta."""
        if demanded <= 0:
            return 0.0
        f = sold / demanded
        if f >= self.fulfillment_target:
            return (f - self.fulfillment_target) * self.fulfillment_reward_scale
        return -(self.fulfillment_target - f) * self.stockout_penalty_scale

    def clamp_rating(self, r: float) -> float:
        return min(self.max_rating, max(self.min_rating, r))


def contract_refund(price: int, qty: int, duration: int, start_tick: int | None,
                    end_tick: int, current_tick: int, penalty_percent: int) -> int:
    """ContractRefundCalculator.calculate (also the contract's live score value)."""
    if start_tick is None and current_tick >= end_tick:
        return 0
    cost_per_tick = price * qty
    original = cost_per_tick * duration
    remaining = duration
    if start_tick is not None:
        remaining = max(0, duration - (current_tick - start_tick))
    remaining_cost = cost_per_tick * remaining
    penalty = (remaining_cost // 100) * penalty_percent + (remaining_cost % 100) * penalty_percent // 100
    return max(0, min(original, remaining_cost - penalty))


def contract_plan(duration: int, submit_tick: int, last_tick: int, cancel_trick: bool,
                  keep_fraction: float) -> tuple[int, float]:
    """Deliveries and price-multiplier of the net cost for a contract submitted
    after tick `submit_tick`, assuming it activates on the next tick.

    Returns (deliveries, cost_ticks): net cost = offeredPrice * qty * cost_ticks.

    * Ends inside the game, cancel trick: deliveries at s+2..s+D-1, then cancel
      before the last one and get keep_fraction * 2 ticks of cost back.
    * Ends inside the game, no trick: D-1 deliveries, no refund.
    * Extends past the final tick: deliveries until the end and its cancellation
      value counts in the final net worth.
    """
    start = submit_tick + 1
    end = submit_tick + duration
    if end <= last_tick:
        if cancel_trick and duration >= 3:
            return duration - 2, duration - keep_fraction * 2
        return duration - 1, float(duration)
    deliveries = last_tick - start
    refund_ticks = duration - (last_tick - start)
    return deliveries, duration - keep_fraction * refund_ticks


def unit_cost(offered_price: float, duration: int, submit_tick: int, last_tick: int,
              cancel_trick: bool, keep_fraction: float) -> float:
    deliveries, cost_ticks = contract_plan(duration, submit_tick, last_tick, cancel_trick, keep_fraction)
    if deliveries <= 0:
        return math.inf
    return offered_price * cost_ticks / deliveries


# --------------------------------------------------------------------------
# Price optimisation for one store and one tick.
# --------------------------------------------------------------------------

@dataclass
class ZoneView:
    zone_id: int
    population: int
    customers: int          # our customers in this zone next tick
    others_rating: float    # sum of the other eligible stores' ratings
    others_units: float     # estimated units the other stores sell here
    others_price: float     # estimated average price of those units

    @property
    def contested(self) -> bool:
        return self.others_units > 0.5


@dataclass
class PriceProblem:
    zones: list[ZoneView]
    rules: Rules
    d: float                 # demand per customer (calibrated)
    reservation: float       # reservation price R (calibrated)
    rating: float            # our current rating
    rating_value: float      # value of +1.0 rating for the rest of the game
    stock: int | None        # units on the shelf at shopping time; None = unconstrained
    unit_cost: float = 0.0   # used when unconstrained: profit = (p - unit_cost) * sold
    leftover_value: float = 0.0  # value of an unsold unit carried forward
    keep_cap: int = 10**9    # leftover beyond this overflows on the next delivery

    def evaluate(self, price: int) -> tuple[float, int, int]:
        """Return (objective, sold, willing) for a candidate price."""
        frac = demand_fraction(price, self.reservation)
        willing_z = [willing_units(z.customers, self.d, frac) for z in self.zones]
        willing = sum(willing_z)
        if self.stock is None:
            sold = willing
            money = (price - self.unit_cost) * sold
        else:
            sold = min(willing, self.stock)
            left = self.stock - sold
            money = price * sold + self.leftover_value * min(left, self.keep_cap)

        dr = self.rules.fulfillment_delta(willing, sold)
        if sold > 0 and willing > 0:
            adj = 0.0
            for z, wz in zip(self.zones, willing_z):
                if wz <= 0 or not z.contested:
                    continue
                ours = sold * wz / willing
                avg = (ours * price + z.others_units * z.others_price) / (ours + z.others_units)
                if avg > 0:
                    adj += (ours / sold) * (avg - price) / avg
            dr += self.rules.rating_delta_scale * adj
        dr_eff = self.rules.clamp_rating(self.rating + dr) - self.rating
        return money + self.rating_value * dr_eff, sold, willing

    def solve(self) -> tuple[float, int, int, int]:
        """Best integer price; returns (objective, price, sold, willing)."""
        top = max(2, int(math.ceil(self.reservation)))
        best_val, best = -math.inf, (BLOCK_PRICE, 0, 0)
        for p in range(1, top + 1):
            val, sold, willing = self.evaluate(p)
            # ">=" prefers the higher price on ties: same value, fewer units used.
            if val >= best_val - 1e-9:
                best_val, best = val, (p, sold, willing)
        if self.stock is not None:
            block_val, _, _ = self.evaluate(BLOCK_PRICE)
            if block_val > best_val + 1e-9 or best[1] == 0:
                return block_val, BLOCK_PRICE, 0, 0
        return (best_val, *best)

    def best(self, explore_offset: int = 0) -> tuple[int, int, int]:
        """Best integer price; returns (price, sold, willing)."""
        _, price, sold, willing = self.solve()
        if explore_offset and sold > 0 and price != BLOCK_PRICE:
            top = max(2, int(math.ceil(self.reservation)))
            p2 = min(top - 1, max(1, price + explore_offset))
            _, s2, w2 = self.evaluate(p2)
            if s2 > 0:
                return p2, s2, w2
        return price, sold, willing


# --------------------------------------------------------------------------
# Online calibration of the demand curve: sold / customers = d * (1 - p / R)
# --------------------------------------------------------------------------

class DemandCalibrator:
    """Weighted least squares of sold/customers = a - b * price on uncensored
    ticks (shelf not emptied). The level near the prices we actually charge is
    taken from the data; the slope is shrunk toward the announced reservation
    price unless our prices varied enough to measure it."""

    def __init__(self, d0: float, r0: float, prior_price_sd: float = 1.5):
        self.d0 = d0
        self.r0 = r0
        self.prior_price_sd = prior_price_sd
        self.obs: deque[tuple[float, float, float]] = deque(maxlen=80)  # (price, customers, sold)
        self._cache: tuple[float, float] | None = None

    def reset_prior(self, d0: float, r0: float) -> None:
        self.d0, self.r0 = d0, r0
        self._cache = None

    def add(self, price: float, customers: float, sold: float) -> None:
        if customers <= 0 or price <= 0:
            return
        self.obs.append((price, customers, sold))
        self._cache = None

    def price_spread(self) -> float:
        if not self.obs:
            return 0.0
        ps = [o[0] for o in self.obs]
        return max(ps) - min(ps)

    def estimate(self) -> tuple[float, float]:
        if self._cache is not None:
            return self._cache
        if len(self.obs) < 2:
            self._cache = (self.d0, self.r0)
            return self._cache
        pts = [(p, s / c, c) for p, c, s in self.obs]
        sw = sum(w for _, _, w in pts)
        mp = sum(w * p for p, _, w in pts) / sw
        my = sum(w * y for _, y, w in pts) / sw
        sxx = sum(w * (p - mp) ** 2 for p, _, w in pts)
        sxy = sum(w * (p - mp) * (y - my) for p, y, w in pts)
        b_prior = my / (self.r0 - mp) if self.r0 > mp + 1 else self.d0 / self.r0
        lam = sw * self.prior_price_sd ** 2
        b_data = -sxy / sxx if sxx > 1e-9 else b_prior
        b = (sxx * b_data + lam * b_prior) / (sxx + lam)
        a = my + b * mp
        if a <= 0 or b <= 0 or my <= 0:
            self._cache = (self.d0, self.r0)
            return self._cache
        d = min(3 * self.d0, max(0.3 * self.d0, a))
        r = a / b
        p_max = max(p for p, _, _ in self.obs)
        r = min(2.5 * self.r0, max(0.5 * self.r0, p_max + 1, r))
        self._cache = (d, r)
        return self._cache

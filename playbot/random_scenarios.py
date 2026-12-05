"""Seeded, single-product contest scenarios; no server or third-party packages."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import random

if __package__:
    from .strategy_common import Json, Rules
else:
    from strategy_common import Json, Rules


TOPOLOGIES = ("crowded", "clusters", "hubs", "isolated")


@dataclass
class Scenario:
    seed: int
    topology: str
    stores: list[Json]
    zones: list[Json]
    suppliers: list[Json]
    rules: Rules
    settings: Json
    auction_strategy: str = "SEQUENTIAL"
    tick_interval_ms: int = 2000
    initial_rating: float = 3.0
    public_prices: bool = False

    def to_dict(self) -> Json:
        return {"format_version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, data: Json) -> Scenario:
        data = dict(data)
        if data.pop("format_version", None) != 1:
            raise ValueError("Unsupported scenario format_version")
        data["rules"] = Rules(**data["rules"])
        result = cls(**data)
        result.validate()
        return result

    def validate(self) -> None:
        if not self.stores or not self.zones or not self.suppliers:
            raise ValueError("A scenario needs outposts, tribes and suppliers")
        for records in (self.stores, self.zones, self.suppliers):
            ids, names = [r["id"] for r in records], [r["name"] for r in records]
            if len(set(ids)) != len(ids) or len(set(names)) != len(names):
                raise ValueError("Scenario IDs and names must be unique within each collection")
        zone_names = {z["name"] for z in self.zones}
        used = set()
        for store in self.stores:
            memberships = set(store["zones"])
            if not memberships or not memberships <= zone_names or store["shelfCapacity"] <= 0:
                raise ValueError("Every outpost needs positive capacity and valid tribe membership")
            used.update(memberships)
        if used != zone_names or any(z["population"] <= 0 for z in self.zones):
            raise ValueError("Every tribe needs positive population and at least one outpost")
        for supplier in self.suppliers:
            if (supplier["pricePerUnit"] <= 0 or supplier["capacityPerTick"] <= 0
                    or (supplier["productCategory"], supplier["qualityTier"]) != ("PRODUCE", "STANDARD")):
                raise ValueError("The simulator supports positive PRODUCE/STANDARD suppliers only")
        r = self.rules
        if (not 1 <= r.playing_ticks <= 100_000 or not 0 < r.duration_fraction <= 1
                or not 0 <= r.cancel_penalty <= 1 or r.elasticity <= 0 or r.demand_per_customer < 0
                or not 0 < r.min_rating <= self.initial_rating <= r.max_rating
                or not 0 <= r.fulfillment_target <= 1 or r.max_contracts <= 0
                or min(r.fulfillment_reward, r.stockout_penalty, r.rating_scale) < 0):
            raise ValueError("Invalid simulation rules")
        if self.auction_strategy != "SEQUENTIAL":
            raise ValueError("Only SEQUENTIAL auctions are simulated: the competition never uses ZONE_PARALLEL")
        if (not 500 <= self.tick_interval_ms <= 60000
                or self.settings["startingBalance"] <= 0 or self.settings["roundDurationSeconds"] <= 0
                or self.settings["bidCooldownMs"] <= 0 or self.settings["pollIntervalMs"] <= 0
                or self.settings["maxStoresPerTeam"] <= 0
                or not 0 < self.settings["minBid"] <= self.settings["maxBid"]):
            raise ValueError("Invalid auction or timing settings")


def generate_scenario(seed: int, ticks: int = 50, topology: str = "random",
                      tribes: int | None = None, auction: str = "random",
                      tick_interval_ms: int = 2000) -> Scenario:
    """Generate exactly 40 outposts for 20 players, with two ownership slots each.

    Physical coordinates do not affect the engine; membership is the map's
    economic topology. All randomness is local so saving a seed reproduces it.
    Auctions are always SEQUENTIAL. `auction="random"` (the default) only keeps
    the random draw that used to pick the mode, so old seeds give the same maps.
    """
    rng = random.Random(seed)
    if topology == "random":
        topology = rng.choice(TOPOLOGIES if tribes in (None, 40) else TOPOLOGIES[:-1])
    if topology not in TOPOLOGIES:
        raise ValueError(f"Unknown topology: {topology}")
    if tribes is not None and not 1 <= tribes <= 40:
        raise ValueError("Tribes must be between 1 and 40")
    if topology == "isolated" and tribes not in (None, 40):
        raise ValueError("Isolated topology requires 40 tribes")
    count = tribes if tribes is not None else {
        "crowded": rng.randint(1, 3), "clusters": rng.randint(4, 20),
        "hubs": rng.randint(4, 20), "isolated": 40,
    }[topology]
    zone_names = [f"Tribe {index + 1:02d}" for index in range(count)]
    # Plant every tribe at least once, then vary how crowded the remaining
    # tribes are. Shuffling breaks any relation between IDs and location value.
    primary = list(zone_names)
    weights = [rng.uniform(0.3, 2.0) for _ in zone_names]
    primary.extend(rng.choices(zone_names, weights=weights, k=40 - count))
    rng.shuffle(primary)
    stores = []
    for index, zone in enumerate(primary):
        membership = {zone}
        if topology == "hubs" and count > 1 and rng.random() < 0.6:
            extras = rng.sample([z for z in zone_names if z != zone], rng.randint(1, min(2, count - 1)))
            membership.update(extras)
        stores.append({"id": index + 1, "name": f"Outpost {index + 1:02d}",
                       "shelfCapacity": rng.randrange(100, 801, 25), "zones": sorted(membership)})
    population = rng.randint(4000, 16000)
    population_weights = [rng.uniform(0.25, 2.5) for _ in zone_names]
    total_weight = sum(population_weights)
    zones = [{"id": index + 1, "name": name,
              "population": max(1, round(population * population_weights[index] / total_weight))}
             for index, name in enumerate(zone_names)]
    rules = Rules(ticks)
    supplier_count = rng.randint(3, 5)
    base_price = rng.randint(12, 30)
    prices = [base_price + rng.randint(0, 10) for _ in range(supplier_count)]
    reserve_price = rules.elasticity * sum(prices) / len(prices)
    effective_cost = min(prices) * rules.duration / max(1, rules.duration - 1)
    price = min(reserve_price, (reserve_price + effective_cost) / 2)
    demand = {store["id"]: 0.0 for store in stores}
    for zone in zones:
        members = [s for s in stores if zone["name"] in s["zones"]]
        for store in members:
            demand[store["id"]] += zone["population"] / len(members) * rules.demand_per_customer
    throughput = sum(min(s["shelfCapacity"], demand[s["id"]] * (1 - price / reserve_price)) for s in stores)
    supply = max(100, math.ceil(throughput * rng.uniform(0.55, 1.5)))
    capacities = [rng.uniform(0.5, 1.5) for _ in prices]
    capacity_sum = sum(capacities)
    suppliers = [{"id": index + 1, "name": f"Supplier {index + 1}",
                  "productCategory": "PRODUCE", "qualityTier": "STANDARD", "pricePerUnit": price,
                  "capacityPerTick": max(1, round(supply * capacities[index] / capacity_sum))}
                 for index, price in enumerate(prices)]
    if auction.upper() not in ("RANDOM", "SEQUENTIAL"):
        raise ValueError("Only SEQUENTIAL auctions are simulated: the competition never uses ZONE_PARALLEL")
    if auction.upper() == "RANDOM":
        rng.choice((0, 1))  # the former auction-mode draw; kept so seeds reproduce the same scenarios
    auction = "SEQUENTIAL"
    result = Scenario(seed, topology, stores, zones, suppliers, rules, {
        "startingBalance": rng.randrange(70000, 140001, 10000),
        "roundDurationSeconds": 10, "pollIntervalMs": 250, "bidCooldownMs": 500,
        "maxStoresPerTeam": 2, "minBid": 1, "maxBid": 1_000_000,
    }, auction_strategy=auction, tick_interval_ms=tick_interval_ms)
    result.validate()
    return result

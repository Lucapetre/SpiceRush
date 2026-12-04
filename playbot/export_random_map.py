#!/usr/bin/env python3
"""Export a seeded 40-outpost scenario as a server map ZIP and editable sources."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
import math
from pathlib import Path
import random
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

if __package__:
    from .random_scenarios import Scenario, generate_scenario
else:
    from random_scenarios import Scenario, generate_scenario


PALETTE = ("#d9aa57", "#58b9ab", "#a493dc", "#dc8c66", "#8ebc69", "#e1be73", "#709ed4", "#ce8fa9", "#72bfb9", "#d79e83")


def intersection_positions(scenario: Scenario, centers: dict, radius: int, rng: random.Random) -> dict:
    """Populate each overlap lens and keep exclusive stores in every tribe.

    A 5000 m grid with 3000 m radii has horizontal/vertical overlaps without
    diagonal or triple intersections. Membership comes from these positions.
    """
    names = list(centers)
    pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1:]
             if math.dist(centers[a], centers[b]) < 2 * radius]
    if not pairs or len(names) + len(pairs) > len(scenario.stores):
        raise ValueError("Intersections need at least two tribes and enough outposts for each tribe and overlap; use 2–16 tribes")
    exclusive_count = 2 if 2 * len(names) + len(pairs) <= len(scenario.stores) else 1
    slots = []
    for zone in names:
        rotation = rng.random() * math.tau
        for index in range(exclusive_count):
            angle = rotation + index * math.tau / exclusive_count
            center = centers[zone]
            slots.append((center[0] + 1300 * math.cos(angle), center[1] + 1300 * math.sin(angle)))
    rng.shuffle(pairs)
    remaining = len(scenario.stores) - len(slots)
    counts = [remaining // len(pairs) + (index < remaining % len(pairs)) for index in range(len(pairs))]
    for (a, b), count in zip(pairs, counts):
        start, end = centers[a], centers[b]
        distance = math.dist(start, end)
        direction = ((end[0] - start[0]) / distance, (end[1] - start[1]) / distance)
        midpoint = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
        columns = math.ceil(math.sqrt(count / 3))
        rows = math.ceil(count / columns)
        for index in range(count):
            along = 400 * (index % columns / (columns - 1) - 0.5) if columns > 1 else 0
            across = 1800 * (index // columns / (rows - 1) - 0.5) if rows > 1 else 0
            slots.append((midpoint[0] + direction[0] * along - direction[1] * across,
                          midpoint[1] + direction[1] * along + direction[0] * across))
    rng.shuffle(slots)
    positions = {}
    for store, point in zip(scenario.stores, slots):
        store["zones"] = [zone for zone, center in centers.items() if math.dist(point, center) <= radius]
        if not 1 <= len(store["zones"]) <= 2:
            raise ValueError("Intersection placement produced invalid tribe membership")
        positions[store["name"]] = point
    scenario.topology = "hubs"
    return positions


def map_assets(scenario: Scenario, intersections: bool = False) -> tuple[dict, Scenario]:
    """Export disjoint memberships, or derive shared memberships from geometry."""
    scenario.validate()
    if len(scenario.stores) != 40 or scenario.settings["maxStoresPerTeam"] != 2:
        raise ValueError("The contest map requires 40 outposts and a two-outpost limit")
    if not intersections and any(len(store["zones"]) != 1 for store in scenario.stores):
        raise ValueError("Geographic export requires crowded, clusters or isolated topology with one tribe per outpost")
    result = Scenario.from_dict(deepcopy(scenario.to_dict()))
    prefix = f"R{scenario.seed}{'I' if intersections else ''}"
    renamed_zones = {zone["name"]: f"{prefix} {zone['name']}" for zone in result.zones}
    for zone in result.zones:
        zone["name"] = renamed_zones[zone["name"]]
    for store in result.stores:
        store["name"] = f"{prefix} {store['name']}"
        store["zones"] = [renamed_zones[z] for z in store["zones"]]
    for supplier in result.suppliers:
        supplier["name"] = f"{prefix} {supplier['name']}"

    name = f"40 Outposts - Seed {scenario.seed} ({len(result.zones)} Tribes{', Intersections' if intersections else ''})"
    cols = math.ceil(math.sqrt(len(result.zones) * 1.4))
    rows = math.ceil(len(result.zones) / cols)
    radius, spacing, meters_per_degree = 3000, 5000 if intersections else 9000, 111000
    rng = random.Random(scenario.seed ^ 0x6E0)
    centers = {}
    zones_geo, stores_geo = [], []
    for index, zone in enumerate(result.zones):
        center = ((index % cols - (cols - 1) / 2) * spacing,
                  ((rows - 1) / 2 - index // cols) * spacing)
        centers[zone["name"]] = center
        zones_geo.append({"name": zone["name"], "population": zone["population"], "c": PALETTE[index % len(PALETTE)],
                          "center": [round(x / meters_per_degree, 9) for x in center], "radiusMeters": radius})
    shared_positions = intersection_positions(result, centers, radius, rng) if intersections else None
    for zone in result.zones:
        center = centers[zone["name"]]
        members = [s for s in result.stores if zone["name"] in s["zones"]]
        rotation = rng.random() * math.tau
        for offset, store in enumerate(members):
            if shared_positions is not None and store["zones"][0] != zone["name"]:
                continue  # A shared outpost gets one marker, not one per tribe.
            angle = rotation + offset * math.pi * (3 - math.sqrt(5))
            distance = radius * (0.25 + 0.55 * math.sqrt((offset + 0.5) / len(members)))
            point = shared_positions[store["name"]] if shared_positions is not None else (
                center[0] + distance * math.cos(angle), center[1] + distance * math.sin(angle))
            stores_geo.append({"name": store["name"], "shelfCapacity": store["shelfCapacity"],
                               "lng": round(point[0] / meters_per_degree, 9),
                               "lat": round(point[1] / meters_per_degree, 9),
                               "zones": list(store["zones"]), "markerLabel": str(store["id"])})
    stores_geo.sort(key=lambda store: int(store["markerLabel"]))
    padding = radius * 1.4
    bbox = {"minLng": (min(c[0] for c in centers.values()) - padding) / meters_per_degree,
            "maxLng": (max(c[0] for c in centers.values()) + padding) / meters_per_degree,
            "minLat": (min(c[1] for c in centers.values()) - padding) / meters_per_degree,
            "maxLat": (max(c[1] for c in centers.values()) + padding) / meters_per_degree}
    rules, settings = result.rules, result.settings
    shared_count = sum(len(s["zones"]) > 1 for s in result.stores)
    intersection_count = len({tuple(s["zones"]) for s in result.stores if len(s["zones"]) > 1})
    description = (f"Seeded {result.topology} map for 20 players: 40 outposts, {len(result.zones)} tribes, "
                   f"{shared_count} shared outposts in {intersection_count} intersections. "
                   "Randomized populations, shelves, supplier prices and capacities. Includes browser geometry.")
    configuration = {
        "startingBalance": settings["startingBalance"], "playingTicks": rules.playing_ticks,
        "tickIntervalMs": result.tick_interval_ms, "auctionRoundDurationSeconds": settings["roundDurationSeconds"],
        "auctionPollIntervalMs": settings["pollIntervalMs"], "auctionBidCooldownMs": settings["bidCooldownMs"],
        "auctionMaxStoresPerTeam": settings["maxStoresPerTeam"], "auctionMinBid": settings["minBid"],
        "auctionMaxBid": settings["maxBid"], "auctionStrategy": result.auction_strategy,
        "maxContractDurationFraction": rules.duration_fraction, "contractCancelPenaltyPercent": round(rules.cancel_penalty * 100),
        "initialRating": result.initial_rating, "minRating": rules.min_rating, "maxRating": rules.max_rating,
        "demandPerCustomer": rules.demand_per_customer, "demandElasticityK": rules.elasticity,
        "fulfillmentTarget": rules.fulfillment_target, "fulfillmentRewardScale": rules.fulfillment_reward,
        "stockoutPenaltyScale": rules.stockout_penalty, "ratingDeltaScale": rules.rating_scale,
        "publicStoreVisibility": result.public_prices, "exposeQueuedDemand": False, "spectatorPriceVisibility": True,
    }
    assets = {
        "map.yaml": {"name": name, "description": description},
        "stores.yaml": {"stores": [{"name": s["name"], "shelfCapacity": s["shelfCapacity"]} for s in result.stores]},
        "zones.yaml": {"zones": [{"name": z["name"], "population": z["population"],
                                  "stores": [s["name"] for s in result.stores if z["name"] in s["zones"]]} for z in result.zones]},
        "suppliers.yaml": {"suppliers": [{k: v for k, v in s.items() if k != "id"} for s in result.suppliers]},
        "outline.json": {"name": name, "description": description, "bbox": bbox, "boundary": [], "silhouette": []},
        "stores-geo.json": stores_geo, "zones-geo.json": zones_geo,
        "generation.json": {"generator": "playbot/export_random_map.py", "seed": result.seed,
                            "topology": result.topology, "players": 20, "outposts": 40,
                            "intersections": intersections, "sharedOutposts": shared_count,
                            "intersectionCount": intersection_count,
                            "gameConfiguration": configuration},
    }
    return assets, result


def export_map(scenario: Scenario, destination: Path, intersections: bool = False) -> Path:
    if destination.suffix.lower() != ".zip":
        raise ValueError("Map destination must end in .zip")
    assets, exported = map_assets(scenario, intersections)
    directory = destination.with_suffix("")
    directory.mkdir(parents=True, exist_ok=True)
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        for filename, data in assets.items():
            # JSON is a YAML subset, so the four .yaml files need no dependency.
            payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
            (directory / filename).write_text(payload, encoding="utf-8")
            entry = ZipInfo(filename, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            archive.writestr(entry, payload.encode("utf-8"))
    (directory / "scenario.json").write_text(json.dumps(exported.to_dict(), indent=2) + "\n", encoding="utf-8")
    population = sum(z["population"] for z in exported.zones)
    supply = sum(s["capacityPerTick"] for s in exported.suppliers)
    shared_count = assets["generation.json"]["sharedOutposts"]
    intersection_count = assets["generation.json"]["intersectionCount"]
    membership_description = (f"{40 - shared_count} exclusive outposts and {shared_count} shared outposts in "
                              f"{intersection_count} two-tribe intersections. Every intersection contains at least one outpost. "
                              "Tribe memberships are computed from the actual circle geometry. "
                              if intersections else "Each outpost belongs to exactly one tribe. All tribe circles are disjoint. ")
    readme = (f"# {assets['map.yaml']['name']}\n\n"
              f"40 outposts, {len(exported.zones)} tribes, {len(exported.suppliers)} suppliers. "
              f"Total population: {population}; total supply capacity: {supply} units/tick.\n\n"
              f"{membership_description}The renderer geometry matches the server memberships. "
              "Populations, shelves and supply conditions use the saved seed.\n\n"
              f"Upload [the ZIP](../{destination.name}) in Map Management, then select it in Game Management with "
              f"all 20 player teams. The saved settings use {exported.rules.playing_ticks} playing ticks at "
              f"{exported.tick_interval_ms} ms and a two-outpost limit. "
              "The archive includes game configuration; creating, publishing and starting a game remain organizer actions.\n\n"
              "[scenario.json](scenario.json) reproduces these economics in the offline benchmark. "
              "Only the eight server map assets are included in the ZIP. YAML files use valid JSON syntax.\n")
    (directory / "README.md").write_text(readme, encoding="utf-8")
    return destination


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--tribes", type=int, help="Default: 10, or 40 for isolated topology")
    parser.add_argument("--topology", choices=("crowded", "clusters", "isolated"), default="clusters")
    parser.add_argument("--intersections", action="store_true", help="Create overlapping circles and shared outposts; use 2–16 tribes")
    parser.add_argument("--output", type=Path, help="Default: maps/random-forty-outposts-seed-SEED.zip")
    args = parser.parse_args(argv)
    try:
        tribes = args.tribes if args.tribes is not None else 40 if args.topology == "isolated" else 10
        scenario = generate_scenario(args.seed, topology=args.topology, tribes=tribes, auction="SEQUENTIAL")
        destination = export_map(scenario, args.output or Path(f"maps/random-forty-outposts-seed-{args.seed}.zip"), args.intersections)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"Created {destination}: 40 outposts, {len(scenario.zones)} tribes, {len(scenario.suppliers)} suppliers")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

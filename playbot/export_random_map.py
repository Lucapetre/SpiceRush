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


def map_assets(scenario: Scenario) -> tuple[dict, Scenario]:
    """Use disjoint circles so visible geometry exactly matches membership.

    An arbitrary simulator hub graph need not be representable by the map
    renderer's circles. Export single-membership scenarios without changing
    their economic relationships; reject hub graphs instead of drawing false
    intersections.
    """
    scenario.validate()
    if len(scenario.stores) != 40 or scenario.settings["maxStoresPerTeam"] != 2:
        raise ValueError("The contest map requires 40 outposts and a two-outpost limit")
    if any(len(store["zones"]) != 1 for store in scenario.stores):
        raise ValueError("Geographic export requires crowded, clusters or isolated topology with one tribe per outpost")
    result = Scenario.from_dict(deepcopy(scenario.to_dict()))
    prefix = f"R{scenario.seed}"
    renamed_zones = {zone["name"]: f"{prefix} {zone['name']}" for zone in result.zones}
    for zone in result.zones:
        zone["name"] = renamed_zones[zone["name"]]
    for store in result.stores:
        store["name"] = f"{prefix} {store['name']}"
        store["zones"] = [renamed_zones[z] for z in store["zones"]]
    for supplier in result.suppliers:
        supplier["name"] = f"{prefix} {supplier['name']}"

    name = f"40 Outposts - Seed {scenario.seed} ({len(result.zones)} Tribes)"
    description = (f"Seeded {result.topology} map for 20 players: 40 outposts, {len(result.zones)} disjoint tribes, "
                   "randomized populations, shelves, supplier prices and capacities. Includes browser geometry.")
    cols = math.ceil(math.sqrt(len(result.zones) * 1.4))
    rows = math.ceil(len(result.zones) / cols)
    radius, spacing, meters_per_degree = 3000, 9000, 111000
    rng = random.Random(scenario.seed ^ 0x6E0)
    centers = {}
    zones_geo, stores_geo = [], []
    for index, zone in enumerate(result.zones):
        center = ((index % cols - (cols - 1) / 2) * spacing,
                  ((rows - 1) / 2 - index // cols) * spacing)
        centers[zone["name"]] = center
        zones_geo.append({"name": zone["name"], "population": zone["population"], "c": PALETTE[index % len(PALETTE)],
                          "center": [round(x / meters_per_degree, 9) for x in center], "radiusMeters": radius})
        members = [s for s in result.stores if zone["name"] in s["zones"]]
        rotation = rng.random() * math.tau
        for offset, store in enumerate(members):
            angle = rotation + offset * math.pi * (3 - math.sqrt(5))
            distance = radius * (0.25 + 0.55 * math.sqrt((offset + 0.5) / len(members)))
            stores_geo.append({"name": store["name"], "shelfCapacity": store["shelfCapacity"],
                               "lng": round((center[0] + distance * math.cos(angle)) / meters_per_degree, 9),
                               "lat": round((center[1] + distance * math.sin(angle)) / meters_per_degree, 9),
                               "zones": list(store["zones"]), "markerLabel": str(store["id"])})
    stores_geo.sort(key=lambda store: int(store["markerLabel"]))
    padding = radius * 1.4
    bbox = {"minLng": (min(c[0] for c in centers.values()) - padding) / meters_per_degree,
            "maxLng": (max(c[0] for c in centers.values()) + padding) / meters_per_degree,
            "minLat": (min(c[1] for c in centers.values()) - padding) / meters_per_degree,
            "maxLat": (max(c[1] for c in centers.values()) + padding) / meters_per_degree}
    rules, settings = result.rules, result.settings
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
                            "gameConfiguration": configuration},
    }
    return assets, result


def export_map(scenario: Scenario, destination: Path) -> Path:
    if destination.suffix.lower() != ".zip":
        raise ValueError("Map destination must end in .zip")
    assets, exported = map_assets(scenario)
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
    readme = (f"# {assets['map.yaml']['name']}\n\n"
              f"40 outposts, {len(exported.zones)} tribes, {len(exported.suppliers)} suppliers. "
              f"Total population: {population}; total supply capacity: {supply} units/tick.\n\n"
              "Each outpost belongs to exactly one tribe. All tribe circles are disjoint, and the renderer geometry "
              "matches the server memberships. Populations, shelves and supply conditions use the saved seed.\n\n"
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
    parser.add_argument("--output", type=Path, help="Default: maps/random-forty-outposts-seed-SEED.zip")
    args = parser.parse_args(argv)
    try:
        tribes = args.tribes if args.tribes is not None else 40 if args.topology == "isolated" else 10
        scenario = generate_scenario(args.seed, topology=args.topology, tribes=tribes, auction="SEQUENTIAL")
        destination = export_map(scenario, args.output or Path(f"maps/random-forty-outposts-seed-{args.seed}.zip"))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"Created {destination}: 40 outposts, {len(scenario.zones)} tribes, {len(scenario.suppliers)} suppliers")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

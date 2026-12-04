"""Reproducible live-training maps with exact single/double/triple membership."""

from __future__ import annotations

import json
import math
from pathlib import Path
import random
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

if __package__:
    from .export_random_map import map_assets
    from .random_scenarios import generate_scenario
else:
    from export_random_map import map_assets
    from random_scenarios import generate_scenario


def build_training_map(kind: str, seed: int, destination: Path, *, ticks: int = 500,
                       tick_interval_ms: int = 2000, auction_seconds: int = 10) -> dict:
    """Produce 40 outposts with a saved scenario, archive and coverage manifest."""
    options = {
        "crowded": (1, (40, 0, 0), 0.65, (100, 450)),
        "isolated": (40, (40, 0, 0), 1.35, (150, 800)),
        "duopoly": (20, (40, 0, 0), 1.0, (200, 700)),
        "mixed-scarce": (9, (16, 16, 8), 0.65, (100, 350)),
        "mixed-abundant": (9, (10, 14, 16), 1.4, (350, 950)),
        "validation-a": (9, (14, 14, 12), 0.9, (125, 750)),
        "validation-b": (6, (16, 12, 12), 1.15, (200, 900)),
    }
    tribes, counts, supply_factor, shelves = options[kind]
    source = generate_scenario(seed, ticks=ticks, topology="clusters", tribes=tribes, auction="SEQUENTIAL", tick_interval_ms=tick_interval_ms)
    rng = random.Random(seed ^ 0x7A1A)
    if kind == "duopoly":
        for index, store in enumerate(source.stores):
            store["zones"] = [source.zones[index // 2]["name"]]
    for store in source.stores:
        store["shelfCapacity"] = rng.randrange(shelves[0], shelves[1] + 1, 25)
    for supplier in source.suppliers:
        supplier["capacityPerTick"] = max(1, round(supplier["capacityPerTick"] * supply_factor))
    source.settings.update(startingBalance=100000, roundDurationSeconds=auction_seconds)
    assets, scenario = map_assets(source)
    centers = {z["name"]: (z["center"][0] * 111000, z["center"][1] * 111000) for z in assets["zones-geo.json"]}
    if counts[2]:
        columns = 3
        raw = [(i % columns * 4400 + (i // columns % 2) * 2200,
                i // columns * 4400 * math.sqrt(3) / 2) for i in range(tribes)]
        mid_x = (min(p[0] for p in raw) + max(p[0] for p in raw)) / 2
        mid_y = (min(p[1] for p in raw) + max(p[1] for p in raw)) / 2
        centers = {zone["name"]: (p[0] - mid_x, p[1] - mid_y) for zone, p in zip(assets["zones-geo.json"], raw)}
        def memberships(point):
            return [name for name, center in centers.items() if math.dist(point, center) <= 3000]
        points = []
        for center in centers.values():
            angle = rng.random() * math.tau
            point = (center[0] + 650 * math.cos(angle), center[1] + 650 * math.sin(angle))
            assert len(memberships(point)) == 1
            points.append(point)
        minimum_x = min(p[0] for p in centers.values()) - 2500
        maximum_x = max(p[0] for p in centers.values()) + 2500
        minimum_y = min(p[1] for p in centers.values()) - 2500
        maximum_y = max(p[1] for p in centers.values()) + 2500
        for order, wanted in enumerate(counts, 1):
            remaining = wanted - (tribes if order == 1 else 0)
            for _ in range(remaining):
                for attempt in range(100000):
                    point = (rng.uniform(minimum_x, maximum_x), rng.uniform(minimum_y, maximum_y))
                    if len(memberships(point)) == order and all(math.dist(point, old) >= 300 for old in points):
                        points.append(point)
                        break
                else:
                    raise ValueError(f"Cannot place membership order {order} on {kind}")
        rng.shuffle(points)
        geo_by_name = {s["name"]: s for s in assets["stores-geo.json"]}
        for store, point in zip(scenario.stores, points):
            store["zones"] = memberships(point)
            geo_by_name[store["name"]].update(lng=round(point[0] / 111000, 9), lat=round(point[1] / 111000, 9), zones=store["zones"])
        for zone in assets["zones-geo.json"]:
            zone["center"] = [round(x / 111000, 9) for x in centers[zone["name"]]]
            zone["radiusMeters"] = 3000
        assets["zones.yaml"]["zones"] = [{"name": z["name"], "population": z["population"],
            "stores": [s["name"] for s in scenario.stores if z["name"] in s["zones"]]} for z in scenario.zones]
        assets["outline.json"]["bbox"] = {
            "minLng": (min(p[0] for p in centers.values()) - 3800) / 111000,
            "maxLng": (max(p[0] for p in centers.values()) + 3800) / 111000,
            "minLat": (min(p[1] for p in centers.values()) - 3800) / 111000,
            "maxLat": (max(p[1] for p in centers.values()) + 3800) / 111000,
        }
        scenario.topology = "hubs"
    coverage = {"single": sum(len(s["zones"]) == 1 for s in scenario.stores),
                "double": sum(len(s["zones"]) == 2 for s in scenario.stores),
                "triple": sum(len(s["zones"]) == 3 for s in scenario.stores)}
    assert tuple(coverage.values()) == counts
    name = f"Training {kind} - {seed} (40 outposts)"
    description = f"20-player live training; membership {coverage}; supply factor {supply_factor}."
    assets["map.yaml"].update(name=name, description=description)
    assets["outline.json"].update(name=name, description=description)
    configuration = assets["generation.json"]["gameConfiguration"]
    configuration.update(playingTicks=ticks, tickIntervalMs=tick_interval_ms, auctionRoundDurationSeconds=auction_seconds, startingBalance=100000)
    assets["generation.json"].update(kind=kind, coverage=coverage, live_training=True, supply_factor=supply_factor)
    scenario.validate()
    directory = destination.with_suffix("")
    directory.mkdir(parents=True, exist_ok=True)
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as archive:
        for filename, body in assets.items():
            payload = json.dumps(body, indent=2) + "\n"
            (directory / filename).write_text(payload, encoding="utf-8")
            entry = ZipInfo(filename, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            archive.writestr(entry, payload)
    (directory / "scenario.json").write_text(json.dumps(scenario.to_dict(), indent=2) + "\n", encoding="utf-8")
    return {"kind": kind, "seed": seed, "name": name, "coverage": coverage, "tribes": tribes,
            "supply_factor": supply_factor, "ticks": ticks, "tick_interval_ms": tick_interval_ms,
            "auction_seconds": auction_seconds, "archive": str(destination)}

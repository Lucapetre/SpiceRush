"""Fixed-holding regression fixture backed by the production offline simulator."""

import json
from pathlib import Path

from random_scenarios import Scenario
from simulation import ReplayClient, ReplayResult, Simulation
from strategy_common import Rules


class Replay(Simulation):
    def __init__(self, strategies, slug="eight-tribes-sixteen-outposts", ticks=50, owners=None):
        directory = Path(__file__).resolve().parents[2] / "maps" / slug
        geometry = json.loads((directory / "stores-geo.json").read_text())
        zones = json.loads((directory / "zones-geo.json").read_text())
        stores = [{**s, "id": index + 1} for index, s in enumerate(geometry)]
        zones = [{**z, "id": index + 1} for index, z in enumerate(zones)]
        suppliers = [{"id": index, "name": f"Drill {index}", "productCategory": "PRODUCE", "qualityTier": "STANDARD",
                      "pricePerUnit": price, "capacityPerTick": 600} for index, price in enumerate((18, 20, 22), 1)]
        scenario = Scenario(0, slug, stores, zones, suppliers, Rules(ticks), {
            "startingBalance": 98000, "roundDurationSeconds": 10, "pollIntervalMs": 250,
            "bidCooldownMs": 500, "maxStoresPerTeam": 2, "minBid": 1, "maxBid": 1_000_000})
        ownership = owners if owners is not None else [index % len(strategies) for index in range(len(stores))]
        # Preserve the original replay's initial auction-time defense.
        super().__init__(scenario, strategies, ownership)
        self.rotate_order = True

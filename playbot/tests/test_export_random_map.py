"""Server archive contracts and renderer/economic membership consistency."""

import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from export_random_map import export_map, map_assets
from random_scenarios import generate_scenario


class MapExportTests(unittest.TestCase):
    def test_exactly_40_visible_stores_have_matching_geometry_and_economics(self):
        source = generate_scenario(42, topology="clusters", tribes=10)
        assets, scenario = map_assets(source)
        self.assertEqual(len(assets["stores-geo.json"]), 40)
        self.assertEqual(len(assets["zones-geo.json"]), 10)
        for before, after in zip(source.stores, scenario.stores):
            self.assertEqual(before["shelfCapacity"], after["shelfCapacity"])
        self.assertEqual([z["population"] for z in source.zones], [z["population"] for z in scenario.zones])
        self.assertEqual([s["capacityPerTick"] for s in source.suppliers], [s["capacityPerTick"] for s in scenario.suppliers])
        bbox = assets["outline.json"]["bbox"]
        longitude_scale = 111000 * math.cos((bbox["minLat"] + bbox["maxLat"]) / 2 * math.pi / 180)
        for store in assets["stores-geo.json"]:
            visible_zones = [zone["name"] for zone in assets["zones-geo.json"]
                             if math.hypot((store["lng"] - zone["center"][0]) * longitude_scale,
                                           (store["lat"] - zone["center"][1]) * 111000) <= zone["radiusMeters"]]
            server_zones = [zone["name"] for zone in assets["zones.yaml"]["zones"] if store["name"] in zone["stores"]]
            self.assertEqual(visible_zones, store["zones"])
            self.assertEqual(server_zones, store["zones"])
            self.assertTrue(bbox["minLng"] <= store["lng"] <= bbox["maxLng"])
            self.assertTrue(bbox["minLat"] <= store["lat"] <= bbox["maxLat"])
        self.assertEqual(len({s["markerLabel"] for s in assets["stores-geo.json"]}), 40)

    def test_archive_has_only_allowed_root_assets_and_reproduces_bytes(self):
        scenario = generate_scenario(42, topology="clusters", tribes=10)
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "map.zip"
            export_map(scenario, destination)
            first = destination.read_bytes()
            export_map(scenario, destination)
            self.assertEqual(destination.read_bytes(), first)
            with ZipFile(destination) as archive:
                self.assertEqual(set(archive.namelist()), {"map.yaml", "stores.yaml", "zones.yaml", "suppliers.yaml",
                                                          "generation.json", "outline.json", "stores-geo.json", "zones-geo.json"})
                configuration = json.loads(archive.read("generation.json"))["gameConfiguration"]
                self.assertEqual(configuration["playingTicks"], 50)
                self.assertEqual(configuration["tickIntervalMs"], 2000)
                self.assertEqual(configuration["auctionMaxStoresPerTeam"], 2)
            self.assertTrue((destination.with_suffix("") / "scenario.json").is_file())

    def test_hub_graph_is_rejected_instead_of_misrepresented_by_circles(self):
        scenario = generate_scenario(42, topology="hubs", tribes=10)
        self.assertTrue(any(len(s["zones"]) > 1 for s in scenario.stores))
        with self.assertRaises(ValueError):
            map_assets(scenario)


if __name__ == "__main__":
    unittest.main()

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

    def test_intersections_have_shared_outposts_and_exact_geographic_memberships(self):
        for seed in (0, 42, 99):
            for tribes in (2, 10, 16):
                source = generate_scenario(seed, topology="clusters", tribes=tribes)
                assets, scenario = map_assets(source, intersections=True)
                with self.subTest(seed=seed, tribes=tribes):
                    self.assertEqual(len(assets["stores-geo.json"]), 40)
                    self.assertEqual(len({s["name"] for s in assets["stores-geo.json"]}), 40)
                    self.assertEqual(len({(s["lng"], s["lat"]) for s in assets["stores-geo.json"]}), 40)
                    self.assertEqual([s["shelfCapacity"] for s in source.stores], [s["shelfCapacity"] for s in scenario.stores])
                    self.assertEqual([z["population"] for z in source.zones], [z["population"] for z in scenario.zones])
                    self.assertEqual([s["capacityPerTick"] for s in source.suppliers], [s["capacityPerTick"] for s in scenario.suppliers])
                    self.assertEqual([s["pricePerUnit"] for s in source.suppliers], [s["pricePerUnit"] for s in scenario.suppliers])
                    self.assertTrue(assets["generation.json"]["intersections"])
                    self.assertIn("Intersections", assets["map.yaml"]["name"])
                    zones = assets["zones-geo.json"]
                    bbox = assets["outline.json"]["bbox"]
                    scale = 111000 * math.cos((bbox["minLat"] + bbox["maxLat"]) / 2 * math.pi / 180)
                    for store in assets["stores-geo.json"]:
                        physical = [z["name"] for z in zones if math.hypot((store["lng"] - z["center"][0]) * scale,
                                    (store["lat"] - z["center"][1]) * 111000) <= z["radiusMeters"]]
                        memberships = [z["name"] for z in assets["zones.yaml"]["zones"] if store["name"] in z["stores"]]
                        self.assertEqual(physical, store["zones"])
                        self.assertEqual(memberships, store["zones"])
                        self.assertIn(len(store["zones"]), (1, 2))
                    for index, a in enumerate(zones):
                        self.assertTrue(any(s["zones"] == [a["name"]] for s in scenario.stores))
                        for b in zones[index + 1:]:
                            distance = math.hypot((a["center"][0] - b["center"][0]) * scale,
                                                  (a["center"][1] - b["center"][1]) * 111000)
                            if distance < a["radiusMeters"] + b["radiusMeters"]:
                                self.assertTrue(any(set(s["zones"]) == {a["name"], b["name"]} for s in scenario.stores))
                    if tribes == 10:
                        self.assertEqual(assets["generation.json"]["sharedOutposts"], 20)
                        self.assertEqual(assets["generation.json"]["intersectionCount"], 13)

    def test_intersection_archive_preserves_shared_memberships_and_is_reproducible(self):
        scenario = generate_scenario(42, topology="clusters", tribes=10)
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "shared.zip"
            export_map(scenario, destination, intersections=True)
            first = destination.read_bytes()
            export_map(scenario, destination, intersections=True)
            self.assertEqual(first, destination.read_bytes())
            with ZipFile(destination) as archive:
                stores = json.loads(archive.read("stores-geo.json"))
                zones = json.loads(archive.read("zones.yaml"))["zones"]
                self.assertEqual(sum(len(s["zones"]) == 2 for s in stores), 20)
                for store in stores:
                    self.assertEqual(store["zones"], [z["name"] for z in zones if store["name"] in z["stores"]])
            saved = json.loads((destination.with_suffix("") / "scenario.json").read_text())
            self.assertEqual(sum(len(s["zones"]) == 2 for s in saved["stores"]), 20)

    def test_impossible_intersection_layout_is_rejected_before_writing(self):
        for count in (1, 40):
            with self.subTest(tribes=count), self.assertRaises(ValueError):
                map_assets(generate_scenario(42, topology="clusters", tribes=count), intersections=True)


if __name__ == "__main__":
    unittest.main()

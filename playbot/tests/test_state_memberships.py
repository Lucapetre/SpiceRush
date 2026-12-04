"""Regression coverage for zone membership in old and new game snapshots."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot_evo import EvoRunner, EvoStrategy, Genome
from strategy_common import GameClient, Rules, World
from test_strategy_variants import STORE, SUPPLIER, make_world


class StateMembershipTests(unittest.TestCase):
    def test_store_ids_replace_memberships_and_accept_long_ids(self):
        world = make_world()
        large_id = 2 ** 53 + 17
        world.stores[large_id] = {**STORE, "id": large_id}
        world.apply_zones([
            {"id": 1, "name": "North", "population": 40, "storeIds": [12, large_id]},
            {"id": 2, "name": "South", "population": 80, "storeIds": [13, large_id]},
        ])
        self.assertEqual(world.memberships, {12: {"North"}, 13: {"South"}, large_id: {"North", "South"}})
        world.apply_zones([{"id": 1, "name": "North", "population": 40, "storeIds": []}])
        self.assertEqual(world.memberships, {12: set(), 13: {"South"}, large_id: {"South"}})

    def test_old_snapshot_preserves_disclosed_memberships_and_stats_update_them(self):
        world = make_world()
        before = deepcopy(world.memberships)
        world.apply_zones([{"id": 1, "name": "North", "population": 100}])
        self.assertEqual(world.memberships, before)
        world.apply_zones([{"zoneId": 1, "zoneName": "North", "population": 100,
                            "stores": [{"storeId": 12, "storeName": "Renamed", "rating": 4, "ownerTeam": "Beta"}]}])
        self.assertEqual(world.memberships[12], {"North", "South"})
        self.assertEqual(world.memberships[13], {"South"})
        self.assertEqual(world.stores[12]["name"], "Renamed")
        self.assertEqual(world.stores[12]["rating"], 4)

    def snapshot_runner(self, disclosed):
        state = {"phase": "LOBBY", "tick": 0, "mapId": 1, "gameName": "Membership regression",
                 "auctionSettings": make_world().settings,
                 "stores": [{"id": sid, "name": name, "rating": 3, "owner": None, "pricing": []}
                            for sid, name in ((12, "North shop"), (13, "Hub"), (14, "South shop"), (15, "Unzoned"))],
                 "zones": [{"id": 1, "name": "North", "population": 100},
                           {"id": 2, "name": "South", "population": 200},
                           {"id": 3, "name": "Empty", "population": 50}]}
        if disclosed:
            for zone, ids in zip(state["zones"], ([12, 13], [13, 14], [])):
                zone["storeIds"] = ids
        client = GameClient("http://unused", "test-key")

        def response(method, route, body=None):
            self.assertEqual(method, "GET")
            if route == "/game/state":
                return deepcopy(state)
            if route == "/teams/me":
                return {"teamName": "Beta", "balance": 100000}
            if route == "/suppliers":
                return [deepcopy(SUPPLIER)]
            if route == "/game/map":
                return {"mapId": 1, "data": None}
            if route.startswith("/stores/"):
                store = next(s for s in state["stores"] if s["id"] == int(route.rsplit("/", 1)[1]))
                return {**deepcopy(STORE), **store}
            self.fail(f"Unexpected request: {route}")

        runner = EvoRunner(client, EvoStrategy(client, Genome()), Rules(50))
        return state, client, runner, response

    def test_trained_runner_uses_state_memberships_without_map_endpoint_or_warning(self):
        state, client, runner, response = self.snapshot_runner(disclosed=True)
        with patch.object(client, "request", side_effect=response) as request, self.assertNoLogs("playbot.strategy", level="INFO"):
            runner.refresh()
        self.assertEqual(runner.world.memberships, {12: {"North"}, 13: {"North", "South"}, 14: {"South"}, 15: set()})
        self.assertFalse(any(call.args[1] == "/game/map" for call in request.call_args_list))
        north = runner.world.zones[1]
        self.assertEqual({s["id"] for s in runner.world.zone_stores(north, owned_only=False)}, {12, 13})
        # A later snapshot can move a store without retaining stale membership.
        state["zones"][0]["storeIds"] = [12]
        with patch.object(client, "request", side_effect=response):
            runner.refresh()
        self.assertEqual(runner.world.memberships[13], {"South"})

    def test_trained_runner_keeps_conservative_fallback_for_old_api(self):
        _, client, runner, response = self.snapshot_runner(disclosed=False)
        with patch.object(client, "request", side_effect=response) as request, self.assertLogs("playbot.strategy", level="INFO") as logs:
            runner.refresh()
        self.assertEqual(runner.world.memberships, {})
        self.assertTrue(any(call.args[1] == "/game/map" for call in request.call_args_list))
        self.assertTrue(any("Map membership unavailable" in entry for entry in logs.output))


if __name__ == "__main__":
    unittest.main()

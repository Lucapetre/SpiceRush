"""The simulator against golden cases that the Java server's own test suite
(OfflineSimulationParityTest) checks against the real SimulationEngine."""
import json
import unittest
from pathlib import Path

from spicesim.engine import Contract, Engine, GameConfig, MapData, Supplier

FIXTURES = Path(__file__).resolve().parents[2] / "playbot" / "tests" / "fixtures" / "simulation_parity.json"


def build(fixture: dict) -> Engine:
    sc = fixture["scenario"]
    zones = [{"name": z["name"], "population": z["population"],
              "stores": [s["name"] for s in sc["stores"] if z["name"] in s["zones"]]} for z in sc["zones"]]
    stores = [{"name": s["name"], "shelfCapacity": s["shelfCapacity"]} for s in sc["stores"]]
    sups = [{"name": s["name"], "pricePerUnit": s["pricePerUnit"], "capacityPerTick": s["capacityPerTick"]}
            for s in sc["suppliers"]]
    r = sc["rules"]
    cfg = GameConfig(playing_ticks=r["playing_ticks"], demand_per_customer=r["demand_per_customer"],
                     elasticity_k=r["elasticity"], fulfillment_target=r["fulfillment_target"],
                     fulfillment_reward_scale=r["fulfillment_reward"], stockout_penalty_scale=r["stockout_penalty"],
                     rating_delta_scale=r["rating_scale"], min_rating=r["min_rating"], max_rating=r["max_rating"],
                     cancel_penalty_percent=round(r["cancel_penalty"] * 100),
                     starting_balance=sc["settings"]["startingBalance"])
    eng = Engine(cfg, MapData("fixture", zones, stores, sups), ["Team 0", "Team 1"])
    # Use the fixture's ids.
    eng.suppliers = {s["id"]: Supplier(s["id"], s["name"], s["pricePerUnit"], s["capacityPerTick"])
                     for s in sc["suppliers"]}
    for t in eng.teams.values():
        t.balance = cfg.starting_balance
    eng.phase = "PLAYING"
    eng.tick = fixture["tick"]
    for owner, st in zip(fixture["owners"], eng.stores.values()):
        st.owner = None if owner is None else f"Team {owner}"
        init = fixture["initial_stores"].get(str(st.id), {})
        st.qty = init.get("quantity", 0)
        st.price = init.get("price")
    for c in fixture["contracts"]:
        eng.contracts[c["contractId"]] = Contract(
            c["contractId"], c["team"], c["supplierId"], c["storeId"], c["quantityPerTick"], c["offeredPrice"],
            c["durationTicks"], c["endTick"], c["submittedTick"], c["status"], c["startTick"])
        if c["status"] == "ACTIVE":
            eng.suppliers[c["supplierId"]].used += c["quantityPerTick"]
    return eng


class ParityTest(unittest.TestCase):
    def test_fixtures(self):
        for fixture in json.loads(FIXTURES.read_text()):
            eng = build(fixture)
            for exp in fixture["expected"]:
                eng.play_tick()
                self.assertEqual(eng.tick, exp["tick"])
                for sid, st in exp["stores"].items():
                    self.assertEqual(eng.stores[int(sid)].qty, st["quantity"], fixture["name"])
                    self.assertAlmostEqual(eng.stores[int(sid)].rating, st["rating"], places=12)
                for team, rev in exp["revenue"].items():
                    self.assertEqual(eng.teams[team].revenue, rev)
                    self.assertEqual(eng.score_breakdown(team)[0], exp["scores"][team], fixture["name"])
                for sid, used in exp["used_capacity"].items():
                    self.assertEqual(eng.suppliers[int(sid)].used, used)
                for cid, c in exp["contracts"].items():
                    self.assertEqual(eng.contracts[int(cid)].status, c["status"])
                    self.assertEqual(eng.contracts[int(cid)].start_tick, c["startTick"])


if __name__ == "__main__":
    unittest.main()

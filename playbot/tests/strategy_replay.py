"""Deterministic single-SKU trading replay, with fixed ownership and no live server.

This isolates PLAYING decisions; it does not simulate auctions, SSE/network
latency or HTTP rate limits. Tick ordering, stock allocation, ratings and
contract refunds follow SimulationEngine and ContractRefundCalculator.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import threading

from strategy_common import (LIVE, RequestError, Rules, World, allocate_stock,
                             cancellation_refund, game_round)


@dataclass
class ReplayResult:
    scores: dict[str, int]
    revenue: dict[str, int]
    ordered: dict[str, int]
    discarded: dict[str, int]


class Replay:
    def __init__(self, strategies, slug="eight-tribes-sixteen-outposts", ticks=50, owners=None):
        directory = Path(__file__).resolve().parents[2] / "maps" / slug
        geometry = json.loads((directory / "stores-geo.json").read_text())
        zones = json.loads((directory / "zones-geo.json").read_text())
        self.rules = Rules(ticks)
        self.tick = 0
        self.teams = [f"Team {index}" for index in range(len(strategies))]
        self.balance = {team: 98000 for team in self.teams}  # Equal, fixed acquisition cost.
        self.revenue = {team: 0 for team in self.teams}
        self.ordered = {team: 0 for team in self.teams}
        self.discarded = {team: 0 for team in self.teams}
        self.stores = {}
        for index, store in enumerate(geometry):
            owner = self.teams[owners[index] if owners else index % len(self.teams)]
            self.stores[index + 1] = {"id": index + 1, "name": store["name"], "rating": 3.0, "owner": owner,
                                      "shelfCapacity": store["shelfCapacity"], "quantity": 0, "price": 0,
                                      "zones": set(store["zones"])}
        self.zones = {index + 1: {"id": index + 1, "name": zone["name"], "population": zone["population"]}
                      for index, zone in enumerate(zones)}
        self.suppliers = [{"id": index, "name": f"Drill {index}", "productCategory": "PRODUCE", "qualityTier": "STANDARD",
                           "pricePerUnit": price, "capacityPerTick": 600, "usedCapacity": 0}
                          for index, price in enumerate((18, 20, 22), 1)]
        self.contracts = []
        self.bots = []
        for team, strategy in zip(self.teams, strategies):
            bot = strategy(ReplayClient(self, team))
            bot.automatic_ticks = False
            bot.defend_new_stores(self.view(team, "AUCTION"))
            self.bots.append(bot)

    def view(self, team, phase="PLAYING"):
        stores = {}
        for store_id, source in self.stores.items():
            own = source["owner"] == team
            stores[store_id] = {key: value for key, value in source.items() if key not in {"quantity", "price", "zones"}}
            stores[store_id]["inventory"] = [{"quantity": source["quantity"], "productCategory": "PRODUCE", "qualityTier": "STANDARD"}] if own else []
            stores[store_id]["pricing"] = [{"price": source["price"], "productCategory": "PRODUCE", "qualityTier": "STANDARD"}] if own else None
        return World(team, self.balance[team], self.rules, suppliers=deepcopy(self.suppliers), stores=deepcopy(stores),
                     zones=deepcopy(self.zones), memberships={s: set(store["zones"]) for s, store in self.stores.items()},
                     contracts=deepcopy([c for c in self.contracts if c["team"] == team and c["status"] in LIVE]),
                     phase=phase, tick=self.tick)

    def step(self):
        self.tick += 1
        # Existing ACTIVE contracts deliver before new contracts activate.
        for contract in self.contracts:
            if contract["status"] != "ACTIVE":
                continue
            store = self.stores[contract["storeId"]]
            delivered = min(contract["quantityPerTick"], store["shelfCapacity"] - store["quantity"])
            store["quantity"] += delivered
            self.discarded[contract["team"]] += contract["quantityPerTick"] - delivered
        queued = sorted((c for c in self.contracts if c["status"] == "QUEUED"), key=lambda c: -c["offeredPrice"])
        for contract in queued:
            if self.tick >= contract["endTick"]:
                contract["status"] = "EXPIRED"
        for contract in queued:
            if contract["status"] != "QUEUED":
                continue
            supplier = self.suppliers[contract["supplierId"] - 1]
            if supplier["capacityPerTick"] - supplier["usedCapacity"] >= contract["quantityPerTick"]:
                contract.update(status="ACTIVE", startTick=self.tick)
                supplier["usedCapacity"] += contract["quantityPerTick"]
        # Expiring ACTIVE capacity is unavailable to this tick's activations.
        for contract in self.contracts:
            if contract["status"] == "ACTIVE" and self.tick >= contract["endTick"]:
                contract["status"] = "EXPIRED"
                self.suppliers[contract["supplierId"] - 1]["usedCapacity"] -= contract["quantityPerTick"]
        self.shopping()

    def shopping(self):
        pools = {s: {} for s in self.stores}
        for zone_id, zone in self.zones.items():
            members = [s for s in self.stores.values() if zone["name"] in s["zones"]]
            total_rating = sum(s["rating"] for s in members)
            for store in members:
                customers = game_round(zone["population"] * store["rating"] / total_rating)
                pools[store["id"]][zone_id] = game_round(customers * self.rules.demand_per_customer)
        sold, willing = {}, {}
        reserve = self.rules.elasticity * sum(s["pricePerUnit"] for s in self.suppliers) / len(self.suppliers)
        for store_id, store in self.stores.items():
            willing[store_id] = {z: game_round(demand * max(0, 1 - store["price"] / reserve)) for z, demand in pools[store_id].items()}
            sold[store_id] = allocate_stock(store["quantity"], willing[store_id])
            units = sum(sold[store_id].values())
            store["quantity"] -= units
            revenue = units * store["price"]
            self.balance[store["owner"]] += revenue
            self.revenue[store["owner"]] += revenue
        adjustments = {}
        for store_id, store in self.stores.items():
            demand, units = sum(willing[store_id].values()), sum(sold[store_id].values())
            gap = units / demand - self.rules.fulfillment_target if demand else 0
            delta = gap * (self.rules.fulfillment_reward if gap >= 0 else self.rules.stockout_penalty)
            if units:
                for zone_id, quantity in sold[store_id].items():
                    sellers = [s for s in self.stores if sold[s].get(zone_id, 0) > 0]
                    if quantity <= 0 or len(sellers) < 2:
                        continue
                    volume = sum(sold[s][zone_id] for s in sellers)
                    average = sum(sold[s][zone_id] * self.stores[s]["price"] for s in sellers) / volume
                    if average > 0:
                        delta += quantity / units * (average - store["price"]) / average * self.rules.rating_scale
            adjustments[store_id] = delta
        for store_id, delta in adjustments.items():
            store = self.stores[store_id]
            store["rating"] = min(self.rules.max_rating, max(self.rules.min_rating, store["rating"] + delta))

    def run(self):
        for _ in range(self.rules.playing_ticks):
            self.step()
            if self.tick == self.rules.playing_ticks:
                break
            # Rotate submission order so a fixed team does not always win
            # equal-offer supplier queue ties.
            for offset in range(len(self.bots)):
                index = (self.tick + offset) % len(self.bots)
                self.bots[index].trade(self.view(self.teams[index]))
        scores = dict(self.balance)
        minimum = min(s["pricePerUnit"] for s in self.suppliers)
        for store in self.stores.values():
            scores[store["owner"]] += store["quantity"] * minimum
        for contract in self.contracts:
            if contract["status"] in LIVE:
                scores[contract["team"]] += cancellation_refund(contract, self.tick, self.rules)
        return ReplayResult(scores, self.revenue, self.ordered, self.discarded)


class ReplayClient:
    def __init__(self, game, team):
        self.game, self.team = game, team
        self.stopped = threading.Event()
        self.latency_ms = 0

    def request(self, method, path, body=None):
        game = self.game
        if method == "PUT":
            store = game.stores[int(path.split('/')[2])]
            assert store["owner"] == self.team
            store["price"] = body["price"]
        elif method == "POST" and path == "/contracts":
            supplier = game.suppliers[body["supplierId"] - 1]
            if body["durationTicks"] > game.rules.duration:
                raise RequestError(400, "HTTP_ERROR", f"Contract duration must not exceed the limit of {game.rules.duration} ticks")
            cost = body["offeredPrice"] * body["quantityPerTick"] * body["durationTicks"]
            assert game.stores[body["storeId"]]["owner"] == self.team
            assert 0 < body["quantityPerTick"] <= supplier["capacityPerTick"]
            assert body["offeredPrice"] >= supplier["pricePerUnit"]
            assert cost <= game.balance[self.team]
            game.balance[self.team] -= cost
            game.ordered[self.team] += body["quantityPerTick"] * body["durationTicks"]
            game.contracts.append({**body, "team": self.team, "contractId": len(game.contracts) + 1,
                                   "startTick": None, "endTick": game.tick + body["durationTicks"], "status": "QUEUED"})
        elif method == "DELETE":
            contract = next(c for c in game.contracts if c["contractId"] == int(path.split('/')[-1]))
            assert contract["team"] == self.team and contract["status"] in LIVE
            game.balance[self.team] += cancellation_refund(contract, game.tick, game.rules)
            if contract["status"] == "ACTIVE":
                game.suppliers[contract["supplierId"] - 1]["usedCapacity"] -= contract["quantityPerTick"]
            contract["status"] = "CANCELLED"
        else:
            raise AssertionError((method, path))

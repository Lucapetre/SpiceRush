"""Offline single-SKU auctions and trading with a deterministic virtual clock.

Economic ordering follows the Java services. HTTP/SSE latency, general request
rate limits and CPU deadlines are not modeled. Auction polling and team bid
cooldowns are modeled; equal-priority supplier queues use submission order.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import random
import threading
from typing import Callable

if __package__:
    from .random_scenarios import Scenario
    from .strategy_common import (LIVE, AuctionPolicy, Json, RequestError, World, allocate_stock,
                                  cancellation_refund, game_round)
else:
    from random_scenarios import Scenario
    from strategy_common import (LIVE, AuctionPolicy, Json, RequestError, World, allocate_stock,
                                 cancellation_refund, game_round)


@dataclass
class ReplayResult:
    scores: dict[str, int]
    revenue: dict[str, int]
    ordered: dict[str, int]
    discarded: dict[str, int]
    acquisition: dict[str, int] = field(default_factory=dict)
    holdings: dict[str, list[int]] = field(default_factory=dict)
    cash: dict[str, int] = field(default_factory=dict)
    inventory_value: dict[str, int] = field(default_factory=dict)
    refund_value: dict[str, int] = field(default_factory=dict)
    bids: int = 0


class Simulation:
    def __init__(self, scenario: Scenario, strategies, owners=None,
                 trace: Callable[[Json], None] | None = None, auction_policy: AuctionPolicy | None = None,
                 auction_seed: int | None = None):
        scenario.validate()
        if not strategies:
            raise ValueError("At least one strategy is required")
        if owners is not None and (len(owners) != len(scenario.stores)
                                   or any(o is not None and not 0 <= o < len(strategies) for o in owners)):
            raise ValueError("Ownership must specify a valid team slot or null for each outpost")
        self.scenario, self.rules = scenario, scenario.rules
        self.tick = 0
        self.teams = [f"Team {index}" for index in range(len(strategies))]
        self.balance = {team: scenario.settings["startingBalance"] for team in self.teams}
        self.revenue = {team: 0 for team in self.teams}
        self.ordered = {team: 0 for team in self.teams}
        self.discarded = {team: 0 for team in self.teams}
        self.acquisition = {team: 0 for team in self.teams}
        self.rng = random.Random(scenario.seed ^ 0x5EED)
        self.trace = trace
        self.phase = "AUCTION" if owners is None else "PLAYING"
        self.time_ms = 0
        self.bid_count = 0
        self.last_attempt = {}
        self.auctions = {}
        self.bid_history = {}
        self.stores = {}
        for index, store in enumerate(scenario.stores):
            owner = self.teams[owners[index]] if owners is not None and owners[index] is not None else None
            self.stores[store["id"]] = {**store, "rating": scenario.initial_rating, "owner": owner,
                                       "quantity": 0, "price": None, "zones": set(store["zones"])}
        self.zones = {zone["id"]: dict(zone) for zone in scenario.zones}
        self.suppliers = [{**supplier, "usedCapacity": 0} for supplier in scenario.suppliers]
        self.supplier_by_id = {s["id"]: s for s in self.suppliers}
        self.contracts = []
        self.bots = []
        for team, strategy in zip(self.teams, strategies):
            bot = strategy(ReplayClient(self, team))
            bot.automatic_ticks = False
            if auction_policy is not None:
                bot.auction_policy = auction_policy
            bot.auction_seed = f"{scenario.seed if auction_seed is None else auction_seed}:{team}"
            bot.auction_rng.seed(bot.auction_seed)
            self.bots.append(bot)
        for team, bot in zip(self.teams, self.bots):
            if owners is None:
                bot.prepare(self.view(team, "LOBBY"))
            bot.defend_new_stores(self.view(team))

    def view(self, team, phase=None):
        stores = {}
        for store_id, source in self.stores.items():
            own = source["owner"] == team
            stores[store_id] = {key: value for key, value in source.items() if key not in {"quantity", "price", "zones"}}
            stores[store_id]["inventory"] = [{"quantity": source["quantity"], "productCategory": "PRODUCE", "qualityTier": "STANDARD"}] if own else []
            visible = own or self.scenario.public_prices
            stores[store_id]["pricing"] = ([{"price": source["price"], "productCategory": "PRODUCE", "qualityTier": "STANDARD"}]
                                            if source["price"] is not None else []) if visible else None
        return World(team, self.balance[team], self.rules, suppliers=[dict(s) for s in self.suppliers], stores=stores,
                     zones={z: dict(zone) for z, zone in self.zones.items()},
                     memberships={s: set(store["zones"]) for s, store in self.stores.items()},
                     contracts=deepcopy([c for c in self.contracts if c["team"] == team and c["status"] in LIVE]),
                     auctions={r: dict(a) for r, a in self.auctions.items()}, settings=dict(self.scenario.settings),
                     phase=phase or self.phase, tick=self.tick)

    def emit(self, event, **data):
        if self.trace:
            self.trace({"event": event, "tick": self.tick, "time_ms": self.time_ms, **data})

    def auction_batches(self):
        ids = list(self.stores)
        self.rng.shuffle(ids)
        if self.scenario.auction_strategy == "SEQUENTIAL":
            return [[s] for s in ids]
        # GameService.calculateBatches: first zone by ID owns each hub; merge
        # singleton batches into the next batch (or previous for the last).
        assigned, batches = set(), []
        for zone_id in sorted(self.zones):
            name = self.zones[zone_id]["name"]
            batch = [s for s in ids if s not in assigned and name in self.stores[s]["zones"]]
            if batch:
                assigned.update(batch)
                batches.append(batch)
        while len(batches) > 1:
            singleton = next((i for i, batch in enumerate(batches) if len(batch) == 1), None)
            if singleton is None:
                break
            target = singleton + 1 if singleton + 1 < len(batches) else singleton - 1
            batches[target].extend(batches[singleton])
            batches.pop(singleton)
        return batches

    def close_round(self, round_id):
        auction = self.auctions[round_id]
        bids = sorted(self.bid_history[round_id], key=lambda bid: (-bid["amount"], bid["sequence"]))
        winner = None
        for bid in bids:
            team, amount = bid["team"], bid["amount"]
            owned = sum(s["owner"] == team for s in self.stores.values())
            if owned >= self.scenario.settings["maxStoresPerTeam"] or self.balance[team] < amount:
                continue
            self.balance[team] -= amount
            self.acquisition[team] += amount
            self.stores[auction["storeId"]]["owner"] = team
            winner = team
            self.emit("award", round_id=round_id, store_id=auction["storeId"], team=team, amount=amount)
            break
        outcome = "NO_BIDS" if not bids else "NO_WINNER" if winner is None else "HIGH_BIDDER" if winner == bids[0]["team"] else "FALLBACK"
        for team, bot in zip(self.teams, self.bots):
            bot.auction_closed({**auction, "status": "CLOSED", "winOutcome": outcome}, auction["storeId"])
            bot.confirm_auctions(self.view(team))
        self.emit("auction_closed", round_id=round_id, store_id=auction["storeId"], winner=winner)
        del self.auctions[round_id]

    def run_auction(self):
        if self.phase != "AUCTION":
            return
        duration = self.scenario.settings["roundDurationSeconds"] * 1000
        poll = self.scenario.settings["pollIntervalMs"]
        round_id = 0
        for batch in self.auction_batches():
            deadline = self.time_ms + duration
            for store_id in batch:
                round_id += 1
                store = self.stores[store_id]
                self.auctions[round_id] = {"roundId": round_id, "storeId": store_id, "storeName": store["name"],
                                           "zoneNames": sorted(store["zones"]), "shelfCapacity": store["shelfCapacity"],
                                           "status": "OPEN", "currentHighBid": 0, "currentLeader": None,
                                           "endsAtEpochMs": deadline}
                self.bid_history[round_id] = []
                self.emit("auction_open", auction=dict(self.auctions[round_id]))
            while self.time_ms < deadline:
                order = list(range(len(self.bots)))
                self.rng.shuffle(order)
                for index in order:
                    bot, team = self.bots[index], self.teams[index]
                    if (sum(s["owner"] == team for s in self.stores.values()) >= self.scenario.settings["maxStoresPerTeam"]
                            or self.time_ms / 1000 - bot.last_bid_at < self.scenario.settings["bidCooldownMs"] / 1000):
                        continue
                    world = self.view(team)
                    # Supplied strategies do no bidding outside their declared
                    # window. Skip repeated valuation work on those idle polls.
                    if not any(a["currentLeader"] != team
                               and a["endsAtEpochMs"] - self.time_ms > bot.client.latency_ms + 25
                               and bot.bid_window(world, a, a["endsAtEpochMs"] - self.time_ms)
                               for a in world.auctions.values()):
                        continue
                    # The virtual clock is supplied explicitly to strategy code;
                    # no wall-clock waiting or monkeypatching time is required.
                    bot.auction(world, now_ms=self.time_ms, now=self.time_ms / 1000)
                self.time_ms = min(deadline, self.time_ms + poll)
            # Parallel closes sort by highest bid then earliest leading bid.
            closing = sorted(self.auctions, key=lambda r: (
                -self.auctions[r]["currentHighBid"],
                self.bid_history[r][-1]["sequence"] if self.bid_history[r] else float("inf")))
            for current in closing:
                self.close_round(current)
            for team, bot in zip(self.teams, self.bots):
                bot.defend_new_stores(self.view(team))
            if all(sum(s["owner"] == team for s in self.stores.values()) >= self.scenario.settings["maxStoresPerTeam"]
                   for team in self.teams):
                break
        self.phase = "PLAYING"

    def step(self):
        self.tick += 1
        self.time_ms += self.scenario.tick_interval_ms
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
            supplier = self.supplier_by_id[contract["supplierId"]]
            if supplier["capacityPerTick"] - supplier["usedCapacity"] >= contract["quantityPerTick"]:
                contract.update(status="ACTIVE", startTick=self.tick)
                supplier["usedCapacity"] += contract["quantityPerTick"]
                self.emit("activation", contract_id=contract["contractId"], team=contract["team"],
                          delay=self.tick - contract.get("submittedTick", contract["endTick"] - contract["durationTicks"]))
        # Expiring ACTIVE capacity is unavailable to this tick's activations.
        for contract in self.contracts:
            if contract["status"] == "ACTIVE" and self.tick >= contract["endTick"]:
                contract["status"] = "EXPIRED"
                self.supplier_by_id[contract["supplierId"]]["usedCapacity"] -= contract["quantityPerTick"]
        self.shopping()

    def shopping(self):
        owned = {s: store for s, store in self.stores.items() if store["owner"] is not None}
        pools = {s: {} for s in owned}
        for zone_id, zone in self.zones.items():
            members = [s for s in owned.values() if zone["name"] in s["zones"]]
            if not members:
                continue
            total_rating = sum(s["rating"] for s in members)
            for store in members:
                customers = game_round(zone["population"] * store["rating"] / total_rating)
                pools[store["id"]][zone_id] = game_round(customers * self.rules.demand_per_customer)
        sold, willing = {}, {}
        reserve = self.rules.elasticity * sum(s["pricePerUnit"] for s in self.suppliers) / len(self.suppliers)
        for store_id, store in owned.items():
            price = store["price"] or 0
            willing[store_id] = {z: game_round(demand * max(0, 1 - price / reserve)) for z, demand in pools[store_id].items()}
            sold[store_id] = allocate_stock(store["quantity"], willing[store_id])
            units = sum(sold[store_id].values())
            store["quantity"] -= units
            revenue = units * price
            self.balance[store["owner"]] += revenue
            self.revenue[store["owner"]] += revenue
        adjustments = {}
        for store_id, store in owned.items():
            demand, units = sum(willing[store_id].values()), sum(sold[store_id].values())
            gap = units / demand - self.rules.fulfillment_target if demand else 0
            delta = gap * (self.rules.fulfillment_reward if gap >= 0 else self.rules.stockout_penalty)
            if units:
                for zone_id, quantity in sold[store_id].items():
                    sellers = [s for s in owned if sold[s].get(zone_id, 0) > 0]
                    if quantity <= 0 or len(sellers) < 2:
                        continue
                    volume = sum(sold[s][zone_id] for s in sellers)
                    average = sum(sold[s][zone_id] * (self.stores[s]["price"] or 0) for s in sellers) / volume
                    if average > 0:
                        delta += quantity / units * (average - (store["price"] or 0)) / average * self.rules.rating_scale
            adjustments[store_id] = delta
        for store_id, delta in adjustments.items():
            store = self.stores[store_id]
            store["rating"] = min(self.rules.max_rating, max(self.rules.min_rating, store["rating"] + delta))

    def run(self):
        self.run_auction()
        for _ in range(self.rules.playing_ticks):
            self.step()
            self.emit("tick", scores=self.score(), balances=dict(self.balance))
            if self.tick == self.rules.playing_ticks:
                break
            # Legacy fixed-holding replays rotate; contest simulations sample
            # a seeded order each tick to vary equal-offer queue priority.
            order = [(self.tick + offset) % len(self.bots) for offset in range(len(self.bots))]
            if not getattr(self, "rotate_order", False):
                self.rng.shuffle(order)
            for index in order:
                self.bots[index].trade(self.view(self.teams[index]))
        self.phase = "FINISHED"
        scores, inventory_value, refund_value = self.score_breakdown()
        return ReplayResult(scores, dict(self.revenue), dict(self.ordered), dict(self.discarded),
                            dict(self.acquisition), {team: [s for s, store in self.stores.items() if store["owner"] == team]
                                                     for team in self.teams},
                            dict(self.balance), inventory_value, refund_value, self.bid_count)

    def score(self):
        return self.score_breakdown()[0]

    def score_breakdown(self):
        scores = dict(self.balance)
        inventory_value = {team: 0 for team in self.teams}
        refund_value = {team: 0 for team in self.teams}
        minimum = min(s["pricePerUnit"] for s in self.suppliers)
        for store in self.stores.values():
            if store["owner"]:
                inventory_value[store["owner"]] += store["quantity"] * minimum
        for contract in self.contracts:
            if contract["status"] in LIVE:
                refund_value[contract["team"]] += cancellation_refund(contract, self.tick, self.rules)
        for team in self.teams:
            scores[team] += inventory_value[team] + refund_value[team]
        return scores, inventory_value, refund_value


class ReplayClient:
    def __init__(self, game, team):
        self.game, self.team = game, team
        self.stopped = threading.Event()
        self.latency_ms = 0

    def request(self, method, path, body=None):
        game = self.game
        if game.phase == "FINISHED":
            raise RequestError(409, "WRONG_PHASE", "The game has finished")
        if method == "POST" and path == "/auction/bid":
            previous = game.last_attempt.get(self.team, float("-inf"))
            if game.time_ms - previous < game.scenario.settings["bidCooldownMs"]:
                raise RequestError(429, "BID_COOLDOWN", "Team bid cooldown")
            game.last_attempt[self.team] = game.time_ms
            if game.phase != "AUCTION":
                raise RequestError(409, "WRONG_PHASE", "Bidding requires AUCTION")
            auction = game.auctions.get(body["roundId"])
            if auction is None or game.time_ms >= auction["endsAtEpochMs"]:
                raise RequestError(409, "ROUND_EXPIRED", "Round is not open")
            amount = body["amount"]
            if not game.scenario.settings["minBid"] <= amount <= game.scenario.settings["maxBid"]:
                raise RequestError(400, "BID_OUT_OF_RANGE", "Bid outside configured bounds")
            if sum(s["owner"] == self.team for s in game.stores.values()) >= game.scenario.settings["maxStoresPerTeam"]:
                raise RequestError(409, "STORE_LIMIT_REACHED", "Team has reached the outpost limit")
            if amount <= auction["currentHighBid"]:
                raise RequestError(400, "BID_TOO_LOW", "Bid must exceed the leading bid")
            if auction["currentLeader"] == self.team:
                raise RequestError(409, "ALREADY_LEADING", "Team already leads this round")
            if amount > game.balance[self.team]:
                raise RequestError(400, "INSUFFICIENT_FUNDS", "Bid exceeds cash")
            game.bid_count += 1
            game.bid_history[body["roundId"]].append({"team": self.team, "amount": amount, "sequence": game.bid_count})
            auction.update(currentHighBid=amount, currentLeader=self.team)
        elif method == "PUT" and path.startswith("/stores/") and path.endswith("/pricing"):
            store = game.stores[int(path.split('/')[2])]
            if store["owner"] != self.team:
                raise RequestError(403, "NOT_OWNER", "Team does not own this outpost")
            if body["price"] < 0 or (body["productCategory"], body["qualityTier"]) != ("PRODUCE", "STANDARD"):
                raise RequestError(400, "INVALID_PRICE", "Invalid product or price")
            store["price"] = body["price"]
        elif method == "POST" and path == "/contracts":
            if game.phase != "PLAYING":
                raise RequestError(409, "WRONG_PHASE", "Contracts require PLAYING")
            supplier = game.supplier_by_id[body["supplierId"]]
            if game.stores[body["storeId"]]["owner"] != self.team:
                raise RequestError(403, "NOT_OWNER", "Team does not own this outpost")
            if (not 0 < body["quantityPerTick"] <= supplier["capacityPerTick"]
                    or body["offeredPrice"] < supplier["pricePerUnit"] or body["durationTicks"] <= 0):
                raise RequestError(400, "INVALID_CONTRACT", "Invalid contract price, quantity or duration")
            if body["durationTicks"] > game.rules.duration:
                raise RequestError(400, "HTTP_ERROR", f"Contract duration must not exceed the limit of {game.rules.duration} ticks")
            cost = body["offeredPrice"] * body["quantityPerTick"] * body["durationTicks"]
            if sum(c["team"] == self.team and c["status"] in LIVE for c in game.contracts) >= game.rules.max_contracts:
                raise RequestError(429, "CONTRACT_LIMIT", "Team live contract limit reached")
            if cost > game.balance[self.team]:
                raise RequestError(400, "INSUFFICIENT_FUNDS", "Contract exceeds cash")
            game.balance[self.team] -= cost
            game.ordered[self.team] += body["quantityPerTick"] * body["durationTicks"]
            game.contracts.append({**body, "team": self.team, "contractId": len(game.contracts) + 1,
                                   "startTick": None, "submittedTick": game.tick,
                                   "endTick": game.tick + body["durationTicks"], "status": "QUEUED"})
        elif method == "DELETE" and path.startswith("/contracts/"):
            if game.phase != "PLAYING":
                raise RequestError(409, "WRONG_PHASE", "Cancellation requires PLAYING")
            contract = next(c for c in game.contracts if c["contractId"] == int(path.split('/')[-1]))
            if contract["team"] != self.team:
                raise RequestError(403, "NOT_OWNER", "Contract belongs to another team")
            if contract["status"] not in LIVE:
                return
            game.balance[self.team] += cancellation_refund(contract, game.tick, game.rules)
            if contract["status"] == "ACTIVE":
                game.supplier_by_id[contract["supplierId"]]["usedCapacity"] -= contract["quantityPerTick"]
            contract["status"] = "CANCELLED"
        else:
            raise AssertionError((method, path))
        game.emit("action", team=self.team, method=method, path=path, body=body)

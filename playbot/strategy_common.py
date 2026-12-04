"""Shared transport, game model and runner for the standalone strategies.

The reference bot remains unchanged. Only its SSE parser and stream connection
are reused; decisions and HTTP error handling belong to these variants.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import json
import logging
import math
from pathlib import Path
import queue
import random
import signal
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

if __package__:
    from .bot import Client as ReferenceClient, stream_events
else:
    from bot import Client as ReferenceClient, stream_events


LOG = logging.getLogger("playbot.strategy")
Json = dict[str, Any]
LIVE = {"ACTIVE", "QUEUED"}


def game_round(value: float) -> int:
    """Math.round for the nonnegative quantities used by the Java engine."""
    return math.floor(value + 0.5)


def allocate_stock(stock: int, demand: dict[int, int]) -> dict[int, int]:
    """Largest remainders, with ascending zone ID as the final tiebreaker."""
    total = sum(demand.values())
    if total <= 0 or stock <= 0:
        return {zone: 0 for zone in demand}
    available = min(stock, total)
    result = {zone: available * qty // total for zone, qty in demand.items()}
    ranked = sorted(demand, key=lambda zone: (-(available * demand[zone] % total), zone))
    for zone in ranked[:available - sum(result.values())]:
        result[zone] += 1
    return result


class RequestError(RuntimeError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"HTTP {status} {code}: {message}")
        self.status, self.code = status, code


class GameReset(RequestError):
    pass


class Deferred(RequestError):
    """The request's budget is cooling down; the runner must keep receiving SSE."""


class GameClient(ReferenceClient):
    def __init__(self, server: str, api_key: str) -> None:
        super().__init__(server, api_key)
        self.paused_until: dict[str, float] = {}
        self.latency_ms = 100.0
        self.stopped = threading.Event()
        self.mutations_allowed = True

    def reset(self) -> None:
        # Retry-After belongs to the HTTP budget, not the game generation.
        self.mutations_allowed = True

    def http_error(self, error: HTTPError, kind: str) -> RequestError:
        raw = error.read().decode("utf-8", errors="replace")
        error.close()
        try:
            detail = json.loads(raw)
        except ValueError:
            detail = {}
        if not isinstance(detail, dict):
            detail = {}
        code = detail.get("code", "HTTP_ERROR")
        if error.code == 409 and code == "GAME_RESET":
            self.mutations_allowed = False
            return GameReset(409, code, "Refresh game state")
        if error.code == 429:
            retry = error.headers.get("Retry-After")
            try:
                delay = max(0.0, float(retry)) if retry is not None else max(
                    1.0, float(detail.get("retryAfterMs", 1000)) / 1000)
            except ValueError:
                try:
                    delay = max(0.0, (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    delay = 1.0
            budget = error.headers.get("X-Limit-Budget", "")
            key = {"requests": "all", "mutations": "mutations", "auction_bid": "bid",
                   "stream_reconnects": "stream"}.get(budget, kind)
            self.paused_until[key] = time.monotonic() + delay
            return Deferred(429, code, f"Retry in {delay:g}s")
        return RequestError(error.code, code, str(detail.get("error", "Request rejected")))

    def open_stream(self) -> Any:
        if self.stopped.is_set() or any(self.paused_until.get(key, 0) > time.monotonic()
                                        for key in ("all", "stream")):
            raise Deferred(429, "COOLDOWN", "Waiting to reconnect SSE")
        try:
            return super().open_stream()
        except HTTPError as error:
            raise self.http_error(error, "stream") from error

    def request(self, method: str, path: str, body: Json | None = None) -> Any:
        if self.stopped.is_set() or (method != "GET" and not self.mutations_allowed):
            raise Deferred(0, "STOPPED", "Game actions are stopped")
        kind = "read" if method == "GET" else "bid" if path == "/auction/bid" else "trade"
        now = time.monotonic()
        budgets = ("all", kind) if method == "GET" else ("all", "mutations", kind)
        if any(self.paused_until.get(key, 0) > now for key in budgets):
            raise Deferred(429, "COOLDOWN", "Waiting for Retry-After")
        headers = {"X-Api-Key": self.api_key, "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = Request(self.server + path, data=data, headers=headers, method=method)
        started = time.monotonic()
        try:
            with urlopen(request, timeout=5) as response:
                payload = response.read()
                return json.loads(payload) if payload else None
        except HTTPError as error:
            raise self.http_error(error, kind) from error
        except (URLError, OSError, HTTPException, ValueError) as error:
            # A timeout may happen after a mutation committed. Do not retry it
            # until a subsequent tick/snapshot reconciles the server's state.
            raise RequestError(0, "CONNECTION", type(error).__name__) from error
        finally:
            elapsed = (time.monotonic() - started) * 1000
            self.latency_ms = max(10.0, self.latency_ms * 0.8 + elapsed * 0.2)


@dataclass(frozen=True)
class Rules:
    playing_ticks: int
    demand_per_customer: float = 1.5
    elasticity: float = 3.0
    duration_fraction: float = 0.1
    cancel_penalty: float = 0.2
    fulfillment_target: float = 0.8
    fulfillment_reward: float = 0.02
    stockout_penalty: float = 0.05
    rating_scale: float = 0.05
    min_rating: float = 0.5
    max_rating: float = 5.0
    max_contracts: int = 256
    contract_duration_limit: int | None = None

    @property
    def duration(self) -> int:
        if self.contract_duration_limit is not None:
            return self.contract_duration_limit
        return max(1, min(self.playing_ticks, math.floor(self.playing_ticks * self.duration_fraction)))


@dataclass
class World:
    team: str
    balance: int
    rules: Rules
    suppliers: list[Json] = field(default_factory=list)
    stores: dict[int, Json] = field(default_factory=dict)
    zones: dict[int, Json] = field(default_factory=dict)
    # Unknown memberships conservatively include every zone until disclosed.
    memberships: dict[int, set[str]] = field(default_factory=dict)
    contracts: list[Json] = field(default_factory=list)
    auctions: dict[int, Json] = field(default_factory=dict)
    settings: Json = field(default_factory=dict)
    leaderboard: list[Json] = field(default_factory=list)
    phase: str = "LOBBY"
    tick: int = 0

    def owned(self) -> list[Json]:
        return [s for s in self.stores.values() if s.get("owner") == self.team]

    def in_zone(self, store_id: int, zone: Json) -> bool:
        return store_id not in self.memberships or zone["name"] in self.memberships[store_id]

    def zone_stores(self, zone: Json, owned_only: bool = True) -> list[Json]:
        disqualified = {e["teamName"] for e in self.leaderboard
                        if e.get("classificationStatus") in {"DSQ", "DISQUALIFIED"}}
        return [s for s in self.stores.values() if self.in_zone(s["id"], zone)
                and (not owned_only or (s.get("owner") and s["owner"] not in disqualified))]

    def apply_zones(self, zones: list[Json]) -> None:
        for item in zones:
            zone_id = item.get("zoneId", item.get("id"))
            name = item.get("zoneName", item.get("name"))
            self.zones[zone_id] = {"id": zone_id, "name": name, "population": item["population"]}
            if "storeIds" in item or "stores" in item:
                for store_id in self.stores.keys() | self.memberships.keys():
                    self.memberships.setdefault(store_id, set()).discard(name)
                store_ids = item["storeIds"] if "storeIds" in item else [s["storeId"] for s in item["stores"]]
                for store_id in store_ids:
                    self.memberships.setdefault(store_id, set()).add(name)
            for store in item.get("stores", []):
                store_id = store["storeId"]
                self.stores.setdefault(store_id, {"id": store_id}).update({
                    "name": store["storeName"], "rating": store["rating"], "owner": store.get("ownerTeam")})


@dataclass(frozen=True)
class Economics:
    wholesale: float
    minimum: int
    reserve_price: float
    effective_cost: float
    optimal_price: int
    category: str
    quality: str


def economics(world: World) -> Economics:
    suppliers = world.suppliers
    if not suppliers:
        raise ValueError("The game map has no suppliers")
    variants = {(s["productCategory"], s["qualityTier"]) for s in suppliers}
    if len(variants) != 1:
        raise ValueError("These strategies require the game's single product/quality catalog")
    category, quality = next(iter(variants))
    minimum = min(s["pricePerUnit"] for s in suppliers)
    wholesale = sum(s["pricePerUnit"] for s in suppliers) / len(suppliers)
    reserve = world.rules.elasticity * wholesale
    duration = world.rules.duration
    effective = minimum * duration / (duration - 1) if duration > 1 else math.inf
    optimal = math.ceil(reserve) if duration == 1 or effective >= reserve else max(minimum, min(
        math.ceil(reserve), game_round((reserve + effective) / 2)))
    return Economics(wholesale, minimum, reserve, effective, optimal, category, quality)


def demand_pools(world: World, store: Json, auction: bool = False) -> dict[int, int]:
    result = {}
    for zone_id, zone in world.zones.items():
        if not world.in_zone(store["id"], zone):
            continue
        members = world.zone_stores(zone, owned_only=not auction)
        if auction:
            # The valuation formula rounds population / N * demand only once.
            result[zone_id] = game_round(zone["population"] / max(1, len(members)) * world.rules.demand_per_customer)
        else:
            rating = max(0.0, store.get("rating", 3.0))
            total = sum(max(0.0, s.get("rating", 3.0)) for s in members)
            customers = game_round(zone["population"] * rating / total) if total else 0
            result[zone_id] = game_round(customers * world.rules.demand_per_customer)
    return result


def willing_demand(pools: dict[int, int], price: int, reserve: float) -> dict[int, int]:
    fraction = max(0.0, 1 - price / reserve)
    return {zone: game_round(demand * fraction) for zone, demand in pools.items()}


@dataclass(frozen=True)
class StoreValue:
    profit: float
    reserve: float
    max_bid: int


def value_store(world: World, store: Json, eco: Economics, fraction: float) -> StoreValue:
    capacity = store["shelfCapacity"]
    reserve = capacity * eco.minimum * world.rules.duration * 1.25
    profit = 0.0
    if math.isfinite(eco.effective_cost):
        theoretical_price = (eco.reserve_price + eco.effective_cost) / 2
        volume = min(capacity, sum(demand_pools(world, store, auction=True).values())
                     * max(0.0, 1 - theoretical_price / eco.reserve_price))
        profit = volume * max(0.0, theoretical_price - eco.effective_cost) * max(0, world.rules.playing_ticks - 3)
    starting_cash = world.settings.get("startingBalance", world.balance)
    return StoreValue(profit, reserve, max(0, min(math.floor(fraction * profit), math.floor(starting_cash - reserve))))


def inventory(store: Json) -> int:
    return sum(i["quantity"] for i in store.get("inventory", []))


def incoming(world: World, store_id: int, tick: int, queued: bool = False, exclude: int | None = None) -> int:
    return sum(c["quantityPerTick"] for c in world.contracts
               if c["storeId"] == store_id and c["contractId"] != exclude and c["endTick"] >= tick
               and (c["status"] == "ACTIVE" or (queued and c["status"] == "QUEUED"
                    and c["endTick"] > world.tick + 1)))


def projected_stock(world: World, store: Json, exclude: int | None = None) -> int:
    return min(store["shelfCapacity"], inventory(store) + incoming(world, store["id"], world.tick + 1, exclude=exclude))


def net_unit_cost(offer: int, duration: int, tick: int, rules: Rules) -> float:
    remaining = rules.playing_ticks - (tick + 1)
    deliveries = min(duration - 1, remaining)
    if deliveries <= 0:
        return math.inf
    unused = max(0, duration - remaining)
    return offer * (duration - (1 - rules.cancel_penalty) * unused) / deliveries


def cancellation_refund(contract: Json, tick: int, rules: Rules) -> int:
    remaining = contract["durationTicks"]
    if contract.get("startTick") is not None:
        remaining = max(0, remaining - (tick - contract["startTick"]))
    elif tick >= contract["endTick"]:
        return 0
    cost = contract["offeredPrice"] * contract["quantityPerTick"] * remaining
    # The server floors the penalty, so the refund rounds upward.
    penalty_percent = game_round(rules.cancel_penalty * 100)
    return min(contract["offeredPrice"] * contract["quantityPerTick"] * contract["durationTicks"],
               cost - cost * penalty_percent // 100)


@dataclass(frozen=True)
class PricePlan:
    price: int
    stock: int
    sold: dict[int, int]
    delta: float = 0.0


@dataclass(frozen=True)
class AuctionPolicy:
    min_increment: int = 2
    max_increment: int = 10
    loss_step: int = 5
    loss_threshold: int = 2
    opening_bid: int = 100
    opening_top_fraction: float = 0.2

    def __post_init__(self) -> None:
        if (not 2 <= self.min_increment <= self.max_increment or self.loss_step < 0
                or self.loss_threshold < 1 or self.opening_bid < 0
                or not math.isfinite(self.opening_top_fraction) or not 0 <= self.opening_top_fraction <= 1):
            raise ValueError("Invalid auction policy: increments >= 2, nonnegative loss step/opening bid, "
                             "positive loss threshold and top fraction in [0, 1] are required")


def add_auction_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--snipe-min-increment", type=int, default=2, help="V2–V4: minimum random auction raise")
    parser.add_argument("--snipe-max-increment", type=int, default=10, help="V2–V4: maximum random auction raise")
    parser.add_argument("--snipe-loss-step", type=int, default=5, help="Extra raise per loss once the loss threshold is reached; provisional")
    parser.add_argument("--snipe-loss-threshold", type=int, default=2, help="Consecutive confirmed auction losses before increasing raises")
    parser.add_argument("--opening-bid", type=int, default=100, help="V2–V4: early bid for top-value outposts; 0 disables")
    parser.add_argument("--opening-top-fraction", type=float, default=0.2, help="Fraction of outposts in the top opening-bid group; ties included")
    parser.add_argument("--auction-seed", type=int, help="Optional reproducible bidding seed; live bots otherwise use independent randomness")


def auction_policy_from_args(args: argparse.Namespace) -> AuctionPolicy:
    return AuctionPolicy(args.snipe_min_increment, args.snipe_max_increment, args.snipe_loss_step,
                         args.snipe_loss_threshold, args.opening_bid, args.opening_top_fraction)


class BaseStrategy:
    """Common safety rules; each version defines its decision improvements."""

    bid_fraction = 0.35
    split_orders = False
    supports_auto_ticks = False
    automatic_ticks = False

    def __init__(self, client: GameClient, auction_policy: AuctionPolicy | None = None,
                 auction_seed: int | str | None = None) -> None:
        self.client = client
        self.auction_policy = auction_policy or AuctionPolicy()
        self.auction_seed = auction_seed
        self.reset()

    def reset(self) -> None:
        self.prices: dict[int, int] = {}
        self.known_owned: set[int] = set()
        self.last_bid_at = -math.inf
        self.bid_amounts: dict[int, int] = {}
        self.auctioned: set[int] = set()
        self.values: dict[int, StoreValue] = {}
        self.applied_plans: dict[int, PricePlan] = {}
        self.auction_rng = random.Random(self.auction_seed)

    def group_outposts(self) -> None:
        """Optional value grouping for sniping strategies."""

    def bid_amount(self, world: World, auction: Json, ceiling: float) -> int | None:
        amount = max(world.settings.get("minBid", 1), auction.get("currentHighBid", 0) + 1)
        return amount if amount <= ceiling else None

    def auction_closed(self, auction: Json, store_id: int) -> None:
        self.auctioned.add(store_id)

    def confirm_auctions(self, world: World) -> None:
        """Resolve closed rounds only after fresh ownership has been observed."""

    def action(self, method: str, path: str, body: Json | None = None) -> bool:
        try:
            self.client.request(method, path, body)
            return True
        except GameReset:
            raise
        except Deferred:
            return False
        except RequestError as error:
            LOG.warning("%s %s: %s", method, path, error)
            return False

    def set_price(self, store: Json, price: int, eco: Economics) -> bool:
        store_id = store["id"]
        if self.prices.get(store_id) == price:
            return True
        if self.action("PUT", f"/stores/{store_id}/pricing", {
                "productCategory": eco.category, "qualityTier": eco.quality, "price": price}):
            self.prices[store_id] = price
            store["pricing"] = [{"productCategory": eco.category, "qualityTier": eco.quality, "price": price}]
            LOG.info("Store %s price=%s", store["name"], price)
            return True
        return False

    def defend_new_stores(self, world: World) -> None:
        if world.phase not in {"AUCTION", "PLAYING"} or not world.suppliers:
            return
        eco = economics(world)
        for store in world.owned():
            if store["id"] not in self.known_owned and self.set_price(store, math.ceil(eco.reserve_price), eco):
                self.known_owned.add(store["id"])

    def auction_store(self, world: World, auction: Json) -> Json | None:
        # AuctionEvent exposes storeName, not storeId, in the current server.
        store = world.stores.get(auction.get("storeId"))
        if store is None:
            store = next((s for s in world.stores.values() if s["name"] == auction.get("storeName")), None)
        if store and "zoneNames" in auction:
            world.memberships[store["id"]] = set(auction["zoneNames"])
        return store

    def bid_ceiling(self, world: World, store: Json, values: dict[int, StoreValue]) -> float:
        value = values[store["id"]]
        total_reserve = value.reserve + sum(values[s["id"]].reserve for s in world.owned())
        return min(value.max_bid, world.balance - total_reserve, world.settings.get("maxBid", 1_000_000))

    def bid_window(self, world: World, auction: Json, remaining_ms: float) -> bool:
        return True

    def auction(self, world: World, now_ms: float | None = None, now: float | None = None) -> None:
        if world.phase != "AUCTION" or not world.suppliers:
            return
        self.defend_new_stores(world)
        now_ms = time.time() * 1000 if now_ms is None else now_ms
        now = time.monotonic() if now is None else now
        cooldown = world.settings.get("bidCooldownMs", 500) / 1000
        if now - self.last_bid_at < cooldown or len(world.owned()) >= world.settings.get("maxStoresPerTeam", 2):
            return
        eco = economics(world)
        rounds = [(a, self.auction_store(world, a)) for a in world.auctions.values()]
        self.values = {s["id"]: value_store(world, s, eco, self.bid_fraction) for s in world.stores.values()}
        self.group_outposts()
        rounds.sort(key=lambda pair: self.values[pair[1]["id"]].profit if pair[1] else -1, reverse=True)
        for auction, store in rounds:
            if not store or auction.get("currentLeader") == world.team or auction.get("status") == "CLOSED":
                continue
            remaining = auction.get("endsAtEpochMs", 0) - now_ms
            if remaining <= self.client.latency_ms + 25 or not self.bid_window(world, auction, remaining):
                continue
            ceiling = self.bid_ceiling(world, store, self.values)
            amount = self.bid_amount(world, auction, ceiling)
            if amount is None:
                continue
            if amount <= self.bid_amounts.get(auction["roundId"], 0):
                continue
            # Every admitted attempt consumes the team's cooldown, even rejections.
            self.last_bid_at = now
            if self.action("POST", "/auction/bid", {"roundId": auction["roundId"], "amount": amount}):
                self.bid_amounts[auction["roundId"]] = amount
                auction.update(currentHighBid=amount, currentLeader=world.team)
                LOG.info("Bid round=%s amount=%s store=%s", auction["roundId"], amount, store["name"])
            return

    def audit(self, world: World, eco: Economics) -> None:
        pass

    def prepare(self, world: World) -> None:
        """Optional strategy-specific lobby analysis after map discovery."""

    def supply_target(self, world: World, store: Json, eco: Economics) -> tuple[int, int]:
        pools = demand_pools(world, store)
        target = min(store["shelfCapacity"], sum(willing_demand(pools, eco.optimal_price, eco.reserve_price).values()))
        return target, eco.optimal_price

    def plan_price(self, world: World, store: Json, eco: Economics) -> PricePlan:
        stock = projected_stock(world, store)
        pools = demand_pools(world, store)
        return PricePlan(eco.optimal_price, stock, allocate_stock(stock, willing_demand(pools, eco.optimal_price, eco.reserve_price)))

    def offered_price(self, supplier: Json) -> int:
        return supplier["pricePerUnit"]

    def profitable(self, world: World, offer: int, expected_price: int, eco: Economics) -> bool:
        return world.rules.duration > 1 and offer * world.rules.duration / (world.rules.duration - 1) < expected_price * 0.9

    def trade(self, world: World) -> None:
        if world.phase != "PLAYING" or not world.suppliers:
            return
        eco = economics(world)
        self.defend_new_stores(world)
        self.audit(world, eco)
        plans = {}
        self.applied_plans = plans
        for store in world.owned():
            plan = self.plan_price(world, store, eco)
            if self.set_price(store, plan.price, eco):
                plans[store["id"]] = plan
        if world.tick >= world.rules.playing_ticks - 1 or world.rules.duration <= 1:
            return
        alive = [c for c in world.contracts if c["status"] in LIVE]
        count = len(alive)
        # QUEUED contracts do not reserve server capacity yet. Account for our
        # own outstanding requests so repeated orders cannot overbook it.
        pending: dict[int, int] = {}
        for contract in alive:
            if contract["status"] == "QUEUED":
                supplier_id = contract["supplierId"]
                pending[supplier_id] = pending.get(supplier_id, 0) + contract["quantityPerTick"]
        free = {s["id"]: max(0, s["capacityPerTick"] - s.get("usedCapacity", 0) - pending.get(s["id"], 0))
                for s in world.suppliers}
        for store in world.owned():
            plan = plans.get(store["id"])
            if plan is None:
                continue
            target, forecast_price = self.supply_target(world, store, eco)
            if inventory(store) > 1.5 * target:
                continue
            stock_after = max(0, plan.stock - sum(plan.sold.values()))
            secured = incoming(world, store["id"], world.tick + 2, queued=True)
            needed = max(0, min(store["shelfCapacity"] - stock_after - secured, target - secured))
            expected_price = forecast_price if plan.stock == 0 else min(forecast_price, plan.price)
            for supplier in sorted(world.suppliers, key=lambda s: (s["pricePerUnit"], s["id"])):
                if needed <= 0 or count >= min(256, world.rules.max_contracts):
                    break
                offer = self.offered_price(supplier)
                if not self.profitable(world, offer, expected_price, eco):
                    continue
                qty = min(needed, free[supplier["id"]], world.balance // (offer * world.rules.duration))
                if qty <= 0:
                    continue
                if not self.action("POST", "/contracts", {"supplierId": supplier["id"], "storeId": store["id"],
                        "quantityPerTick": qty, "offeredPrice": offer, "durationTicks": world.rules.duration}):
                    # In particular, a lost response may conceal a committed
                    # order. Wait for reconciliation before spending more cash.
                    return
                world.balance -= offer * qty * world.rules.duration
                free[supplier["id"]] -= qty
                needed -= qty
                count += 1
                LOG.info("Order store=%s supplier=%s qty=%s duration=%s offer=%s",
                         store["name"], supplier["name"], qty, world.rules.duration, offer)
                if not self.split_orders:
                    break


class Runner:
    """One decision thread; the SSE thread only queues ordered events."""

    def __init__(self, client: GameClient, strategy: BaseStrategy, rules: Rules, map_data: Json | None = None) -> None:
        self.client, self.strategy, self.rules = client, strategy, rules
        self.local_map = map_data
        self.world = World("", 0, rules)
        self.events: queue.Queue[tuple[str, Json]] = queue.Queue()
        self.parts: set[str] = set()
        self.traded_tick = -1
        self.refresh_at = 0.0
        self.map_loaded = False
        self.map_identity: tuple[Any, Any] | None = None

    def reset(self) -> None:
        self.world = World(self.world.team, 0, self.rules)
        self.strategy.reset()
        self.parts.clear()
        self.traded_tick = -1
        self.map_loaded = False
        self.map_identity = None
        self.refresh_at = 0.0
        self.client.reset()

    def refresh(self) -> None:
        state = self.client.game_state()
        tick = state.get("tick", 0)
        identity = (state.get("mapId"), state.get("gameName"))
        if tick < self.world.tick or (self.map_identity is not None and identity != self.map_identity) or (
                state["phase"] == "LOBBY" and self.world.phase != "LOBBY"):
            self.reset()
        self.map_identity = identity
        self.world.phase = state["phase"]
        if self.world.phase == "FINISHED":
            self.client.stopped.set()
            return
        # Tick progression and frame completion come exclusively from SSE.
        me = self.client.me()
        self.world.team, self.world.balance = me["teamName"], me["balance"]
        self.world.suppliers = self.client.suppliers()
        self.world.settings = state.get("auctionSettings", {})
        if "stores" in state:
            ids = {s["id"] for s in state["stores"]}
            self.world.stores = {key: value for key, value in self.world.stores.items() if key in ids}
        for summary in state.get("stores", []):
            store_id = summary["id"]
            store = self.world.stores.setdefault(store_id, {})
            was_owned = store.get("owner") == self.world.team
            store.update(summary)
            if "shelfCapacity" not in store or (summary.get("owner") == self.world.team and not was_owned):
                store.update(self.client.request("GET", f"/stores/{store_id}"))
        zones = state.get("zones", [])
        self.world.apply_zones(zones)
        state_has_memberships = bool(zones) and all("storeIds" in zone or "stores" in zone for zone in zones)
        if not self.map_loaded and not state_has_memberships:
            geometry = self.local_map
            if geometry is None:
                try:
                    geometry = self.client.request("GET", "/game/map").get("data")
                except RequestError as error:
                    if error.status not in {403, 404}:
                        raise
            if geometry:
                by_name = {s["name"]: s for s in self.world.stores.values()}
                for item in geometry.get("stores", []):
                    store = by_name.get(item["name"])
                    if store and "zones" in item:
                        self.world.memberships[store["id"]] = set(item["zones"])
            else:
                LOG.info("Map membership unavailable; auction valuations use conservative estimates until disclosed")
        self.map_loaded = True
        self.strategy.confirm_auctions(self.world)
        self.strategy.prepare(self.world)
        self.strategy.defend_new_stores(self.world)
        self.refresh_at = time.monotonic() + (0.75 if self.world.phase == "AUCTION" else 5)

    def apply(self, name: str, data: Json) -> None:
        world = self.world
        if name == "tick":
            tick, phase = data.get("tick", world.tick), data.get("phase", world.phase)
            previous_phase = world.phase
            if tick < world.tick or (phase == "LOBBY" and world.phase != "LOBBY"):
                self.reset()
                world = self.world
            world.tick, world.phase = tick, phase
            if phase != previous_phase:
                self.refresh_at = 0
            world.leaderboard = data.get("leaderboard", world.leaderboard)
            for entry in world.leaderboard:
                if entry["teamName"] == world.team:
                    world.balance = entry["balance"]
            self.parts = {"tick"}
            if phase == "FINISHED":
                self.client.stopped.set()
        elif name == "auction":
            if world.phase == "FINISHED":
                return
            if world.phase != "AUCTION":
                # Cash is assigned at auction start, after lobby identification.
                # A short first round must not wait for the lobby polling timer.
                self.refresh_at = 0
            world.phase = "AUCTION"
            round_id = data["roundId"]
            if data.get("status") == "CLOSED":
                store = self.strategy.auction_store(world, data)
                if store:
                    self.strategy.auction_closed(data, store["id"])
                world.auctions.pop(round_id, None)
                self.refresh_at = 0  # Read actual ownership, including fallback awards.
            else:
                world.auctions[round_id] = data
        elif name == "zone-stats":
            world.apply_zones(data.get("zones", []))
            self.parts.add(name)
        elif name == "market":
            for item in data.get("stores", []):
                store_id = item["storeId"]
                self.world.stores.setdefault(store_id, {"id": store_id}).update({
                    **item, "name": item["storeName"], "owner": world.team})
            self.parts.add(name)
        elif name == "contracts":
            world.contracts = data.get("contracts", [])
            self.parts.add(name)

    def receive(self) -> None:
        last_tick, last_phase = self.world.tick, self.world.phase
        while not self.client.stopped.is_set():
            try:
                with self.client.open_stream() as response:
                    LOG.info("SSE stream connected")
                    self.events.put(("reconnected", {}))
                    for name, data in stream_events(response):
                        if self.client.stopped.is_set():
                            return
                        if name == "tick" and data.get("phase") == "FINISHED":
                            # Stop any in-flight decision batch before the main
                            # thread gets a chance to drain its queue.
                            self.client.stopped.set()
                        if name == "tick":
                            tick, phase = data.get("tick", last_tick), data.get("phase", last_phase)
                            if tick < last_tick or (phase == "LOBBY" and last_phase != "LOBBY"):
                                self.client.mutations_allowed = False
                            last_tick, last_phase = tick, phase
                        self.events.put((name, data))
            except (URLError, OSError, HTTPException, ValueError) as error:
                LOG.warning("SSE disconnected: %s", type(error).__name__)
            except GameReset:
                self.events.put(("reset", {}))
            except Deferred:
                pass
            except RequestError as error:
                LOG.warning("SSE connection: %s", error)
            reconnect_delay = max(2.0, *(self.client.paused_until.get(key, 0) - time.monotonic()
                                        for key in ("all", "stream")))
            if self.client.stopped.wait(reconnect_delay):
                return

    def run(self) -> int:
        while not self.client.stopped.is_set():
            try:
                self.refresh()
                break
            except GameReset:
                self.reset()
            except Deferred:
                self.client.stopped.wait(0.1)
        if self.client.stopped.is_set():
            return 0
        if self.world.suppliers:
            economics(self.world)  # Validate the map before entering the event loop.
        LOG.info("Team=%s strategy=%s ticks=%s D_max=%s", self.world.team,
                 type(self.strategy).__name__, self.rules.playing_ticks, self.rules.duration)
        threading.Thread(target=self.receive, daemon=True).start()
        try:
            while not self.client.stopped.is_set():
                try:
                    name, data = self.events.get(timeout=0.05)
                    if name == "reconnected":
                        self.world.auctions.clear()
                        self.parts.clear()
                        self.refresh_at = 0
                    elif name == "reset":
                        self.reset()
                    else:
                        self.apply(name, data)
                    # Process complete frames, and prioritize FINISHED over work.
                    while not self.events.empty():
                        name, data = self.events.get_nowait()
                        if name == "reconnected":
                            self.world.auctions.clear()
                            self.parts.clear()
                            self.refresh_at = 0
                        elif name == "reset":
                            self.reset()
                        else:
                            self.apply(name, data)
                except queue.Empty:
                    pass
                if self.client.stopped.is_set():
                    break
                try:
                    if time.monotonic() >= self.refresh_at:
                        self.refresh()
                    self.strategy.defend_new_stores(self.world)
                    if self.world.phase == "AUCTION":
                        self.strategy.auction(self.world)
                    elif (self.world.phase == "PLAYING" and self.world.tick != self.traded_tick
                          and {"tick", "market", "contracts", "zone-stats"} <= self.parts):
                        # Pull current free capacity immediately before decisions.
                        self.world.suppliers = self.client.suppliers()
                        self.traded_tick = self.world.tick
                        self.strategy.trade(self.world)
                except GameReset:
                    LOG.info("Game reset; rebuilding state")
                    self.reset()
                except Deferred:
                    pass
                except RequestError as error:
                    LOG.warning("Refresh/decision: %s", error)
                    self.refresh_at = time.monotonic() + 1
        finally:
            self.client.stopped.set()
        LOG.info("Game finished or bot stopped; disconnecting")
        return 0


def parse_args(version: str, argv: list[str] | None = None, *, allow_auto_ticks: bool = False) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"SpiceRush {version} strategy (Python 3.10+, standard library)",
                                     formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--server", default="http://localhost:8080")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--playing-ticks", type=int, required=not allow_auto_ticks,
                        help="Exact game length; V4 can infer a range after obtaining a store in PLAYING")
    if allow_auto_ticks:
        parser.add_argument("--auction-ticks", type=int, default=50,
                            help="Provisional horizon for lobby/auction valuation until V4 can probe contract limits")
    parser.add_argument("--map-data", type=Path, help="Optional renderer data JSON with stores[].name and stores[].zones")
    parser.add_argument("--demand-per-customer", type=float, default=1.5)
    parser.add_argument("--elasticity", type=float, default=3.0)
    parser.add_argument("--duration-fraction", type=float, default=0.1)
    parser.add_argument("--cancel-penalty-percent", type=int, default=20)
    parser.add_argument("--fulfillment-target", type=float, default=0.8)
    parser.add_argument("--fulfillment-reward", type=float, default=0.02)
    parser.add_argument("--stockout-penalty", type=float, default=0.05)
    parser.add_argument("--rating-scale", type=float, default=0.05)
    parser.add_argument("--min-rating", type=float, default=0.5)
    parser.add_argument("--max-rating", type=float, default=5.0)
    parser.add_argument("--max-contracts", type=int, default=256)
    parser.add_argument("--log-level", choices=("debug", "info", "error"), default="info")
    add_auction_arguments(parser)
    args = parser.parse_args(argv)
    server = urlsplit(args.server)
    if server.scheme not in {"http", "https"} or not server.netloc or server.query or server.fragment:
        parser.error("--server must be an HTTP(S) base URL")
    if not args.api_key.strip() or (args.playing_ticks is not None and not 1 <= args.playing_ticks <= 100_000):
        parser.error("A nonempty API key and --playing-ticks in [1, 100000] are required")
    if allow_auto_ticks and not 1 <= args.auction_ticks <= 100_000:
        parser.error("--auction-ticks must be in [1, 100000]")
    for option in ("demand_per_customer", "elasticity", "duration_fraction", "fulfillment_target",
                   "fulfillment_reward", "stockout_penalty", "rating_scale", "min_rating", "max_rating"):
        if not math.isfinite(getattr(args, option)) or getattr(args, option) < 0:
            parser.error(f"--{option.replace('_', '-')} must be finite and nonnegative")
    if not 0 < args.duration_fraction <= 1 or args.elasticity <= 0 or not 0 < args.min_rating <= args.max_rating:
        parser.error("Invalid duration fraction, elasticity or rating limits")
    if not 0 <= args.cancel_penalty_percent <= 100 or args.fulfillment_target > 1 or not 1 <= args.max_contracts <= 256:
        parser.error("Invalid cancellation penalty, fulfillment target or contract limit")
    try:
        auction_policy_from_args(args)
    except ValueError as error:
        parser.error(str(error))
    return args


def main(strategy_type: type[BaseStrategy], version: str, argv: list[str] | None = None) -> int:
    args = parse_args(version, argv, allow_auto_ticks=strategy_type.supports_auto_ticks)
    logging.basicConfig(level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(message)s")
    ticks = args.playing_ticks if args.playing_ticks is not None else args.auction_ticks
    rules = Rules(ticks, args.demand_per_customer, args.elasticity, args.duration_fraction,
                  args.cancel_penalty_percent / 100, args.fulfillment_target, args.fulfillment_reward,
                  args.stockout_penalty, args.rating_scale, args.min_rating, args.max_rating, args.max_contracts)
    client = GameClient(args.server, args.api_key)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: client.stopped.set())
    try:
        map_data = json.loads(args.map_data.read_text()) if args.map_data else None
        seed = None if args.auction_seed is None else f"{args.auction_seed}:{args.api_key}"
        strategy = strategy_type(client, auction_policy_from_args(args), seed)
        strategy.automatic_ticks = args.playing_ticks is None
        if strategy.automatic_ticks:
            LOG.info("Provisional auction horizon=%s ticks; contract probing becomes available in PLAYING", ticks)
        return Runner(client, strategy, rules, map_data).run()
    except (RequestError, ValueError, OSError) as error:
        LOG.error("Bot stopped: %s", error)
        return 1

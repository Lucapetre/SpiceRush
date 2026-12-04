#!/usr/bin/env python3
"""Python reference bot. Run with --help; no third-party packages are required."""

from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass, field
from http.client import HTTPException
import json
import logging
import math
import signal
import threading
from typing import Any, BinaryIO, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


LOG = logging.getLogger("playbot")
JsonObject = dict[str, Any]
LIVE_CONTRACTS = {"ACTIVE", "QUEUED"}


class ApiError(RuntimeError):
    """An unsuccessful game API request, including the server's explanation."""


class Client:
    def __init__(self, server: str, api_key: str) -> None:
        self.server = server.rstrip("/")
        self.api_key = api_key

    def request(self, method: str, path: str, body: JsonObject | None = None) -> Any:
        headers = {"X-Api-Key": self.api_key, "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(self.server + path, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=10) as response:
                payload = response.read()
                return json.loads(payload) if payload else None
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise ApiError(f"{method} {path}: HTTP {error.code}: {detail}") from error
        except (URLError, OSError, HTTPException, ValueError) as error:
            raise ApiError(f"{method} {path}: {error}") from error

    def suppliers(self) -> list[JsonObject]:
        return self.request("GET", "/suppliers")

    def me(self) -> JsonObject:
        return self.request("GET", "/teams/me")

    def game_state(self) -> JsonObject:
        return self.request("GET", "/game/state")

    def bid(self, round_id: int, amount: int) -> None:
        self.request("POST", "/auction/bid", {"roundId": round_id, "amount": amount})

    def contract(self, body: JsonObject) -> None:
        self.request("POST", "/contracts", body)

    def price(self, store_id: int, body: JsonObject) -> None:
        self.request("PUT", f"/stores/{store_id}/pricing", body)

    def open_stream(self) -> Any:
        request = Request(self.server + "/stream", headers={
            "X-Api-Key": self.api_key, "Accept": "text/event-stream",
        })
        # The server sends heartbeats every 15 seconds. A stalled stream reconnects.
        return urlopen(request, timeout=30)


def stream_events(stream: BinaryIO) -> Iterator[tuple[str, JsonObject]]:
    """Read SSE frames, including comments, CRLF and multi-line JSON data."""
    name = "message"
    data: list[str] = []
    for raw_line in stream:
        line = raw_line.decode("utf-8-sig").rstrip("\r\n")
        if not line:
            if data and name in {"tick", "auction", "market", "contracts", "zone-stats"}:
                try:
                    payload = json.loads("\n".join(data))
                    if isinstance(payload, dict):
                        yield name, payload
                except ValueError:
                    LOG.debug("Ignoring invalid %s event", name)
            name, data = "message", []
        elif not line.startswith(":"):
            key, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if key == "event":
                name = value
            elif key == "data":
                data.append(value)


@dataclass
class Snapshot:
    team_name: str
    balance: int
    suppliers: list[JsonObject]
    phase: str = "LOBBY"
    tick: int = 0
    stores: list[JsonObject] = field(default_factory=list)
    contracts: list[JsonObject] = field(default_factory=list)
    leaderboard: list[JsonObject] = field(default_factory=list)
    auctions: dict[int, JsonObject] = field(default_factory=dict)
    won_stores: int = 0


class State:
    """SSE updates and strategy snapshots share a lock, never held during HTTP."""

    def __init__(self, team_name: str, balance: int, suppliers: list[JsonObject]) -> None:
        self.lock = threading.Lock()
        self.current = Snapshot(team_name, balance, suppliers)

    def snapshot(self) -> Snapshot:
        with self.lock:
            return deepcopy(self.current)

    def prepare_stream(self, suppliers: list[JsonObject]) -> None:
        with self.lock:
            self.current.suppliers = suppliers
            # Reconnection sends fresh open rounds; remove ones closed while offline.
            self.current.auctions.clear()

    def apply(self, name: str, data: JsonObject) -> None:
        with self.lock:
            state = self.current
            if name == "tick":
                state.phase = data.get("phase", state.phase)
                state.tick = data.get("tick", state.tick)
                state.leaderboard = data.get("leaderboard", state.leaderboard)
                for entry in state.leaderboard:
                    if entry["teamName"] == state.team_name:
                        state.balance = entry["balance"]
                        break
                if state.phase == "LOBBY":
                    state.stores, state.contracts, state.auctions = [], [], {}
                    state.won_stores = 0
            elif name == "market":
                state.stores = data.get("stores") or []
            elif name == "contracts":
                state.contracts = data.get("contracts") or []
            elif name == "auction" and state.phase != "FINISHED":
                round_id = data["roundId"]
                if data.get("status") == "CLOSED":
                    state.auctions.pop(round_id, None)
                else:
                    previous = state.auctions.get(round_id, {})
                    if data.get("currentLeader") == state.team_name and previous.get("currentLeader") != state.team_name:
                        state.won_stores += 1
                    state.auctions[round_id] = data
                state.phase = "AUCTION"


@dataclass(frozen=True)
class Config:
    bid_multiplier: float = 0.3
    price_margin: float = 1.2
    contract_qty: int = 10
    contract_dur: int = 5
    max_contracts: int = 3


class NaiveStrategy:
    """The Go reference strategy: one bid per round and fixed supplier markup."""

    def __init__(self, config: Config, client: Client) -> None:
        self.config = config
        self.client = client
        self.bid_rounds: set[int] = set()
        self.pending_bids = 0
        self.priced_slots: set[tuple[int, str, str]] = set()

    def on_tick(self, state: Snapshot, stopped: threading.Event) -> None:
        LOG.debug("tick=%s phase=%s balance=%s stores=%s contracts=%s",
                  state.tick, state.phase, state.balance, len(state.stores), len(state.contracts))
        if state.phase == "LOBBY":
            self.bid_rounds.clear()
            self.pending_bids = 0
            self.priced_slots.clear()
        elif state.phase == "AUCTION":
            for auction in state.auctions.values():
                if stopped.is_set():
                    return
                self.handle_auction(state, auction)
        elif state.phase == "PLAYING":
            self.handle_contracts(state, stopped)
            self.handle_pricing(state, stopped)

    def handle_auction(self, state: Snapshot, auction: JsonObject) -> None:
        round_id = auction["roundId"]
        if auction.get("currentLeader") == state.team_name or round_id in self.bid_rounds:
            return
        if state.won_stores + self.pending_bids > 0 and not auction.get("restricted", False):
            return
        amount = max(1, int(state.balance * self.config.bid_multiplier), auction.get("currentHighBid", 0) + 1)
        LOG.info("Bidding %s for %s", amount, auction.get("storeName", round_id))
        try:
            self.client.bid(round_id, amount)
        except ApiError as error:
            LOG.warning("Bid failed: %s", error)
        else:
            self.bid_rounds.add(round_id)
            self.pending_bids += 1

    def handle_contracts(self, state: Snapshot, stopped: threading.Event) -> None:
        if not state.stores:
            return
        suppliers = {supplier["id"]: supplier for supplier in state.suppliers}
        alive = [contract for contract in state.contracts if contract.get("status") in LIVE_CONTRACTS]
        covered = {(suppliers[c["supplierId"]]["productCategory"], suppliers[c["supplierId"]]["qualityTier"])
                   for c in alive if c["supplierId"] in suppliers}
        count = len(alive)
        store = state.stores[0]
        for supplier in state.suppliers:
            if stopped.is_set() or count >= self.config.max_contracts:
                return
            key = (supplier["productCategory"], supplier["qualityTier"])
            if key in covered:
                continue
            # Set the price before ordering stock so the first delivery cannot sell for free.
            if not self.set_price(store, supplier) or stopped.is_set():
                continue
            try:
                self.client.contract({
                    "supplierId": supplier["id"], "storeId": store["storeId"],
                    "quantityPerTick": self.config.contract_qty,
                    "offeredPrice": supplier["pricePerUnit"], "durationTicks": self.config.contract_dur,
                })
            except ApiError as error:
                LOG.warning("Contract with %s failed: %s", supplier["name"], error)
            else:
                LOG.info("Submitted contract with %s", supplier["name"])
                covered.add(key)
                count += 1

    def set_price(self, store: JsonObject, supplier: JsonObject) -> bool:
        slot = (store["storeId"], supplier["productCategory"], supplier["qualityTier"])
        if slot in self.priced_slots:
            return True
        price = int(supplier["pricePerUnit"] * self.config.price_margin)
        if price < 1:
            LOG.warning("Computed price is below 1; increase --price-margin")
            return False
        try:
            self.client.price(store["storeId"], {
                "productCategory": supplier["productCategory"], "qualityTier": supplier["qualityTier"],
                "price": price,
            })
        except ApiError as error:
            LOG.warning("Pricing failed: %s", error)
            return False
        self.priced_slots.add(slot)
        LOG.info("Set price %s at %s", price, store.get("storeName", store["storeId"]))
        return True

    def handle_pricing(self, state: Snapshot, stopped: threading.Event) -> None:
        suppliers = {supplier["id"]: supplier for supplier in state.suppliers}
        for store in state.stores:
            for contract in state.contracts:
                if stopped.is_set():
                    return
                supplier = suppliers.get(contract["supplierId"])
                if (supplier and contract.get("status") in LIVE_CONTRACTS
                        and contract["storeId"] == store["storeId"]):
                    self.set_price(store, supplier)


def receive_events(client: Client, state: State, wake: threading.Event, stopped: threading.Event) -> None:
    while not stopped.is_set():
        try:
            state.prepare_stream(client.suppliers())
            with client.open_stream() as response:
                LOG.info("SSE stream connected")
                for name, data in stream_events(response):
                    if stopped.is_set():
                        return
                    state.apply(name, data)
                    if name == "tick" and data.get("phase") == "FINISHED":
                        stopped.set()
                        wake.set()
                        return
                    if name in {"tick", "auction"}:
                        wake.set()
        except (ApiError, URLError, OSError, HTTPException, ValueError) as error:
            if not stopped.is_set():
                LOG.warning("SSE stream disconnected: %s", error)
        # Back off on clean EOF too, and allow shutdown to interrupt the delay.
        if not stopped.is_set():
            LOG.info("Reconnecting in 2 seconds")
        if stopped.wait(2):
            return


def watch_phase(client: Client, state: State, wake: threading.Event, stopped: threading.Event) -> None:
    while not stopped.wait(5):
        try:
            current = client.game_state()
            if current.get("phase") == "FINISHED":
                # Recover the final leaderboard if its one-shot SSE event was missed.
                try:
                    current["leaderboard"] = client.request("GET", "/leaderboard")
                except ApiError as error:
                    LOG.debug("Final leaderboard unavailable: %s", error)
                state.apply("tick", current)
                LOG.info("Phase watchdog detected FINISHED")
                stopped.set()
                wake.set()
                return
        except ApiError as error:
            LOG.debug("Phase watchdog: %s", error)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--server", default="http://localhost:8080", help="Game server base URL")
    parser.add_argument("--api-key", required=True, help="Team API key")
    parser.add_argument("--bid-multiplier", type=float, default=0.3, help="Fraction of balance to bid (0–1)")
    parser.add_argument("--price-margin", type=float, default=1.2, help="Markup over supplier cost")
    parser.add_argument("--contract-qty", type=int, default=10, help="Units per tick per contract")
    parser.add_argument("--contract-dur", type=int, default=5, help="Contract duration in ticks; match the game's limit")
    parser.add_argument("--max-contracts", type=int, default=3, help="Maximum simultaneous active/queued contracts")
    parser.add_argument("--log-level", choices=("debug", "info", "error"), default="info", help="Log verbosity")
    args = parser.parse_args(argv)
    server = urlsplit(args.server)
    if server.scheme not in {"http", "https"} or not server.netloc or server.query or server.fragment:
        parser.error("--server must be an HTTP(S) base URL without a query or fragment")
    if not args.api_key.strip():
        parser.error("--api-key must not be empty")
    if not math.isfinite(args.bid_multiplier) or not 0 <= args.bid_multiplier <= 1:
        parser.error("--bid-multiplier must be between 0 and 1")
    if not math.isfinite(args.price_margin) or args.price_margin <= 0:
        parser.error("--price-margin must be positive and finite")
    if min(args.contract_qty, args.contract_dur, args.max_contracts) < 1:
        parser.error("--contract-qty, --contract-dur and --max-contracts must be positive")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(message)s")
    client = Client(args.server, args.api_key)
    stopped, wake = threading.Event(), threading.Event()

    def shutdown(signum: int, frame: Any) -> None:
        LOG.info("Shutting down")
        stopped.set()
        wake.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, shutdown)
    try:
        suppliers, me, current = client.suppliers(), client.me(), client.game_state()
    except ApiError as error:
        LOG.error("Startup failed: %s", error)
        return 1
    LOG.info("Team %s identified, balance=%s, suppliers=%s", me["teamName"], me["balance"], len(suppliers))
    if current["phase"] == "FINISHED":
        LOG.info("Game already finished; exiting")
        return 0
    if current["phase"] in {"AUCTION", "PLAYING"}:
        LOG.warning("Joined during %s; some or all auction rounds may have been missed", current["phase"])
    state = State(me["teamName"], me["balance"], suppliers)
    state.apply("tick", current)
    strategy = NaiveStrategy(Config(args.bid_multiplier, args.price_margin, args.contract_qty,
                                    args.contract_dur, args.max_contracts), client)
    # SSE keeps applying updates while REST calls run. One wake flag coalesces work.
    for target in (receive_events, watch_phase):
        threading.Thread(target=target, args=(client, state, wake, stopped), daemon=True).start()
    try:
        while not stopped.is_set():
            wake.wait()
            wake.clear()
            if not stopped.is_set():
                strategy.on_tick(state.snapshot(), stopped)
    finally:
        stopped.set()
    final = state.snapshot()
    if final.phase == "FINISHED":
        LOG.info("Game finished; disconnecting")
        for position, entry in enumerate(final.leaderboard, 1):
            if entry["teamName"] == final.team_name:
                LOG.info("Final position=%s score=%s balance=%s revenue=%s", position,
                         entry["score"], entry["balance"], entry["totalRevenue"])
                break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Runs real bot code against the engine: a virtual clock instead of wall time,
an in-process API instead of HTTP, and direct event delivery instead of SSE.

* spicebot runs unchanged: only its `time` module reference and its Api object
  are replaced, so every decision is made by the same code as in a live game.
* WeakbotAgent and RivalAgent provide offline opponents using legal game actions.
"""
from __future__ import annotations

import logging
import random
from typing import Any

from spicebot import api as sb_api
from spicebot import auction as sb_auction
from spicebot import bot as sb_bot
from spicebot import trader as sb_trader
from spicebot.api import ApiError
from spicebot.config import Settings

from .engine import Engine, GameError


# ---------------------------------------------------------------- virtual time
class VirtualTime:
    """Stands in for the `time` module inside spicebot."""
    EPOCH = 1_765_000_000.0

    def __init__(self) -> None:
        self.now = self.EPOCH

    def time(self) -> float:
        return self.now

    monotonic = time
    perf_counter = time

    def sleep(self, seconds: float) -> None:  # never block a simulated agent
        return None

    def set_ms(self, ms: int) -> None:
        self.now = ms / 1000.0

    @property
    def ms(self) -> int:
        return int(round(self.now * 1000))


def install_virtual_time(vt: VirtualTime) -> None:
    for mod in (sb_api, sb_auction, sb_bot, sb_trader):
        mod.time = vt


class AgentLogFilter(logging.Filter):
    """Tags spicebot log lines with the simulated team that produced them."""
    current = "-"

    def filter(self, record: logging.LogRecord) -> bool:
        record.agent = AgentLogFilter.current
        return True


# ---------------------------------------------------------------- spicebot
class FakeApi:
    """Same methods and errors as spicebot.api.Api, served by the engine."""

    def __init__(self, engine: Engine, team: str, vt: VirtualTime, latency_ms: int):
        self.engine = engine
        self.team = team
        self.vt = vt
        self.latency_ms = latency_ms
        self.rtt = 2 * latency_ms / 1000.0
        self.calls = 0

    def _do(self, fn, *args):
        self.calls += 1
        try:
            return fn(*args)
        except GameError as e:
            body = {"code": e.code, "error": e.message} if e.code else {"error": e.message}
            raise ApiError(e.status, e.code, e.message, e.retry_after_ms, body) from None

    def _arrival_ms(self) -> int:
        return self.vt.ms + self.latency_ms

    # reads
    def me(self) -> dict:
        return self.engine.me(self.team)

    def game_state(self) -> dict:
        return self.engine.game_state(self.team)

    def store(self, store_id: int) -> dict:
        return self._do(self.engine.store_view, self.team, int(store_id))

    def suppliers(self) -> list[dict]:
        return self.engine.suppliers_view()

    def leaderboard(self) -> list[dict]:
        return self.engine.leaderboard()

    def game_map(self) -> dict:
        return {"mapId": None, "data": None}

    # writes
    def set_display_name(self, name: str) -> dict:
        self.engine.teams[self.team].display_name = name
        return self.engine.me(self.team)

    def bid(self, round_id: int, amount: int) -> None:
        self._do(self.engine.place_bid, self.team, int(round_id), int(amount), self._arrival_ms())

    def submit_contract(self, supplier_id: int, store_id: int, qty: int, price: int, duration: int) -> None:
        self._do(self.engine.submit_contract, self.team, int(supplier_id), int(store_id), int(qty),
                 int(price), int(duration))

    def cancel_contract(self, contract_id: int) -> None:
        self._do(self.engine.cancel_contract, self.team, int(contract_id))

    def set_price(self, store_id: int, price: int, category: str = "PRODUCE", tier: str = "STANDARD") -> None:
        self._do(self.engine.set_price, self.team, int(store_id), int(price), category, tier)


def make_settings(team: str, overrides: dict[str, Any], playing_ticks: int | None) -> Settings:
    s = Settings(server="sim://", api_key=team, playing_ticks=playing_ticks, log_level="WARNING")
    for k, v in overrides.items():
        if not hasattr(s, k):
            raise ValueError(f"unknown spicebot setting: {k}")
        setattr(s, k, v)
    return s


class SpicebotAgent:
    kind = "spicebot"

    def __init__(self, engine: Engine, team: str, vt: VirtualTime, overrides: dict[str, Any],
                 latency_ms: int = 20):
        self.engine, self.team, self.vt = engine, team, vt
        playing_ticks = overrides.pop("playing_ticks", engine.cfg.playing_ticks)
        self.settings = make_settings(team, overrides, playing_ticks)
        self.bot = sb_bot.Bot(self.settings)
        self.bot.api = FakeApi(engine, team, vt, latency_ms)
        self.bot.clock.low = self.bot.clock.high = 0.0  # server clock == virtual clock
        self.inbox: list[tuple] = []

    def start(self) -> None:
        AgentLogFilter.current = self.team
        self.bot.identify()
        self.bot.refresh_world()

    def deliver(self, name: str, data: dict, t_recv: float) -> None:
        self.inbox.append((name, data, t_recv))

    def step(self, now_ms: int) -> None:
        AgentLogFilter.current = self.team
        bot = self.bot
        items, self.inbox = self.inbox, []
        for item in items:
            bot._safely(bot.handle, *item)
        bot._safely(bot.after_events)
        bot._safely(bot.periodic)

    # auction steps are needed as often as the bot's own loop would run
    auction_poll_ms = 0
    on_round_closed = None

    def after_tick(self, now_ms: int) -> None:
        self.step(now_ms)


class WeakbotAgent:
    """Deliberately poor, reproducible opponents using only legal game actions."""

    kind = "weak"
    auction_poll_ms = 250
    MODES = ("idle", "allin", "random")

    def __init__(self, engine: Engine, team: str, vt: VirtualTime, mode: str,
                 latency_ms: int = 20, seed: int = 0):
        if mode not in self.MODES:
            raise ValueError(f"unknown weak bot mode: {mode}")
        self.engine, self.team, self.vt = engine, team, vt
        self.mode, self.latency_ms = mode, latency_ms
        self.rng = random.Random(f"{seed}:{team}")
        self.last_bid_ms = -10**12

    def start(self) -> None:
        pass

    def deliver(self, name: str, data: dict, t_recv: float) -> None:
        pass

    def step(self, now_ms: int) -> None:
        eng = self.engine
        if eng.phase != "AUCTION" or self.mode == "idle":
            return
        owned = eng.owned_count(self.team)
        if owned >= eng.cfg.max_stores or (self.mode == "allin" and owned):
            return
        if now_ms - self.last_bid_ms < eng.cfg.bid_cooldown_ms:
            return
        balance = eng.teams[self.team].balance
        rounds = [r for r in eng.open_rounds()
                  if (r.high() is None or r.high().team != self.team)
                  and r.end_ms - now_ms > self.latency_ms]
        if not rounds or balance < eng.cfg.min_bid:
            return
        if self.mode == "random" and self.rng.random() < 0.6:
            return
        auction = self.rng.choice(rounds)
        high = auction.high()
        minimum = max(eng.cfg.min_bid, high.amount + 1 if high else 0)
        maximum = min(balance, eng.cfg.max_bid)
        if minimum > maximum:
            return
        amount = maximum if self.mode == "allin" else self.rng.randint(minimum, maximum)
        self.last_bid_ms = now_ms
        try:
            eng.place_bid(self.team, auction.id, amount, now_ms + self.latency_ms)
        except GameError:
            pass

    def after_tick(self, now_ms: int) -> None:
        eng = self.engine
        if eng.phase != "PLAYING" or self.mode != "random":
            return
        for contract in list(eng.contracts.values()):
            if contract.team == self.team and contract.status in ("QUEUED", "ACTIVE") and self.rng.random() < 0.2:
                eng.cancel_contract(self.team, contract.id)
        for store in eng.stores.values():
            if store.owner != self.team:
                continue
            supplier = self.rng.choice(list(eng.suppliers.values()))
            price = self.rng.choice([1, supplier.price // 2, supplier.price, supplier.price * 3, 1_000_000])
            eng.set_price(self.team, store.id, max(1, price))
            duration = self.rng.randint(1, eng.cfg.max_contract_duration)
            offer = supplier.price + self.rng.randint(0, 20)
            affordable = eng.teams[self.team].balance // (offer * duration)
            maximum = min(affordable, store.shelf, supplier.capacity)
            if maximum <= 0:
                continue
            try:
                eng.submit_contract(self.team, supplier.id, store.id, self.rng.randint(1, maximum), offer, duration)
            except GameError:
                pass

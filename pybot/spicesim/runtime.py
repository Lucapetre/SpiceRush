"""Runs real bot code against the engine: a virtual clock instead of wall time,
an in-process API instead of HTTP, and direct event delivery instead of SSE.

* spicebot runs unchanged: only its `time` module reference and its Api object
  are replaced, so every decision is made by the same code as in a live game.
* The colleagues' playbot strategies (V1-V4, Evo/trained genomes) run through
  the same calls their own offline simulator makes.
"""
from __future__ import annotations

import copy
import logging
import random
import sys
from pathlib import Path
from typing import Any

from spicebot import api as sb_api
from spicebot import auction as sb_auction
from spicebot import bot as sb_bot
from spicebot import trader as sb_trader
from spicebot.api import ApiError
from spicebot.config import Settings

from .engine import Engine, GameError

PLAYBOT_DIR = Path(__file__).resolve().parents[2] / "playbot"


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


# ---------------------------------------------------------------- colleagues' bots
def _import_playbot():
    if str(PLAYBOT_DIR) not in sys.path:
        sys.path.insert(0, str(PLAYBOT_DIR))
    import strategy_common  # noqa: F401
    _install_trade_cache(strategy_common)
    return strategy_common


def _install_trade_cache(sc) -> None:
    """Memoize World.zone_stores and demand_pools while a playbot strategy trades one tick.

    Their trade() spends most of the simulation time recomputing these for the same stores
    (rating_delta -> demand_pools -> zone_stores -> in_zone). Within one trade() call owners,
    ratings and zone memberships of the World built for that tick do not change, so the cached
    answers are identical. The cache lives on that World only (PlaybotAgent.after_tick creates
    it): auctions and the playbot code itself are unaffected."""
    if getattr(sc, "_trade_cache_installed", False):
        return
    import bot_v2, bot_v3, bot_v4, bot_evo  # noqa: E401,F401  (they import demand_pools by name)
    zone_stores, pools = sc.World.zone_stores, sc.demand_pools

    def cached_zone_stores(self, zone, owned_only=True):
        cache = self.__dict__.get("_trade_cache")
        if cache is None:
            return zone_stores(self, zone, owned_only)
        key = ("zone", zone["id"], owned_only)
        if key not in cache:
            cache[key] = zone_stores(self, zone, owned_only)
        return list(cache[key])

    def cached_pools(world, store, auction=False):
        cache = world.__dict__.get("_trade_cache")
        if cache is None:
            return pools(world, store, auction)
        key = ("pools", store["id"], store.get("rating", 3.0), auction)
        if key not in cache:
            cache[key] = pools(world, store, auction)
        return dict(cache[key])

    sc.World.zone_stores = cached_zone_stores
    for module in (sc, bot_v2, bot_v3, bot_v4, bot_evo):
        if getattr(module, "demand_pools", None) is pools:
            module.demand_pools = cached_pools
    sc._trade_cache_installed = True


class PlaybotClient:
    """ReplayClient equivalent: their strategies' request() served by the engine."""

    def __init__(self, engine: Engine, team: str, vt: VirtualTime, latency_ms: int):
        self.engine, self.team, self.vt = engine, team, vt
        self.latency_ms = latency_ms
        import threading
        self.stopped = threading.Event()

    def request(self, method: str, path: str, body: dict | None = None):
        sc = _import_playbot()
        eng = self.engine
        try:
            if method == "POST" and path == "/auction/bid":
                eng.place_bid(self.team, int(body["roundId"]), int(body["amount"]), self.vt.ms + self.latency_ms)
            elif method == "PUT" and path.startswith("/stores/") and path.endswith("/pricing"):
                eng.set_price(self.team, int(path.split("/")[2]), int(body["price"]),
                              body.get("productCategory", "PRODUCE"), body.get("qualityTier", "STANDARD"))
            elif method == "POST" and path == "/contracts":
                eng.submit_contract(self.team, int(body["supplierId"]), int(body["storeId"]),
                                    int(body["quantityPerTick"]), int(body["offeredPrice"]),
                                    int(body["durationTicks"]))
            elif method == "DELETE" and path.startswith("/contracts/"):
                eng.cancel_contract(self.team, int(path.rsplit("/", 1)[1]))
            else:
                raise AssertionError((method, path))
        except GameError as e:
            if e.status == 429:
                raise sc.Deferred(429, e.code or "HTTP_ERROR", e.message) from None
            raise sc.RequestError(e.status, e.code or "HTTP_ERROR", e.message) from None
        return None


class PlaybotAgent:
    """Drives a playbot strategy the way playbot/simulation.py does."""
    kind = "playbot"
    auction_poll_ms = 250

    def __init__(self, engine: Engine, team: str, vt: VirtualTime, family: str, genome_path: str | None,
                 latency_ms: int = 20, seed: int = 0):
        sc = _import_playbot()
        self.sc = sc
        self.engine, self.team, self.vt = engine, team, vt
        self.client = PlaybotClient(engine, team, vt, latency_ms)
        cfg = engine.cfg
        self.rules = sc.Rules(cfg.playing_ticks, demand_per_customer=cfg.demand_per_customer,
                              elasticity=cfg.elasticity_k, duration_fraction=cfg.max_contract_fraction,
                              cancel_penalty=cfg.cancel_penalty_percent / 100,
                              fulfillment_target=cfg.fulfillment_target,
                              fulfillment_reward=cfg.fulfillment_reward_scale,
                              stockout_penalty=cfg.stockout_penalty_scale, rating_scale=cfg.rating_delta_scale,
                              min_rating=cfg.min_rating, max_rating=cfg.max_rating,
                              max_contracts=cfg.max_live_contracts)
        self.fast_start_supply = False
        self.strategy = self._build(family, genome_path)
        self.strategy.automatic_ticks = False
        self.strategy.auction_seed = f"{seed}:{team}"
        self.strategy.auction_rng.seed(self.strategy.auction_seed)
        self.closed_seen: set[int] = set()

    def _build(self, family: str, genome_path: str | None):
        import json
        if family == "evo":
            import bot_evo
            path = Path(genome_path) if genome_path else PLAYBOT_DIR / "trained_models" / "champion.json"
            data = json.loads(path.read_text())
            known = set(bot_evo.Genome.__dataclass_fields__)
            genome = bot_evo.Genome(**{k: v for k, v in data.items() if k in known})
            self.fast_start_supply = genome.fast_start_supply
            return bot_evo.build_strategy(self.client, genome)
        mod_cls = {"v1": ("bot_v1", "SurvivalStrategy"), "v2": ("bot_v2", "CompetitiveStrategy"),
                   "v3": ("bot_v3", "OptimalStrategy"), "v4": ("bot_v4", "PortfolioStrategy")}[family]
        mod = __import__(mod_cls[0])
        return getattr(mod, mod_cls[1])(self.client)

    def view(self, phase: str | None = None):
        eng = self.engine
        stores = {}
        for s in eng.stores.values():
            own = s.owner == self.team
            d = {"id": s.id, "name": s.name, "shelfCapacity": s.shelf, "rating": s.rating, "owner": s.owner}
            d["inventory"] = ([{"quantity": s.qty or 0, "productCategory": "PRODUCE", "qualityTier": "STANDARD"}]
                              if own else [])
            visible = own or eng.cfg.public_prices
            d["pricing"] = (eng._pricing(s) if visible else None)
            stores[s.id] = d
        zones = {z.id: {"id": z.id, "name": z.name, "population": z.population} for z in eng.zones.values()}
        memberships = {s.id: {eng.zones[z].name for z in s.zone_ids} for s in eng.stores.values()}
        contracts = [{"contractId": c.id, "supplierId": c.supplier_id, "storeId": c.store_id,
                      "quantityPerTick": c.q, "offeredPrice": c.price, "durationTicks": c.duration,
                      "team": c.team, "startTick": c.start_tick, "submittedTick": c.submitted_tick,
                      "endTick": c.end_tick, "status": c.status}
                     for c in eng.contracts.values() if c.team == self.team and c.status in ("QUEUED", "ACTIVE")]
        auctions = {}
        for r in eng.open_rounds():
            h = r.high()
            st = eng.stores[r.store_id]
            auctions[r.id] = {"roundId": r.id, "storeId": r.store_id, "storeName": st.name,
                              "zoneNames": eng._zone_names(r.store_id), "shelfCapacity": st.shelf,
                              "status": "OPEN", "currentHighBid": h.amount if h else 0,
                              "currentLeader": h.team if h else None, "endsAtEpochMs": r.end_ms}
        settings = eng.auction_settings()
        suppliers = [{k: v for k, v in s.items() if k != "activeTeams"} for s in eng.suppliers_view()]
        return self.sc.World(self.team, eng.teams[self.team].balance, self.rules, suppliers=suppliers,
                             stores=stores, zones=zones, memberships=memberships,
                             contracts=copy.deepcopy(contracts), auctions=auctions, settings=settings,
                             phase=phase or eng.phase, tick=eng.tick)

    def start(self) -> None:
        self.strategy.prepare(self.view("LOBBY"))
        self.strategy.defend_new_stores(self.view())

    def deliver(self, name: str, data: dict, t_recv: float) -> None:
        if name == "auction" and data.get("status") == "CLOSED" and data["roundId"] not in self.closed_seen:
            self.closed_seen.add(data["roundId"])
            r = next(x for x in self.engine.rounds if x.id == data["roundId"])
            self.strategy.auction_closed({**data, "storeId": r.store_id}, r.store_id)
            self.strategy.confirm_auctions(self.view())
            self.strategy.defend_new_stores(self.view())

    def step(self, now_ms: int) -> None:
        eng = self.engine
        if eng.phase != "AUCTION":
            return
        cfg = eng.cfg
        if eng.owned_count(self.team) >= cfg.max_stores:
            return
        if now_ms / 1000 - self.strategy.last_bid_at < cfg.bid_cooldown_ms / 1000:
            return
        world = self.view()
        if not any(a["currentLeader"] != self.team
                   and a["endsAtEpochMs"] - now_ms > self.client.latency_ms + 25
                   and self.strategy.bid_window(world, a, a["endsAtEpochMs"] - now_ms)
                   for a in world.auctions.values()):
            return
        self.strategy.auction(world, now_ms=now_ms, now=now_ms / 1000)

    def after_tick(self, now_ms: int) -> None:
        # Match EvoRunner: only opted-in genomes get the initial tick-zero turn.
        if self.engine.phase == "PLAYING" and (self.engine.tick > 0 or self.fast_start_supply):
            world = self.view()
            world._trade_cache = {}  # see _install_trade_cache
            self.strategy.trade(world)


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

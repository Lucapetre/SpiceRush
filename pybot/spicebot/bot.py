"""Orchestration: connect, follow the phases, dispatch events to the auction
and trading logic. Everything runs on one thread except the SSE reader."""
from __future__ import annotations

import logging
import math
import queue
import time

from .api import Api, ApiError, ClockSync
from .auction import AuctionManager, Round
from .config import Settings
from .model import BLOCK_PRICE, Rules
from .sse import CONNECTED, DISCONNECTED, SseClient
from .trader import Trader
from .world import World

log = logging.getLogger("spicebot")


class Bot:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.rules = Rules(
            demand_per_customer=settings.demand_per_customer,
            elasticity_k=settings.elasticity_k,
            fulfillment_target=settings.fulfillment_target,
            fulfillment_reward_scale=settings.fulfillment_reward_scale,
            stockout_penalty_scale=settings.stockout_penalty_scale,
            rating_delta_scale=settings.rating_delta_scale,
            min_rating=settings.min_rating,
            max_rating=settings.max_rating,
            cancel_penalty_percent=settings.cancel_penalty_percent,
        )
        self.clock = ClockSync()
        self.api = Api(settings.server, settings.api_key, self.clock)
        self.events: queue.Queue = queue.Queue()
        self.sse: SseClient | None = None
        self.team_name: str | None = None
        self.phase: str | None = None
        self.tick = 0
        self.tick_recv: dict[int, float] = {}
        self.balance = 0
        self.score = 0
        self.rank: int | None = None
        self.leaderboard: list[dict] = []
        self.finished = False
        self._refresh_requested = False
        self._last_poll = 0.0
        self._pending_tick: int | None = None
        self._pending_since = 0.0
        self._contracts_seen = False
        self._map_loaded = False
        self.world = World()
        self.auction = AuctionManager(self)
        self.trader = Trader(self)
        self.my_stores: set[int] = set()
        self._t_inferred: int | None = None
        self._t_extra = 0
        self.participated = False

    # ------------------------------------------------------------ game parameters
    @property
    def T(self) -> int:
        base = self.settings.playing_ticks or self._t_inferred or 50
        return base + self._t_extra

    def extend_game(self, t: int) -> None:
        base = self.T - self._t_extra
        self._t_extra = max(self._t_extra, t + 3 - base)
        log.warning("game still running at tick %d: assuming %d ticks now "
                    "(pass --playing-ticks to plan the endgame exactly)", t, self.T)

    def dmax_estimate(self) -> int:
        if self.trader.dmax:
            return self.trader.dmax
        t = self.T
        return max(1, min(t, math.floor(t * self.settings.max_contract_fraction)))

    def on_contract_cap(self, dmax: int) -> None:
        frac = self.settings.max_contract_fraction
        if self.settings.playing_ticks:
            expected = max(1, min(self.settings.playing_ticks,
                                  math.floor(self.settings.playing_ticks * frac)))
            if expected != dmax:
                log.warning("contract cap is %d ticks but --playing-ticks/--max-contract-fraction "
                            "predict %d: check the game settings", dmax, expected)
        elif 0 < frac < 1:
            self._t_inferred = max(dmax, math.ceil(dmax / frac - 1e-9))
            log.info("contract cap %d ticks -> assuming a %d-tick game", dmax, self._t_inferred)
        log.info("contract duration cap: %d ticks", dmax)

    def expected_unit_cost(self) -> float:
        prices = sorted(s.price for s in self.world.suppliers.values()) or [20]
        base = (prices[0] + prices[1]) / 2 if len(prices) > 1 else prices[0]
        dur = min(self.settings.preferred_duration, self.dmax_estimate())
        keep = self.rules.keep_fraction
        if self.settings.cancel_trick and dur >= 3:
            mult = (dur - 2 * keep) / (dur - 2)
        elif dur >= 2:
            mult = dur / (dur - 1)
        else:
            mult = 3.0
        return base * mult

    # ------------------------------------------------------------ state refresh
    def identify(self) -> None:
        me = self.api.me()
        self.team_name = me["teamName"]
        self.balance = int(me.get("balance") or 0)
        log.info("identified as %s (balance %s)", self.team_name, f"{self.balance:,}")

    def refresh_world(self) -> None:
        try:
            gs = self.api.game_state()
        except ApiError as e:
            log.warning("game state unavailable: %s", e)
            return
        self._last_poll = time.time()
        self.world.load_state(gs, self.team_name)
        mine = {st.id for st in self.world.stores.values() if st.owner == self.team_name}
        if mine - self.my_stores:
            self.participated = True
        self.my_stores = mine
        if not self.world.suppliers:
            try:
                self.world.load_suppliers(self.api.suppliers())
            except ApiError:
                pass
        if not self._map_loaded and self.world.stores:
            self._map_loaded = True
            try:
                self.world.load_map((self.api.game_map() or {}).get("data"))
            except ApiError:
                pass
        phase = gs.get("phase")
        if phase == "PLAYING" and self.phase != "PLAYING":
            self.tick = int(gs.get("tick") or 0)
        self.set_phase(phase)
        if self.phase == "AUCTION" and self.balance <= 0:
            try:
                self.balance = int(self.api.me().get("balance") or 0)
            except ApiError:
                pass

    def request_refresh(self) -> None:
        self._refresh_requested = True

    def set_phase(self, phase: str | None) -> None:
        if not phase or phase == self.phase:
            return
        old, self.phase = self.phase, phase
        log.info("phase %s -> %s", old, phase)
        if phase == "LOBBY" and old in ("AUCTION", "PLAYING", "FINISHED"):
            self.new_game()
        elif phase == "AUCTION" and old in (None, "LOBBY", "FINISHED"):
            if old == "FINISHED":
                self.new_game(keep_phase=True)
            self.participated = True  # identified and connected for this auction
            try:  # the starting balance is assigned when the auction starts
                self.identify()
            except ApiError as e:
                log.warning("balance refresh failed: %s", e)
        elif phase == "FINISHED" and self.participated:
            self.report_final()
            self.finished = True

    def new_game(self, keep_phase: bool = False) -> None:
        log.info("new game: resetting state")
        phase = self.phase
        self.world = World()
        self.auction = AuctionManager(self)
        self.trader = Trader(self)
        self.my_stores = set()
        self._t_inferred = None
        self._t_extra = 0
        self._map_loaded = False
        self.finished = False
        self.participated = False
        self.tick_recv.clear()
        try:
            self.identify()
        except ApiError as e:
            log.warning("identify failed: %s", e)
        if keep_phase:
            self.phase = phase

    # ------------------------------------------------------------ auction hooks
    def on_round_closed(self, r: Round) -> None:
        before = set(self.my_stores)
        self.refresh_world()
        try:
            self.balance = int(self.api.me().get("balance") or self.balance)
        except ApiError:
            pass
        sid = self.world.store_by_name.get(r.store_name)
        won = sid is not None and sid in self.my_stores and sid not in before
        owner = self.world.stores[sid].owner if sid is not None else None
        log.info("round %d closed: %s -> %s at %s (%s)%s", r.id, r.store_name, owner or "nobody",
                 f"{r.high:,}", r.win_outcome, "  *** WON ***" if won else "")
        if won:
            try:  # nothing on the shelf yet: block sales so there is no stockout penalty
                self.api.set_price(sid, BLOCK_PRICE)
            except ApiError as e:
                log.warning("could not set block price: %s", e)

    # ------------------------------------------------------------ events
    def handle(self, name: str, data, t_recv: float) -> None:
        if name == "tick":
            t = int(data.get("tick") or 0)
            phase = data.get("phase")
            self.tick = t
            self.tick_recv[t] = t_recv
            self.leaderboard = data.get("leaderboard") or []
            for i, e in enumerate(self.leaderboard):
                if e.get("teamName") == self.team_name:
                    self.balance = int(e.get("balance") or 0)
                    self.score = int(e.get("score") or 0)
                    self.rank = i + 1
            self.set_phase(phase)
            if phase == "PLAYING" and t > self.trader.done_tick:
                self._pending_tick = t
                self._pending_since = time.time()
                self._contracts_seen = False
        elif name == "auction":
            if self.phase != "AUCTION" and data.get("status") == "OPEN":
                self.set_phase("AUCTION")
            self.auction.on_event(data, t_recv)
        elif name == "market":
            self.trader.on_market(data, self.tick)
        elif name == "contracts":
            self.trader.on_contracts(data)
            if self._pending_tick is not None:
                self._contracts_seen = True
        elif name == "zone-stats":
            self.world.apply_zone_stats(data)
        elif name == CONNECTED:
            self.request_refresh()
        elif name == DISCONNECTED:
            log.debug("event stream disconnected")

    def after_events(self) -> None:
        ready = self._pending_tick is not None and (
            self._contracts_seen or time.time() - self._pending_since > 0.5)
        if self.phase == "PLAYING" and not self.trader.started:
            if self._pending_tick is None:
                self.trader.start(self.tick)
            elif ready:
                t, self._pending_tick = self._pending_tick, None
                self.trader.start(t)
        elif ready:
            t, self._pending_tick = self._pending_tick, None
            self.trader.on_tick(t)

    def periodic(self) -> None:
        now = time.time()
        if self.phase == "AUCTION" and self.settings.auction_sniping:
            self.auction.step()
            # A synchronous read may retry and consume the whole round. Auction
            # state changes arrive through SSE; poll again after expiry so a
            # disconnected stream cannot keep us stuck on an obsolete round.
            opened = self.auction.open_rounds()
            if any(r.ends_at > self.clock.server_now() for r in opened):
                return
        if self.phase == "AUCTION":
            quiet = not self.auction.open_rounds() or self.auction.all_closed()
            interval = 0.15 if quiet else 2.0
        elif self.phase == "LOBBY":
            interval = 1.0
        else:
            interval = 5.0
        if self._refresh_requested or now - self._last_poll > interval:
            self._refresh_requested = False
            self.refresh_world()
        if self.phase == "AUCTION":
            self.auction.step()

    def report_final(self) -> None:
        log.info("=== game finished ===")
        for i, e in enumerate(self.leaderboard[:10]):
            mark = "  <== us" if e.get("teamName") == self.team_name else ""
            log.info("%2d. %-24s score %12s  revenue %10s%s", i + 1, e.get("teamName"),
                     f"{e.get('score', 0):,}", f"{e.get('totalRevenue', 0):,}", mark)
        if self.rank and self.rank > 10:
            log.info("our position: %d, score %s", self.rank, f"{self.score:,}")

    # ------------------------------------------------------------ main loop
    def run(self) -> None:
        while True:
            try:
                self.identify()
                break
            except ApiError as e:
                log.warning("cannot identify yet (%s); retrying", e)
                time.sleep(2)
        if self.settings.display_name:
            try:
                self.api.set_display_name(self.settings.display_name)
            except ApiError as e:
                log.info("display name not set: %s", e)
        self.refresh_world()
        self.sse = SseClient(self.settings.server, self.settings.api_key, self.events)
        self.sse.start()
        try:
            while not (self.finished and not self.settings.persist):
                timeout = 0.02 if self.phase == "AUCTION" else 0.1
                try:
                    item = self.events.get(timeout=timeout)
                    while True:
                        self._safely(self.handle, *item)
                        item = self.events.get_nowait()
                except queue.Empty:
                    pass
                self._safely(self.after_events)
                self._safely(self.periodic)
        finally:
            if self.sse:
                self.sse.stop()

    @staticmethod
    def _safely(fn, *args) -> None:
        """Never let one failed request or surprise payload stop the bot mid-game."""
        try:
            fn(*args)
        except ApiError as e:
            log.warning("request failed: %s", e)
        except Exception:  # noqa: BLE001
            log.exception("unexpected error; continuing")
            time.sleep(0.1)

"""In-process port of the game server's economics and auction.

Every rule here follows a specific Java method in game-server (named in the
docstrings), including Java's Math.round and integer arithmetic, so a match
played here gives the same results as the server would for the same requests.
What is not modelled: network latency (callers pass the arrival time), HTTP
rate limits (1000 req/s per team on the server) and database timing.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

PRODUCE, STANDARD = "PRODUCE", "STANDARD"


def jround(x: float) -> int:
    """Java Math.round(double) for the values used here: floor(x + 0.5)."""
    return math.floor(x + 0.5)


class GameError(Exception):
    """A rejected request, with the server's HTTP status, code and message."""

    def __init__(self, status: int, code: str | None, message: str, retry_after_ms: int | None = None):
        super().__init__(f"{status} {code} {message}")
        self.status = status
        self.code = code
        self.message = message
        self.retry_after_ms = retry_after_ms


# ---------------------------------------------------------------- settings
@dataclass
class GameConfig:
    """Per-game settings (GameProperties defaults unless the organizers change them)."""
    playing_ticks: int = 50
    tick_ms: int = 2000
    round_s: int = 10
    poll_ms: int = 250
    bid_cooldown_ms: int = 500
    max_stores: int = 2
    min_bid: int = 1
    max_bid: int = 1_000_000
    starting_balance: int = 100_000
    initial_rating: float = 3.0
    demand_per_customer: float = 1.5
    elasticity_k: float = 3.0
    fulfillment_target: float = 0.8
    fulfillment_reward_scale: float = 0.02
    stockout_penalty_scale: float = 0.05
    rating_delta_scale: float = 0.05
    min_rating: float = 0.5
    max_rating: float = 5.0
    cancel_penalty_percent: int = 20
    max_contract_fraction: float = 0.1
    public_prices: bool = False
    expose_queued: bool = False
    auction_strategy: str = "SEQUENTIAL"  # or ZONE_PARALLEL
    max_contracts_total: int = 5000
    max_live_contracts: int = 256

    @property
    def max_contract_duration(self) -> int:
        """ContractService.submitContract duration cap."""
        cap = math.floor(self.playing_ticks * self.max_contract_fraction)
        return max(1, min(self.playing_ticks, cap))


# ---------------------------------------------------------------- state
@dataclass
class Team:
    name: str
    display_name: str
    balance: int = 0
    revenue: int = 0
    paid_auction: int = 0
    contracts_total: int = 0


@dataclass
class Store:
    id: int
    name: str
    shelf: int
    rating: float = 3.0
    owner: str | None = None
    price: int | None = None     # StorePricing row; None = never priced (sells at 0)
    qty: int | None = None       # ShelfInventory row; None = no row yet
    zone_ids: list[int] = field(default_factory=list)


@dataclass
class Zone:
    id: int
    name: str
    population: int
    store_ids: list[int] = field(default_factory=list)


@dataclass
class Supplier:
    id: int
    name: str
    price: int
    capacity: int
    used: int = 0
    category: str = PRODUCE
    tier: str = STANDARD


@dataclass
class Contract:
    id: int
    team: str
    supplier_id: int
    store_id: int
    q: int
    price: int
    duration: int
    end_tick: int
    submitted_tick: int
    status: str = "QUEUED"
    start_tick: int | None = None
    cancelled_tick: int | None = None


@dataclass
class Bid:
    team: str
    amount: int
    ts_ms: int
    seq: int


@dataclass
class Round:
    id: int
    store_id: int
    batch: int = 0
    status: str = "PENDING"
    start_ms: int | None = None
    end_ms: int | None = None
    bids: list[Bid] = field(default_factory=list)
    winner: str | None = None
    winning_bid: int | None = None
    outcome: str | None = None

    def high(self) -> Bid | None:
        """findFirstByRoundIdOrderByAmountDescTimestampAsc."""
        if not self.bids:
            return None
        return min(self.bids, key=lambda b: (-b.amount, b.ts_ms, b.seq))


@dataclass
class MapData:
    name: str
    zones: list[dict]       # {"name", "population", "stores": [store names]}
    stores: list[dict]      # {"name", "shelfCapacity"}
    suppliers: list[dict]   # {"name", "pricePerUnit", "capacityPerTick", ...}


# ---------------------------------------------------------------- engine
class Engine:
    def __init__(self, cfg: GameConfig, game_map: MapData, team_names: list[str], seed: int = 0):
        self.cfg = cfg
        self.map = game_map
        self.rng = random.Random(seed)
        self.phase = "LOBBY"
        self.tick = 0
        self.teams: dict[str, Team] = {n: Team(n, n) for n in team_names}
        self.participants = list(team_names)
        self.stores: dict[int, Store] = {}
        self.store_by_name: dict[str, int] = {}
        for i, s in enumerate(game_map.stores, start=1):
            self.stores[i] = Store(i, s["name"], int(s["shelfCapacity"]), cfg.initial_rating)
            self.store_by_name[s["name"]] = i
        self.zones: dict[int, Zone] = {}
        for i, z in enumerate(game_map.zones, start=1):
            zone = Zone(i, z["name"], int(z["population"]))
            for sname in z.get("stores") or []:
                sid = self.store_by_name[sname]
                zone.store_ids.append(sid)
                self.stores[sid].zone_ids.append(i)
            self.zones[i] = zone
        self.suppliers: dict[int, Supplier] = {}
        for i, s in enumerate(game_map.suppliers, start=1):
            self.suppliers[i] = Supplier(i, s["name"], int(s["pricePerUnit"]), int(s["capacityPerTick"]), 0,
                                         s.get("productCategory", PRODUCE), s.get("qualityTier", STANDARD))
        self.contracts: dict[int, Contract] = {}
        self._contract_seq = 0
        self.rounds: list[Round] = []
        self._bid_seq = 0
        self._last_bid_attempt: dict[str, int] = {}
        self._last_auction_broadcast: dict[int, tuple] | None = None
        self.final_leaderboard: list[dict] | None = None
        self.events: list[tuple] = []  # (audience: str | None, name, data); None = everyone
        self.auction_started_ms: int | None = None
        self.playing_started_ms: int | None = None

    # ------------------------------------------------------------ helpers
    def emit(self, name: str, data: dict, team: str | None = None) -> None:
        self.events.append((team, name, data))

    def drain_events(self) -> list[tuple]:
        ev, self.events = self.events, []
        return ev

    def owned_count(self, team: str) -> int:
        return sum(1 for s in self.stores.values() if s.owner == team)

    def _zone_names(self, store_id: int) -> list[str]:
        return sorted(self.zones[z].name for z in self.stores[store_id].zone_ids)

    def _avg_wholesale(self) -> float:
        prices = [s.price for s in self.suppliers.values()]
        return sum(prices) / len(prices)

    # ------------------------------------------------------------ auction
    def start_auction(self, now_ms: int) -> None:
        """GameService.startAuctionForGame + AdminController's first openNextRound."""
        self.phase = "AUCTION"
        self.auction_started_ms = now_ms
        for t in self.teams.values():
            t.balance = self.cfg.starting_balance
            t.revenue = 0
        for s in self.stores.values():
            s.owner, s.rating = None, self.cfg.initial_rating
        for sup in self.suppliers.values():
            sup.used = 0
        # Rounds come from a Set<Store> without equals/hashCode: effectively random order.
        if self.cfg.auction_strategy == "ZONE_PARALLEL":
            for b, batch in enumerate(self._batches()):
                for sid in batch:
                    self.rounds.append(Round(len(self.rounds) + 1, sid, b))
        else:
            ids = list(self.stores)
            self.rng.shuffle(ids)
            for sid in ids:
                self.rounds.append(Round(len(self.rounds) + 1, sid))
        self.open_next_round(now_ms)

    def _batches(self) -> list[list[int]]:
        """GameService.calculateBatches."""
        assigned: set[int] = set()
        raw: list[list[int]] = []
        for zid in sorted(self.zones):
            members = list(self.zones[zid].store_ids)
            self.rng.shuffle(members)
            batch = [sid for sid in members if sid not in assigned]
            assigned.update(batch)
            if batch:
                raw.append(batch)
        changed = True
        while changed and len(raw) > 1:
            changed = False
            for i, b in enumerate(raw):
                if len(b) == 1:
                    into = i + 1 if i + 1 < len(raw) else i - 1
                    raw[into].extend(b)
                    raw.pop(i)
                    changed = True
                    break
        return raw

    def open_rounds(self) -> list[Round]:
        return [r for r in self.rounds if r.status == "OPEN"]

    def open_next_round(self, now_ms: int) -> None:
        """AuctionService.openNextRound."""
        if self.close_rounds_if_all_at_limit(now_ms):
            return
        dur = self.cfg.round_s * 1000
        if self.cfg.auction_strategy == "ZONE_PARALLEL":
            def key(r: Round):
                h = r.high()
                return (-(h.amount if h else 0), h.ts_ms if h else math.inf)
            for r in sorted(self.open_rounds(), key=key):
                self.close_round(r)
            if self.close_rounds_if_all_at_limit(now_ms):
                return
            pending = [r for r in self.rounds if r.status == "PENDING"]
            if not pending:
                return
            nb = min(r.batch for r in pending)
            for r in pending:
                if r.batch == nb:
                    r.status, r.start_ms, r.end_ms = "OPEN", now_ms, now_ms + dur
        else:
            for r in self.open_rounds()[:1]:
                self.close_round(r)
            if self.close_rounds_if_all_at_limit(now_ms):
                return
            pending = [r for r in self.rounds if r.status == "PENDING"]
            if pending:
                r = pending[0]
                r.status, r.start_ms, r.end_ms = "OPEN", now_ms, now_ms + dur

    def _eligible(self, team: str) -> bool:
        return team in self.teams and team in self.participants and self.owned_count(team) < self.cfg.max_stores

    def close_round(self, r: Round) -> None:
        """AuctionService.closeRound."""
        if r.status != "OPEN":
            return
        store = self.stores[r.store_id]
        skipped = False
        for b in sorted(r.bids, key=lambda b: (-b.amount, b.ts_ms, b.seq)):
            if not self._eligible(b.team) or store.owner is not None:
                skipped = True
                continue
            team = self.teams[b.team]
            if team.balance >= b.amount:
                team.balance -= b.amount
                team.paid_auction += b.amount
                r.winner, r.winning_bid = b.team, b.amount
                r.outcome = "FALLBACK" if skipped else "HIGH_BIDDER"
                store.owner = b.team
                break
            skipped = True
        if r.winner is None:
            r.outcome = "NO_BIDS" if not r.bids else "NO_WINNER"
        r.status = "CLOSED"
        self.emit("auction", self._auction_event(r, "CLOSED"))

    def close_rounds_if_all_at_limit(self, now_ms: int) -> bool:
        """AuctionService.closeRoundsIfAllParticipantsAtStoreLimit."""
        if self.phase != "AUCTION" or not self.participants:
            return False
        if any(self.owned_count(t) < self.cfg.max_stores for t in self.participants):
            return False
        for r in self.open_rounds():
            self.close_round(r)
        for r in self.rounds:
            if r.status == "PENDING":
                r.status, r.outcome = "CLOSED", "NO_BIDS"
        return True

    def all_rounds_closed(self) -> bool:
        return all(r.status == "CLOSED" for r in self.rounds)

    def _auction_event(self, r: Round, status: str) -> dict:
        h = r.high()
        st = self.stores[r.store_id]
        return {"roundId": r.id, "storeName": st.name, "shelfCapacity": st.shelf,
                "currentHighBid": h.amount if h else 0, "currentLeader": h.team if h else None,
                "endsAtEpochMs": r.end_ms or 0, "restricted": False, "status": status,
                "zoneNames": self._zone_names(r.store_id),
                "winOutcome": r.outcome if status == "CLOSED" else None}

    def auction_tick(self, now_ms: int) -> None:
        """SimulationEngine.auctionTick (runs every poll_ms)."""
        if self.phase != "AUCTION":
            return
        if self.close_rounds_if_all_at_limit(now_ms):
            self.start_game(now_ms)
            return
        if self.cfg.auction_strategy == "ZONE_PARALLEL":
            opened = self.open_rounds()
            expired = bool(opened) and all(r.end_ms is not None and now_ms >= r.end_ms for r in opened)
            if expired or not opened:
                self.open_next_round(now_ms)
        else:
            opened = self.open_rounds()
            if opened and opened[0].end_ms is not None and now_ms >= opened[0].end_ms:
                self.open_next_round(now_ms)
        if self.all_rounds_closed():
            self.start_game(now_ms)
            return
        snapshot = {}
        for r in self.open_rounds():
            ev = self._auction_event(r, "OPEN")
            snapshot[r.id] = ev
        prev = self._last_auction_broadcast
        for rid, ev in snapshot.items():
            if prev is None or prev.get(rid) != ev:
                self.emit("auction", ev)
        self._last_auction_broadcast = snapshot

    def place_bid(self, team: str, round_id: int, amount: int, now_ms: int) -> None:
        """AuctionBidFilter + AuctionBidLimiter + AuctionService.placeBid, in that order."""
        cfg = self.cfg
        if self.phase != "AUCTION":
            raise GameError(409, "WRONG_PHASE", "Bidding is only available during AUCTION")
        if team not in self.participants:
            raise GameError(403, "NOT_PARTICIPANT", "Team is not an auction participant")
        prev = self._last_bid_attempt.get(team)
        if prev is not None and now_ms - prev < cfg.bid_cooldown_ms:
            wait = cfg.bid_cooldown_ms - (now_ms - prev)
            raise GameError(429, "BID_RATE_LIMITED", "Wait before bidding again", wait)
        self._last_bid_attempt[team] = now_ms
        if amount < cfg.min_bid or amount > cfg.max_bid:
            raise GameError(400, "BID_OUT_OF_RANGE", f"Bid must be between {cfg.min_bid} and {cfg.max_bid}")
        r = next((x for x in self.rounds if x.id == round_id and x.status == "OPEN"), None)
        if r is None:
            raise GameError(409, "NO_OPEN_ROUND", "No open auction round with that id")
        if r.end_ms is None or now_ms >= r.end_ms:
            raise GameError(409, "ROUND_EXPIRED", "Auction round has expired")
        if self.owned_count(team) >= cfg.max_stores:
            raise GameError(409, "STORE_LIMIT_REACHED", "Team has reached the store ownership limit")
        h = r.high()
        if h is not None:
            if amount <= h.amount:
                raise GameError(400, "BID_TOO_LOW", f"Bid must exceed current high bid of {h.amount}")
            if h.team == team:
                raise GameError(409, "ALREADY_LEADING", "Team is already leading this auction")
        bal = self.teams[team].balance
        if bal < amount:
            raise GameError(400, "INSUFFICIENT_FUNDS", f"Insufficient balance: have {bal}, bid {amount}")
        self._bid_seq += 1
        r.bids.append(Bid(team, int(amount), now_ms, self._bid_seq))

    def start_game(self, now_ms: int) -> None:
        """GameStateService.startGame: PLAYING begins at tick 0."""
        self.phase = "PLAYING"
        self.playing_started_ms = now_ms
        self._last_auction_broadcast = None

    # ------------------------------------------------------------ trading requests
    def set_price(self, team: str, store_id: int, price: int, category: str = PRODUCE,
                  tier: str = STANDARD) -> None:
        """PricingRequest validation + PricingService.setPrice."""
        if price < 1:
            raise GameError(400, None, "price must be at least 1")
        if price > 1_000_000:
            raise GameError(400, None, "price must not exceed 1000000")
        if self.phase not in ("AUCTION", "PLAYING"):
            raise GameError(409, "WRONG_PHASE", "Prices can only change during AUCTION or PLAYING")
        st = self.stores.get(store_id)
        if st is None:
            raise GameError(404, None, f"Store not found: {store_id}")
        if st.owner != team:
            raise GameError(400, None, f"Team does not own store {store_id}")
        if (category, tier) != (PRODUCE, STANDARD):
            raise GameError(400, None, f"Unknown product category and quality tier: {category}/{tier}")
        st.price = int(price)

    def submit_contract(self, team: str, supplier_id: int, store_id: int, q: int, price: int,
                        duration: int) -> Contract:
        """ContractService.submitContract."""
        if self.phase != "PLAYING":
            raise GameError(409, "WRONG_PHASE", "Supplier contracts are only available during PLAYING")
        sup = self.suppliers.get(supplier_id)
        if sup is None:
            raise GameError(400, None, f"Supplier not found: {supplier_id}")
        st = self.stores.get(store_id)
        if st is None:
            raise GameError(400, None, f"Store not found: {store_id}")
        if st.owner != team:
            raise GameError(400, None, f"Team does not own store {store_id}")
        if price <= 0 or q <= 0 or duration <= 0:
            raise GameError(400, None, "Price, quantity and duration must be positive")
        if price < sup.price:
            raise GameError(400, None, f"offeredPrice must be at least the supplier's listed price of {sup.price}")
        if q > sup.capacity:
            raise GameError(400, None, f"Quantity per tick must not exceed supplier capacity of {sup.capacity}")
        cap = self.cfg.max_contract_duration
        if duration > cap:
            raise GameError(400, None, f"Contract duration must not exceed the limit of {cap} ticks")
        cost = price * q * duration
        t = self.teams[team]
        if t.contracts_total >= self.cfg.max_contracts_total:
            raise GameError(429, "CONTRACT_LIMIT", "The team contract budget is exhausted")
        live = sum(1 for c in self.contracts.values() if c.team == team and c.status in ("QUEUED", "ACTIVE"))
        if live >= self.cfg.max_live_contracts:
            raise GameError(429, "CONTRACT_LIMIT", "The team contract budget is exhausted")
        if t.balance < cost:
            raise GameError(400, None, f"Insufficient balance: need {cost}")
        t.balance -= cost
        t.contracts_total += 1
        self._contract_seq += 1
        c = Contract(self._contract_seq, team, supplier_id, store_id, int(q), int(price), int(duration),
                     self.tick + duration, self.tick)
        self.contracts[c.id] = c
        return c

    def cancel_contract(self, team: str, contract_id: int) -> None:
        """ContractService.cancelContract."""
        if self.phase != "PLAYING":
            raise GameError(409, "WRONG_PHASE", "Supplier contracts are only available during PLAYING")
        c = self.contracts.get(contract_id)
        if c is None:
            raise GameError(400, None, f"Contract not found: {contract_id}")
        if c.team != team:
            raise GameError(400, None, "Contract does not belong to this team")
        if c.status in ("CANCELLED", "EXPIRED"):
            raise GameError(409, None, f"Contract already {c.status}")
        was_active = c.status == "ACTIVE"
        c.status = "CANCELLED"
        c.cancelled_tick = self.tick
        self.teams[team].balance += self.refund(c, self.tick)
        if c.start_tick is not None and was_active:
            self.suppliers[c.supplier_id].used -= c.q
        self.emit("contracts", self.contracts_event(team), team)

    def refund(self, c: Contract, tick: int) -> int:
        """ContractRefundCalculator.calculate."""
        if c.start_tick is None and tick >= c.end_tick:
            return 0
        per_tick = c.price * c.q
        original = per_tick * c.duration
        remaining = c.duration
        if c.start_tick is not None:
            remaining = max(0, c.duration - (tick - c.start_tick))
        rem_cost = per_tick * remaining
        pct = self.cfg.cancel_penalty_percent
        penalty = (rem_cost // 100) * pct + (rem_cost % 100) * pct // 100
        return max(0, min(original, rem_cost - penalty))

    # ------------------------------------------------------------ playing tick
    def play_tick(self) -> None:
        """SimulationEngine.tick."""
        if self.phase != "PLAYING":
            return
        self.tick += 1
        tick = self.tick
        active = [c for c in self.contracts.values() if c.status == "ACTIVE"]
        for c in active:                                   # processDeliveries
            st = self.stores[c.store_id]
            cur = st.qty or 0
            give = min(c.q, st.shelf - cur)
            if give > 0:
                st.qty = cur + give
        queued = [c for c in self.contracts.values() if c.status == "QUEUED"]
        for c in queued:                                   # processSupplierQueue
            if tick >= c.end_tick:
                c.status = "EXPIRED"
        by_sup: dict[int, list[Contract]] = {}
        for c in queued:
            if tick < c.end_tick:
                by_sup.setdefault(c.supplier_id, []).append(c)
        for sid, lst in by_sup.items():
            sup = self.suppliers[sid]
            for c in sorted(lst, key=lambda x: -x.price):  # stable: equal offers keep id order
                if sup.capacity - sup.used >= c.q and c.status == "QUEUED":
                    c.status, c.start_tick = "ACTIVE", tick
                    sup.used += c.q
        for c in active:                                   # expireContracts
            if tick >= c.end_tick and c.status == "ACTIVE":
                c.status = "EXPIRED"
                self.suppliers[c.supplier_id].used -= c.q
        self._shopping()
        if self.cfg.playing_ticks > 0 and tick >= self.cfg.playing_ticks:
            self.final_leaderboard = self.leaderboard()
            self.phase = "FINISHED"
        self._broadcast_tick()

    def _shopping(self) -> None:
        """SimulationEngine.simulateShopping + updateRatings (single SKU)."""
        cfg = self.cfg
        wholesale = self._avg_wholesale()
        k = cfg.elasticity_k
        demand_by_store: dict[int, list[tuple[int, int]]] = {}
        for zid in sorted(self.zones):
            zone = self.zones[zid]
            owned = [self.stores[s] for s in zone.store_ids
                     if self.stores[s].owner is not None and self.stores[s].owner in self.participants]
            if not owned:
                continue
            total = sum(s.rating for s in owned)
            for s in owned:
                if total > 0:
                    customers = int(jround(zone.population * s.rating / total))
                else:
                    customers = zone.population // len(owned)
                pool = int(jround(customers * cfg.demand_per_customer))
                demand_by_store.setdefault(s.id, []).append((zid, pool))
        sales: list[tuple[int, int, int, int]] = []  # (zone, store, qty, price)
        book: dict[int, tuple[int, int]] = {}
        for sid, txs in demand_by_store.items():
            txs.sort(key=lambda x: x[0])
            st = self.stores[sid]
            price = st.price if st.price is not None else 0
            fraction = 1.0 if wholesale <= 0 or k <= 0 else max(0.0, 1.0 - price / (k * wholesale))
            pools = [p for _, p in txs]
            demand = [min(int(jround(p * fraction)), p) for p in pools]
            sold_total = 0
            if st.qty is not None:
                alloc = allocate_stock(st.qty, demand)
                for (zid, _), take in zip(txs, alloc):
                    if take:
                        sales.append((zid, sid, take, price))
                        sold_total += take
                if sold_total:
                    st.qty -= sold_total
                    if price > 0:
                        t = self.teams[st.owner]
                        t.balance += price * sold_total
                        t.revenue += price * sold_total
            book[sid] = (sum(demand), sold_total)
        # updateRatings
        price_delta: dict[int, float] = {}
        by_zone: dict[int, list[tuple[int, int, int, int]]] = {}
        for s in sales:
            by_zone.setdefault(s[0], []).append(s)
        for zsales in by_zone.values():
            if len({s[1] for s in zsales}) < 2:
                continue
            units = sum(s[2] for s in zsales)
            avg = sum(float(s[3]) * s[2] for s in zsales) / units
            if avg == 0:
                continue
            for _, sid, q, p in zsales:
                diff = (avg - p) / avg
                weight = q / book[sid][1]
                price_delta[sid] = price_delta.get(sid, 0.0) + weight * diff * cfg.rating_delta_scale
        for sid, (demanded, sold) in book.items():
            st = self.stores[sid]
            delta = self._fulfillment_delta(demanded, sold) + price_delta.get(sid, 0.0)
            st.rating = min(cfg.max_rating, max(cfg.min_rating, st.rating + delta))

    def _fulfillment_delta(self, demanded: int, sold: int) -> float:
        if demanded <= 0:
            return 0.0
        f = sold / demanded
        c = self.cfg
        if f >= c.fulfillment_target:
            return (f - c.fulfillment_target) * c.fulfillment_reward_scale
        return -(c.fulfillment_target - f) * c.stockout_penalty_scale

    # ------------------------------------------------------------ scoring
    def score_breakdown(self, team: str) -> tuple[int, int, int]:
        """ScoringService.computeScoreBreakdown: (score, inventory value, refund value)."""
        cheapest = min(s.price for s in self.suppliers.values())
        inv = sum((s.qty or 0) * cheapest for s in self.stores.values() if s.owner == team)
        refund = sum(self.refund(c, self.tick) for c in self.contracts.values()
                     if c.team == team and c.status in ("QUEUED", "ACTIVE"))
        return self.teams[team].balance + inv + refund, inv, refund

    def leaderboard(self) -> list[dict]:
        if self.phase == "FINISHED" and self.final_leaderboard is not None:
            return self.final_leaderboard
        rows = []
        for name in self.participants:
            t = self.teams[name]
            rows.append({"teamName": name, "score": self.score_breakdown(name)[0], "balance": t.balance,
                         "totalRevenue": t.revenue})
        rows.sort(key=lambda e: -e["score"])
        return rows

    # ------------------------------------------------------------ events and views
    def _broadcast_tick(self) -> None:
        """SimulationEngine.broadcastEvents."""
        self.emit("tick", {"tick": self.tick, "phase": self.phase, "leaderboard": self.leaderboard()})
        self.emit("zone-stats", {"zones": [
            {"zoneId": z.id, "zoneName": z.name, "population": z.population,
             "stores": [{"storeId": s, "storeName": self.stores[s].name, "rating": self.stores[s].rating,
                         "ownerTeam": self.stores[s].owner} for s in z.store_ids]}
            for z in self.zones.values()]})
        for name in self.participants:
            self.emit("market", self.market_event(name), name)
            self.emit("contracts", self.contracts_event(name), name)

    def market_event(self, team: str) -> dict:
        out = []
        for s in self.stores.values():
            if s.owner != team:
                continue
            inv = [] if s.qty is None else [{"productCategory": PRODUCE, "qualityTier": STANDARD, "quantity": s.qty}]
            out.append({"storeId": s.id, "storeName": s.name, "rating": s.rating, "shelfCapacity": s.shelf,
                        "usedShelfSpace": s.qty or 0, "inventory": inv})
        return {"stores": out}

    def contracts_event(self, team: str) -> dict:
        live, expired, cancelled = [], [], []
        for c in self.contracts.values():
            if c.team != team:
                continue
            if c.status in ("QUEUED", "ACTIVE"):
                live.append({"contractId": c.id, "supplierId": c.supplier_id,
                             "supplierName": self.suppliers[c.supplier_id].name, "storeId": c.store_id,
                             "quantityPerTick": c.q, "offeredPrice": c.price, "durationTicks": c.duration,
                             "startTick": c.start_tick, "endTick": c.end_tick, "status": c.status})
            elif c.status == "EXPIRED":
                expired.append(c.id)
            else:
                cancelled.append(c.id)
        ev: dict = {"contracts": live}
        if expired:
            ev["expired"] = expired
        if cancelled:
            ev["cancelled"] = cancelled
        return ev

    def _can_read_prices(self, team: str, st: Store) -> bool:
        return self.cfg.public_prices or st.owner == team

    def _pricing(self, st: Store) -> list[dict]:
        if st.price is None:
            return []
        return [{"productCategory": PRODUCE, "qualityTier": STANDARD, "price": st.price}]

    def auction_settings(self) -> dict:
        c = self.cfg
        return {"startingBalance": c.starting_balance, "roundDurationSeconds": c.round_s,
                "pollIntervalMs": c.poll_ms, "bidCooldownMs": c.bid_cooldown_ms,
                "maxStoresPerTeam": c.max_stores, "minBid": c.min_bid, "maxBid": c.max_bid}

    def game_state(self, team: str) -> dict:
        """GameController.getState as seen by a team."""
        return {
            "phase": self.phase, "gameName": self.map.name, "mapId": None,
            "auctionSettings": self.auction_settings(),
            "teamDisplayNames": {n: t.display_name for n, t in self.teams.items()},
            "tick": self.tick,
            "storeRevenueVisible": False, "storeRevenueSummaryVisible": False,
            "supplierAssociationsVisible": False,
            "stores": [{"id": s.id, "name": s.name, "rating": s.rating, "owner": s.owner,
                        "pricing": self._pricing(s) if self._can_read_prices(team, s) else None,
                        "financials": None} for s in self.stores.values()],
            "zones": [{"id": z.id, "name": z.name, "population": z.population, "storeIds": list(z.store_ids)}
                      for z in self.zones.values()],
        }

    def store_view(self, team: str, store_id: int) -> dict:
        """GameController.getStore."""
        st = self.stores.get(store_id)
        if st is None:
            raise GameError(404, None, f"Store not found: {store_id}")
        out = {"id": st.id, "name": st.name, "rating": st.rating, "shelfCapacity": st.shelf, "owner": st.owner}
        if st.owner == team or self.cfg.public_prices:
            out["inventory"] = ([] if st.qty is None else
                                [{"productCategory": PRODUCE, "qualityTier": STANDARD, "quantity": st.qty}])
        if self._can_read_prices(team, st):
            out["pricing"] = self._pricing(st)
        out["financials"] = None
        return out

    def suppliers_view(self) -> list[dict]:
        out = []
        queued: dict[int, int] = {}
        if self.cfg.expose_queued:
            for c in self.contracts.values():
                if c.status == "QUEUED":
                    queued[c.supplier_id] = queued.get(c.supplier_id, 0) + c.q
        for s in self.suppliers.values():
            m = {"id": s.id, "name": s.name, "productCategory": s.category, "qualityTier": s.tier,
                 "pricePerUnit": s.price, "capacityPerTick": s.capacity, "usedCapacity": s.used,
                 "activeTeams": None}
            if self.cfg.expose_queued:
                m["queuedQuantity"] = queued.get(s.id, 0)
            out.append(m)
        return out

    def me(self, team: str) -> dict:
        t = self.teams[team]
        return {"teamName": t.name, "displayName": t.display_name, "balance": t.balance}


def allocate_stock(stock: int, demand: list[int]) -> list[int]:
    """SimulationEngine.allocateStock: proportional shares, largest remainders first."""
    n = len(demand)
    allocated = [0] * n
    total = sum(demand)
    if total == 0 or stock == 0:
        return allocated
    available = min(stock, total)
    leftover = available
    rem = [0] * n
    for i, d in enumerate(demand):
        num = available * d
        allocated[i] = num // total
        leftover -= allocated[i]
        rem[i] = num % total
    order = sorted(range(n), key=lambda i: (-rem[i], i))
    for i in range(leftover):
        allocated[order[i]] += 1
    return allocated

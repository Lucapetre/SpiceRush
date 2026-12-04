"""Differential check: play a real game on a running server, then replay every
accepted request in the simulator and compare the state after every tick.

    python3 -m spicesim.verify_live --server http://localhost:8080 --admin-secret changeme-local

Needs a local server (it resets the server and creates teams). Compared per
tick: every team's score, cash and revenue, every store's rating, every owned
store's inventory, and every contract's status and start tick.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
import urllib.request
from collections import defaultdict

from spicebot.api import Api
from spicebot.bot import Bot
from spicebot.config import Settings

from .engine import Contract, Engine, GameConfig
from .maps import load_map

log = logging.getLogger("verify")


class Admin:
    def __init__(self, server: str, secret: str):
        self.server, self.secret = server.rstrip("/"), secret

    def call(self, method: str, path: str, body=None):
        req = urllib.request.Request(self.server + path, method=method,
                                     headers={"X-Admin-Secret": self.secret, "Content-Type": "application/json"},
                                     data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return json.loads(raw) if raw else None


class Recorder:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.actions: list[dict] = []
        self.events: dict[str, list[tuple]] = defaultdict(list)

    def action(self, **kw) -> None:
        with self.lock:
            self.actions.append(kw)


class RecordingApi(Api):
    """The normal client; successful writes are recorded with the bot's view of the tick."""

    def __init__(self, *a, recorder: Recorder, team: str, **kw):
        super().__init__(*a, **kw)
        self.rec, self.team = recorder, team
        self.bot: Bot | None = None

    def _note(self, kind: str, **args) -> None:
        b = self.bot
        self.rec.action(team=self.team, kind=kind, args=args, t=time.time(),
                        tick=b.tick if b else 0, phase=b.phase if b else None)

    def bid(self, round_id: int, amount: int) -> None:
        super().bid(round_id, amount)
        self._note("bid", round_id=int(round_id), amount=int(amount))

    def submit_contract(self, supplier_id, store_id, qty, price, duration) -> None:
        super().submit_contract(supplier_id, store_id, qty, price, duration)
        self._note("submit", supplier_id=int(supplier_id), store_id=int(store_id), q=int(qty),
                   price=int(price), duration=int(duration))

    def cancel_contract(self, contract_id) -> None:
        super().cancel_contract(contract_id)
        self._note("cancel", contract_id=int(contract_id))

    def set_price(self, store_id, price, category="PRODUCE", tier="STANDARD") -> None:
        super().set_price(store_id, price, category, tier)
        self._note("price", store_id=int(store_id), price=int(price))


def play_live(a: argparse.Namespace, rec: Recorder) -> tuple[dict, list[str]]:
    admin = Admin(a.server, a.admin_secret)
    admin.call("POST", "/admin/reset")
    names = [f"V{i}" for i in range(a.teams)]
    created = admin.call("POST", "/admin/teams/named-bulk", {"names": names})
    keys = {t["name"]: t["apiKey"] for t in created}
    ids = {t["name"]: t["id"] for t in admin.call("GET", "/admin/teams")}
    game = admin.call("POST", "/admin/game/init", {
        "name": "verify", "tickIntervalMs": a.tick_ms, "playingTicks": a.ticks,
        "auctionRoundDurationSeconds": a.round_s, "startingBalance": 100000,
        "participatingTeamIds": [ids[n] for n in names], "mapId": None})
    gid = game["gameId"]
    admin.call("POST", f"/admin/game/{gid}/publish")
    variants = [{}, {"cancel_trick": False}, {"value_haircut": 0.6, "safety_stock": 0.25},
                {"base_aggression": 0.75}, {"explore": False}, {"preferred_duration": 3}]
    threads = []
    for i, n in enumerate(names):
        s = Settings(server=a.server, api_key=keys[n], playing_ticks=a.ticks, log_level="WARNING")
        for k, v in variants[i % len(variants)].items():
            setattr(s, k, v)
        bot = Bot(s)
        api = RecordingApi(a.server, keys[n], bot.clock, recorder=rec, team=n)
        api.bot = bot
        bot.api = api
        orig = bot.handle

        def handle(name, data, t_recv, _orig=orig, _n=n):
            with rec.lock:
                rec.events[_n].append((name, data, t_recv))
            _orig(name, data, t_recv)
        bot.handle = handle
        th = threading.Thread(target=bot.run, daemon=True)
        th.start()
        threads.append(th)
    time.sleep(3)
    admin.call("POST", f"/admin/game/{gid}/start-auction")
    log.info("game %s: auction started with %d bots", gid, len(names))
    for th in threads:
        th.join(timeout=3600)
    state = json.loads(urllib.request.urlopen(urllib.request.Request(
        a.server + "/game/state", headers={"X-Api-Key": keys[names[0]]})).read())
    sups = json.loads(urllib.request.urlopen(urllib.request.Request(
        a.server + "/suppliers", headers={"X-Api-Key": keys[names[0]]})).read())
    return {"state": state, "suppliers": sups}, names


def replay(a: argparse.Namespace, rec: Recorder, server: dict, names: list[str]) -> int:
    cfg = GameConfig(playing_ticks=a.ticks, tick_ms=a.tick_ms, round_s=a.round_s)
    eng = Engine(cfg, load_map("default"), names)
    sid = {s["id"]: eng.store_by_name[s["name"]] for s in server["state"]["stores"]}
    sup_by_name = {s.name: s.id for s in eng.suppliers.values()}
    supid = {s["id"]: sup_by_name[s["name"]] for s in server["suppliers"]}
    first = names[0]
    ev0 = rec.events[first]

    # --- auction outcome (and a consistency check of the bids)
    bids = defaultdict(list)
    for act in rec.actions:
        if act["kind"] == "bid":
            bids[act["args"]["round_id"]].append((act["t"], act["team"], act["args"]["amount"]))
    problems = 0
    for t in eng.teams.values():
        t.balance = cfg.starting_balance
    for name, data, _ in ev0:
        if name != "auction" or data.get("status") != "CLOSED" or not data.get("currentLeader"):
            continue
        rb = sorted(bids[data["roundId"]])
        top = max((x[2] for x in rb), default=0)
        if top != data["currentHighBid"]:
            log.error("round %s: recorded top bid %s, server high %s", data["roundId"], top, data["currentHighBid"])
            problems += 1
        owner = next((s["owner"] for s in server["state"]["stores"] if s["name"] == data["storeName"]), None)
        if owner:
            paid = max(x[2] for x in rb if x[1] == owner)
            st = eng.stores[eng.store_by_name[data["storeName"]]]
            st.owner = owner
            eng.teams[owner].balance -= paid
            eng.teams[owner].paid_auction += paid
    eng.phase = "PLAYING"

    # --- server truth per tick
    lb, ratings, inv, cons = {}, {}, defaultdict(dict), defaultdict(dict)
    tick_recv = {}
    for name, data, t_recv in ev0:
        if name == "tick" and data.get("phase") in ("PLAYING", "FINISHED"):
            lb[data["tick"]] = {e["teamName"]: e for e in data["leaderboard"]}
            tick_recv[data["tick"]] = t_recv
            cur = data["tick"]
        elif name == "zone-stats":
            ratings[cur] = {eng.store_by_name[s["storeName"]]: s["rating"]
                            for z in data["zones"] for s in z["stores"]}
    contract_ids: dict[int, tuple] = {}
    for n in names:
        cur = 0
        for name, data, _ in rec.events[n]:
            if name == "tick":
                cur = data["tick"]
            elif name == "market" and cur:
                inv[cur][n] = {sid[s["storeId"]]: s["usedShelfSpace"] for s in data["stores"]}
            elif name == "contracts" and cur:
                cons[cur][n] = data
                for c in data["contracts"]:
                    contract_ids[c["contractId"]] = (n, supid[c["supplierId"]], sid[c["storeId"]],
                                                     c["quantityPerTick"], c["offeredPrice"], c["durationTicks"],
                                                     c["endTick"] - c["durationTicks"])

    # --- map each recorded submit to its server contract id
    pending = defaultdict(list)
    for cid, key in sorted(contract_ids.items()):
        pending[key].append(cid)
    actions = sorted((x for x in rec.actions if x["kind"] != "bid"), key=lambda x: x["t"])
    for act in actions:
        if act["kind"] == "submit":
            ar = act["args"]
            found = None
            for st_tick in (act["tick"], act["tick"] + 1, act["tick"] - 1):
                key = (act["team"], supid[ar["supplier_id"]], sid[ar["store_id"]], ar["q"], ar["price"],
                       ar["duration"], st_tick)
                if pending.get(key):
                    found = pending[key].pop(0)
                    if st_tick != act["tick"]:
                        log.warning("submit raced a tick: bot tick %s, server tick %s", act["tick"], st_tick)
                    act["tick"] = st_tick
                    break
            act["server_id"] = found
            if found is None:
                log.warning("submit %s not seen in contract events (expired before activation?)", ar)
        elif act["kind"] in ("price", "cancel"):
            nxt = tick_recv.get(act["tick"] + 1)
            if nxt is not None and act["t"] > nxt - 0.05:
                log.warning("%s by %s at tick %s may have raced tick %s", act["kind"], act["team"], act["tick"],
                            act["tick"] + 1)
    sorted_actions = sorted(actions, key=lambda x: (x["tick"], x.get("server_id") or 0, x["t"]))
    id_map: dict[int, int] = {}  # server contract id -> engine contract id

    compared = 0
    for t in range(0, cfg.playing_ticks):
        for act in (x for x in sorted_actions if x["tick"] == t):
            ar, team = act["args"], act["team"]
            try:
                if act["kind"] == "price":
                    eng.stores[sid[ar["store_id"]]].price = ar["price"]
                elif act["kind"] == "submit":
                    c = eng.submit_contract(team, supid[ar["supplier_id"]], sid[ar["store_id"]], ar["q"],
                                            ar["price"], ar["duration"])
                    if act.get("server_id"):
                        id_map[act["server_id"]] = c.id
                elif act["kind"] == "cancel":
                    eng.cancel_contract(team, id_map[ar["contract_id"]])
            except Exception as e:  # noqa: BLE001
                log.error("tick %s: replaying %s %s failed: %s", t, act["kind"], ar, e)
                problems += 1
        eng.play_tick()
        eng.drain_events()
        tk = eng.tick
        if tk not in lb:
            continue
        compared += 1
        for n in names:
            score = eng.score_breakdown(n)[0]
            srv = lb[tk][n]
            mine = (score, eng.teams[n].balance, eng.teams[n].revenue)
            theirs = (srv["score"], srv["balance"], srv["totalRevenue"])
            if mine != theirs:
                log.error("tick %s %s: sim (score, cash, revenue)=%s server=%s", tk, n, mine, theirs)
                problems += 1
            for s_id, q in inv[tk].get(n, {}).items():
                if (eng.stores[s_id].qty or 0) != q:
                    log.error("tick %s %s store %s: sim inventory %s server %s", tk, n, eng.stores[s_id].name,
                              eng.stores[s_id].qty, q)
                    problems += 1
            ce = cons[tk].get(n)
            if ce:
                for c in ce["contracts"]:
                    mine_c: Contract | None = eng.contracts.get(id_map.get(c["contractId"], -1))
                    if mine_c is None or (mine_c.status, mine_c.start_tick) != (c["status"], c["startTick"]):
                        log.error("tick %s contract %s: sim %s server %s/%s", tk, c["contractId"],
                                  None if mine_c is None else (mine_c.status, mine_c.start_tick),
                                  c["status"], c["startTick"])
                        problems += 1
        for s_id, r in (ratings.get(tk) or {}).items():
            if abs(eng.stores[s_id].rating - r) > 1e-9:
                log.error("tick %s store %s: sim rating %.12f server %.12f", tk, eng.stores[s_id].name,
                          eng.stores[s_id].rating, r)
                problems += 1
    log.info("compared %d ticks, %d actions, %d contracts: %d mismatches",
             compared, len(actions), len(id_map), problems)
    final = {n: lb[max(lb)][n]["score"] for n in names} if lb else {}
    log.info("final scores (server): %s", final)
    return problems


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="spicesim.verify_live")
    p.add_argument("--server", default="http://localhost:8080")
    p.add_argument("--admin-secret", default="changeme-local")
    p.add_argument("--teams", type=int, default=6)
    p.add_argument("--ticks", type=int, default=30)
    p.add_argument("--tick-ms", type=int, default=1500)
    p.add_argument("--round-s", type=int, default=3)
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)-5s %(name)s: %(message)s")
    log.setLevel(logging.INFO)
    rec = Recorder()
    server, names = play_live(a, rec)
    problems = replay(a, rec, server, names)
    print("IDENTICAL" if problems == 0 else f"{problems} MISMATCHES")
    return 0 if problems == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

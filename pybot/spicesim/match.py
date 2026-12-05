"""Play one complete game offline: LOBBY -> AUCTION -> PLAYING -> FINISHED.

    python3 -m spicesim.match --map default --ticks 50 spice spice:value_haircut=0.6 evo v4

Agent specs:
  spice                     spicebot with default settings
  spice:k=v,k=v             spicebot with Settings overrides (e.g. value_haircut=0.6)
  evo | evo:PATH.json       colleagues' evolved bot (default: trained champion genome)
  v1 | v2 | v3 | v4         colleagues' strategy versions
  weak:idle|allin|random     deliberately poor training opponents
  rival:patient|late|penny|pressure|fast  LAN-inspired auction stress opponents
  NAME=SPEC                 the same, with an explicit team name
"""
from __future__ import annotations

import argparse
import ast
import json
import logging
from pathlib import Path
import random
import sys
import time as wall
from dataclasses import asdict, dataclass, field

from .engine import Engine, GameConfig, MapData
from .maps import load_map
from .runtime import AgentLogFilter, PlaybotAgent, SpicebotAgent, VirtualTime, WeakbotAgent, install_virtual_time
from .opponents import PROFILES, RivalAgent


@dataclass
class AgentSpec:
    kind: str                    # "spice" | "evo" | "v1".."v4" | "weak"
    overrides: dict = field(default_factory=dict)
    genome: str | None = None
    name: str | None = None

    @property
    def label(self) -> str:
        if self.kind == "spice":
            if not self.overrides:
                return "spice"
            return "spice[" + ",".join(f"{k}={v}" for k, v in self.overrides.items()) + "]"
        if self.kind == "evo" and self.genome:
            return f"evo[{Path(self.genome).name}]"
        if self.kind == "weak":
            return f"weak[{self.overrides['mode']}]"
        if self.kind == "rival":
            return f"rival[{self.overrides['profile']}]"
        return self.kind


def _value(text: str):
    if text in ("None", "none", "null"):
        return None
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return text


def parse_spec(text: str) -> AgentSpec:
    name = None
    if "=" in text.split(":", 1)[0]:
        name, text = text.split("=", 1)
    kind, _, rest = text.partition(":")
    kind = kind.strip().lower()
    if kind in ("spice", "spicebot"):
        overrides = {}
        for part in filter(None, rest.split(",")):
            k, _, v = part.partition("=")
            overrides[k.strip().replace("-", "_")] = _value(v.strip())
        return AgentSpec("spice", overrides, name=name)
    if kind == "evo":
        return AgentSpec("evo", genome=rest or None, name=name)
    if kind == "rival":
        profile = rest or "patient"
        if profile not in PROFILES:
            raise ValueError(f"unknown rival profile: {profile}")
        return AgentSpec("rival", {"profile": profile}, name=name)
    if kind == "weak":
        mode = rest or "random"
        if mode not in WeakbotAgent.MODES:
            raise ValueError(f"unknown weak bot mode: {mode}")
        return AgentSpec("weak", {"mode": mode}, name=name)
    if kind in ("v1", "v2", "v3", "v4"):
        return AgentSpec(kind, name=name)
    raise ValueError(f"unknown agent spec: {text}")


@dataclass
class TeamResult:
    team: str
    label: str
    score: int
    balance: int
    revenue: int
    inventory_value: int
    refund_value: int
    paid_auction: int
    stores: list[str]
    rank: int = 0

    @property
    def dnq(self) -> bool:
        return not self.stores


@dataclass
class MatchResult:
    map_name: str
    seed: int
    teams: list[TeamResult]
    wall_s: float
    auction_s: float

    def by_label(self) -> dict[str, list[TeamResult]]:
        out: dict[str, list[TeamResult]] = {}
        for t in self.teams:
            out.setdefault(t.label, []).append(t)
        return out

    def to_json(self) -> dict:
        return {"map": self.map_name, "seed": self.seed, "wall_s": self.wall_s,
                "teams": [asdict(t) | {"dnq": t.dnq} for t in self.teams]}


def run_match(game_map: MapData, cfg: GameConfig, specs: list[AgentSpec], seed: int = 0,
              step_ms: int = 50, latency_ms: int = 20, log_team: str | None = None) -> MatchResult:
    t0 = wall.perf_counter()
    rng = random.Random(seed)
    vt = VirtualTime()
    install_virtual_time(vt)
    names = []
    for i, sp in enumerate(specs):
        names.append(sp.name or f"T{i + 1:02d}-{sp.label}"[:40])
    if len(set(names)) != len(names):
        raise ValueError("team names must be unique")
    engine = Engine(cfg, game_map, names, seed)
    agents = []
    for sp, name in zip(specs, names):
        if sp.kind == "spice":
            agents.append(SpicebotAgent(engine, name, vt, dict(sp.overrides), latency_ms))
        elif sp.kind == "rival":
            agents.append(RivalAgent(engine, name, vt, sp.overrides["profile"], latency_ms))
        elif sp.kind == "weak":
            agents.append(WeakbotAgent(engine, name, vt, sp.overrides["mode"], latency_ms, seed))
        else:
            agents.append(PlaybotAgent(engine, name, vt, sp.kind, sp.genome, latency_ms, seed))
    _configure_logging(log_team)

    def dispatch(now_ms: int) -> None:
        t_recv = (now_ms + latency_ms) / 1000.0
        for audience, name, data in engine.drain_events():
            for a in agents:
                if audience is None or audience == a.team:
                    a.deliver(name, data, t_recv)

    # LOBBY: bots connect and identify.
    now = vt.ms
    for a in agents:
        a.start()
    now += 1000
    vt.set_ms(now)
    engine.start_auction(now)
    auction_start = now
    next_poll = now + cfg.poll_ms
    order = list(range(len(agents)))
    limit = now + (len(engine.rounds) + 2) * (cfg.round_s * 1000 + 2 * cfg.poll_ms) + 60_000
    while engine.phase == "AUCTION" and now < limit:
        if now >= next_poll:
            engine.auction_tick(now)
            next_poll += cfg.poll_ms
        dispatch(now)
        rng.shuffle(order)
        vt.set_ms(now + latency_ms)
        for i in order:
            a = agents[i]
            if a.auction_poll_ms and (now - auction_start) % a.auction_poll_ms >= step_ms:
                continue
            a.step(now + latency_ms)
        dispatch(now)
        now += step_ms
    auction_s = (now - auction_start) / 1000.0
    if engine.phase != "PLAYING":
        raise RuntimeError("auction did not finish")

    # The tick scheduler started with the auction and runs at a fixed rate.
    k = (engine.playing_started_ms - auction_start) // cfg.tick_ms + 1
    next_tick = auction_start + k * cfg.tick_ms
    dispatch(now)
    while now < next_tick:                       # bots notice PLAYING before tick 1
        vt.set_ms(now)
        for i in order:
            agents[i].step(now)
        now += 100
    for a in agents:
        if a.kind == "playbot":
            vt.set_ms(now)
            a.after_tick(now)
    while engine.phase == "PLAYING":
        now = next_tick
        vt.set_ms(now)
        engine.play_tick()
        dispatch(now)
        rng.shuffle(order)
        vt.set_ms(now + latency_ms + 5)
        for i in order:
            agents[i].after_tick(now + latency_ms + 5)
        dispatch(now + latency_ms + 5)
        mid = now + cfg.tick_ms // 2
        vt.set_ms(mid)
        for i in order:
            if agents[i].kind == "spicebot":
                agents[i].step(mid)
        next_tick += cfg.tick_ms
    vt.set_ms(now + 50)
    for a in agents:
        if a.kind == "spicebot":
            a.step(now + 50)

    teams = []
    for sp, name in zip(specs, names):
        score, inv, refund = engine.score_breakdown(name)
        t = engine.teams[name]
        teams.append(TeamResult(name, sp.label, score, t.balance, t.revenue, inv, refund, t.paid_auction,
                                [s.name for s in engine.stores.values() if s.owner == name]))
    teams.sort(key=lambda r: -r.score)
    for i, t in enumerate(teams):
        t.rank = i + 1
    return MatchResult(game_map.name, seed, teams, wall.perf_counter() - t0, auction_s)


_LOG_HANDLER: logging.Handler | None = None


def _configure_logging(log_team: str | None) -> None:
    """Quiet by default; with log_team, show that team's spicebot log."""
    global _LOG_HANDLER
    root = logging.getLogger("spicebot")
    if _LOG_HANDLER is not None:
        root.removeHandler(_LOG_HANDLER)
        _LOG_HANDLER = None
    for name in ("strategy_common", "bot_evo", "bot_v1", "bot_v2", "bot_v3", "bot_v4", "root"):
        logging.getLogger(name).setLevel(logging.ERROR)
    logging.getLogger().setLevel(logging.ERROR)
    if not log_team:
        root.setLevel(logging.ERROR)
        return
    root.setLevel(logging.INFO)
    root.propagate = False
    h = logging.StreamHandler(sys.stderr)
    h.addFilter(AgentLogFilter())
    h.addFilter(lambda r: getattr(r, "agent", "") == log_team)
    h.setFormatter(logging.Formatter("%(levelname)-5s %(name)s: %(message)s"))
    root.addHandler(h)
    _LOG_HANDLER = h


def config_from_args(a: argparse.Namespace) -> GameConfig:
    cfg = GameConfig(playing_ticks=a.ticks, tick_ms=a.tick_ms, round_s=a.round_s,
                     starting_balance=a.balance, public_prices=a.public_prices,
                     expose_queued=a.expose_queued,
                     max_contract_fraction=a.contract_fraction)
    return cfg


def add_game_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("game settings")
    g.add_argument("--map", default="default", help="default | folder name under maps/ | path | random:SEED")
    g.add_argument("--ticks", type=int, default=50)
    g.add_argument("--tick-ms", type=int, default=2000)
    g.add_argument("--round-s", type=int, default=10)
    g.add_argument("--balance", type=int, default=100_000)
    g.add_argument("--contract-fraction", type=float, default=0.1)
    g.add_argument("--public-prices", action="store_true")
    g.add_argument("--expose-queued", action="store_true")


def print_result(res: MatchResult) -> None:
    print(f"map {res.map_name}, seed {res.seed}: auction {res.auction_s:.0f}s simulated, "
          f"match run in {res.wall_s:.1f}s")
    print(f"{'#':>2} {'team':34s} {'score':>9} {'cash':>9} {'revenue':>9} {'stock':>6} "
          f"{'refund':>6} {'paid':>7}  stores")
    for t in res.teams:
        stores = ", ".join(t.stores) if t.stores else "DNQ (no store)"
        print(f"{t.rank:2d} {t.team[:34]:34s} {t.score:>9,} {t.balance:>9,} {t.revenue:>9,} "
              f"{t.inventory_value:>6,} {t.refund_value:>6,} {t.paid_auction:>7,}  {stores}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="spicesim.match", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("agents", nargs="+", help="agent specs (see above)")
    add_game_args(p)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--step-ms", type=int, default=50, help="auction time step")
    p.add_argument("--latency-ms", type=int, default=20, help="one-way network latency")
    p.add_argument("--log-team", default=None, help="print this team's spicebot log")
    p.add_argument("--json", default=None, help="write the result to this file")
    a = p.parse_args(argv)
    res = run_match(load_map(a.map), config_from_args(a), [parse_spec(s) for s in a.agents],
                    seed=a.seed, step_ms=a.step_ms, latency_ms=a.latency_ms, log_team=a.log_team)
    print_result(res)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(res.to_json(), f, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())

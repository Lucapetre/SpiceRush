"""Maps for the simulator: the same YAML files the server imports (a folder or
.zip with zones.yaml, stores.yaml, suppliers.yaml), the server's built-in
default map, and seeded random maps for training."""
from __future__ import annotations

import io
import random
import zipfile
from pathlib import Path

import yaml

from .engine import MapData

REPO = Path(__file__).resolve().parents[2]
DEFAULT_MAP_DIR = REPO / "game-server" / "src" / "main" / "resources" / "config"
MAPS_DIR = REPO / "maps"


def _from_texts(texts: dict[str, str], fallback_name: str) -> MapData:
    def load(name: str) -> dict:
        return yaml.safe_load(texts[name]) if name in texts else {}
    meta = load("map.yaml")
    zones = load("zones.yaml").get("zones") or []
    stores = load("stores.yaml").get("stores") or []
    suppliers = load("suppliers.yaml").get("suppliers") or []
    if not zones or not stores or not suppliers:
        raise ValueError(f"map {fallback_name}: zones.yaml, stores.yaml and suppliers.yaml are required")
    return MapData(meta.get("name") or fallback_name, zones, stores, suppliers)


def load_map(spec: str | Path) -> MapData:
    """'default', a map folder name under maps/, a folder path or a .zip path."""
    s = str(spec)
    if s == "default":
        path = DEFAULT_MAP_DIR
    elif s in PRESETS:
        return preset_map(s)
    elif s.startswith("tribal:"):
        parts = s.split(":")
        if len(parts) not in (2, 3):
            raise ValueError("tribal map spec must be tribal:SEED[:STORES]")
        return random_tribal(int(parts[1]), int(parts[2]) if len(parts) == 3 else None)
    elif s == "random" or s.startswith("random:"):
        seed = int(s.split(":", 1)[1]) if ":" in s else 0
        return random_map(seed)
    else:
        path = Path(s)
        if not path.exists() and (MAPS_DIR / s).exists():
            path = MAPS_DIR / s
    if not path.exists():
        raise FileNotFoundError(f"map not found: {spec}")
    if path.is_file() and path.suffix == ".zip":
        with zipfile.ZipFile(path) as zf:
            texts = {Path(n).name: zf.read(n).decode("utf-8") for n in zf.namelist() if n.endswith(".yaml")}
        return _from_texts(texts, path.stem)
    texts = {p.name: p.read_text(encoding="utf-8") for p in path.glob("*.yaml")}
    return _from_texts(texts, path.name)


def available_maps() -> list[str]:
    names = ["default"]
    if MAPS_DIR.exists():
        names += sorted(p.name for p in MAPS_DIR.iterdir() if p.is_dir() and (p / "zones.yaml").exists())
    return names


def random_map(seed: int, stores: int | None = None, zones: int | None = None) -> MapData:
    """A seeded map in the range of the organizers' examples: 1-16 zones,
    12-40 stores (some shared between zones), 3-7 suppliers."""
    rng = random.Random(seed)
    n_stores = stores or rng.choice([16, 20, 24, 30, 40])
    n_zones = zones or rng.randint(1, min(16, n_stores))
    zone_names = [f"Zone {i + 1:02d}" for i in range(n_zones)]
    pop_total = rng.randint(220, 420) * n_stores // 2
    weights = [rng.uniform(0.5, 1.6) for _ in zone_names]
    pops = [max(50, round(pop_total * w / sum(weights))) for w in weights]
    members: dict[str, list[str]] = {z: [] for z in zone_names}
    store_list = []
    shared_p = rng.choice([0.0, 0.15, 0.3, 0.5])
    for i in range(n_stores):
        name = f"Outpost {i + 1:02d}"
        home = zone_names[i % n_zones] if i < n_zones else rng.choice(zone_names)
        zs = {home}
        if n_zones > 1 and rng.random() < shared_p:
            zs.add(rng.choice([z for z in zone_names if z != home]))
        for z in zs:
            members[z].append(name)
        store_list.append({"name": name, "shelfCapacity": rng.randrange(200, 501, 10)})
    zone_list = [{"name": z, "population": p, "stores": members[z]} for z, p in zip(zone_names, pops)]
    n_sup = rng.randint(3, 7)
    base = rng.randint(16, 26)
    demand = pop_total * 1.5 * 0.5
    cap_total = demand * rng.uniform(0.7, 1.4)
    caps = [rng.uniform(0.6, 1.4) for _ in range(n_sup)]
    sup_list = [{"name": f"Supplier {i + 1}", "productCategory": "PRODUCE", "qualityTier": "STANDARD",
                 "pricePerUnit": base + rng.randint(-3, 4),
                 "capacityPerTick": max(50, round(cap_total * c / sum(caps)))} for i, c in enumerate(caps)]
    return MapData(f"random-{seed}", zone_list, store_list, sup_list)


def map_to_zip_bytes(m: MapData) -> bytes:
    """The map as an importable server archive (for checking a simulated map live)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("map.yaml", yaml.safe_dump({"name": m.name}))
        zf.writestr("zones.yaml", yaml.safe_dump({"zones": m.zones}, sort_keys=False))
        zf.writestr("stores.yaml", yaml.safe_dump({"stores": m.stores}, sort_keys=False))
        zf.writestr("suppliers.yaml", yaml.safe_dump({"suppliers": m.suppliers}, sort_keys=False))
    return buf.getvalue()


# ---------------------------------------------------------------- tribal maps
def tribal_map(seed: int, name: str, zones: int, stores: int, mix: dict[int, float],
               population: int | None = None, pop_skew: float = 0.6, shelf: tuple[int, int] = (200, 500),
               suppliers: tuple[int, int] = (4, 6), supply_ratio: float = 1.0,
               base_price: tuple[int, int] = (17, 24)) -> MapData:
    """A map with every kind of outpost: exclusive to one tribe and shared by
    2, 3 or 4 tribes (shares in `mix`). Tribe 1 is a monopoly (exactly one
    outpost); shared outposts mostly join neighbouring tribes on a ring, like
    overlapping territories, sometimes distant ones."""
    rng = random.Random(seed)
    names = [f"Tribul {i + 1:02d}" for i in range(zones)]
    kinds = [k for k, w in mix.items() if w > 0 and k <= max(1, zones - 1)]
    counts = {k: 1 for k in kinds}                      # every kind at least once
    rest = stores - sum(counts.values())
    weights = [mix[k] for k in kinds]
    for k in rng.choices(kinds, weights=weights, k=rest):
        counts[k] += 1
    plan = [k for k, c in counts.items() for _ in range(c)]
    rng.shuffle(plan)
    plan.remove(1)
    plan.insert(0, 1)                                   # store 1: the monopoly outpost
    others = names[1:]                                  # tribes the other outposts may join
    members: dict[str, list[str]] = {z: [] for z in names}
    store_list = []
    excl_cursor = 0
    for i, k in enumerate(plan):
        sname = f"Outpost {i + 1:02d}"
        if i == 0:
            zs = [names[0]]
        elif k == 1:
            zs = [others[excl_cursor % len(others)]] if excl_cursor < len(others) else [rng.choice(others)]
            excl_cursor += 1
        else:
            k = min(k, len(others))
            if rng.random() < 0.7:                      # neighbouring territories
                start = rng.randrange(len(others))
                zs = [others[(start + j) % len(others)] for j in range(k)]
            else:
                zs = rng.sample(others, k)
        for z in zs:
            members[z].append(sname)
        store_list.append({"name": sname, "shelfCapacity": rng.randrange(shelf[0], shelf[1] + 1, 10)})
    for z in names:                                     # no empty tribe
        if not members[z]:
            sname = rng.choice([s["name"] for s in store_list[1:]])
            members[z].append(sname)
    total = population or rng.randint(180, 260) * stores
    w = [rng.lognormvariate(0, pop_skew) for _ in names]
    pops = [max(40, round(total * x / sum(w))) for x in w]
    zone_list = [{"name": z, "population": p, "stores": members[z]} for z, p in zip(names, pops)]
    n_sup = rng.randint(*suppliers)
    base = rng.randint(*base_price)
    prices = [base + rng.randint(-2, 4) for _ in range(n_sup)]
    demand = sum(pops) * 1.5 * 0.5                      # units/tick near the profit-maximising price
    caps = [rng.uniform(0.6, 1.4) for _ in range(n_sup)]
    sup_list = [{"name": f"Furnizor {i + 1}", "productCategory": "PRODUCE", "qualityTier": "STANDARD",
                 "pricePerUnit": prices[i], "capacityPerTick": max(40, round(demand * supply_ratio * c / sum(caps)))}
                for i, c in enumerate(caps)]
    return MapData(name, zone_list, store_list, sup_list)


def coverage(m: MapData) -> dict:
    """How many outposts belong to 1, 2, 3, 4 tribes, monopoly tribes, supply vs demand."""
    tribes_of: dict[str, int] = {}
    for z in m.zones:
        for s in z.get("stores") or []:
            tribes_of[s] = tribes_of.get(s, 0) + 1
    by_k: dict[int, int] = {}
    for s in m.stores:
        k = tribes_of.get(s["name"], 0)
        by_k[k] = by_k.get(k, 0) + 1
    pop = sum(z["population"] for z in m.zones)
    cap = sum(s["capacityPerTick"] for s in m.suppliers)
    return {"tribes": len(m.zones), "outposts": len(m.stores), "by_tribes": dict(sorted(by_k.items())),
            "monopoly_tribes": sum(1 for z in m.zones if len(z.get("stores") or []) == 1),
            "max_per_tribe": max(len(z.get("stores") or []) for z in m.zones),
            "population": pop, "supply_per_tick": cap,
            "supply_vs_demand": round(cap / (pop * 1.5 * 0.5), 2),
            "supplier_prices": sorted(s["pricePerUnit"] for s in m.suppliers)}


# Training rounds: one map and game setup per round, each stressing something else.
PRESETS: dict[str, dict] = {
    "R1-echilibru":  dict(map=dict(seed=101, zones=10, stores=40, mix={1: .5, 2: .3, 3: .15, 4: .05}),
                          game=dict(playing_ticks=50)),
    "R2-huburi":     dict(map=dict(seed=202, zones=8, stores=36, mix={1: .3, 2: .35, 3: .25, 4: .1},
                                   supply_ratio=0.8), game=dict(playing_ticks=50)),
    "R3-aglomerat":  dict(map=dict(seed=303, zones=4, stores=48, mix={1: .6, 2: .3, 3: .1},
                                   supply_ratio=1.3, population=9000), game=dict(playing_ticks=40)),
    "R4-fragmentat": dict(map=dict(seed=404, zones=16, stores=40, mix={1: .55, 2: .3, 3: .15},
                                   pop_skew=1.0), game=dict(playing_ticks=60, auction_strategy="ZONE_PARALLEL")),
    "R5-penurie":    dict(map=dict(seed=505, zones=12, stores=30, mix={1: .4, 2: .3, 3: .2, 4: .1},
                                   supply_ratio=0.6), game=dict(playing_ticks=80, starting_balance=80_000)),
    "R6-validare":   dict(map=dict(seed=606, zones=10, stores=44, mix={1: .45, 2: .3, 3: .2, 4: .05}),
                          game=dict(playing_ticks=50, public_prices=True)),
}


def preset_map(name: str) -> MapData:
    p = PRESETS[name]["map"]
    return tribal_map(name=name, **p)


def random_tribal(seed: int, stores: int | None = None) -> MapData:
    """Random tribal map; optionally fix its outpost count for a training league."""
    if stores is not None and stores < 4:
        raise ValueError("tribal maps require at least four stores")
    rng = random.Random(seed * 7919 + 13)
    zones = rng.choice([3, 4, 6, 8, 10, 12, 16])
    stores = rng.choice([28, 32, 36, 40, 44, 48]) if stores is None else stores
    mix = {1: rng.uniform(0.3, 0.65), 2: rng.uniform(0.15, 0.35), 3: rng.uniform(0.05, 0.25),
           4: rng.uniform(0.0, 0.1)}
    return tribal_map(seed, f"tribal-{seed}", zones, stores, mix, pop_skew=rng.uniform(0.3, 1.0),
                      supply_ratio=rng.uniform(0.6, 1.4))

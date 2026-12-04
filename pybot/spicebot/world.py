"""Everything the bot knows about the map: stores, zones, suppliers, owners,
ratings. Nothing here is hardcoded; it is discovered at runtime from
/game/state, /game/map, auction events and zone-stats events."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

log = logging.getLogger("spicebot.world")


@dataclass
class StoreInfo:
    id: int
    name: str
    rating: float = 3.0
    owner: str | None = None
    shelf: int | None = None
    zone_ids: set[int] = field(default_factory=set)
    price: int | None = None  # only when visible (own store or public visibility)


@dataclass
class ZoneInfo:
    id: int
    name: str
    population: int
    store_ids: set[int] = field(default_factory=set)


@dataclass
class SupplierInfo:
    id: int
    name: str
    price: int
    capacity: int
    used: int
    category: str = "PRODUCE"
    tier: str = "STANDARD"
    queued: int | None = None  # only when organizers expose queued demand

    @property
    def headroom(self) -> int:
        return self.capacity - self.used


class World:
    def __init__(self) -> None:
        self.stores: dict[int, StoreInfo] = {}
        self.store_by_name: dict[str, int] = {}
        self.zones: dict[int, ZoneInfo] = {}
        self.zone_by_name: dict[str, int] = {}
        self.suppliers: dict[int, SupplierInfo] = {}
        self.auction_settings: dict = {}
        self.participants: list[str] = []
        self.membership_complete = False
        # Pending names seen before /game/state resolved their ids.
        self._pending_zone_names: dict[str, list[str]] = {}
        self.public_prices = False

    # ------------------------------------------------------------ loading
    def load_state(self, gs: dict, my_team: str | None = None) -> None:
        self.auction_settings = gs.get("auctionSettings") or self.auction_settings
        names = gs.get("teamDisplayNames") or {}
        self.participants = [n for n in names if n != "Spectator"]
        for z in gs.get("zones") or []:
            zone = self.zones.get(z["id"])
            if zone is None:
                zone = self.zones[z["id"]] = ZoneInfo(z["id"], z["name"], int(z["population"]))
            zone.name, zone.population = z["name"], int(z["population"])
            self.zone_by_name[z["name"]] = z["id"]
        seen_public = False
        for s in gs.get("stores") or []:
            st = self.stores.get(s["id"])
            if st is None:
                st = self.stores[s["id"]] = StoreInfo(s["id"], s["name"])
            st.name = s["name"]
            st.rating = float(s.get("rating") or st.rating)
            st.owner = s.get("owner")
            pricing = s.get("pricing")
            if pricing:
                for item in pricing:
                    st.price = int(item.get("price"))
                if st.owner and st.owner != my_team:
                    seen_public = True
            self.store_by_name[s["name"]] = s["id"]
        if seen_public:
            self.public_prices = True
        # Newer servers list each zone's store ids in /game/state: full membership
        # (including outposts shared by 2-4 tribes) is known before the auction.
        zones_with_ids = [z for z in gs.get("zones") or [] if z.get("storeIds") is not None]
        for z in zones_with_ids:
            zone = self.zones[z["id"]]
            for sid in z["storeIds"]:
                st = self.stores.get(sid)
                if st is None:
                    continue
                st.zone_ids.add(z["id"])
                zone.store_ids.add(sid)
        if zones_with_ids and len(zones_with_ids) == len(gs.get("zones") or []) and not self.membership_complete:
            self.membership_complete = True
            log.info("zone membership loaded from /game/state storeIds")
        for name, zones in list(self._pending_zone_names.items()):
            if name in self.store_by_name:
                self.note_store_zones(name, zones)
                del self._pending_zone_names[name]

    def load_map(self, data: dict | None) -> None:
        """Renderer geometry from /game/map (only for uploaded maps)."""
        if not data:
            return
        stores = data.get("stores") or []
        for s in stores:
            name = s.get("name")
            if name:
                self.note_store_zones(name, s.get("zones") or [], s.get("shelfCapacity"))
        if stores and all(st.zone_ids for st in self.stores.values()):
            self.membership_complete = True
            log.info("zone membership loaded from map geometry")

    def load_suppliers(self, lst: list[dict]) -> None:
        for s in lst:
            sup = self.suppliers.get(s["id"])
            if sup is None:
                sup = self.suppliers[s["id"]] = SupplierInfo(
                    s["id"], s["name"], int(s["pricePerUnit"]), int(s["capacityPerTick"]),
                    int(s.get("usedCapacity") or 0))
            sup.name = s["name"]
            sup.price = int(s["pricePerUnit"])
            sup.capacity = int(s["capacityPerTick"])
            sup.used = int(s.get("usedCapacity") or 0)
            sup.category = s.get("productCategory") or sup.category
            sup.tier = s.get("qualityTier") or sup.tier
            sup.queued = int(s["queuedQuantity"]) if s.get("queuedQuantity") is not None else None

    def note_store_zones(self, store_name: str, zone_names: list[str], shelf: int | None = None) -> None:
        sid = self.store_by_name.get(store_name)
        if sid is None:
            self._pending_zone_names[store_name] = list(zone_names)
            return
        st = self.stores[sid]
        if shelf:
            st.shelf = int(shelf)
        for zn in zone_names:
            zid = self.zone_by_name.get(zn)
            if zid is None:
                continue
            st.zone_ids.add(zid)
            self.zones[zid].store_ids.add(sid)

    def apply_zone_stats(self, zs: dict) -> None:
        """zone-stats (PLAYING): complete membership, ratings and owners."""
        for z in zs.get("zones") or []:
            zid = z["zoneId"]
            zone = self.zones.get(zid)
            if zone is None:
                zone = self.zones[zid] = ZoneInfo(zid, z["zoneName"], int(z["population"]))
                self.zone_by_name[z["zoneName"]] = zid
            zone.population = int(z["population"])
            for s in z.get("stores") or []:
                sid = s["storeId"]
                st = self.stores.get(sid)
                if st is None:
                    st = self.stores[sid] = StoreInfo(sid, s["storeName"])
                    self.store_by_name[s["storeName"]] = sid
                st.rating = float(s["rating"])
                st.owner = s.get("ownerTeam")
                st.zone_ids.add(zid)
                zone.store_ids.add(sid)
        self.membership_complete = True

    # ------------------------------------------------------------ queries
    def ratings_snapshot(self) -> dict[int, float]:
        return {sid: st.rating for sid, st in self.stores.items()}

    def owned_stores_in_zone(self, zone_id: int) -> list[int]:
        zone = self.zones.get(zone_id)
        if zone is None:
            return []
        return [sid for sid in zone.store_ids if self.stores[sid].owner]

    def cheapest_supplier_price(self) -> int:
        return min((s.price for s in self.suppliers.values()), default=20)

    def average_supplier_price(self) -> float:
        prices = [s.price for s in self.suppliers.values()]
        return sum(prices) / len(prices) if prices else 20.0

    def avg_zones_per_store(self) -> float:
        known = [len(st.zone_ids) for st in self.stores.values() if st.zone_ids]
        return sum(known) / len(known) if known else 1.2

    def expected_store_count(self, zone_id: int) -> float:
        """Stores belonging to a zone; estimated while membership is incomplete."""
        zone = self.zones[zone_id]
        known = len(zone.store_ids)
        if self.membership_complete or not self.zones:
            return max(1, known)
        unseen = sum(1 for st in self.stores.values() if not st.zone_ids)
        extra = unseen * self.avg_zones_per_store() / max(1, len(self.zones))
        return max(1.0, known + extra)

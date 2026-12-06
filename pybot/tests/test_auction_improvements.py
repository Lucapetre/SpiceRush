"""Tests for opt-in LAN log-derived improvements in auction.py and trader.py."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from spicebot.auction import AuctionManager, Round
from spicebot.config import Settings
from spicebot.model import Rules, ZoneView
from spicebot.trader import Actions, Contract, StoreBook, Trader
from spicebot.world import StoreInfo, SupplierInfo, World


class AuctionAndQueueImprovementsTests(unittest.TestCase):
    def _bot(self, **setting_overrides):
        settings = Settings(server="sim://", api_key="test", playing_ticks=500, **setting_overrides)
        world = World()
        world.participants = ["Me"] + [f"Rival-{i}" for i in range(1, 10)]
        world.auction_settings = {"minBid": 1, "maxBid": 1_000_000, "roundDurationSeconds": 3, "bidCooldownMs": 500}
        for i in range(1, 21):
            st = StoreInfo(i, f"Store-{i:02d}", shelf=300, zone_ids={1})
            world.stores[i] = st
            world.store_by_name[st.name] = i
        clock = SimpleNamespace(server_now=lambda: 100.0, uncertainty=0.0)
        api = SimpleNamespace(rtt=0.04)
        return SimpleNamespace(
            settings=settings,
            world=world,
            team_name="Me",
            balance=100_000,
            my_stores=set(),
            clock=clock,
            api=api,
            rules=Rules(),
            T=500,
            dmax_estimate=lambda: 50,
            expected_unit_cost=lambda: 20.0,
        )

    def test_defaults_remain_neutral(self):
        s = Settings(server="sim://", api_key="test")
        self.assertFalse(s.uncontested_pickup)
        self.assertEqual(s.alt_rank_scale, 0.0)
        self.assertEqual(s.snipe_end_fraction, 0.0)
        self.assertEqual(s.queue_max_wait, 0)

    def test_alt_rank_scale_shifts_future_threshold_down_for_competition(self):
        values = {i: (21 - i) * 10_000.0 for i in range(1, 21)}  # Store-01=200k .. Store-20=10k
        bot_old = self._bot(alt_rank_scale=0.0)
        mgr_old = AuctionManager(bot_old)
        mgr_old.store_value = lambda sid: (values[sid], 50.0)
        mgr_old.rounds = {10: Round(10, "Store-10", status="OPEN")}
        # 9 rivals * 2 slots = 18 other_slots; old logic compares against Store-01 (200k).
        self.assertEqual(mgr_old.future_threshold(10, 1, 19), 200_000.0)

        bot_new = self._bot(alt_rank_scale=0.35)
        mgr_new = AuctionManager(bot_new)
        mgr_new.store_value = lambda sid: (values[sid], 50.0)
        mgr_new.rounds = {10: Round(10, "Store-10", status="OPEN")}
        # shift = round(0.35 * 18) = 6 -> idx=6 (7th best unseen = Store-07 = 140k).
        self.assertEqual(mgr_new.future_threshold(10, 1, 19), 140_000.0)

    def test_uncontested_pickup_only_bids_minbid_inside_snipe_window_when_scarce(self):
        bot = self._bot(
            uncontested_pickup=True,
            auction_sniping=True,
            bid_safety_ms=40,
            snipe_lead_ms=120,
            shade_bids=True,
            skip_ratio=0.0,
        )
        mgr = AuctionManager(bot)
        # Store-05 is worth 120k, but shading against Store-01 (500k) sets regular cap=0.
        values = {i: (500_000.0 if i <= 3 else 120_000.0) for i in range(1, 21)}
        mgr.store_value = lambda sid: (values[sid], 40.0)
        mgr.reserve_for = lambda sids: 5000.0
        mgr.future_threshold = lambda sid, slots, rem: 500_000.0

        # Case A: before snipe window (ends_at=102.0 -> time_left=2.0 > snipe_target_s ~0.25) -> 0
        r = Round(1, "Store-05", status="OPEN", ends_at=102.0)
        mgr.rounds = {1: r}
        self.assertEqual(mgr.cap_for(r), 0)

        # Case B: inside snipe window (ends_at=100.1 -> time_left=0.1 <= snipe_target_s)
        # better_remaining = 3 < other_slots(18) + free_slots(2) -> returns minBid=1
        r.ends_at = 100.1
        self.assertEqual(mgr.cap_for(r), 1)

        # Case C: rival already bid -> returns 0
        r.high = 1
        r.leader = "Rival-1"
        self.assertEqual(mgr.cap_for(r), 0)

        # Case D: plenty of strictly better stores remain (>= other_slots + free_slots) -> returns 0
        r_weak = Round(2, "Store-15", status="OPEN", ends_at=100.1)
        mgr.rounds = {2: r_weak}
        bot.world.participants = ["Me", "Rival-1"]  # other_slots=2, free_slots=2 -> threshold=4
        values_plenty = {i: (500_000.0 if i <= 10 else 120_000.0) for i in range(1, 21)}
        mgr.store_value = lambda sid: (values_plenty[sid], 40.0)
        self.assertEqual(mgr.cap_for(r_weak), 0)

    def test_snipe_end_fraction_ramps_on_late_or_contested_rounds(self):
        bot_flat = self._bot(auction_sniping=True, bid_safety_ms=40, snipe_lead_ms=120,
                             snipe_cap_fraction=0.2, snipe_end_fraction=0.0)
        mgr_flat = AuctionManager(bot_flat)
        r_late = Round(40, "Store-20", high=10_000, leader="Rival-1", ends_at=100.1)
        mgr_flat.rounds = {i: Round(i, f"Store-{i:02d}", status="CLOSED" if i < 20 else "OPEN") for i in range(1, 21)}
        mgr_flat.rounds[20] = r_late
        # cap=50_000, high=10_000, delta=40_000 -> flat 0.2 gives 10_000 + 8_000 = 18_000
        self.assertEqual(mgr_flat.sniper_amount(r_late, 50_000, 0.1), 18_000)

        bot_ramp = self._bot(auction_sniping=True, bid_safety_ms=40, snipe_lead_ms=120,
                             snipe_cap_fraction=0.2, snipe_end_fraction=0.9)
        mgr_ramp = AuctionManager(bot_ramp)
        mgr_ramp.rounds = dict(mgr_flat.rounds)
        # remaining_after=0 <= slots(2) -> u=1.0 -> fraction=0.9 -> 10_000 + 36_000 = 46_000
        self.assertEqual(mgr_ramp.sniper_amount(r_late, 50_000, 0.1), 46_000)

        # Early uncontested-price round (round 1 of 20, high=100 vs cap=50_000, low scarcity) keeps 0.2
        bot_early = self._bot(auction_sniping=True, bid_safety_ms=40, snipe_lead_ms=120,
                              snipe_cap_fraction=0.2, snipe_end_fraction=0.9)
        bot_early.world.participants = ["Me", "Rival-1", "Rival-2"]  # scarcity = 4/20 = 0.2 (< 0.6)
        mgr_early = AuctionManager(bot_early)
        r_early = Round(1, "Store-01", high=100, leader="Rival-1", ends_at=100.1)
        mgr_early.rounds = {1: r_early}
        self.assertEqual(mgr_early.sniper_amount(r_early, 50_000, 0.1), 100 + int(0.2 * 49_900))

    def test_queue_max_wait_avoids_immediate_cancel_on_low_headroom(self):
        def setup_trader(queue_max_wait: int):
            bot = self._bot(queue_patience=False, queue_max_wait=queue_max_wait)
            bot.world.suppliers[1] = SupplierInfo(1, "Sup-1", price=20, capacity=100, used=100)  # headroom=0
            bot.world.zones[1] = ZoneView(1, 200, 100, 0.0, 0.0, 40.0)
            trader = Trader(bot)
            trader.books[1] = StoreBook(1, "Store-01", shelf=300, inventory=100, rating=3.0)
            trader.contracts[99] = Contract(
                id=99, supplier_id=1, store_id=1, q=20, price=20,
                duration=20, start_tick=None, end_tick=30, status="QUEUED",
            )
            return trader

        zv = [ZoneView(1, 200, 100, 0.0, 0.0, 40.0)]
        # Old rule (queue_max_wait=0): cancels immediately at t=11 because sup.headroom (0) < c.q (20).
        tr_old = setup_trader(0)
        acts_old = Actions()
        tr_old.zone_views = lambda *a: zv
        tr_old.plan_store(tr_old.books[1], 11, 500, acts_old, 50_000)
        self.assertIn(99, acts_old.cancels)

        # New rule (queue_max_wait=3): keeps at t=11 (wait=1) and t=12 (wait=2), cancels at t=13 (wait=3)
        tr_new = setup_trader(3)
        tr_new.zone_views = lambda *a: zv
        for t_cur, should_cancel in ((11, False), (12, False), (13, True)):
            acts = Actions()
            tr_new.plan_store(tr_new.books[1], t_cur, 500, acts, 50_000)
            self.assertEqual(99 in acts.cancels, should_cancel, f"t={t_cur}")


if __name__ == "__main__":
    unittest.main()

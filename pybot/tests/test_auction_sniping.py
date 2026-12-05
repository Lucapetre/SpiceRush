"""Deadline and cooldown regressions from the December 5 LAN matches."""
from unittest.mock import Mock, patch

import pytest

from spicebot.api import ApiError
from spicebot.auction import Round
from spicebot.bot import Bot
from spicebot.config import Settings, parse_args
from spicebot.world import StoreInfo
from spicesim.engine import Engine, GameConfig, MapData
from spicesim.runtime import SpicebotAgent, VirtualTime, install_virtual_time


def bot_at_deadline():
    bot = Bot(Settings(server="sim://", api_key="test", playing_ticks=500,
                       auction_sniping=True, bid_safety_ms=40))
    bot.team_name, bot.phase, bot.balance = "Us", "AUCTION", 100000
    bot.clock.low = bot.clock.high = 0
    bot.api.rtt = 0.04
    bot.api.bid = Mock()
    round_ = Round(1, "Store", high=10000, leader="Rival", ends_at=103)
    bot.auction.rounds[1] = round_
    bot.auction.cap_for = Mock(return_value=50000)
    return bot, round_


def test_policy_is_opt_in_and_explicit_flags_work():
    assert not Settings(server="sim://", api_key="test").auction_sniping
    settings = parse_args(["--api-key", "test", "--auction-sniping", "--snipe-lead-ms", "80"])
    assert settings.auction_sniping and settings.snipe_lead_ms == 80


def test_waits_for_final_window_then_uses_economic_cap():
    bot, round_ = bot_at_deadline()
    with patch("spicebot.auction.time.time", return_value=101):
        bot.auction.step()
        bot.api.bid.assert_not_called()
    now = round_.ends_at - bot.auction.snipe_target_s(round_) + 0.01
    with patch("spicebot.auction.time.time", return_value=now):
        bot.auction.step()
    bot.api.bid.assert_called_once_with(1, 50000)
    assert round_.leader == "Us"


def test_opens_once_at_minimum_and_does_not_escalate_before_snipe():
    bot, round_ = bot_at_deadline()
    round_.high, round_.leader = 0, None
    with patch("spicebot.auction.time.time", return_value=100):
        bot.auction.step()
    bot.api.bid.assert_called_once_with(1, 1)
    round_.high, round_.leader = 100, "Rival"
    with patch("spicebot.auction.time.time", return_value=101):
        bot.auction.step()
    assert bot.api.bid.call_count == 1


@pytest.mark.parametrize("left", [0.07, -0.01])
def test_never_sends_after_transport_safety_boundary(left):
    bot, round_ = bot_at_deadline()
    with patch("spicebot.auction.time.time", return_value=round_.ends_at - left):
        bot.auction.step()
    bot.api.bid.assert_not_called()


def test_cooldown_starts_after_slow_response_and_keeps_retry_after():
    bot, round_ = bot_at_deadline()
    with patch("spicebot.auction.time.time", side_effect=[100, 100.3, 100.3]):
        bot.auction.place(round_, 12345)
    assert bot.auction.next_allowed == pytest.approx(100.82)
    bot.api.bid.side_effect = ApiError(429, "BID_RATE_LIMITED", retry_after_ms=240)
    with patch("spicebot.auction.time.time", return_value=101):
        bot.auction.place(round_, 13000)
    assert bot.auction.next_allowed == pytest.approx(101.26)


def test_rejection_updates_high_without_repeating_an_opening():
    bot, round_ = bot_at_deadline()
    bot.api.bid.side_effect = ApiError(400, "BID_TOO_LOW", "Bid must exceed current high bid of 23456")
    with patch("spicebot.auction.time.time", return_value=100):
        bot.auction.place(round_, 12345)
    assert round_.high == 23456 and round_.opening_attempted
    assert bot.auction.sniper_amount(round_, 20000, 0.2) is None


def test_clock_error_is_fully_covered_and_fraction_respects_cap():
    bot, round_ = bot_at_deadline()
    bot.clock.low, bot.clock.high = -0.3, 0.3
    assert bot.auction.safety_s() == pytest.approx(0.38)
    bot.settings.snipe_cap_fraction = 0.5
    assert bot.auction.sniper_amount(round_, 50000, 0.4) == 30000


def test_background_poll_does_not_block_final_counterbid():
    bot, round_ = bot_at_deadline()
    bot.refresh_world = Mock()
    bot.request_refresh()
    now = round_.ends_at - bot.auction.snipe_target_s(round_) + 0.01
    with patch("spicebot.bot.time.time", return_value=now):
        bot.periodic()
    bot.api.bid.assert_called_once()
    bot.refresh_world.assert_not_called()
    assert bot._refresh_requested


def test_poll_defers_when_its_timeout_could_run_past_the_snipe_window():
    bot, _ = bot_at_deadline()
    bot.api.timeout = 6.0
    bot.refresh_world = Mock()
    bot.request_refresh()
    with patch("spicebot.bot.time.time", return_value=100):
        bot.periodic()
    bot.refresh_world.assert_not_called()


def test_expired_round_does_not_prevent_recovery_poll_after_lost_sse():
    bot, _ = bot_at_deadline()
    bot.refresh_world = Mock()
    bot.request_refresh()
    with patch("spicebot.bot.time.time", return_value=104):
        bot.periodic()
    bot.refresh_world.assert_called_once()


def test_price_only_events_reuse_value_but_metadata_changes_invalidate_it():
    bot, round_ = bot_at_deadline()
    bot.world.stores[1] = StoreInfo(1, "Store", shelf=400)
    bot.world.store_by_name["Store"] = 1
    round_.shelf = 400
    bot.auction.value_cache[1] = (10000, 50)
    event = {"roundId": 1, "storeName": "Store", "shelfCapacity": 400,
             "endsAtEpochMs": 103000, "currentHighBid": 20000, "currentLeader": "Rival"}
    bot.auction.on_event(event, 100)
    assert bot.auction.value_cache[1] == (10000, 50)
    event["shelfCapacity"] = 450
    bot.auction.on_event(event, 100)
    assert 1 not in bot.auction.value_cache


def test_stale_broadcast_does_not_erase_a_newer_accepted_bid():
    bot, round_ = bot_at_deadline()
    round_.high, round_.leader, round_.my_bid = 50000, "Us", 50000
    bot.auction.on_event({"roundId": 1, "currentHighBid": 20000,
                          "currentLeader": "Rival", "endsAtEpochMs": 103000}, 100)
    assert (round_.high, round_.leader) == (50000, "Us")
    with patch("spicebot.auction.time.time", return_value=102.8):
        bot.auction.step()
    bot.api.bid.assert_not_called()


def late_bid_duel(enabled):
    cfg = GameConfig(playing_ticks=500, round_s=3)
    game_map = MapData("duel", [{"name": "Zone", "population": 300, "stores": ["Store"]}],
                       [{"name": "Store", "shelfCapacity": 400}],
                       [{"name": "Supply", "pricePerUnit": 20, "capacityPerTick": 1000}])
    vt = VirtualTime()
    # Restore the module clocks after exercising the real simulator adapter.
    from spicebot import api, auction, bot, trader
    with patch.object(api, "time", vt), patch.object(auction, "time", vt), \
            patch.object(bot, "time", vt), patch.object(trader, "time", vt):
        install_virtual_time(vt)
        engine = Engine(cfg, game_map, ["Us", "Rival"], 7)
        agent = SpicebotAgent(engine, "Us", vt,
                              {"auction_sniping": enabled, "bid_safety_ms": 40 if enabled else 350})
        agent.start()
        start = vt.ms
        engine.start_auction(start)
        rid = engine.open_rounds()[0].id
        agent.bot.auction.cap_for = Mock(return_value=50000)
        rival_bid = False
        for elapsed in range(0, 3250, 20):
            vt.set_ms(start + elapsed)
            if elapsed >= 2660 and not rival_bid:
                high = engine.open_rounds()[0].high()
                engine.place_bid("Rival", rid, max(15000, high.amount + 1 if high else 1), vt.ms)
                rival_bid = True
            if elapsed % 100 == 0:
                engine.auction_tick(vt.ms)
            for _, name, data in engine.drain_events():
                if name == "auction":
                    agent.bot.handle(name, data, vt.time())
            if engine.phase != "AUCTION":
                break
            agent.bot.auction.step()
        return engine.stores[1].owner


def test_reclaims_late_rival_bid_that_legacy_policy_cannot_answer():
    assert late_bid_duel(False) == "Rival"
    assert late_bid_duel(True) == "Us"

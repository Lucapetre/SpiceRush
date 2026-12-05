"""Reproducible mixed fields and fixed competition constraints."""
import json
from pathlib import Path

import pytest

from spicebot.config import load_model
from spicesim.analyze_auctions import analyze
from spicesim.evolve import Member
from spicesim.maps import load_map
from spicesim.match import parse_spec
from spicesim.opponents import PROFILES
from spicesim.train_sniper import ROOT, build_field, export_profile, initial_candidates, scenarios


def test_fresh_scenarios_are_paired_reproducible_and_obey_competition_rules():
    excluded = {12, 34}
    games = scenarios(12, 17, excluded, "lan")
    assert games == scenarios(12, 17, {12, 34}, "lan")
    assert len(excluded) == 14
    assert {row["config"]["playing_ticks"] for row in games} == {500}
    assert {row["config"]["auction_strategy"] for row in games} == {"SEQUENTIAL"}
    assert {row["config"]["starting_balance"] for row in games} == {100000}
    assert {row["config"]["max_stores"] for row in games} == {2}
    assert {row["config"]["round_s"] for row in games} == {3, 10}
    assert all(len(load_map(row["map_spec"]).stores) == 40 for row in games)
    assert not {row["map_spec"] for row in games} & {
        row["map_spec"] for row in scenarios(12, 18, excluded, "lan")}


def test_lan_field_includes_ten_proxies_and_nine_mixed_controls():
    baseline = load_model(ROOT / "models/final.json")
    field = build_field(baseline, "lan")
    assert len(field) == len({row["name"] for row in field}) == 19
    specs = [parse_spec(row["spec"]) for row in field]
    assert sum(spec.kind == "rival" for spec in specs) == 10
    assert sum(spec.kind == "evo" for spec in specs) == 3
    assert all(Path(spec.genome).is_absolute() for spec in specs if spec.genome)
    candidates = initial_candidates(baseline)
    assert candidates["baseline"] == baseline
    assert not baseline.get("auction_sniping", False)
    assert all(params["auction_sniping"] for name, params in candidates.items() if name != "baseline")


def test_rival_specs_validate_profile_and_preserve_name():
    for profile in PROFILES:
        spec = parse_spec(f"Opponent=rival:{profile}")
        assert spec.kind == "rival" and spec.name == "Opponent"
        assert spec.overrides == {"profile": profile}
    with pytest.raises(ValueError, match="unknown rival profile"):
        parse_spec("rival:unknown")


def test_export_preserves_frozen_params_evidence_and_native_fingerprint(tmp_path):
    params = {"playing_ticks": 500, "auction_sniping": True, "snipe_cap_fraction": 0.2}
    row = {"name": "challenger", "games": 40, "dnq": 0, "score": 1000000, "rank": 4,
           "paid": 70000, "stores": 2, "metrics": {}, "paired": {"evidence": "inconclusive"}}
    (tmp_path / "summary.json").write_text(json.dumps({
        "winner": "incumbent", "settings": params, "validation": {"lan": [row], "mixed": [row]}}))
    path = tmp_path / "profile.json"
    profile = export_profile(tmp_path, path)
    effective = load_model(path)
    assert profile["params"] == params
    assert effective["auction_sniping"] and effective["playing_ticks"] == 500
    assert effective["snipe_lead_ms"] == 120
    assert profile["source"]["fingerprint"] == Member(profile["name"], "spice", params).fingerprint
    assert profile["validation"]["lan"]["games"] == 40


def test_log_analysis_distinguishes_timing_from_cap_limits(tmp_path):
    log = tmp_path / "game.log"
    bot_dir = tmp_path / "bots"
    bot_dir.mkdir()
    (bot_dir / "bot-01.log").write_text(
        "20:28:25.000 INFO spicebot.auction: round 81 open: Store cap=38,385\n"
        "20:28:26.000 INFO spicebot.auction: bid 37,418 on Store (1.0s left)\n"
        "20:28:27.000 INFO spicebot.auction: bid 40,000 on Store rejected: 429 BID_RATE_LIMITED\n"
        "20:30:00.000 INFO spicebot.trade: t=499 cash=100000\n")
    log.write_text(
        "20:28:26.000 [game=3 tick=0 team=OurTeam-01 request=x] bid placed: round=81 amount=37418\n"
        "20:28:26.500 [game=3 tick=0 team=RivalTeam-01 request=y] bid placed: round=81 amount=46287\n"
        "20:28:27.000 [game=3 tick=0 team=game-loop request=] auction round 81 closing: store=Store winner=RivalTeam-01 bid=46287\n")
    result = analyze(log, bot_dir)
    assert result["rival_overtakes"][0]["above_initial_caps"]
    assert result["our_responses_after_rival_bid"] == 0
    assert result["bots"]["bot-01.log"]["rejections"] == {"BID_RATE_LIMITED": 1}
    assert result["bots"]["bot-01.log"]["last_playing_tick"] == 499
    assert result["last_accepted_bid_seconds_before_close"]["RivalTeam"] == [0.5]

"""Definitions for 20 distinct bots per generation across the 6 training runs."""

from __future__ import annotations

from dataclasses import asdict

if __package__:
    from .bot_evo import Genome
else:
    from bot_evo import Genome


def gen1_lineup() -> list[Genome]:
    """Match 1: 20 distinct baseline bots spanning V1, V2, V3, V4 and initial Evo variants."""
    return [
        Genome(name="G1-01-V1-Conservative", family="v1", bid_fraction=0.35),
        Genome(name="G1-02-V1-Assertive", family="v1", bid_fraction=0.50),
        Genome(name="G1-03-V2-Sniper", family="v2", bid_fraction=0.45),
        Genome(name="G1-04-V2-Bold", family="v2", bid_fraction=0.60),
        Genome(name="G1-05-V3-Standard", family="v3", bid_fraction=0.45),
        Genome(name="G1-06-V3-LowBid", family="v3", bid_fraction=0.35),
        Genome(name="G1-07-V3-HighBid", family="v3", bid_fraction=0.60),
        Genome(name="G1-08-V4-Standard", family="v4", bid_fraction=0.45),
        Genome(name="G1-09-V4-Aggressive", family="v4", bid_fraction=0.60),
        Genome(name="G1-10-V4-Cautious", family="v4", bid_fraction=0.35),
        Genome(name="G1-11-Evo-FastWindow", bid_fraction=0.50, snipe_window_ms=1300),
        Genome(name="G1-12-Evo-InstantBid", bid_fraction=0.45, snipe_window_ms=0),
        Genome(name="G1-13-Evo-LeanReserve", bid_fraction=0.55, reserve_mult=0.95, snipe_window_ms=1000),
        Genome(name="G1-14-Evo-HighRating", bid_fraction=0.50, rating_weight=0.55, snipe_window_ms=900),
        Genome(name="G1-15-Evo-LowRating", bid_fraction=0.50, rating_weight=0.15, snipe_window_ms=900),
        Genome(name="G1-16-Evo-MonopolyFocus", bid_fraction=0.55, monopoly_bid_bonus=1.25, snipe_window_ms=1100),
        Genome(name="G1-17-Evo-TightMargin", bid_fraction=0.50, margin_threshold=0.96, snipe_window_ms=1000),
        Genome(name="G1-18-Evo-Buffered", bid_fraction=0.50, shelf_buffer_ticks=0.25, snipe_window_ms=1000),
        Genome(name="G1-19-Evo-DeepSnipe", bid_fraction=0.65, reserve_mult=1.05, snipe_window_ms=650),
        Genome(name="G1-20-Evo-Balanced", bid_fraction=0.52, reserve_mult=1.10, snipe_window_ms=1200, rating_weight=0.30),
    ]


def to_dict_list(genomes: list[Genome]) -> list[dict]:
    return [asdict(g) for g in genomes]


def gen2_lineup() -> list[Genome]:
    """Match 2 (Improvement 1): 20 distinct bots testing Fast-Auction Jump Bidding,
    Selective Store Filtering, and Working-Capital Reserve tuning against Gen 1 leaders."""
    return [
        # Keep Gen 1 top reference bots for direct comparison
        Genome(name="G2-01-V3-Baseline", family="v3", bid_fraction=0.45),
        Genome(name="G2-02-V4-Baseline", family="v4", bid_fraction=0.45),
        # Diverse Gen 2 jump-bidders and selective store hunters
        Genome(name="G2-03-Jump10-W1300", bid_fraction=0.52, reserve_mult=1.10, snipe_window_ms=1300, jump_bid_ratio=0.10, rating_weight=0.30),
        Genome(name="G2-04-Jump20-W1400", bid_fraction=0.55, reserve_mult=1.05, snipe_window_ms=1400, jump_bid_ratio=0.20, rating_weight=0.35),
        Genome(name="G2-05-Jump30-W1500", bid_fraction=0.60, reserve_mult=1.00, snipe_window_ms=1500, jump_bid_ratio=0.30, rating_weight=0.30),
        Genome(name="G2-06-OpenJump05-Selective30", bid_fraction=0.55, reserve_mult=1.05, snipe_window_ms=1400, open_jump_ratio=0.05, jump_bid_ratio=0.15, selective_floor_quantile=0.30, rating_weight=0.35),
        Genome(name="G2-07-OpenJump10-Selective40", bid_fraction=0.60, reserve_mult=1.00, snipe_window_ms=1500, open_jump_ratio=0.10, jump_bid_ratio=0.20, selective_floor_quantile=0.40, rating_weight=0.35),
        Genome(name="G2-08-OpenJump15-Selective50", bid_fraction=0.65, reserve_mult=0.95, snipe_window_ms=1600, open_jump_ratio=0.15, jump_bid_ratio=0.25, selective_floor_quantile=0.50, rating_weight=0.30),
        Genome(name="G2-09-OpenJump03-Instant", bid_fraction=0.55, reserve_mult=1.05, snipe_window_ms=0, open_jump_ratio=0.03, jump_bid_ratio=0.12, selective_floor_quantile=0.25, rating_weight=0.35),
        Genome(name="G2-10-MonopolyHunter", bid_fraction=0.62, reserve_mult=1.05, snipe_window_ms=1400, open_jump_ratio=0.08, jump_bid_ratio=0.20, monopoly_bid_bonus=1.30, selective_floor_quantile=0.35, rating_weight=0.25),
        Genome(name="G2-11-PatientSniper-Q55", bid_fraction=0.68, reserve_mult=1.00, snipe_window_ms=1200, open_jump_ratio=0.05, jump_bid_ratio=0.25, selective_floor_quantile=0.55, rating_weight=0.35),
        Genome(name="G2-12-AggressiveBid75", bid_fraction=0.75, reserve_mult=0.90, snipe_window_ms=1500, open_jump_ratio=0.12, jump_bid_ratio=0.25, selective_floor_quantile=0.45, rating_weight=0.40),
        Genome(name="G2-13-LeanCash-R085", bid_fraction=0.58, reserve_mult=0.85, snipe_window_ms=1350, open_jump_ratio=0.06, jump_bid_ratio=0.18, selective_floor_quantile=0.35, rating_weight=0.30),
        Genome(name="G2-14-FastSnipe-W1000", bid_fraction=0.58, reserve_mult=1.05, snipe_window_ms=1000, open_jump_ratio=0.08, jump_bid_ratio=0.20, selective_floor_quantile=0.30, rating_weight=0.35),
        Genome(name="G2-15-UltraFast-W1700", bid_fraction=0.56, reserve_mult=1.05, snipe_window_ms=1700, open_jump_ratio=0.04, jump_bid_ratio=0.15, selective_floor_quantile=0.35, rating_weight=0.35),
        Genome(name="G2-16-HighRating55-Jump", bid_fraction=0.55, reserve_mult=1.05, snipe_window_ms=1400, open_jump_ratio=0.05, jump_bid_ratio=0.15, selective_floor_quantile=0.30, rating_weight=0.55),
        Genome(name="G2-17-LowRating15-Jump", bid_fraction=0.55, reserve_mult=1.05, snipe_window_ms=1400, open_jump_ratio=0.05, jump_bid_ratio=0.15, selective_floor_quantile=0.30, rating_weight=0.15),
        Genome(name="G2-18-ZeroRating-Jump", bid_fraction=0.55, reserve_mult=1.05, snipe_window_ms=1400, open_jump_ratio=0.05, jump_bid_ratio=0.15, selective_floor_quantile=0.30, rating_weight=0.0),
        Genome(name="G2-19-V3-Aggressive65", family="v3", bid_fraction=0.65),
        Genome(name="G2-20-ConservativeJump", bid_fraction=0.48, reserve_mult=1.15, snipe_window_ms=1300, open_jump_ratio=0.02, jump_bid_ratio=0.10, selective_floor_quantile=0.20, rating_weight=0.30),
    ]


def gen3_lineup() -> list[Genome]:
    """Match 3 (Improvement 2): 20 distinct bots built on Gen 2 winner (LeanCash-R085) +
    Zero-Stockout Bridge Buffering, Tick-0 Fast-Start Supply, Actual-Price Targets, and Capped Proactive Markups."""
    return [
        # Carry forward Gen 1 & Gen 2 champions as benchmarks
        Genome(name="G3-01-V3-Gen1Champ", family="v3", bid_fraction=0.45),
        Genome(name="G3-02-Gen2Champ-LeanR085", bid_fraction=0.58, reserve_mult=0.85, snipe_window_ms=1350, open_jump_ratio=0.06, jump_bid_ratio=0.18, selective_floor_quantile=0.35, rating_weight=0.30),
        # Diverse Gen 3 supply & fast-start contenders
        Genome(name="G3-03-FastStart-Buf05", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.06, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.50, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-04-FastStart-Buf08", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.06, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.80, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-05-FastStart-Buf10", bid_fraction=0.55, reserve_mult=0.85, snipe_window_ms=1350, jump_bid_ratio=0.08, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.6, max_markup_cap=7, shelf_buffer_ticks=1.00, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-06-FastStart-Buf03", bid_fraction=0.50, reserve_mult=0.95, snipe_window_ms=1250, jump_bid_ratio=0.05, selective_floor_quantile=0.25, proactive_markup=True, markup_aggression=0.4, max_markup_cap=5, shelf_buffer_ticks=0.30, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-07-NoJump-FastStart", bid_fraction=0.48, reserve_mult=0.90, snipe_window_ms=1200, jump_bid_ratio=0.0, selective_floor_quantile=0.25, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.60, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-08-CapMarkup4-Buf07", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.05, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.3, max_markup_cap=4, shelf_buffer_ticks=0.70, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-09-CapMarkup8-Buf07", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.05, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.8, max_markup_cap=8, shelf_buffer_ticks=0.70, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-10-CapMarkup2-Lean", bid_fraction=0.45, reserve_mult=0.85, snipe_window_ms=1300, jump_bid_ratio=0.04, selective_floor_quantile=0.20, proactive_markup=True, markup_aggression=0.2, max_markup_cap=2, shelf_buffer_ticks=0.50, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-11-MonopolySafe-Buf06", bid_fraction=0.56, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.05, monopoly_bid_bonus=1.20, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.60, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-12-HighBid58-Buf06", bid_fraction=0.58, reserve_mult=0.85, snipe_window_ms=1350, jump_bid_ratio=0.10, selective_floor_quantile=0.35, proactive_markup=True, markup_aggression=0.6, max_markup_cap=6, shelf_buffer_ticks=0.60, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-13-LowBid38-Value", bid_fraction=0.38, reserve_mult=0.95, snipe_window_ms=1300, jump_bid_ratio=0.02, selective_floor_quantile=0.15, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.60, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-14-Tick1-Buf07", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.05, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.70, actual_price_target=True, fast_start_supply=False),
        Genome(name="G3-15-StaticTarget-Fast", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.05, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.50, actual_price_target=False, fast_start_supply=True),
        Genome(name="G3-16-HighRating50-Fast", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.05, rating_weight=0.50, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.60, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-17-LowRating15-Fast", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.05, rating_weight=0.15, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.60, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-18-PatientQ45-Fast", bid_fraction=0.54, reserve_mult=0.88, snipe_window_ms=1150, jump_bid_ratio=0.06, selective_floor_quantile=0.45, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.60, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-19-LateSnipe850-Fast", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=850, jump_bid_ratio=0.08, selective_floor_quantile=0.25, proactive_markup=True, markup_aggression=0.6, max_markup_cap=6, shelf_buffer_ticks=0.60, actual_price_target=True, fast_start_supply=True),
        Genome(name="G3-20-Margin94-Fast", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.05, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.70, actual_price_target=True, fast_start_supply=True, margin_threshold=0.94),
    ]


def gen4_lineup() -> list[Genome]:
    """Match 4 (Improvement 3): 20 distinct bots built on Gen 3 winner (FastStart-Buf08) +
    Zone-Aware Monopoly Zero-Rating, Equilibrium Rival Priors, and Refined Auction Discipline."""
    base = dict(
        bid_fraction=0.50,
        reserve_mult=0.88,
        snipe_window_ms=1300,
        jump_bid_ratio=0.05,
        selective_floor_quantile=0.25,
        proactive_markup=True,
        markup_aggression=0.45,
        max_markup_cap=5,
        shelf_buffer_ticks=0.80,
        actual_price_target=True,
        fast_start_supply=True,
        monopoly_zero_rating=True,
        smart_rival_prior=True,
    )
    return [
        # Benchmarks from earlier generations
        Genome(name="G4-01-V3-Gen1Champ", family="v3", bid_fraction=0.45),
        Genome(name="G4-02-Gen3Champ-Buf08", bid_fraction=0.52, reserve_mult=0.90, snipe_window_ms=1300, jump_bid_ratio=0.06, selective_floor_quantile=0.30, proactive_markup=True, markup_aggression=0.5, max_markup_cap=6, shelf_buffer_ticks=0.80, actual_price_target=True, fast_start_supply=True),
        # Gen 4 variants exploring Zone-Aware Rating, Rival Priors, Buffer & Markup Cap
        Genome(**{**base, "name": "G4-03-Balanced-RW30"}),
        Genome(**{**base, "name": "G4-04-NoJump-RW30", "jump_bid_ratio": 0.0}),
        Genome(**{**base, "name": "G4-05-LowRW15-Prior", "rating_weight": 0.15}),
        Genome(**{**base, "name": "G4-06-HighRW45-Prior", "rating_weight": 0.45}),
        Genome(**{**base, "name": "G4-07-ZeroRW-PureMargin", "rating_weight": 0.0}),
        Genome(**{**base, "name": "G4-08-Buf065-Cap4", "shelf_buffer_ticks": 0.65, "max_markup_cap": 4}),
        Genome(**{**base, "name": "G4-09-Buf090-Cap4", "shelf_buffer_ticks": 0.90, "max_markup_cap": 4}),
        Genome(**{**base, "name": "G4-10-Buf080-Cap2", "shelf_buffer_ticks": 0.80, "max_markup_cap": 2, "markup_aggression": 0.25}),
        Genome(**{**base, "name": "G4-11-Buf080-Cap3", "shelf_buffer_ticks": 0.80, "max_markup_cap": 3, "markup_aggression": 0.35}),
        Genome(**{**base, "name": "G4-12-Bid44-Sel20", "bid_fraction": 0.44, "selective_floor_quantile": 0.20}),
        Genome(**{**base, "name": "G4-13-Bid56-Sel35", "bid_fraction": 0.56, "selective_floor_quantile": 0.35}),
        Genome(**{**base, "name": "G4-14-MonopolyBonus125", "monopoly_bid_bonus": 1.25, "bid_fraction": 0.54}),
        Genome(**{**base, "name": "G4-15-Snipe1100-Jump08", "snipe_window_ms": 1100, "jump_bid_ratio": 0.08}),
        Genome(**{**base, "name": "G4-16-Snipe1500-Jump03", "snipe_window_ms": 1500, "jump_bid_ratio": 0.03}),
        Genome(**{**base, "name": "G4-17-LeanRes080-Buf085", "reserve_mult": 0.80, "shelf_buffer_ticks": 0.85}),
        Genome(**{**base, "name": "G4-18-Margin95-Buf080", "margin_threshold": 0.95}),
        Genome(**{**base, "name": "G4-19-NoMonoZero-Prior", "monopoly_zero_rating": False, "smart_rival_prior": True}),
        Genome(**{**base, "name": "G4-20-MonoZero-NoPrior", "monopoly_zero_rating": True, "smart_rival_prior": False}),
    ]

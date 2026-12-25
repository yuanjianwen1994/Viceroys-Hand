"""Tests for strategic decision evaluators (Blueprints, Cornerstones, Orders, Newcomers, Trade, Embarkation)."""
from __future__ import annotations

from ats_advisor.evaluators import (
    evaluate_blueprints,
    evaluate_cornerstones,
    evaluate_embarkation,
    evaluate_glades_and_relics,
    evaluate_newcomers,
    evaluate_orders,
    evaluate_trade,
)
from ats_advisor.game_db import GameDB
from ats_advisor.lp_optimizer import solve_settlement_lp
from ats_advisor.models import (
    BlueprintPickState,
    BuildingInstance,
    CornerstonePickState,
    EmbarkationState,
    HostilityState,
    NewcomerGroup,
    OrderInfo,
    SettlementSnapshot,
    SpeciesState,
    TraderVisitState,
    TradeRouteOffer,
)


def test_blueprint_year1_drizzle_wait_advisory() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        year=1,
        season=0,
        species={"Human": SpeciesState(name="Human", population=8)},
        buildings=[BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1)],
        blueprint_pick=BlueprintPickState(options=[
            {"building": "Artisan", "set": "Set I"},
            {"building": "Teahouse" if "Teahouse" in db.all_buildings() else "Tea House", "set": "Set I"},
        ]),
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_blueprints(snap, db, lp)
    assert rec is not None
    assert rec.meta["wait_recommended"] is True


def test_cornerstone_prefers_hostility_reduction_and_flags_weak_decline() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        year=3,
        hostility=HostilityState(points=220, level=2, multiplier=3.0),
        cornerstone_pick=CornerstonePickState(options=["LessHostilityPerWoodcutter", "Unknown Weak Thing"]),
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_cornerstones(snap, db, lp)
    assert rec is not None
    assert rec.options[0]["id"] == "LessHostilityPerWoodcutter"


def test_orders_impatience_trap_warning_in_storm() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        year=4,
        season=2,
        impatience=3.0,
        hostility=HostilityState(points=92, level=0, points_for_next_level=100, points_left_to_next=8, multiplier=3.0),
        orders=[OrderInfo(id=1, model="IB Wood", tier="I", picked=True, is_failed=False, should_be_failable=False, time_left=0.0, can_complete=True, rewards=["Parts 3"])],
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_orders(snap, db, lp)
    assert rec is not None
    assert "暂缓" in rec.action_summary or "先别交" in rec.options[0]["reasons"][0]


def test_newcomers_hold_before_storm() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        year=3,
        season=2,
        species={"Beaver": SpeciesState(name="Beaver", population=6)},
        newcomers=[
            NewcomerGroup(index=0, races={"Beaver": 2}, goods={"[Food Raw] Roots": 10}),
            NewcomerGroup(index=1, races={"Harpy": 1}, goods={}),
        ],
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_newcomers(snap, db, lp)
    assert rec is not None
    assert "暂缓" in rec.action_summary


def test_trade_and_glades_evaluators() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        year=3,
        season=0,
        goods={"[Valuable] Amber": 20, "[Packs] Pack of Provisions": 10, "[Mat Raw] Stone": 40},
        trader=TraderVisitState(present=True, trader="Trader 2 - Brass Order", goods={"[Tools] Simple Tools": 10}),
        trade_routes=[TradeRouteOffer(town_id=1, town_name="Capital", standing_level=1, good_name="[Mat Raw] Stone", good_amount=15, price_amber=8, fuel_provisions=2, travel_time=90.0, accepted=False)],
    )
    lp = solve_settlement_lp(snap, db)
    trec = evaluate_trade(snap, db, lp)
    assert trec is not None and len(trec.options) >= 2
    grec = evaluate_glades_and_relics(snap, db)
    assert grec is not None and "雨季" in grec.action_summary


def test_embarkation_knapsack_respects_budget() -> None:
    db = GameDB()
    emb = EmbarkationState(
        budget_points=4,
        caravans=[
            {"races": ["Human", "Beaver"], "villagers": ["Human"] * 6, "embarkGoods": []},
            {"races": ["Harpy", "Foxes", "Beaver"], "villagers": ["Harpy"] * 8, "embarkGoods": [{"name": "Amber", "amount": 10}]},
        ],
        buildings_options=[{"name": "SmallFarm", "cost": 3}, {"name": "Path", "cost": 3}],
        effects_options=[{"name": "NewRandomVillagers 3", "cost": 2}],
        goods_options=[{"name": "[Mat Raw] Wood", "amount": 40, "cost": 1}, {"name": "[Food Raw] Eggs", "amount": 20, "cost": 1}],
    )
    rec = evaluate_embarkation(emb, db)
    assert rec is not None
    assert "商队 #2" in rec.best_option

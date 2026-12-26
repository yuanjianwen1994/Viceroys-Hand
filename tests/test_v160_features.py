"""Tests for v1.6.0 features: unsellable/trader-desired filtering, archetype tags, construction advisor & node byproducts."""
from __future__ import annotations

from ats_advisor.advisor import AdvisorEngine
from ats_advisor.evaluators import (
    evaluate_blueprints,
    evaluate_construction,
    evaluate_cornerstones,
    evaluate_trade,
)
from ats_advisor.game_db import GameDB
from ats_advisor.lp_optimizer import available_deposit_goods, solve_settlement_lp
from ats_advisor.mechanics import build_settlement_context, compute_strategic_reserves
from ats_advisor.models import (
    BlueprintPickState,
    BuildingInstance,
    CornerstonePickState,
    GladeInfo,
    SettlementSnapshot,
    SpeciesState,
    TraderVisitState,
)


def test_trader_never_recommends_selling_purging_fire_or_undesired_goods() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        biome="Royal Woodlands",
        prestige=2,
        year=3,
        species={"Human": SpeciesState(name="Human", population=8)},
        goods={
            "[Valuable] Amber": 5,
            "Blight Fuel": 50,
            "Purging Fire": 50,
            "[Water] Drizzle Water": 50,
            "[Mat Raw] Stone": 60,     # Not in trader desired_goods below
            "[Packs] Pack of Trade Goods": 12,  # In desired_goods -> only sellable item
        },
        trader=TraderVisitState(
            present=True,
            trader="Trader 1 - Zhorg",
            goods={"[Tools] Simple Tools": 8},
            desired_goods=["[Packs] Pack of Trade Goods", "[Mat Raw] Clay"],
        ),
    )
    lp = solve_settlement_lp(snap, db)
    reserves = compute_strategic_reserves(snap, db, lp)
    assert reserves["Blight Fuel"]["hard_locked"] is True
    assert reserves["Purging Fire"]["hard_locked"] is True
    assert reserves["[Water] Drizzle Water"]["hard_locked"] is True

    rec = evaluate_trade(snap, db, lp)
    assert rec is not None
    sold_ids = {o["id"] for o in rec.options if o.get("kind") in ("trader_sell", "trader_combo")}
    assert "sell:Blight Fuel" not in sold_ids and "combo:Blight Fuel" not in sold_ids
    assert "sell:Purging Fire" not in sold_ids and "combo:Purging Fire" not in sold_ids
    assert "sell:[Water] Drizzle Water" not in sold_ids
    assert "sell:[Mat Raw] Stone" not in sold_ids and "combo:[Mat Raw] Stone" not in sold_ids
    assert any("Trade Goods" in i for i in sold_ids)


def test_archetype_labeled_decisions_show_per_archetype_picks() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        biome="Royal Woodlands",
        year=3,
        species={
            "Human": SpeciesState(name="Human", population=6),
            "Harpy": SpeciesState(name="Harpy", population=6),
        },
        buildings=[BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1)],
        blueprint_pick=BlueprintPickState(options=[
            {"building": "Guild House", "set": "Set I"},
            {"building": "Toolshop", "set": "Set I"},
            {"building": "Kiln", "set": "Set I"},
        ]),
        cornerstone_pick=CornerstonePickState(
            options=["CS_Trade", "CS_Tools"],
            option_details={
                "CS_Trade": {"id": "CS_Trade", "displayName": "Trade Hub", "description": "+3 Amber per trade route"},
                "CS_Tools": {"id": "CS_Tools", "displayName": "Explorer Tools", "description": "+2 Simple Tools per glade opened"},
            },
        ),
    )
    lp = solve_settlement_lp(snap, db)
    bp_rec = evaluate_blueprints(snap, db, lp)
    assert bp_rec is not None
    assert bp_rec.meta.get("archetype_picks")
    assert bp_rec.meta.get("archetype_summary")
    assert any(o.get("archetype_tags") for o in bp_rec.options)

    cs_rec = evaluate_cornerstones(snap, db, lp)
    assert cs_rec is not None
    assert cs_rec.meta.get("archetype_picks")
    assert cs_rec.meta.get("archetype_summary")
    assert any(o.get("archetype_tags") for o in cs_rec.options if not o.get("is_decline"))


def test_construction_advisor_recommends_unlocked_unbuilt_buildings_and_skips_under_construction() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        biome="Royal Woodlands",
        year=2,
        species={
            "Human": SpeciesState(name="Human", population=6),
            "Beaver": SpeciesState(name="Beaver", population=5),
        },
        goods={
            "[Mat Processed] Planks": 20,
            "[Mat Processed] Bricks": 15,
            "[Mat Processed] Fabric": 15,
            "[Mat Raw] Wood": 60,
        },
        buildings=[
            BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1),
            BuildingInstance(id=2, model="Woodcutters Camp", category="camp", workplaces=3),
            BuildingInstance(id=3, model="Woodcutters Camp", category="camp", workplaces=3),
        ],
        unlocked_buildings=[
            "Kiln",
            "Bakery",
            "Trading Post",
            "Mine",  # No ore discovered -> gated out!
        ],
        under_construction=["Trading Post"],  # Already queued in game -> should be skipped!
    )
    rep = AdvisorEngine(db).analyze(snap)
    build_decs = [d for d in rep.decisions if d.category == "construction"]
    assert len(build_decs) == 1
    bd = build_decs[0]
    ids = {o["id"] for o in bd.options}
    assert "Trading Post" not in ids
    assert "Mine" not in ids
    assert "Kiln" in ids or "Bakery" in ids
    assert any(o.get("ready") for o in bd.options)
    assert any(a.code == "BUILD_RECOMMEND" for a in rep.alerts)


def test_node_byproducts_included_in_map_resources_lp_and_effect_scoring() -> None:
    db = GameDB()
    # Royal Woodlands Clay deposit yields Reeds as a secondary byproduct
    snap_rw = SettlementSnapshot(
        biome="Royal Woodlands",
        year=2,
        species={"Human": SpeciesState(name="Human", population=8)},
        discovered_glades=[GladeInfo(model="Glade 1", danger_level=1, deposits=["Clay Deposit"])],
        cornerstone_pick=CornerstonePickState(
            options=["CS_ReedsByprod", "CS_SaltDead"],
            option_details={
                "CS_ReedsByprod": {
                    "id": "CS_ReedsByprod",
                    "displayName": "Reed Baskets",
                    "description": "Reeds gathering yield +1",
                    "effectRole": "raw_prod_bonus",
                    "targetGoods": ["[Mat Raw] Reeds"],
                    "isPositive": True,
                },
                "CS_SaltDead": {
                    "id": "CS_SaltDead",
                    "displayName": "Salt Miners",
                    "description": "Salt gathering speed +50% and +1 yield",
                    "effectRole": "raw_prod_bonus",
                    "targetGoods": ["[Mat Raw] Salt"],
                    "isPositive": True,
                },
            },
        ),
    )
    avail = available_deposit_goods(snap_rw, db)
    assert "[Mat Raw] Clay" in avail
    assert "[Mat Raw] Reeds" in avail

    lp = solve_settlement_lp(snap_rw, db)
    ctx = build_settlement_context(snap_rw, db, lp)
    assert "[Mat Raw] Reeds" in ctx["discovered_byproduct_goods"]
    assert "[Mat Raw] Reeds" in ctx["map_available_raw_goods"]

    rec = evaluate_cornerstones(snap_rw, db, lp, ctx=ctx)
    assert rec is not None
    by_id = {o["id"]: o for o in rec.options}
    assert by_id["CS_ReedsByprod"]["score"] > by_id["CS_SaltDead"]["score"] + 6.0
    assert any("副产品" in r for r in by_id["CS_ReedsByprod"]["reasons"])
    assert any("缺乏" in r for r in by_id["CS_SaltDead"]["reasons"])

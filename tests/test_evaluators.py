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
from ats_advisor.mechanics import compute_strategic_reserves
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


def test_a20_early_game_blocks_selling_core_and_survival_goods() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        biome="Royal Woodlands",
        prestige=20,
        year=1,
        season=0,
        species={"Human": SpeciesState(name="Human", population=5), "Harpy": SpeciesState(name="Harpy", population=4)},
        goods={
            "[Valuable] Amber": 0,
            "[Mat Processed] Parts": 25,
            "[Mat Processed] Wildfire Essence": 4,
            "[Tools] Simple Tools": 16,
            "[Crafting] Coal": 20,
            "[Food Raw] Eggs": 30,
            "[Mat Raw] Clay": 30,
        },
        trader=TraderVisitState(
            present=True,
            trader="Trader 1 - Zhorg",
            goods={"[Mat Raw] Wood": 40},
        ),
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_trade(snap, db, lp)
    assert rec is not None
    sells = [o for o in rec.options if o.get("kind") in ("trader_sell", "trader_combo")]
    assert len(sells) == 0
    assert rec.options[0]["kind"] == "hold_assets"
    assert "P20" in rec.options[0]["reasons"][0]


def test_a20_2ply_combo_uses_trade_packs_to_buy_high_roi_perk_not_parts() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        biome="Royal Woodlands",
        prestige=20,
        year=3,
        season=1,
        hostility=HostilityState(points=240, level=2, multiplier=3.0),
        species={"Human": SpeciesState(name="Human", population=6), "Beaver": SpeciesState(name="Beaver", population=5)},
        goods={
            "[Valuable] Amber": 4,
            "[Mat Processed] Parts": 22,
            "[Packs] Pack of Trade Goods": 10,
            "[Food Raw] Eggs": 40,
            "[Mat Raw] Wood": 60,
        },
        trader=TraderVisitState(
            present=True,
            trader="Trader 3 - Sahilda",
            offered_effects=[{"name": "LessHostilityPerWoodcutter", "price": 14}],
        ),
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_trade(snap, db, lp)
    assert rec is not None
    combos = [o for o in rec.options if o.get("kind") == "trader_combo"]
    assert len(combos) >= 1
    assert "Pack of Trade Goods" in combos[0]["id"]
    assert all("Parts" not in o["id"] for o in rec.options if o.get("kind") in ("trader_sell", "trader_combo"))


def test_biome_scarcity_adjusts_coal_and_stone_reserves() -> None:
    db = GameDB()
    rocky = SettlementSnapshot(
        biome="Rocky Ravine",
        prestige=20,
        year=2,
        species={"Human": SpeciesState(name="Human", population=6)},
        goods={"[Crafting] Coal": 22, "[Mat Raw] Wood": 20, "[Food Raw] Roots": 40},
    )
    ashen = SettlementSnapshot(
        biome="Ashen Thicket",
        prestige=0,
        year=2,
        species={"Human": SpeciesState(name="Human", population=6)},
        goods={"[Crafting] Coal": 70, "[Mat Raw] Wood": 120, "[Food Raw] Roots": 80},
    )
    r_rocky = compute_strategic_reserves(rocky, db)
    r_ashen = compute_strategic_reserves(ashen, db)
    assert r_rocky["[Crafting] Coal"]["sellable_surplus"] == 0
    assert r_ashen["[Crafting] Coal"]["sellable_surplus"] > 0


def test_trade_route_blocks_starvation_and_prioritizes_safe_route_at_p20() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        biome="Royal Woodlands",
        prestige=20,
        year=2,
        species={"Human": SpeciesState(name="Human", population=6), "Foxes": SpeciesState(name="Foxes", population=4)},
        goods={
            "[Valuable] Amber": 2,
            "[Packs] Pack of Provisions": 10,
            "[Packs] Pack of Crops": 8,
            "[Food Raw] Eggs": 18,
        },
        trade_routes=[
            TradeRouteOffer(town_id=1, town_name="T1", standing_level=0, good_name="[Food Raw] Eggs", good_amount=15, price_amber=9, fuel_provisions=1, travel_time=90.0, accepted=False),
            TradeRouteOffer(town_id=2, town_name="T2", standing_level=1, good_name="[Packs] Pack of Crops", good_amount=5, price_amber=10, fuel_provisions=2, travel_time=90.0, accepted=False),
        ],
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_trade(snap, db, lp)
    assert rec is not None
    assert "Pack of Crops" in rec.options[0]["id"]
    assert rec.options[0]["ready"] is True
    eggs_opt = next(o for o in rec.options if "Eggs" in o["id"])
    assert eggs_opt["ready"] is False
    assert "战略保留线" in " ".join(eggs_opt["reasons"])


def test_blueprint_penalizes_expensive_workshop_below_kiln_carpenter_lumbermill() -> None:
    db = GameDB()
    for p in (0, 20):
        snap = SettlementSnapshot(
            biome="Royal Woodlands",
            prestige=p,
            year=1,
            season=0,
            species={
                "Human": SpeciesState(name="Human", population=3),
                "Harpy": SpeciesState(name="Harpy", population=4),
                "Beaver": SpeciesState(name="Beaver", population=3),
            },
            goods={
                "[Mat Raw] Wood": 30,
                "[Food Raw] Eggs": 30,
                "[Mat Raw] Clay": 20,
                "[Mat Raw] Plant Fiber": 20,
            },
            buildings=[
                BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1),
                BuildingInstance(id=2, model="Woodcutters Camp", category="camp", workplaces=3),
                BuildingInstance(id=3, model="Crude Workstation", category="workshop", workplaces=2),
            ],
            blueprint_pick=BlueprintPickState(
                options=[
                    {"building": "Workshop"},
                    {"building": "Lumbermill"},
                    {"building": "Carpenter"},
                    {"building": "Kiln"},
                    {"building": "Clothier"},
                ]
            ),
        )
        lp = solve_settlement_lp(snap, db)
        rec = evaluate_blueprints(snap, db, lp)
        assert rec is not None
        by_id = {o["id"]: o for o in rec.options}
        assert by_id["Workshop"]["score"] < by_id["Lumbermill"]["score"]
        assert by_id["Workshop"]["score"] < by_id["Carpenter"]["score"]
        assert by_id["Workshop"]["score"] < by_id["Kiln"]["score"]
        if p == 20:
            assert by_id["Workshop"]["score"] < 5.0
            assert by_id["Workshop"]["cost_penalty"] > 7.45


def test_newcomers_encourages_healthy_growth_at_16_pop() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        prestige=20,
        year=3,
        season=0,
        hostility=HostilityState(points=150, level=1, multiplier=3.0),
        species={
            "Human": SpeciesState(name="Human", population=8),
            "Harpy": SpeciesState(name="Harpy", population=8),
        },
        goods={"[Food Raw] Roots": 80, "[Food Processed] Jerky": 20},
        buildings=[
            BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1),
            BuildingInstance(id=2, model="Woodcutters Camp", category="camp", workplaces=3, assigned_workers=3),
            BuildingInstance(id=3, model="Smokehouse", category="workshop", workplaces=2, assigned_workers=2),
        ],
        newcomers=[
            NewcomerGroup(index=0, races={"Harpy": 3, "Human": 1}, goods={"[Food Raw] Roots": 10}),
            NewcomerGroup(index=1, races={"Beaver": 2}, goods={}),
        ],
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_newcomers(snap, db, lp)
    assert rec is not None
    assert rec.options[0]["score"] > 10.0
    assert "推荐接收" in rec.action_summary


def test_trader_buy_recommends_tools_resolve_push_and_workshop_inputs() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        prestige=12,
        year=4,
        season=0,
        reputation=8.0,
        species={
            "Harpy": SpeciesState(name="Harpy", population=6, current_resolve=12.0, target_resolve=12.0),
            "Beaver": SpeciesState(name="Beaver", population=5, current_resolve=14.0, target_resolve=14.0),
        },
        goods={"[Valuable] Amber": 35, "[Food Raw] Roots": 80, "[Mat Raw] Wood": 80},
        buildings=[
            BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1),
            BuildingInstance(id=2, model="Bakery", category="workshop", workplaces=2, assigned_workers=2),
        ],
        trader=TraderVisitState(
            present=True,
            trader="Trader 2 - Brass Order",
            goods={
                "[Tools] Simple Tools": 10,
                "[Needs] Coats": 20,
                "[Crafting] Flour": 25,
            },
            offered_effects=[{"name": "LessHostilityPerWoodcutter", "price": 14}],
        ),
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_trade(snap, db, lp)
    assert rec is not None
    buy_ids = {o["id"]: o for o in rec.options if o.get("kind") == "trader_buy"}
    assert "buy_perk:LessHostilityPerWoodcutter" in buy_ids
    assert "buy:[Tools] Simple Tools" in buy_ids
    assert "buy:[Needs] Coats" in buy_ids
    assert "buy:[Crafting] Flour" in buy_ids
    assert "冲声望" in buy_ids["buy:[Needs] Coats"]["label"]
    assert "推荐买入" in rec.action_summary

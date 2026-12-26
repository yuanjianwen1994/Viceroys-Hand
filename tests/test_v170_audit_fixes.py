"""Regression tests for v1.7.0 audit fixes against real live Unity DB IDs & P20 meta rules."""
from __future__ import annotations

import json
import pathlib

import pytest

from ats_advisor.evaluators import (
    evaluate_blueprints,
    evaluate_cornerstones,
    evaluate_embarkation,
    evaluate_orders,
)
from ats_advisor.game_db import GameDB
from ats_advisor.lp_optimizer import solve_settlement_lp
from ats_advisor.mechanics import (
    blightrot_storm_forecast,
    compute_strategic_reserves,
    prestige_modifiers,
    project_species_resolve,
)
from ats_advisor.models import (
    BlueprintPickState,
    BuildingInstance,
    CornerstonePickState,
    EmbarkationState,
    GladeInfo,
    HostilityState,
    OrderInfo,
    SettlementSnapshot,
    SpeciesState,
)
from ats_advisor.storm_solver import solve_storm_and_micro
from ats_advisor.telemetry import parse_live_dto


def test_prestige_off_by_one_healed_in_db_and_live_dto() -> None:
    db = GameDB()
    assert db.get_difficulty("1 Hard")["prestige"] == 0
    assert db.get_difficulty("4 Ascension I")["prestige"] == 1
    assert db.get_difficulty("13 Ascension X")["prestige"] == 10
    assert db.get_difficulty("22 Ascension XIX")["prestige"] == 19
    assert db.get_difficulty("23 Ascension XX")["prestige"] == 20
    assert db.get_difficulty("23 Ascension XX")["hostilityMultiplier"] == pytest.approx(3.0)

    # Simulate stale v1.6.0 bridge payload reporting prestige=19 on Ascension XX
    dto = {
        "mode": "settlement",
        "timestamp": 1000,
        "conditions": {
            "biomeName": "Royal Woodlands",
            "difficulty": "23 Ascension XX",
            "prestige": 19,
            "reputationToWin": 18,
            "reputationPenaltyToLoose": 14,
        },
        "calendar": {"year": 3, "season": 1, "timeTillNextSeasonChange": 60},
        "objectives": {"reputation": 4, "reputationPenalty": 2},
        "hostility": {"points": 200, "level": 2, "multiplier": 3.0},
        "blight": {"activeCysts": 10, "freeCysts": 10, "cystsActive": True},
        "goods": {"Blight Fuel": 25, "[Mat Processed] Pipe": 12, "[Mat Raw] Wood": 50},
        "buildings": {
            "hearths": [{"id": 1, "model": "Small Hearth", "workers": [1]}],
            "blightPosts": [{"id": 2, "model": "Blight Post", "workers": [1, 2, 3]}],
        },
        "species": {"Human": {"population": 10, "currentResolve": 15, "targetResolve": 15, "minResolveForReputation": 30}},
    }
    snap = parse_live_dto(dto, db)
    assert snap.prestige == 20
    assert snap.blight.purging_fire_stock == 25

    fc = blightrot_storm_forecast(snap)
    assert fc["danger"] is False

    reserves = compute_strategic_reserves(snap, db)
    assert reserves["[Mat Processed] Pipe"]["reserve"] >= 6
    assert reserves["[Mat Processed] Pipe"]["sellable_surplus"] < 12


def test_prestige_8_11_18_modifiers_and_blight_fighter_danger() -> None:
    m8 = prestige_modifiers(8)
    assert m8["service_consumption_mult"] == pytest.approx(1.5)
    assert m8["fuel_burn_mult"] == pytest.approx(1.0)

    m11 = prestige_modifiers(11)
    assert m11["blight_cyst_spawn_mult"] == pytest.approx(2.0)
    assert m11["blight_corruption_mult"] == pytest.approx(1.5)

    m18 = prestige_modifiers(18)
    assert m18["sacrifice_burn_mult"] == pytest.approx(1.35)

    # Even with plenty of Blight Fuel, 0 assigned Blight Fighters with 10 cysts is still danger
    snap = SettlementSnapshot(
        prestige=11,
        season=2,
        buildings=[BuildingInstance(id=1, model="Blight Post", category="blight_post", workplaces=3, assigned_workers=0)],
    )
    snap.blight.active_cysts = 10
    snap.blight.purging_fire_stock = 20
    assert blightrot_storm_forecast(snap)["danger"] is True


def test_storm_hostility_minus6_favoring_minus5_and_sacrifice_wood_coal_only() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        biome="Royal Woodlands",
        difficulty="23 Ascension XX",
        prestige=20,
        year=3,
        season=0,  # Drizzle
        hostility=HostilityState(points=220, level=2, multiplier=3.0),
        species={
            "Human": SpeciesState(name="Human", population=6, current_resolve=12.0, target_resolve=12.0),
            "Beaver": SpeciesState(name="Beaver", population=5, current_resolve=12.0, target_resolve=12.0),
        },
        buildings=[BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1)],
    )
    # Drizzle -> Storm at same L2 hostility drops -4/lvl (Looming Darkness), so 12 -> 4
    proj_storm = project_species_resolve(snap, db, season=2, hostility_level_override=2, favor_race="Human")
    assert proj_storm["Human"] == pytest.approx(9.0)   # 12 - 8 + 5
    assert proj_storm["Beaver"] == pytest.approx(-1.0) # 12 - 8 - 5 (Negligence is -5, not -2!)

    # Storm sacrifice MUST pick Coal or Wood, NEVER Sea Marrow or Oil
    snap_sac = SettlementSnapshot(
        biome="Royal Woodlands",
        difficulty="23 Ascension XX",
        prestige=20,
        year=3,
        season=2,
        hostility=HostilityState(points=320, level=3, multiplier=3.0),
        species={"Harpy": SpeciesState(name="Harpy", population=6, current_resolve=-10.0, target_resolve=-10.0)},
        goods={"[Crafting] Sea Marrow": 30, "[Crafting] Oil": 30, "[Crafting] Coal": 30, "[Mat Raw] Wood": 100},
        buildings=[BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1)],
    )
    micro = solve_storm_and_micro(snap_sac, db)
    assert micro["sacrifice_plan"] is not None
    assert micro["sacrifice_plan"]["fuel"] in ("[Crafting] Coal", "[Mat Raw] Wood")
    assert micro["firekeeper_advice"] is not None


def test_marshlands_never_recommends_farms_and_y1_wait_and_reroll_work() -> None:
    db = GameDB()
    # Marshlands blueprint draft must not recommend Farms over Kiln/Lumbermill/Guild House
    snap_ml = SettlementSnapshot(
        biome="The Marshlands",
        difficulty="23 Ascension XX",
        prestige=20,
        year=2,
        season=0,
        species={
            "Human": SpeciesState(name="Human", population=5),
            "Harpy": SpeciesState(name="Harpy", population=5),
        },
        goods={"[Mat Raw] Wood": 20, "[Food Raw] Meat": 10, "[Mat Processed] Planks": 6, "[Mat Processed] Bricks": 6},
        buildings=[
            BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1),
            BuildingInstance(id=2, model="Woodcutters Camp", category="camp", workplaces=3, assigned_workers=3),
        ],
        blueprint_pick=BlueprintPickState(options=[
            {"building": "SmallFarm"},
            {"building": "Plantation"},
            {"building": "Kiln"},
            {"building": "Lumbermill"},
            {"building": "Guild House"},
        ]),
    )
    lp_ml = solve_settlement_lp(snap_ml, db)
    bp_ml = evaluate_blueprints(snap_ml, db, lp_ml)
    assert bp_ml is not None
    assert bp_ml.options[0]["id"] in ("Kiln", "Lumbermill", "Guild House")
    by_id = {o["id"]: o for o in bp_ml.options}
    assert by_id["SmallFarm"]["score"] < 0.0
    assert by_id["Plantation"]["score"] < 0.0

    # Ranch & Greenhouse must NOT receive false "仅产基础建材" penalty
    snap_rw = SettlementSnapshot(
        biome="Royal Woodlands",
        prestige=20,
        year=1,
        season=0,
        species={"Human": SpeciesState(name="Human", population=6)},
        goods={"[Valuable] Amber": 15, "[Mat Raw] Wood": 30, "[Food Raw] Roots": 25},
        buildings=[BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1)],
        discovered_glades=[GladeInfo(model="Available Field Resources", danger_level=0, deposits=["Roots Deposit"])],
        blueprint_pick=BlueprintPickState(
            options=[{"building": "Ranch"}, {"building": "Greenhouse Workshop"}, {"building": "Clay Pit Workshop"}],
            rerolls_left=0,
            rerolls_used=0,
        ),
    )
    lp_rw = solve_settlement_lp(snap_rw, db)
    bp_rw = evaluate_blueprints(snap_rw, db, lp_rw)
    assert bp_rw is not None
    assert bp_rw.meta["wait_recommended"] is True  # Synthetic Available Field Resources must not block Y1 wait!
    for opt in bp_rw.options:
        assert not any("仅产基础建材" in r for r in opt["reasons"])

    # Paid reroll note triggers when rerolls_used=0, amber >= 10, and best score < 4.5
    snap_weak = SettlementSnapshot(
        biome="Royal Woodlands",
        prestige=20,
        year=3,
        season=1,
        species={"Human": SpeciesState(name="Human", population=6)},
        goods={"[Valuable] Amber": 15, "[Mat Raw] Wood": 60, "[Food Raw] Roots": 60},
        buildings=[BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1)],
        blueprint_pick=BlueprintPickState(
            options=[{"building": "Brickyard"}, {"building": "Weaver"}],
            rerolls_left=0,
            rerolls_used=0,
        ),
    )
    lp_w = solve_settlement_lp(snap_weak, db)
    bp_w = evaluate_blueprints(snap_weak, db, lp_w)
    assert bp_w is not None
    assert "重随" in bp_w.action_summary


def test_cornerstones_live_db_clause_splitting_and_p20_meta_sanity() -> None:
    db = GameDB()
    live = json.loads((pathlib.Path(__file__).resolve().parent.parent / "data" / "game_db_live.json").read_text(encoding="utf-8"))
    effs = live["effects"]

    snap = SettlementSnapshot(
        biome="Royal Woodlands",
        difficulty="23 Ascension XX",
        prestige=20,
        year=2,
        season=0,
        hostility=HostilityState(points=180, level=1, multiplier=3.0),
        species={
            "Human": SpeciesState(name="Human", population=5, current_resolve=15, target_resolve=15),
            "Beaver": SpeciesState(name="Beaver", population=5, current_resolve=12, target_resolve=12),
            "Harpy": SpeciesState(name="Harpy", population=4, current_resolve=10, target_resolve=10),
        },
        goods={"[Valuable] Amber": 10, "[Mat Raw] Wood": 40, "[Food Raw] Roots": 30},
        buildings=[
            BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1),
            BuildingInstance(id=2, model="Woodcutters Camp", category="camp", workplaces=3, assigned_workers=3),
        ],
        cornerstone_pick=CornerstonePickState(
            options=[
                "Hidden From The Queen",
                "LessHostilityPerWoodcutter 8",
                "LessHostilityPerWoodcutter",
                "Woodcutters Camp +100",
                "Woodcutters Camp +50",
                "Royal Guard Training",
                "ModifierEffect_TradeBlock",
            ],
            option_details={k: effs[k] for k in (
                "Hidden From The Queen",
                "LessHostilityPerWoodcutter 8",
                "LessHostilityPerWoodcutter",
                "Woodcutters Camp +100",
                "Woodcutters Camp +50",
                "Royal Guard Training",
                "ModifierEffect_TradeBlock",
            ) if k in effs},
            decline_payoff_amount=10,
        ),
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_cornerstones(snap, db, lp)
    assert rec is not None
    by_id = {o["id"]: o for o in rec.options}

    # Hidden From The Queen (S-tier P20) must beat +10 Amber decline
    assert by_id["Hidden From The Queen"]["score"] > by_id["__decline__"]["score"]
    # Higher tier magnitude must outscore lower tier
    assert by_id["LessHostilityPerWoodcutter 8"]["score"] > by_id["LessHostilityPerWoodcutter"]["score"]
    assert by_id["Woodcutters Camp +100"]["score"] > by_id["Woodcutters Camp +50"]["score"]
    # Woodcutters Camp +100 must NOT falsely match [Tools] Simple Tools
    assert not any("工具 (Tools)" in r for r in by_id["Woodcutters Camp +100"]["reasons"])
    # Royal Guard Training (Brawling/Bloodthirst not needed by Human/Beaver/Harpy) & TradeBlock lose to decline
    assert by_id["Royal Guard Training"]["score"] < by_id["__decline__"]["score"]
    assert by_id["ModifierEffect_TradeBlock"]["score"] < 0.0


def test_multi_complex_food_binge_lock_and_marshlands_embarkation() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        year=3,
        season=0,
        species={"Harpy": SpeciesState(name="Harpy", population=6, current_resolve=9.0, target_resolve=9.0)},
        goods={"[Food Processed] Jerky": 30, "[Food Processed] Paste": 15, "[Food Raw] Roots": 80},
        buildings=[
            BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1),
            BuildingInstance(id=2, model="Smokehouse", category="workshop", workplaces=2, assigned_workers=2, active_recipes=["Jerky"]),
            BuildingInstance(id=3, model="Field Kitchen", category="workshop", workplaces=2, assigned_workers=2, active_recipes=["Paste"]),
        ],
        consumption_permits={"Harpy": {"[Food Processed] Jerky": True, "[Food Processed] Paste": True}},
    )
    res = solve_storm_and_micro(snap, db)
    locks = [c["good"] for c in res["consumption_advice"] if c["action"] == "LOCK"]
    assert "[Food Processed] Paste" in locks
    assert "[Food Processed] Jerky" not in locks

    emb = EmbarkationState(
        budget_points=4,
        biome="The Marshlands",
        caravans=[{"races": ["Lizard", "Foxes"], "villagers": ["Lizard"] * 7, "embarkGoods": [{"name": "Amber", "amount": 10}]}],
        buildings_options=[{"name": "SmallFarm", "cost": 3}, {"name": "Plantation", "cost": 3}],
        goods_options=[{"name": "[Mat Raw] Wood", "amount": 40, "cost": 1}, {"name": "[Valuable] Amber", "amount": 28, "cost": 2}, {"name": "[Crafting] Coal", "amount": 30, "cost": 2}],
    )
    erec = evaluate_embarkation(emb, db)
    assert erec is not None
    picked_ids = {o["id"] for o in erec.options if o["id"] not in ("caravan_1",)}
    assert "SmallFarm" not in picked_ids and "Plantation" not in picked_ids

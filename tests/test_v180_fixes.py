"""Tests for v1.8.0 fixes: deposit size matching, world-map caravan accuracy, and Smoldering City upgrades."""
from __future__ import annotations

from ats_advisor.advisor import AdvisorEngine
from ats_advisor.evaluators import (
    evaluate_blueprints,
    evaluate_capital_upgrades,
    evaluate_construction,
    evaluate_embarkation,
)
from ats_advisor.game_db import GameDB
from ats_advisor.lp_optimizer import solve_settlement_lp
from ats_advisor.mechanics import fuel_runway_seconds
from ats_advisor.models import (
    BlueprintPickState,
    BuildingInstance,
    CapitalMetaState,
    GladeInfo,
    SettlementSnapshot,
    SpeciesState,
)
from ats_advisor.storm_solver import solve_storm_and_micro
from ats_advisor.telemetry import parse_capital_meta, parse_embarkation


def _base_snap(**kwargs) -> SettlementSnapshot:
    defaults = dict(
        biome="Royal Woodlands",
        difficulty="Prestige 5",
        prestige=5,
        year=2,
        season=0,
        species={
            "Human": SpeciesState(name="Human", population=4, idle=4, current_resolve=12.0, target_resolve=12.0),
            "Harpy": SpeciesState(name="Harpy", population=4, idle=4, current_resolve=10.0, target_resolve=10.0),
        },
        goods={"[Mat Raw] Wood": 40, "[Mat Raw] Food": 0, "[Food Raw] Berries": 10, "[Mat Processed] Parts": 6, "[Mat Processed] Planks": 8},
        buildings=[BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1)],
    )
    defaults.update(kwargs)
    return SettlementSnapshot(**defaults)


def test_large_only_deposits_never_recommend_primitive_camps() -> None:
    db = GameDB()
    snap = _base_snap(
        discovered_glades=[
            GladeInfo(
                model="Available Field Resources",
                danger_level=0,
                deposits=["Universal Node Dewberries - Big", "Wood Node Moss Broccoli - Big"],
                lakes=["Lake - Scales - Big"],
            ),
        ],
        unlocked_buildings=[
            "Primitive Herbalist's Camp",
            "Primitive Forager's Camp",
            "Primitive Fishing Hut",
            "Herbalist's Camp",
        ],
    )
    lp = solve_settlement_lp(snap, db)
    rec_c = evaluate_construction(snap, db, lp)
    assert rec_c is not None
    ids = {o["id"] for o in rec_c.options}
    assert "Primitive Herbalist's Camp" not in ids
    assert "Primitive Forager's Camp" not in ids
    assert "Primitive Fishing Hut" not in ids
    assert "Herbalist's Camp" in ids

    # LP must NOT assign workers to a built Primitive Herbalist's Camp on a Large-only Dewberries node
    snap_built_prim = _base_snap(
        discovered_glades=snap.discovered_glades,
        buildings=[
            BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1),
            BuildingInstance(id=2, model="Primitive Herbalist's Camp", category="gatherer", workplaces=2, assigned_workers=0),
        ],
    )
    lp_prim = solve_settlement_lp(snap_built_prim, db)
    prim_assigns = [a for a in lp_prim["assignments"] if a["building"] == "Primitive Herbalist's Camp"]
    assert prim_assigns == []

    # Blueprint evaluation should boost upgraded Herbalist's Camp on Large Dewberries
    snap_bp = _base_snap(
        discovered_glades=snap.discovered_glades,
        blueprint_pick=BlueprintPickState(
            options=[
                {"building": "Herbalist's Camp", "set": "A"},
                {"building": "Primitive Herbalist's Camp", "set": "B"},
            ]
        ),
    )
    bp_rec = evaluate_blueprints(snap_bp, db, lp)
    assert bp_rec is not None
    assert bp_rec.options[0]["id"] == "Herbalist's Camp"
    assert any("大型" in r for r in bp_rec.options[0]["reasons"])
    assert any("无法采集" in r for r in bp_rec.options[1]["reasons"])


def test_depleted_small_node_with_remaining_large_node_blocks_primitive_camp() -> None:
    db = GameDB()
    snap = _base_snap(
        discovered_glades=[
            GladeInfo(
                model="Glade 1",
                danger_level=1,
                deposits=["Universal Node Dewberries - Small", "Universal Node Dewberries - Big"],
            ),
            GladeInfo(
                model="Available Field Resources",
                danger_level=0,
                deposits=["Universal Node Dewberries - Big"],
            ),
        ],
        unlocked_buildings=["Primitive Herbalist's Camp"],
    )
    lp = solve_settlement_lp(snap, db)
    rec_c = evaluate_construction(snap, db, lp)
    if rec_c is not None:
        assert "Primitive Herbalist's Camp" not in {o["id"] for o in rec_c.options}


def test_small_deposit_allows_primitive_camp() -> None:
    db = GameDB()
    snap = _base_snap(
        discovered_glades=[
            GladeInfo(
                model="Available Field Resources",
                danger_level=0,
                deposits=["Universal Node Dewberries - Small"],
            ),
        ],
        unlocked_buildings=["Primitive Herbalist's Camp"],
    )
    lp = solve_settlement_lp(snap, db)
    rec_c = evaluate_construction(snap, db, lp)
    assert rec_c is not None
    assert "Primitive Herbalist's Camp" in {o["id"] for o in rec_c.options}


def test_world_map_caravans_match_in_game_and_respect_fair_play() -> None:
    db = GameDB()
    meta = {
        "perks": {"bonusPreparationPoints": 1, "bonusCaravans": 0},
        "gameConditions": {"biome": "Royal Woodlands", "difficulty": "1 Hard"},
        "embarkBonuses": {
            "caravans": [
                {
                    "revealedRaces": 2,
                    "races": ["Human", "Lizard", "Foxes"],
                    "villagers": ["Human", "Foxes", "Foxes", "Foxes", "Human", "Human", "Human", "Foxes"],
                    "embarkGoods": [{"name": "[Food Raw] Eggs", "amount": 30}],
                    "bonusEmbarkGoods": [{"name": "[Food Raw] Berries", "amount": 20}, {"name": "[Needs] Boots", "amount": 20}],
                    "embarkEffects": [],
                    "bonusEmbarkEffects": ["NewRandomVillagers 2"],
                },
                {
                    "revealedRaces": 1,
                    "races": ["Lizard", "Harpy", "Foxes"],
                    "villagers": ["Foxes"] * 8,
                    "embarkGoods": [{"name": "[Food Raw] Eggs", "amount": 30}],
                    "bonusEmbarkGoods": [{"name": "[Mat Processed] Planks", "amount": 15}],
                    "embarkEffects": [],
                    "bonusEmbarkEffects": ["NewRandomVillagers 2"],
                },
                {
                    "revealedRaces": 1,
                    "races": ["Beaver", "Human", "Lizard"],
                    "villagers": ["Beaver"] * 7,
                    "embarkGoods": [],
                    "bonusEmbarkGoods": [],
                    "embarkEffects": [],
                    "bonusEmbarkEffects": [],
                },
            ],
            "buildingsOptions": [
                {"name": "Path", "cost": 3},
                {"name": "Storage (buildable)", "cost": 1},
                {"name": "Temporary Hearth (buildable)", "cost": 2},
            ],
            "effectsOptions": [{"name": "Small Farm", "cost": 3}, {"name": "NewRandomVillagers 3", "cost": 2}],
            "goodsOptions": [{"name": "[Mat Raw] Wood", "amount": 40, "cost": 1}, {"name": "[Food Raw] Roots", "amount": 20, "cost": 1}],
        },
    }
    emb = parse_embarkation(meta, db, world_effects={"bonusPreparationPoints": 1})
    assert emb is not None
    # Exact budget: EmbarkConfig(3) + perks(1) + world(1) = 5
    assert emb.budget_points == 5
    # Exact caravans count: initialCaravans(2) + bonusCaravans(0) = 2 (3rd slot is locked!)
    assert len(emb.caravans) == 2
    # Dead legacy buildings filtered out
    assert emb.buildings_options == []

    rec = evaluate_embarkation(emb, db, fair_play_mode=True)
    assert rec is not None
    car_opts = [o for o in rec.options if o.get("kind") == "caravan"]
    assert len(car_opts) == 2
    labels = " ".join(o["label"] for o in car_opts)
    # Exact in-game race counts & '?' hidden slots; never leak Lizard/Harpy
    assert "人类×4 + 狐狸×4 + ?" in labels
    assert "狐狸×8 + ? + ?" in labels
    assert "蜥蜴" not in labels
    assert "鸟身女怪" not in labels

    # Marshlands must suppress Small Farm even when passed via effects_options
    emb_marsh = parse_embarkation(
        {
            **meta,
            "gameConditions": {"biome": "The Marshlands", "difficulty": "1 Hard"},
        },
        db,
    )
    assert emb_marsh is not None
    rec_marsh = evaluate_embarkation(emb_marsh, db, fair_play_mode=True)
    assert rec_marsh is not None
    picked_ids = {o["id"] for o in rec_marsh.options if o.get("kind") == "embark_pick"}
    assert "Small Farm" not in picked_ids


def test_capital_upgrades_evaluator_and_settlement_perks_integration() -> None:
    db = GameDB()
    assert len(db.all_capital_structures()) == 7
    assert len(db.all_capital_upgrades()) == 99

    meta_dict = {
        "level": {"level": 7, "exp": 322, "targetExp": 400},
        "economy": {"metaCurrencies": {"Food Stockpiles": 22, "Machinery": 5, "Artifacts": 13}},
        "capitalState": {
            "unlockedUpgrades": [
                "Obsidian Archives Level 01",
                "Obsidian Archives Level 02",
                "Obsidian Archives Level 03",
                "Obsidian Archives Level 04",
                "Monastery Level 01",
                "Monastery Level 02",
                "Pioneers Gate Level 01",
                "Brass Forge Level 01",
                "Brass Forge Level 02",
                "Brass Forge Level 03",
                "Brass Forge Level 04",
                "First Dawn Level 01",
                "Dim Square Level 01",
                "Vanguard Spire Level 01",
            ]
        },
        "perks": {
            "rainpunkEnabled": False,
            "tradeRoutesEnabled": True,
            "consumptionControlEnabled": False,
            "reputationRewardsRerollEnabled": False,
            "globalProductionSpeedBonusRate": 0.20,
            "fuelConsumptionBonusRate": -0.10,
            "unlockedHubs": 3,
        },
        "content": {"races": ["Human", "Harpy", "Foxes"], "buildings": []},
    }
    cap = parse_capital_meta(meta_dict, db=db)
    assert cap is not None
    assert 0 in cap.owned_dlcs

    cap_rec = evaluate_capital_upgrades(cap, db)
    assert cap_rec is not None
    assert len(cap_rec.options) == 7  # 1 frontier upgrade per structure
    assert cap_rec.options[0]["kind"] == "buy_now"
    # Obsidian Archives Lv.5 should highlight Lv.6 Rainpunk lookahead
    obs = next(o for o in cap_rec.options if o["id"] == "Obsidian Archives Level 05")
    assert any("Obsidian Archives Level 06" in r for r in obs["reasons"])
    # No raw {0} format tokens in reward strings
    for o in cap_rec.options:
        assert "{0}" not in " ".join(o["reasons"])

    # In-settlement perks: Rainpunk disabled -> Rain Catcher penalized; Consumption Control disabled -> no LOCK/ENABLE advice
    snap_locked = _base_snap(
        capital=cap,
        buildings=[
            BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1),
            BuildingInstance(id=2, model="Carpenter", category="workshop", workplaces=2, assigned_workers=2, rainpunk_unlocked=True, engines=[0, 0]),
        ],
        blueprint_pick=BlueprintPickState(options=[{"building": "Rain Catcher", "set": "A"}]),
    )
    lp_fast = solve_settlement_lp(snap_locked, db)
    bp_locked = evaluate_blueprints(snap_locked, db, lp_fast)
    assert bp_locked is not None
    assert any("尚未解锁雨朋克" in r for r in bp_locked.options[0]["reasons"])

    micro = solve_storm_and_micro(snap_locked, db, lp_fast)
    assert micro["consumption_advice"] == []
    assert micro["rainpunk_advice"] == []

    # Fuel runway & LP speed scale with Citadel perks
    snap_zero = _base_snap(capital=CapitalMetaState(level=1, perks={"fuelConsumptionBonusRate": 0.0, "globalProductionSpeedBonusRate": 0.0}))
    assert fuel_runway_seconds(snap_locked, db) > fuel_runway_seconds(snap_zero, db)

    # AdvisorEngine world mode includes both embarkation & capital_upgrades
    snap_world = SettlementSnapshot(
        mode="world_or_menu",
        capital=cap,
        embarkation=parse_embarkation({"perks": meta_dict["perks"], "embarkBonuses": {"caravans": [], "goodsOptions": [{"name": "[Mat Raw] Wood", "amount": 40, "cost": 1}]}}, db),
    )
    rep_world = AdvisorEngine(db).analyze(snap_world)
    cats = {d.category for d in rep_world.decisions}
    assert {"embarkation", "capital_upgrades"} <= cats

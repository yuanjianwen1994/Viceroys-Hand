"""Verified unit tests for exact game mechanics and combinatorial Storm/Micro solver."""
from __future__ import annotations

import pytest

from ats_advisor.game_db import GameDB
from ats_advisor.mechanics import (
    blightrot_storm_forecast,
    detect_settlement_archetype,
    impatience_forecast,
    prestige_modifiers,
    project_species_resolve,
    species_resolve_threshold,
    species_rpm,
)
from ats_advisor.models import BlightState, BuildingInstance, CornerstonePickState, HostilityState, SettlementSnapshot, SpeciesState
from ats_advisor.storm_solver import solve_storm_and_micro


def test_prestige_modifiers() -> None:
    assert prestige_modifiers(1)["rep_to_win"] == 18
    assert prestige_modifiers(2)["storm_duration_mult"] == 2.0
    assert prestige_modifiers(5)["leaving_speed_mult"] == 2.0
    assert prestige_modifiers(7)["food_consumption_mult"] == 1.5
    assert prestige_modifiers(10)["trade_value_mult"] == 0.5
    assert prestige_modifiers(14)["rep_impatience_reduction"] == 0.5
    assert prestige_modifiers(15)["decadence_extra"] == 1.0


def test_species_resolve_threshold_and_rpm() -> None:
    db = GameDB()
    # Beaver: minResolveForReputation=30, decadence=2.0
    assert species_resolve_threshold("Beaver", 3.0, prestige=14, db=db) == pytest.approx(36.0)
    assert species_resolve_threshold("Beaver", 3.0, prestige=15, db=db) == pytest.approx(39.0)

    assert species_rpm("Beaver", 25.0, population=8, threshold=30.0, db=db) == pytest.approx(0.0)
    rpm = species_rpm("Beaver", 32.0, population=8, threshold=30.0, db=db)
    assert 0.0 < rpm <= 1.5
    rpm_cap = species_rpm("Beaver", 90.0, population=30, threshold=30.0, db=db)
    expected_cap = float(db.get_race("Beaver")["maxReputationFromResolvePerSec"]) * 60.0
    assert rpm_cap == pytest.approx(expected_cap)


def test_foxes_hostility_immunity() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        season=2,
        hostility=HostilityState(points=220, level=2, multiplier=1.0),
        species={
            "Beaver": SpeciesState(name="Beaver", population=5, target_resolve=6.0),
            "Foxes": SpeciesState(name="Foxes", population=5, target_resolve=6.0),
        },
    )
    proj = project_species_resolve(snap, db, season=2, hostility_level_override=0)
    # Dropping from hostility level 2 -> 0 in Storm adds +8 for Beaver, +0 for Foxes
    assert proj["Beaver"] > proj["Foxes"]


def test_bats_cannot_be_favored() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        season=2,
        hostility=HostilityState(points=50, level=0, multiplier=1.0),
        species={
            "Beaver": SpeciesState(name="Beaver", population=6, target_resolve=12.0),
            "Bat": SpeciesState(name="Bat", population=4, target_resolve=0.0, can_be_favored=False),
        },
    )
    res = solve_storm_and_micro(snap, db)
    assert res["storm_plan"]["favor_race"] != "Bat"
    assert res["drizzle_favor_plan"]["favor_race"] != "Bat"


def test_woodcutter_pullback_drops_hostility() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        season=2,
        hostility=HostilityState(points=108, level=1, multiplier=1.0, points_per_woodcutter=4),
        species={"Beaver": SpeciesState(name="Beaver", population=6, target_resolve=2.0)},
        buildings=[
            BuildingInstance(id=1, model="Woodcutters Camp", category="camp", workplaces=3, assigned_workers=3),
        ],
    )
    res = solve_storm_and_micro(snap, db)
    plan = res["storm_plan"]
    assert plan["pull_woodcutters"] == 3
    assert plan["new_hostility_points"] == 96
    assert plan["new_hostility_level"] == 0


def test_impatience_hostility_trap() -> None:
    snap = SettlementSnapshot(
        prestige=0,
        impatience=2.0,
        hostility=HostilityState(points=95, level=0, points_for_next_level=100, points_left_to_next=5),
    )
    fc = impatience_forecast(snap)
    assert fc["impatience_hostility_trap"] is True


def test_blightrot_forecast() -> None:
    snap = SettlementSnapshot(
        prestige=0,
        season=1,
        blight=BlightState(is_blight_active=True, active_cysts=6, purging_fire_stock=0),
        buildings=[],
    )
    fc = blightrot_storm_forecast(snap)
    assert fc["danger"] is True
    assert fc["recommended_fighters"] >= 1
    assert fc["unmitigated_storm_corruption_pct"] > 100.0


def test_archetype_detection_distinguishes_trade_tools_and_rainpunk() -> None:
    db = GameDB()
    trade_snap = SettlementSnapshot(
        year=4,
        goods={"[Valuable] Amber": 35, "[Packs] Pack of Trade Goods": 12},
        buildings=[BuildingInstance(id=1, model="Guild House", category="institution", workplaces=2)],
        cornerstone_pick=CornerstonePickState(active_cornerstones=["Protected Trade"]),
    )
    tools_snap = SettlementSnapshot(
        biome="Scarlet Orchard",
        year=3,
        goods={"[Tools] Simple Tools": 14},
        species={"Foxes": SpeciesState(name="Foxes", population=6)},
        buildings=[BuildingInstance(id=1, model="Toolshop", category="workshop", workplaces=2, assigned_workers=2)],
    )
    rain_snap = SettlementSnapshot(
        year=4,
        goods={"[Crafting] Coal": 40},
        buildings=[
            BuildingInstance(id=1, model="Kiln", category="workshop", workplaces=2, assigned_workers=2, engines=[1, 1]),
            BuildingInstance(id=2, model="Temple", category="institution", workplaces=2),
        ],
    )
    a_trade = detect_settlement_archetype(trade_snap, db)
    a_tools = detect_settlement_archetype(tools_snap, db)
    a_rain = detect_settlement_archetype(rain_snap, db)
    assert a_trade["primary"]["id"] == "trade_engine"
    assert a_trade["target_pop_max"] >= 38
    assert a_tools["primary"]["id"] == "tools_explorer"
    assert a_rain["primary"]["id"] == "hostility_rainpunk"


def test_consumption_control_keeps_produced_complex_food_enabled() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        year=3,
        season=0,
        species={"Harpy": SpeciesState(name="Harpy", population=6, current_resolve=8.5, target_resolve=8.5)},
        goods={"[Food Processed] Jerky": 20, "[Needs] Coats": 10, "[Food Raw] Roots": 80},
        buildings=[
            BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1),
            BuildingInstance(id=2, model="Smokehouse", category="workshop", workplaces=2, assigned_workers=2, active_recipes=["Jerky"]),
        ],
        consumption_permits={"Harpy": {"[Food Processed] Jerky": True, "[Needs] Coats": True}},
    )
    res = solve_storm_and_micro(snap, db)
    locks = [c["good"] for c in res["consumption_advice"] if c["action"] == "LOCK"]
    assert "[Food Processed] Jerky" not in locks
    assert "[Needs] Coats" in locks

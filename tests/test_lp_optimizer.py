"""Tests for HiGHS LP supply-chain optimizer and counterfactual blueprint evaluation."""
from __future__ import annotations

from ats_advisor.game_db import GameDB
from ats_advisor.lp_optimizer import evaluate_candidate_building, solve_settlement_lp
from ats_advisor.models import BuildingInstance, GladeInfo, HostilityState, SettlementSnapshot, SpeciesState


def _make_base_snap() -> SettlementSnapshot:
    return SettlementSnapshot(
        year=3,
        season=0,
        prestige=0,
        reputation=4.0,
        reputation_to_win=14,
        hostility=HostilityState(points=80, level=0, multiplier=1.0),
        species={
            "Beaver": SpeciesState(name="Beaver", population=5, current_resolve=12.0, target_resolve=12.0, min_resolve_for_rep=30),
            "Lizard": SpeciesState(name="Lizard", population=5, current_resolve=10.0, target_resolve=10.0, min_resolve_for_rep=15),
        },
        goods={
            "[Mat Raw] Wood": 40,
            "[Food Raw] Meat": 30,
            "[Food Raw] Mushrooms": 40,
            "[Mat Raw] Clay": 25,
        },
        buildings=[
            BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1),
            BuildingInstance(id=2, model="Woodcutters Camp", category="camp", workplaces=3, assigned_workers=2),
            BuildingInstance(id=3, model="Crude Workstation", category="workshop", workplaces=2, assigned_workers=2),
            BuildingInstance(id=4, model="Lumbermill", category="workshop", workplaces=2, assigned_workers=0),
        ],
        discovered_glades=[
            GladeInfo(model="Glade 1", danger_level=2, deposits=["Marsh Node Small Reptile Nest - Small", "Marsh Node Mushroom Deposit - Small"]),
        ],
    )


def test_lp_always_feasible_even_in_starvation() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        year=2,
        season=2,
        species={"Human": SpeciesState(name="Human", population=8, current_resolve=2.0, target_resolve=2.0)},
        goods={},
        buildings=[BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1, assigned_workers=1)],
    )
    res = solve_settlement_lp(snap, db)
    assert res["success"] is True
    assert res["food_slack"] > 0.0
    assert res["fuel_slack"] > 0.0


def test_lp_prefers_three_star_lumbermill_over_crude_for_planks() -> None:
    db = GameDB()
    snap = _make_base_snap()
    res = solve_settlement_lp(snap, db)
    assert res["success"] is True
    plank_assigns = [a for a in res["assignments"] if a["output_good"] == "[Mat Processed] Planks"]
    assert plank_assigns, "LP should assign workers to produce Planks"
    assert any(a["building"] == "Lumbermill" and a["grade"] == 3 for a in plank_assigns)
    assert not any(a["building"] == "Crude Workstation" for a in plank_assigns)


def test_lp_shadow_prices_finite_and_non_degenerate() -> None:
    db = GameDB()
    snap = _make_base_snap()
    res = solve_settlement_lp(snap, db)
    assert res["success"] is True
    for g, sp in res["shadow_prices"].items():
        assert 0.0 < sp < 600.0, f"Unexpected shadow price for {g}: {sp}"


def test_counterfactual_candidate_building_evaluates_smokehouse() -> None:
    db = GameDB()
    snap = _make_base_snap()
    base = solve_settlement_lp(snap, db)
    ev = evaluate_candidate_building(snap, db, "Smokehouse", base)
    assert ev["delta_obj"] > 0.0
    assert any(a["output_good"] == "[Food Processed] Jerky" for a in ev["candidate_assignments"])

"""Exact HiGHS Linear Programming Supply-Chain & Workforce Optimizer."""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.optimize import linprog

from ats_advisor.game_db import GameDB
from ats_advisor.mechanics import (
    CORE_LOCKED_GOODS,
    _resolve_deposit_names_to_goods,
    amber_unit_scale,
    biome_resource_profile,
    capital_perks_profile,
    extract_active_deposits,
    prestige_modifiers,
    resolve_deposits_by_grade,
)
from ats_advisor.models import BuildingInstance, SettlementSnapshot


# Map discovered deposits/lakes/ore names to raw good names they yield
DEPOSIT_TO_GOODS: list[tuple[str, list[str]]] = [
    ("mushroom", ["[Food Raw] Mushrooms"]),
    ("berry", ["[Food Raw] Berries"]),
    ("berries", ["[Food Raw] Berries"]),
    ("herb", ["[Food Raw] Herbs"]),
    ("grain", ["[Food Raw] Grain"]),
    ("root", ["[Food Raw] Roots"]),
    ("veg", ["[Food Raw] Vegetables"]),
    ("meat", ["[Food Raw] Meat", "[Mat Raw] Leather"]),
    ("reptile", ["[Food Raw] Meat", "[Food Raw] Eggs", "[Mat Raw] Leather"]),
    ("nest", ["[Food Raw] Meat", "[Food Raw] Eggs", "[Mat Raw] Leather"]),
    ("insect", ["[Food Raw] Insects"]),
    ("egg", ["[Food Raw] Eggs"]),
    ("fish", ["[Food Raw] Fish", "[Mat Raw] Scales"]),
    ("algae", ["[Mat Raw] Algae", "[Food Raw] Fish"]),
    ("stone", ["[Mat Raw] Stone"]),
    ("clay", ["[Mat Raw] Clay"]),
    ("marrow", ["[Crafting] Sea Marrow"]),
    ("fiber", ["[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre"]),
    ("flax", ["[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre"]),
    ("reed", ["[Mat Raw] Reeds"]),
    ("copper", ["[Metal] Copper Ore"]),
    ("coal", ["[Crafting] Coal"]),
    ("salt", ["[Crafting] Salt", "[Mat Raw] Salt"]),
]


def available_deposit_min_grades(snap: SettlementSnapshot, db: GameDB) -> dict[str, int]:
    """Return minimum camp grade (1 or 2) required for each currently harvestable deposit good."""
    min_grades: dict[str, int] = {"[Mat Raw] Wood": 1}
    bprof = biome_resource_profile(snap.biome, db, live_biome_resources=snap.biome_resources)
    for tg in bprof.get("renewable_tree_goods") or set():
        min_grades[tg] = 1

    raw_items = extract_active_deposits(snap)
    dep_info = resolve_deposits_by_grade(raw_items, db)
    for g, req in dep_info["min_grade_by_good"].items():
        min_grades[g] = req if g not in min_grades else min(min_grades[g], req)
    for bp in _resolve_deposit_names_to_goods(raw_items, db):
        if bp not in min_grades:
            min_grades[bp] = dep_info["min_grade_by_good"].get(bp, 1)

    for b in snap.buildings:
        if b.category == "mine":
            recs = b.active_recipes or ["Coal", "Copper Ore"]
            for rn in recs:
                low = rn.lower()
                if "coal" in low:
                    min_grades["[Crafting] Coal"] = min(min_grades.get("[Crafting] Coal", 2), 2)
                if "copper" in low:
                    min_grades["[Metal] Copper Ore"] = min(min_grades.get("[Metal] Copper Ore", 2), 2)
                if "salt" in low:
                    min_grades["[Crafting] Salt"] = min(min_grades.get("[Crafting] Salt", 2), 2)
                    min_grades["[Mat Raw] Salt"] = min(min_grades.get("[Mat Raw] Salt", 2), 2)
    return min_grades


def available_deposit_goods(snap: SettlementSnapshot, db: GameDB) -> set[str]:
    return set(available_deposit_min_grades(snap, db).keys())


def _species_comfort_bonus(snap: SettlementSnapshot, bname: str, out_good: str, db: GameDB) -> float:
    """Estimate double-yield / speed multiplier from present species comfort tags."""
    bonus = 0.0
    for rname, sp in snap.species.items():
        if sp.population <= 0:
            continue
        rm = db.get_race(rname)
        tags = set(rm.get("doubleYieldTags") or [])
        if "Woodworking" in tags and ("Planks" in out_good or "Lumber" in bname or "Carpenter" in bname):
            bonus = max(bonus, 0.10)
        if "Farming" in tags and ("Farm" in bname or "Herb Garden" in bname or "Plantation" in bname):
            bonus = max(bonus, 0.10)
        if "Meat" in tags and ("Meat" in out_good or "Jerky" in out_good or "Skewers" in out_good):
            bonus = max(bonus, 0.10)
        if "Alchemy" in tags and ("Tea" in out_good or "Crystalized" in out_good or "Dye" in out_good or "Paste" in out_good):
            bonus = max(bonus, 0.10)
        if "Metallurgy" in tags and ("Copper" in out_good or "Tools" in out_good or "Pipe" in out_good):
            bonus = max(bonus, 0.10)
        if "Rainwater" in tags and ("Water" in out_good or "Porridge" in out_good):
            bonus = max(bonus, 0.10)
    return bonus


def _compute_need_value(snap: SettlementSnapshot, need_id: str, db: GameDB) -> float:
    """How valuable is fulfilling 100% of need_id across matching species right now?"""
    need = db.get_need(need_id)
    bonus = float(need.get("resolveBonus", 4))
    rep_left = max(0.5, float(snap.reputation_to_win) - snap.reputation)
    push_weight = 1.8 if rep_left <= 6.0 else 0.7
    total = 0.0
    for rname, sp in snap.species.items():
        if sp.population <= 0:
            continue
        rm = db.get_race(rname)
        if need_id not in (rm.get("needs") or []):
            continue
        # Weight by population, low threshold / low decadence
        dec = max(1.5, float(rm.get("decadence", 4.0)))
        urgency = 1.6 if sp.target_resolve < 5.0 else 1.0
        gap = max(1.0, float(sp.min_resolve_for_rep) - sp.target_resolve)
        win_affinity = 1.5 if gap <= 12.0 else 0.8
        total += bonus * (sp.population / 5.0) * (4.0 / dec) * push_weight * urgency * win_affinity
    return total


def solve_settlement_lp(
    snap: SettlementSnapshot,
    db: GameDB,
    candidate_buildings: list[str] | None = None,
    horizon_sec: float = 600.0,
) -> dict[str, Any]:
    """
    Solve exact HiGHS LP for workforce allocation, recipe selection, fuel/food balance,
    and economic shadow prices. Always feasible via emergency slack variables.
    """
    mods = prestige_modifiers(snap.prestige)
    cp = capital_perks_profile(snap)
    bprof = biome_resource_profile(snap.biome, db, live_biome_resources=snap.biome_resources)
    total_pop = snap.total_population
    hearths = [b for b in snap.buildings if b.category == "hearth"]
    num_hearths = max(1, len(hearths))
    firekeepers = min(total_pop, num_hearths)
    scouts = sum(r.assigned_workers for r in snap.active_relics if not r.investigation_finished)
    if scouts == 0:
        scouts = sum(b.assigned_workers for b in snap.buildings if b.category == "relic")
    other_staffed = sum(b.assigned_workers for b in snap.buildings if b.category in ("institution", "shrine", "port"))
    available_workers = max(0, total_pop - firekeepers - scouts - other_staffed)

    all_buildings: list[tuple[BuildingInstance, bool]] = [(b, False) for b in snap.buildings]
    for idx, cb in enumerate(candidate_buildings or []):
        binfo = db.get_building(cb)
        if not binfo:
            continue
        cat_map = {
            "Workshop": "workshop", "Camp": "camp", "GathererHut": "gatherer",
            "FishingHut": "fishing", "Farm": "farm", "Mine": "mine",
            "RainCatcher": "rain_catcher", "Extractor": "extractor",
            "BlightPost": "blight_post", "Institution": "institution",
        }
        cat = cat_map.get(binfo.get("type", "Workshop"), "workshop")
        all_buildings.append((
            BuildingInstance(
                id=90000 + idx,
                model=cb,
                category=cat,
                workplaces=int(binfo.get("workplaces", 2)),
            ),
            True,
        ))

    has_water_producer = any(b.category in ("rain_catcher", "extractor") for b, _ in all_buildings)
    if candidate_buildings and not has_water_producer and (not cp["has_meta"] or cp["rainpunk_enabled"] or "Rain Catcher" in snap.unlocked_buildings):
        rc_info = db.get_building("Rain Catcher")
        if rc_info:
            all_buildings.append((
                BuildingInstance(id=99001, model="Rain Catcher", category="rain_catcher", workplaces=int(rc_info.get("workplaces", 2))),
                False,
            ))

    avail_deposit_grades = available_deposit_min_grades(snap, db)
    dep_grade_summary = resolve_deposits_by_grade(extract_active_deposits(snap), db)
    built_institutions = {b.model for b, _ in all_buildings if b.category == "institution"}
    provided_service_needs: set[str] = set()
    for inst in built_institutions:
        for sn in db.get_building(inst).get("providedNeeds") or []:
            provided_service_needs.add(sn)

    # Active order good targets (boost value of goods needed by active orders)
    order_good_boost: dict[str, float] = {}
    for o in snap.orders:
        if o.picked and not o.is_failed and not o.can_complete:
            om = o.model.lower()
            for gid, gm in db.all_goods().items():
                short = gm.get("en", "").lower()
                if short and len(short) > 3 and short in om:
                    order_good_boost[gid] = order_good_boost.get(gid, 0.0) + 1.5

    # Collect universe of goods
    goods_set: set[str] = set(snap.goods.keys()) | set(db.all_goods().keys())
    goods_list = sorted(goods_set)
    g_idx = {g: i for i, g in enumerate(goods_list)}

    # Build LP variables
    # Column metadata: {"kind": ..., "c": float, "ub": float, ...}
    cols: list[dict[str, Any]] = []

    prod_cats = {"workshop", "camp", "gatherer", "fishing", "farm", "mine", "rain_catcher", "extractor", "blight_post"}
    bld_var_groups: list[tuple[BuildingInstance, bool, list[int]]] = []
    best_built_grade: dict[str, int] = {}
    has_built_farm = any(b.category == "farm" for b in snap.buildings)
    year_sec = max(
        600.0,
        (snap.drizzle_duration or 240.0)
        + (snap.clearance_duration or 240.0)
        + (snap.storm_duration if snap.storm_duration > 0 else 120.0 * mods["storm_duration_mult"]),
    )
    for b in snap.buildings:
        if b.workplaces <= 0:
            continue
        for rec in db.get_building(b.model).get("recipes") or []:
            og = rec.get("producedGood", "")
            if og:
                best_built_grade[og] = max(best_built_grade.get(og, 0), int(rec.get("grade", 0)))

    for b, is_cand in all_buildings:
        if b.category not in prod_cats or b.workplaces <= 0:
            continue
        binfo = db.get_building(b.model)
        recipes = list(binfo.get("recipes") or [])
        if b.category == "extractor" and not recipes:
            wtype = str(b.extra.get("waterType", "")).lower()
            ex_amt = float(binfo.get("producedAmount", 10) or 10)
            ex_time = max(10.0, float(binfo.get("productionTime", 30.0) or 30.0))
            if "drizzle" in wtype:
                w_targets = ["[Water] Drizzle Water"]
            elif "clearance" in wtype:
                w_targets = ["[Water] Clearance Water"]
            elif "storm" in wtype:
                w_targets = ["[Water] Storm Water"]
            else:
                w_targets = ["[Water] Drizzle Water", "[Water] Clearance Water", "[Water] Storm Water"]
            for wg in w_targets:
                recipes.append({"producedGood": wg, "amount": ex_amt / len(w_targets), "productionTime": ex_time, "grade": 2, "ingredients": []})
        if not recipes:
            continue
        v_indices: list[int] = []
        for rec in recipes:
            out_good = rec.get("producedGood", "")
            if out_good not in g_idx:
                continue
            amt = float(rec.get("amount", 1))
            ptime = max(4.0, float(rec.get("productionTime", 30.0)))
            grade = int(rec.get("grade", 1))
            # Check raw deposit / fertile soil availability
            if b.category == "farm":
                if bprof["no_fertile_soil"]:
                    if is_cand or b.assigned_workers == 0:
                        continue
                    eff_factor = 0.05
                else:
                    eff_factor = 1.0 if has_built_farm else 0.70
            elif b.category in ("camp", "gatherer", "fishing", "mine"):
                # Woodcutters always have trees; others check both deposit presence AND camp grade >= node minGrade
                req_grade = avail_deposit_grades.get(out_good)
                if req_grade is None:
                    if is_cand or b.assigned_workers == 0:
                        continue
                    eff_factor = 0.05  # minimal fallback if already staffed without discovered node
                elif grade < req_grade:
                    # Grade-1 Primitive camps literally cannot harvest Grade-2 Large-only nodes in-game
                    continue
                else:
                    eff_factor = 1.0
            else:
                eff_factor = 1.0

            # Rainpunk speed bonus, Smoldering City prod/farming/double-yield perks, and species comfort
            rp_speed = 1.0 + (0.25 if any(lv > 0 for lv in b.engines) else 0.0)
            dbl = _species_comfort_bonus(snap, b.model, out_good, db) + cp["double_yield_bonus"]
            if b.category == "farm":
                # 1 farmer tends ~6.5 tiles harvested once per year (not every 60s!)
                out_rate = (amt * 6.5 / year_sec) * (1.0 + cp["farming_bonus"]) * (1.0 + dbl) * eff_factor
            else:
                out_rate = (amt / ptime) * (rp_speed + cp["prod_speed_bonus"]) * (1.0 + dbl) * eff_factor

            slots = rec.get("ingredients") or []
            # Expand ingredient slot choices (cartesian capped or primary combinations)
            combos: list[list[tuple[str, float]]] = [[]]
            for slot in slots:
                if not slot:
                    continue
                new_combos: list[list[tuple[str, float]]] = []
                for prev in combos[:4]:
                    for alt in slot[:4]:
                        gname = alt["good"]
                        gamt = float(alt["amount"])
                        if gname in g_idx:
                            new_combos.append(prev + [(gname, gamt / ptime)])
                if new_combos:
                    combos = new_combos
            if not combos:
                combos = [[]]

            for combo in combos:
                # Tiny tie-break bonus for higher star grade; penalize recipes strictly dominated by an already-built building
                best_g = best_built_grade.get(out_good, grade)
                if not is_cand and b.category == "workshop" and grade < best_g:
                    star_bonus = -0.06 * (best_g - grade)
                else:
                    star_bonus = 0.04 * grade + (0.0 if is_cand else 0.02)
                if b.category in ("gatherer", "fishing") and grade >= 2 and out_good in dep_grade_summary["large_primary_goods"]:
                    star_bonus += 0.08
                c_idx = len(cols)
                cols.append({
                    "kind": "work",
                    "building": b,
                    "is_candidate": is_cand,
                    "out_good": out_good,
                    "out_rate": out_rate,
                    "grade": grade,
                    "inputs": combo,
                    "ub": float(b.workplaces),
                    "obj": star_bonus,
                })
                v_indices.append(c_idx)
        if v_indices:
            bld_var_groups.append((b, is_cand, v_indices))

    # Fuel burn variables f[g]
    fuel_vars: list[int] = []
    for gname in goods_list:
        gm = db.get_good(gname)
        if gm.get("canBeBurned") and snap.allowed_fuels.get(gname, True):
            btime = float(gm.get("burningTime", 18.0))
            fuel_vars.append(len(cols))
            cols.append({
                "kind": "fuel",
                "good": gname,
                "burn_time": btime,
                "ub": 20.0,
                "obj": -0.001,  # prefer preserving valuable fuels when equal
            })

    # Raw/Processed food consumption variables c_food[g]
    food_vars: list[int] = []
    for gname in goods_list:
        gm = db.get_good(gname)
        if gm.get("eatable"):
            full = float(gm.get("eatingFullness", 1.0))
            is_proc = gm.get("category") == "FoodProcessed"
            food_vars.append(len(cols))
            cols.append({
                "kind": "food",
                "good": gname,
                "fullness": full,
                "ub": 20.0,
                # Slightly prefer raw food for basic calories unless complex food needed for resolve
                "obj": -0.05 if is_proc else -0.01,
            })

    # Need fulfillment variables u[need_id] in [0, 1]
    need_vars: list[int] = []
    for nid, ninfo in db.db.get("needs", {}).items():
        ref_good = ninfo.get("referenceGood")
        if not ref_good or ref_good not in g_idx:
            continue
        if ninfo.get("requiresInstitution") and nid not in provided_service_needs:
            continue
        # Calculate demand rate across species that have this need
        demand_rate = 0.0
        for rname, sp in snap.species.items():
            if sp.population <= 0:
                continue
            rm = db.get_race(rname)
            if nid in (rm.get("needs") or []):
                iv = float(db.get_race(rname).get("needsInterval", 110.0))
                demand_rate += sp.population / max(30.0, iv)
        if demand_rate <= 0.0:
            continue
        val = _compute_need_value(snap, nid, db)
        ngm = db.get_good(ref_good)
        is_cf = bool(ngm.get("eatable")) and (
            str(ngm.get("category", "")) in ("FoodProcessed", "Food")
            or str(ref_good).startswith("[Food Processed]")
        )
        need_vars.append(len(cols))
        cols.append({
            "kind": "need",
            "need": nid,
            "good": ref_good,
            "demand_rate": demand_rate,
            "is_complex_food": is_cf,
            "fullness": float(ngm.get("eatingFullness", 1.0) or 1.0),
            "ub": 1.0,
            "obj": val,
        })

    # Trade export variables sell[g] (exclude core locked assets; reflect P10 trader penalty)
    sell_vars: list[int] = []
    tmult = mods["trade_value_mult"]
    a_scale = amber_unit_scale(db)
    trade_pack_goods = {
        "[Packs] Pack of Crops",
        "[Packs] Pack of Building Materials",
        "[Packs] Pack of Trade Goods",
        "[Packs] Pack of Luxury Goods",
    }
    for gname in goods_list:
        if gname in CORE_LOCKED_GOODS:
            continue
        gm = db.get_good(gname)
        sval = float(gm.get("tradingSellValue", 0.0)) / a_scale
        if sval > 0.0 and gname != "[Valuable] Amber":
            boost = order_good_boost.get(gname, 0.0)
            sell_perk_mult = 1.0 + max(0.0, cp["trader_sell_bonus"])
            if gname in trade_pack_goods:
                sell_obj = sval * 1.35 * sell_perk_mult + boost
            elif snap.prestige >= 10:
                sell_obj = sval * tmult * 0.75 * sell_perk_mult + boost
            else:
                sell_obj = sval * tmult * 1.2 * sell_perk_mult + boost
            sell_vars.append(len(cols))
            cols.append({
                "kind": "sell",
                "good": gname,
                "ub": 10.0,
                "obj": sell_obj,
            })

    # Strategic stockpile / value scaled by difficulty & biome scarcity
    stockpile_vars: list[int] = []
    b_mult = mods["building_cost_mult"]
    f_mult = mods["fuel_burn_mult"] * (1.25 if bprof["wood_scarce"] else 1.0)
    bl_mult = mods["blight_corruption_mult"]
    priority_goods = {
        "[Mat Processed] Planks": 0.65 * b_mult,
        "[Mat Processed] Bricks": 0.65 * b_mult,
        "[Mat Processed] Fabric": 0.65 * b_mult,
        "[Tools] Simple Tools": 2.40,
        "[Packs] Pack of Provisions": 1.15,
        "[Mat Raw] Wood": 0.22 * f_mult,
        "[Crafting] Coal": 0.60 * f_mult,
        "[Crafting] Oil": 0.60 * f_mult,
        "[Crafting] Sea Marrow": 0.65 * f_mult,
        "Blight Fuel": 0.80 * bl_mult,
        "Purging Fire": 0.80 * bl_mult,
    }
    for gname, pval in priority_goods.items():
        if gname in g_idx:
            stockpile_vars.append(len(cols))
            cols.append({
                "kind": "stockpile",
                "good": gname,
                "ub": 2.0,
                "obj": pval + order_good_boost.get(gname, 0.0),
            })

    # Emergency slack variables (guarantee 100% feasibility)
    slack_food_idx = len(cols)
    cols.append({"kind": "slack_food", "ub": 100.0, "obj": -500.0})
    slack_fuel_idx = len(cols)
    cols.append({"kind": "slack_fuel", "ub": 100.0, "obj": -500.0})
    slack_blight_idx = len(cols)
    cols.append({"kind": "slack_blight", "ub": 100.0, "obj": -400.0})
    good_slack_idx: dict[str, int] = {}
    for gname in goods_list:
        good_slack_idx[gname] = len(cols)
        cols.append({"kind": "slack_good", "good": gname, "ub": 1000.0, "obj": -50000.0})

    n_vars = len(cols)
    # Maximize obj -> minimize -obj
    c_vec = np.array([-col["obj"] for col in cols], dtype=float)
    bounds = [(0.0, col["ub"]) for col in cols]

    # Inequality constraints A_ub @ x <= b_ub
    rows_A: list[np.ndarray] = []
    rows_b: list[float] = []
    row_names: list[str] = []

    # 1. Total available workers: sum(w) <= available_workers
    r_workers = np.zeros(n_vars, dtype=float)
    for idx, col in enumerate(cols):
        if col["kind"] == "work":
            r_workers[idx] = 1.0
    rows_A.append(r_workers)
    rows_b.append(float(available_workers))
    row_names.append("labor_pool")

    # 2. Per-building workplace slots: sum_{r in b} w <= b.workplaces
    for b, is_cand, v_indices in bld_var_groups:
        r_b = np.zeros(n_vars, dtype=float)
        for idx in v_indices:
            r_b[idx] = 1.0
        rows_A.append(r_b)
        rows_b.append(float(b.workplaces))
        row_names.append(f"slot:{b.id}:{b.model}")

    # 3. Material balance per good over horizon H:
    #    inputs + fuel + food + need + sell + stockpile - production - good_slack <= initial_stock / H
    good_rows: dict[str, int] = {}
    for gname in goods_list:
        r_g = np.zeros(n_vars, dtype=float)
        r_g[good_slack_idx[gname]] = -1.0
        good_rows[gname] = len(rows_A)
        rows_A.append(r_g)
        stock = float(snap.goods.get(gname, 0))
        rows_b.append(stock / horizon_sec)
        row_names.append(f"good:{gname}")

    for idx, col in enumerate(cols):
        k = col["kind"]
        if k == "work":
            rows_A[good_rows[col["out_good"]]][idx] -= col["out_rate"]
            for ing_g, ing_rate in col["inputs"]:
                rows_A[good_rows[ing_g]][idx] += ing_rate
        elif k == "fuel":
            rows_A[good_rows[col["good"]]][idx] += 1.0
        elif k == "food":
            rows_A[good_rows[col["good"]]][idx] += 1.0
        elif k == "need":
            rows_A[good_rows[col["good"]]][idx] += col["demand_rate"]
        elif k == "sell":
            rows_A[good_rows[col["good"]]][idx] += 1.0
        elif k == "stockpile":
            rows_A[good_rows[col["good"]]][idx] += 1.0

    # 4. Caloric food survival: -(sum food*fullness + complex_needs*fullness + slack_food) <= -food_demand
    food_demand = 0.0
    for rname, sp in snap.species.items():
        if sp.population > 0:
            iv = float(db.get_race(rname).get("needsInterval", 110.0))
            food_demand += (sp.population / max(30.0, iv)) * mods["food_consumption_mult"]
    r_food = np.zeros(n_vars, dtype=float)
    for idx in food_vars:
        r_food[idx] = -cols[idx]["fullness"]
    for idx in need_vars:
        if cols[idx].get("is_complex_food"):
            r_food[idx] = -cols[idx]["demand_rate"] * cols[idx]["fullness"]
    r_food[slack_food_idx] = -1.0
    rows_A.append(r_food)
    rows_b.append(-food_demand)
    row_names.append("survival:food")

    # 5. Hearth fuel survival: -(sum fuel*burn_time + slack_fuel) <= -fuel_demand
    fuel_demand = num_hearths * mods["fuel_burn_mult"] * max(0.5, 1.0 + cp["fuel_burn_bonus"])
    r_fuel = np.zeros(n_vars, dtype=float)
    for idx in fuel_vars:
        r_fuel[idx] = -cols[idx]["burn_time"]
    r_fuel[slack_fuel_idx] = -1.0
    rows_A.append(r_fuel)
    rows_b.append(-fuel_demand)
    row_names.append("survival:fuel")

    # 6. Blightrot Purging Fire requirement if cysts active/predicted
    if snap.blight.active_cysts > 0 or (snap.prestige >= 3 and snap.year % 3 == 0):
        min_wave = 10 if snap.prestige >= 11 else 5
        cysts_needed = max(snap.blight.active_cysts, min_wave if snap.prestige >= 3 and snap.year % 3 == 0 else 0)
        fire_rate_needed = max(0.0, cysts_needed - snap.blight.purging_fire_stock) / max(120.0, snap.time_till_next_season)
        if fire_rate_needed > 0 and ("Blight Fuel" in good_rows or "Purging Fire" in good_rows):
            r_bl = np.zeros(n_vars, dtype=float)
            # Purging Fire production minus slack_blight >= fire_rate_needed
            for idx, col in enumerate(cols):
                if col["kind"] == "work" and col["out_good"] in ("Blight Fuel", "Purging Fire"):
                    r_bl[idx] = -col["out_rate"]
            r_bl[slack_blight_idx] = -1.0
            rows_A.append(r_bl)
            rows_b.append(-fire_rate_needed)
            row_names.append("survival:blight")

    A_ub = np.vstack(rows_A)
    b_ub = np.array(rows_b, dtype=float)

    res = linprog(c_vec, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")

    if not res.success:
        return {
            "success": False,
            "message": res.message,
            "objective": 0.0,
            "assignments": [],
            "shadow_prices": {},
            "bottlenecks": [],
            "idle_recommendations": [],
        }

    x = res.x
    marginals = getattr(res, "ineqlin", None)
    duals = marginals.marginals if marginals is not None else np.zeros(len(row_names))

    # Extract workforce plan aggregated per building + recipe
    assignments: list[dict[str, Any]] = []
    for idx, col in enumerate(cols):
        if col["kind"] == "work" and x[idx] > 0.05:
            b = col["building"]
            assignments.append({
                "building_id": b.id,
                "building": b.model,
                "building_label": db.t(b.model),
                "is_candidate": col["is_candidate"],
                "output_good": col["out_good"],
                "output_label": db.t(col["out_good"]),
                "grade": col["grade"],
                "recommended_workers": round(float(x[idx]), 2),
                "recommended_slots": int(round(float(x[idx]))),
                "current_workers": b.assigned_workers,
                "max_slots": b.workplaces,
                "rate_per_min": round(float(x[idx]) * col["out_rate"] * 60.0, 2),
                "inputs": [db.t(g) for g, _ in col["inputs"]],
            })

    assignments.sort(key=lambda a: (a["is_candidate"], -a["recommended_workers"], -a["grade"]))

    # Extract shadow prices (positive dual on good<=stock/H means extra supply increases objective)
    shadow_prices: dict[str, float] = {}
    for gname, r_idx in good_rows.items():
        raw_dual = float(-duals[r_idx])
        # Ignore slack-bound artifacts (>= 40000) and tiny numerical noise
        if raw_dual >= 40000.0:
            continue
        sp_val = max(0.0, raw_dual / horizon_sec * 100.0)
        if sp_val > 0.005:
            shadow_prices[gname] = round(sp_val, 3)

    bottlenecks = [
        {"good": g, "label": db.t(g), "shadow_price": v, "stock": snap.goods.get(g, 0)}
        for g, v in sorted(shadow_prices.items(), key=lambda kv: -kv[1])[:8]
    ]

    labor_shadow = round(float(-duals[0]), 3) if len(duals) > 0 else 0.0
    suboptimal_alerts: list[str] = []
    # Detect if current Crude Workstation / low-star building is staffed when a higher-star building exists
    best_grade_for_good: dict[str, int] = {}
    for b in snap.buildings:
        for rec in db.get_building(b.model).get("recipes") or []:
            g = rec.get("producedGood", "")
            best_grade_for_good[g] = max(best_grade_for_good.get(g, 0), int(rec.get("grade", 0)))

    for b in snap.buildings:
        if b.assigned_workers > 0 and b.category == "workshop":
            b_recs = db.get_building(b.model).get("recipes") or []
            for rname in b.active_recipes:
                for rec in b_recs:
                    g = rec.get("producedGood", "")
                    if g and rec.get("grade", 0) < best_grade_for_good.get(g, 0):
                        if g.split("]")[-1].strip().lower() in rname.lower() or rname == g:
                            suboptimal_alerts.append(
                                f"{db.t(b.model)} 正在运行 {rec.get('grade',0)}星 {db.t(g)}，但已有更高星级建筑可用！"
                            )

    starter_plan: list[dict[str, Any]] = []
    if not assignments and available_workers > 0 and candidate_buildings is None:
        starter_lp = solve_settlement_lp(
            snap,
            db,
            candidate_buildings=["Woodcutters Camp", "Woodcutters Camp", "Crude Workstation", "Makeshift Post"],
            horizon_sec=horizon_sec,
        )
        starter_plan = starter_lp.get("assignments", [])

    slack_pen = (
        500.0 * float(x[slack_food_idx])
        + 500.0 * float(x[slack_fuel_idx])
        + 400.0 * float(x[slack_blight_idx])
        + 50000.0 * sum(float(x[idx]) for idx in good_slack_idx.values())
    )
    econ_obj = float(-res.fun) + slack_pen

    return {
        "success": True,
        "objective": round(float(-res.fun), 4),
        "economic_objective": round(econ_obj, 4),
        "available_workers": available_workers,
        "assigned_total": round(float(sum(x[i] for i, c in enumerate(cols) if c["kind"] == "work")), 2),
        "labor_shadow_value": labor_shadow,
        "assignments": assignments or starter_plan,
        "has_starter_plan": bool(starter_plan),
        "shadow_prices": shadow_prices,
        "bottlenecks": bottlenecks,
        "suboptimal_alerts": list(dict.fromkeys(suboptimal_alerts)),
        "food_slack": round(float(x[slack_food_idx]), 4),
        "fuel_slack": round(float(x[slack_fuel_idx]), 4),
    }


def evaluate_candidate_building(
    snap: SettlementSnapshot,
    db: GameDB,
    building_name: str,
    baseline_lp: dict[str, Any],
) -> dict[str, Any]:
    """Counterfactual LP solve: inject candidate building into settlement and measure delta objective."""
    cand_lp = solve_settlement_lp(snap, db, candidate_buildings=[building_name])
    delta_obj = float(cand_lp.get("objective", 0.0)) - float(baseline_lp.get("objective", 0.0))
    delta_econ = float(cand_lp.get("economic_objective", cand_lp.get("objective", 0.0))) - float(
        baseline_lp.get("economic_objective", baseline_lp.get("objective", 0.0))
    )
    food_relief = max(0.0, float(baseline_lp.get("food_slack", 0.0)) - float(cand_lp.get("food_slack", 0.0)))
    fuel_relief = max(0.0, float(baseline_lp.get("fuel_slack", 0.0)) - float(cand_lp.get("fuel_slack", 0.0)))
    cand_assignments = [a for a in cand_lp.get("assignments", []) if a.get("is_candidate")]
    return {
        "building": building_name,
        "delta_obj": round(delta_obj, 4),
        "delta_econ_obj": round(delta_econ, 4),
        "food_relief": round(food_relief, 4),
        "fuel_relief": round(fuel_relief, 4),
        "candidate_assignments": cand_assignments,
    }

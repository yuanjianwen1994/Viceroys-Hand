"""Combinatorial Storm Survival, Favoring, Consumption Control & Resolve Push Solver."""
from __future__ import annotations

from typing import Any

from ats_advisor.game_db import GameDB
from ats_advisor.mechanics import (
    active_relic_working_debuffs,
    food_runway_seconds,
    hostility_level_info,
    project_species_resolve,
    species_resolve_threshold,
    species_rpm,
)
from ats_advisor.models import SettlementSnapshot


def solve_storm_and_micro(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    h_info = hostility_level_info(snap)
    cur_lvl = h_info["level"]
    wc_assigned = h_info["woodcutters_assigned"]
    per_wc = max(1.0, h_info["effective_pts_per_woodcutter"])
    active_debuffs = active_relic_working_debuffs(snap)

    # 1. Evaluate all discrete (woodcutter_pullback, favor_race) combinations for Storm safety
    favor_candidates: list[str | None] = [None] + [
        r for r, sp in snap.species.items()
        if sp.population > 0 and db.get_race(r).get("canBeFavored", True)
    ]

    # Possible woodcutter pullbacks: 0, or exact counts to drop 1, 2, ... levels, or all woodcutters
    pullback_options: list[int] = [0]
    for target_drop in range(1, cur_lvl + 1):
        pts_needed = snap.hostility.points - ((cur_lvl - target_drop + 1) * 100 - 1)
        k = int((pts_needed + per_wc - 0.01) // per_wc)
        if 0 < k <= wc_assigned and k not in pullback_options:
            pullback_options.append(k)
    if wc_assigned > 0 and wc_assigned not in pullback_options:
        pullback_options.append(wc_assigned)

    best_storm_plan: dict[str, Any] | None = None
    best_storm_score = -1e9

    for k in sorted(pullback_options):
        new_pts = max(0, snap.hostility.points - int(round(k * per_wc)))
        new_lvl = new_pts // 100
        for fav in favor_candidates:
            proj = project_species_resolve(
                snap, db, season=2, hostility_level_override=new_lvl, favor_race=fav
            )
            min_res = min(
                (v for r, v in proj.items() if snap.species[r].population > 0),
                default=10.0,
            )
            leaving_cnt = sum(
                1 for r, v in proj.items()
                if snap.species[r].population > 0 and v <= 0.0
            )
            # Prefer 0 leaving, minimal woodcutter pullback (keep wood production!), highest min_resolve
            score = -1000.0 * leaving_cnt + min(10.0, min_res) * 5.0 - 1.5 * k - (0.3 if fav else 0.0)
            if score > best_storm_score:
                best_storm_score = score
                best_storm_plan = {
                    "pull_woodcutters": k,
                    "new_hostility_points": new_pts,
                    "new_hostility_level": new_lvl,
                    "favor_race": fav,
                    "projected_storm_resolve": proj,
                    "min_storm_resolve": round(min_res, 1),
                    "leaving_species": [r for r, v in proj.items() if snap.species[r].population > 0 and v <= 0.0],
                }

    # 2. If Storm still has leaving_species even after max pullback + favoring, compute cheapest Hearth Sacrifice
    sacrifice_plan: dict[str, Any] | None = None
    if best_storm_plan and best_storm_plan["leaving_species"]:
        # Hearth sacrifice recipes: Wood (-50 host / 30 wood/min?), Sea Marrow (-80), Coal (-60), Oil (-50)
        # Standard AtS sacrifice: Wood (-50 hostility per stack, ~2.5 wood/sec? 150/min), Coal (-60 host, ~20/min), Oil (-50), Sea Marrow (-80)
        sac_candidates = [
            ("[Crafting] Sea Marrow", 80, 12.0),
            ("[Crafting] Coal", 60, 15.0),
            ("[Crafting] Oil", 50, 20.0),
            ("[Mat Raw] Wood", 50, 60.0),
        ]
        best_sac = None
        for gname, h_red, per_min in sac_candidates:
            stock = snap.goods.get(gname, 0)
            if stock >= max(5, int(per_min * 0.5)):
                for stacks in (1, 2, 3):
                    if stock >= int(per_min * stacks * 0.5):
                        proj = project_species_resolve(
                            snap, db, season=2,
                            hostility_level_override=max(0, (best_storm_plan["new_hostility_points"] - stacks * h_red) // 100),
                            favor_race=best_storm_plan["favor_race"],
                        )
                        if all(v > 0.0 for r, v in proj.items() if snap.species[r].population > 0):
                            best_sac = {
                                "fuel": gname,
                                "fuel_label": db.t(gname),
                                "stacks": stacks,
                                "hostility_reduction": stacks * h_red,
                                "projected_resolve": proj,
                            }
                            break
                if best_sac:
                    break
        sacrifice_plan = best_sac

    # 3. Drizzle/Clearance Optimal Favoring (maximize RPM without pushing anyone < 1)
    best_rep_plan: dict[str, Any] = {"favor_race": None, "total_rpm": 0.0, "per_species_rpm": {}}
    best_rep_val = -1e9
    for fav in favor_candidates:
        proj = project_species_resolve(
            snap, db, season=snap.season if snap.season != 2 else 0,
            hostility_level_override=snap.hostility.level, favor_race=fav
        )
        min_res = min((v for r, v in proj.items() if snap.species[r].population > 0), default=10.0)
        if min_res <= 1.0 and fav is not None:
            continue
        rpm_map: dict[str, float] = {}
        tot_rpm = 0.0
        for rname, sp in snap.species.items():
            if sp.population <= 0:
                continue
            thr = species_resolve_threshold(rname, sp.reputation_gained, snap.prestige, db)
            r_rpm = species_rpm(rname, proj[rname], sp.population, thr, db)
            rpm_map[rname] = round(r_rpm, 3)
            tot_rpm += r_rpm
        val = tot_rpm * 100.0 + min_res * 0.01 - (0.05 if fav else 0.0)
        if val > best_rep_val:
            best_rep_val = val
            best_rep_plan = {
                "favor_race": fav,
                "favor_label": db.t(fav) if fav else "不偏袒 (None)",
                "total_rpm": round(tot_rpm, 3),
                "per_species_rpm": rpm_map,
                "projected_resolve": proj,
            }

    # 4. Optimal Consumption Control & Resolve Win Push Detection
    consumption_advice: list[dict[str, Any]] = []
    push_candidates: list[dict[str, Any]] = []
    rep_needed = max(0.0, float(snap.reputation_to_win) - snap.reputation)
    built_insts = {b.model for b in snap.buildings if b.category == "institution"}
    avail_service_needs: set[str] = set()
    for inst in built_insts:
        avail_service_needs.update(db.get_building(inst).get("providedNeeds") or [])

    produced_goods: set[str] = {
        str(a.get("output_good", ""))
        for a in (lp_base or {}).get("assignments", [])
        if not a.get("is_candidate") and float(a.get("recommended_workers", 0.0)) > 0.0
    }
    if not produced_goods:
        for b in snap.buildings:
            if b.category in ("workshop", "farm", "camp", "gatherer", "fishing"):
                for rec in db.get_building(b.model).get("recipes") or []:
                    if b.assigned_workers > 0 or not b.active_recipes or any(
                        str(rec.get("producedGood", "")).split("]")[-1].strip().lower() in ar.lower()
                        for ar in b.active_recipes
                    ):
                        og = rec.get("producedGood", "")
                        if og:
                            produced_goods.add(og)
    food_sec = food_runway_seconds(snap, db)

    for rname, sp in snap.species.items():
        if sp.population <= 0:
            continue
        rm = db.get_race(rname)
        thr = species_resolve_threshold(rname, sp.reputation_gained, snap.prestige, db)
        permits = snap.consumption_permits.get(rname, {})
        potential_gain = 0.0
        unlockable_items: list[dict[str, Any]] = []

        for nid in rm.get("needs") or []:
            ninfo = db.get_need(nid)
            ref_good = ninfo.get("referenceGood")
            if not ref_good:
                continue
            if ninfo.get("requiresInstitution") and nid not in avail_service_needs:
                continue
            stock = snap.goods.get(ref_good, 0)
            bonus = float(ninfo.get("resolveBonus", 4))
            currently_allowed = permits.get(ref_good, True)
            gm = db.get_good(ref_good)
            is_complex_food = str(gm.get("category", "")) == "FoodProcessed" or ref_good.startswith("[Food Processed]")
            is_produced = ref_good in produced_goods

            if is_complex_food and is_produced:
                # Never recommend starving villagers of actively produced complex food (multiplies calories + boosts resolve!)
                if not currently_allowed:
                    consumption_advice.append({
                        "species": rname,
                        "species_label": db.t(rname),
                        "good": ref_good,
                        "good_label": db.t(ref_good),
                        "action": "ENABLE",
                        "reason": f"✅ 已稳定量产 {db.t(ref_good)}，建议保持对 {db.t(rname)} 开启消费（既省生食又能稳住满意度）！",
                    })
            elif currently_allowed and stock > 0 and sp.target_resolve > 8.0 and sp.target_resolve < thr - 6.0:
                if not is_produced and (not is_complex_food and stock < 25 or (is_complex_food and stock < 15 and food_sec > 600.0)):
                    consumption_advice.append({
                        "species": rname,
                        "species_label": db.t(rname),
                        "good": ref_good,
                        "good_label": db.t(ref_good),
                        "action": "LOCK",
                        "reason": f"{db.t(rname)} 暂无量产且满意度 {sp.target_resolve:.0f} 距阈值 {thr:.0f} 较远，可暂锁稀缺 {db.t(ref_good)} 留待冲刺。",
                    })
            if stock >= max(6, sp.population):
                if not currently_allowed:
                    potential_gain += bonus
                unlockable_items.append({"need": nid, "good": ref_good, "bonus": bonus, "stock": stock, "allowed": currently_allowed})

        fav_bonus = 5.0 if rm.get("canBeFavored", True) else 0.0
        push_resolve = sp.target_resolve + potential_gain + (fav_bonus if snap.favorite_race != rname else 0.0)
        if push_resolve >= thr and snap.season != 2 and unlockable_items:
            push_rpm = species_rpm(rname, push_resolve, sp.population, thr, db)
            push_candidates.append({
                "species": rname,
                "species_label": db.t(rname),
                "projected_push_resolve": round(push_resolve, 1),
                "threshold": round(thr, 1),
                "push_rpm": round(push_rpm, 3),
                "minutes_for_1_rep": round(1.0 / max(0.01, push_rpm), 2),
                "items_to_enable": [db.t(x["good"]) for x in unlockable_items if not x["allowed"]],
                "can_favor": bool(rm.get("canBeFavored", True)),
            })

    # 5. Rainpunk Engine Comfort / Blightrot Advice
    rainpunk_advice: list[str] = []
    for b in snap.buildings:
        if b.category == "workshop" and b.rainpunk_unlocked and b.assigned_workers > 0:
            # Right dial (engine index 1) gives +5 resolve to workers!
            if len(b.engines) >= 2 and b.engines[1] == 0:
                rainpunk_advice.append(f"{db.t(b.model)} 已开启雨朋克且有工人，可考虑在冲刺声望时微调右侧水泵提供 +5 满意度（注意疫腐囊肿）。")

    # Note: active event debuffs already reflect in snap.hostility/target_resolve;
    # record if an active working debuff will expire cleanly before Storm starts.
    if best_storm_plan is not None:
        clearing = [e for e in active_debuffs["active_list"] if e.get("clears_before_storm")]
        best_storm_plan["clears_before_storm_relief"] = [
            {"label": e["label"], "time_left_sec": e["time_left_sec"], "tags": e["impacts"]["tags"]}
            for e in clearing
        ]

    return {
        "hostility": h_info,
        "storm_plan": best_storm_plan,
        "sacrifice_plan": sacrifice_plan,
        "drizzle_favor_plan": best_rep_plan,
        "consumption_advice": consumption_advice[:10],
        "resolve_push_opportunities": sorted(push_candidates, key=lambda x: -x["push_rpm"]),
        "rainpunk_advice": rainpunk_advice,
        "active_event_debuffs": active_debuffs,
        "rep_remaining": round(rep_needed, 2),
    }

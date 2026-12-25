"""Strategic decision evaluators for Blueprints, Cornerstones, Orders, Newcomers, Trade, Glades, and Embarkation."""
from __future__ import annotations

import math
import re
from typing import Any

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

from ats_advisor.game_db import GameDB
from ats_advisor.lp_optimizer import available_deposit_goods, evaluate_candidate_building
from ats_advisor.mechanics import (
    amber_unit_scale,
    biome_resource_profile,
    blightrot_storm_forecast,
    collect_active_relic_missing_goods,
    collect_active_seal_goods,
    compute_strategic_reserves,
    detect_settlement_archetype,
    food_runway_seconds,
    fuel_runway_seconds,
    hostility_level_info,
    impatience_forecast,
    parse_effect_impacts,
    prestige_modifiers,
    project_species_resolve,
    species_resolve_threshold,
)
from ats_advisor.models import DecisionRecommendation, EmbarkationState, SettlementSnapshot


def _has_building(snap: SettlementSnapshot, bname: str) -> bool:
    return any(b.model == bname for b in snap.buildings) or (bname in snap.unlocked_buildings)


_BUILD_COST_WEIGHTS: dict[str, float] = {
    "[Mat Processed] Planks": 1.0,
    "[Mat Processed] Bricks": 1.0,
    "[Mat Processed] Fabric": 1.0,
    "[Mat Processed] Parts": 2.8,
    "Hearth Parts": 4.0,
    "[Mat Processed] Wildfire Essence": 4.0,
    "[Mat Processed] Pipes": 1.6,
    "[Metal] Copper Bar": 1.2,
    "[Metal] Crystalized Dew": 1.2,
    "[Mat Raw] Wood": 0.2,
    "[Mat Raw] Stone": 0.2,
    "[Mat Raw] Clay": 0.2,
    "[Mat Raw] Leather": 0.2,
    "[Mat Raw] Plant Fiber": 0.2,
    "[Mat Raw] Plant Fibre": 0.2,
    "[Mat Raw] Reeds": 0.2,
}


def _archetype_building_bonus(
    bname: str,
    btype: str,
    recipes: list[dict[str, Any]],
    arch: dict[str, Any],
    matched_species_needs: bool,
) -> tuple[float, str]:
    aid = arch["primary"]["id"]
    goods_str = " ".join(str(r.get("producedGood", "")) for r in recipes)
    if aid == "trade_engine":
        if any(k in bname for k in ("Guild House", "Market", "Forum", "Provisioner", "Supplier", "Scribe")) or "[Packs]" in goods_str:
            return 2.8, f"契合流派【{arch['primary']['name']}】贸易/打包引擎"
    elif aid == "tools_explorer":
        if "[Tools]" in goods_str or "[Metal]" in goods_str or btype == "Mine" or "Explorers" in bname:
            return 3.0, f"契合流派【{arch['primary']['name']}】工具/金属线"
    elif aid == "hostility_rainpunk":
        if any(k in bname for k in ("Temple", "Monastery", "Kiln", "Druid")) or "[Crafting] Coal" in goods_str or "[Crafting] Oil" in goods_str:
            return 3.0, f"契合流派【{arch['primary']['name']}】压敌意/燃料线"
    elif aid == "resolve_service":
        if (btype == "Institution" or any("[Food Processed]" in str(r.get("producedGood", "")) for r in recipes)) and matched_species_needs:
            return 2.5, f"契合流派【{arch['primary']['name']}】满意度冲刺"
    return 0.0, ""


def _archetype_effect_bonus(text_low: str, arch: dict[str, Any]) -> tuple[float, str]:
    aid = arch["primary"]["id"]
    if aid == "trade_engine" and any(k in text_low for k in ("trade", "amber", "guild", "prosper", "route", "贸易", "琥珀")):
        return 4.0, f"高度契合【{arch['primary']['name']}】"
    if aid == "tools_explorer" and any(k in text_low for k in ("tool", "cache", "glade", "explor", "relic", "工具", "空地", "事件")):
        return 4.0, f"高度契合【{arch['primary']['name']}】"
    if aid == "hostility_rainpunk" and any(k in text_low for k in ("hostility", "baptism", "burnt", "flame", "blight", "sacrifice", "敌意", "献祭", "腐化")):
        return 4.0, f"高度契合【{arch['primary']['name']}】"
    if aid == "resolve_service" and any(k in text_low for k in ("resolve", "reputation", "满意度", "声望")):
        return 3.0, f"高度契合【{arch['primary']['name']}】"
    return 0.0, ""


def evaluate_blueprints(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
    archetype: dict[str, Any] | None = None,
) -> DecisionRecommendation | None:
    bp = snap.blueprint_pick
    if bp is None or not bp.options:
        return None

    arch = archetype or detect_settlement_archetype(snap, db, lp_base)
    mods = prestige_modifiers(snap.prestige)
    bprof = biome_resource_profile(snap.biome, db)
    shadow = lp_base.get("shadow_prices", {})
    avail_deposits = available_deposit_goods(snap, db)
    rep_left = max(1.0, float(snap.reputation_to_win) - snap.reputation)
    is_early = snap.year == 1 and snap.season == 0 and len(snap.discovered_glades) == 0

    # Existing best recipe grade per good
    best_existing_grade: dict[str, int] = {}
    for b in snap.buildings:
        for rec in db.get_building(b.model).get("recipes") or []:
            g = rec.get("producedGood", "")
            best_existing_grade[g] = max(best_existing_grade.get(g, 0), int(rec.get("grade", 0)))

    # Active species needs
    species_needs: dict[str, int] = {}
    for rname, sp in snap.species.items():
        if sp.population <= 0:
            continue
        for nid in db.get_race(rname).get("needs") or []:
            species_needs[nid] = species_needs.get(nid, 0) + sp.population

    mat_weights = {
        "[Mat Processed] Planks": 1.0,
        "[Mat Processed] Fabric": 0.50,
        "[Mat Processed] Bricks": 0.45,
    }
    mat_star_vals = {1: 1.6, 2: 3.4, 3: 6.2}
    mat_stage_mult = (1.15 if snap.year <= 3 else 0.65) * (1.15 if snap.prestige >= 6 else 1.0)

    scored_options: list[dict[str, Any]] = []
    for opt in bp.options:
        bname = opt.get("building", "")
        binfo = db.get_building(bname)
        btype = binfo.get("type", "Workshop")
        workplaces = int(binfo.get("workplaces", 2) or 2)
        reasons: list[str] = []

        # 1. Counterfactual LP gain
        cf = evaluate_candidate_building(snap, db, bname, lp_base)
        lp_delta = float(cf.get("delta_obj", 0.0))
        if lp_delta > 0.5:
            reasons.append(f"LP供应链净收益 +{lp_delta:.1f}")

        # 2. Recipes: differentiated building-mat diminishing returns + win/survival engines
        synergy = 0.0
        recipes = binfo.get("recipes") or []
        mat_upgrades: list[tuple[float, str]] = []
        has_scaling_recipe = btype != "Workshop"

        for rec in recipes:
            g = str(rec.get("producedGood", ""))
            grade = int(rec.get("grade", 1))
            gm = db.get_good(g)
            gcat = str(gm.get("category", ""))

            # Needs / complex food / clothing / services matching current species
            matched_need = False
            for nid, pop_cnt in species_needs.items():
                ninfo = db.get_need(nid)
                if ninfo.get("referenceGood") == g:
                    matched_need = True
                    gain = (1.5 + 0.6 * grade) * (pop_cnt / 4.0)
                    if best_existing_grade.get(g, -1) < grade:
                        synergy += gain
                        reasons.append(f"提供 {grade}星 {db.t(g)}（匹配 {pop_cnt} 名居民需求）")
                    else:
                        synergy += gain * 0.25

            is_complex_food = gcat == "FoodProcessed" or g.startswith("[Food Processed]")
            if is_complex_food:
                has_scaling_recipe = True
                if matched_need:
                    synergy += (1.8 if snap.prestige >= 7 else 1.0) * grade

            # Building material upgrades: collect for diminishing-return slot contention scoring
            if g in mat_weights:
                if best_existing_grade.get(g, 0) < grade:
                    m_val = mat_star_vals.get(grade, 1.5 * grade) * mat_weights[g] * mat_stage_mult
                    mat_upgrades.append((m_val, f"升级建材 {grade}星 {db.t(g)}"))
                continue

            # Win-condition / survival engines
            if g in ("[Crafting] Coal", "[Crafting] Oil"):
                has_scaling_recipe = True
                fuel_bonus = 2.4 * grade * (1.35 if (snap.prestige >= 8 or bprof["wood_scarce"]) else 1.0)
                synergy += fuel_bonus
                reasons.append(f"核心燃料引擎 {grade}星 {db.t(g)}")
            elif g == "[Tools] Simple Tools":
                has_scaling_recipe = True
                synergy += 2.6 * grade
                reasons.append(f"声望/开箱核心 {grade}星 {db.t(g)}")
            elif g in ("[Packs] Pack of Luxury Goods", "[Packs] Pack of Trade Goods"):
                has_scaling_recipe = True
                synergy += 1.6 * grade * (1.25 if snap.prestige >= 10 else 1.0)
                reasons.append(f"高阶贸易变现包 {grade}星 {db.t(g)}")
            elif g == "[Packs] Pack of Provisions":
                has_scaling_recipe = True
                synergy += 1.4 * grade * (1.30 if snap.prestige >= 10 else 1.0)
            elif (
                gcat in ("Needs", "Tools", "Metal", "Vessel")
                or g.startswith(("[Needs]", "[Tools]", "[Metal]", "[Vessel]", "[Packs]"))
                or g in ("[Crafting] Flour", "[Crafting] Dye")
            ):
                has_scaling_recipe = True

            if g in shadow and shadow[g] > 1.0:
                synergy += min(6.0, shadow[g] * 0.12)
                reasons.append(f"缓解瓶颈物资 {db.t(g)}")

        # Diminishing returns across Planks / Fabric / Bricks in one building + 2-slot contention
        if mat_upgrades:
            mat_upgrades.sort(key=lambda x: -x[0])
            decay_weights = (1.0, 0.40, 0.20)
            slot_factor = min(1.0, workplaces / 2.5) if workplaces <= 2 else 1.0
            for idx, (m_val, m_reason) in enumerate(mat_upgrades[:3]):
                dw = decay_weights[idx] * (slot_factor if idx > 0 else 1.0)
                synergy += m_val * dw
                reasons.append(m_reason)

        if btype == "Workshop":
            if workplaces >= 3:
                synergy += 1.2
            if not has_scaling_recipe:
                no_scale_pen = 2.8 if snap.year <= 2 else 4.5
                synergy -= no_scale_pen
                reasons.append("⚠️ 仅产基础建材（无食物/燃料/工具/服务赢点），后期易闲置")

        # 3. Institutions
        if btype == "Institution":
            prov = binfo.get("providedNeeds") or []
            matched_pop = sum(species_needs.get(n, 0) for n in prov)
            inst_score = 4.0 + matched_pop * 0.8 + (3.0 if rep_left <= 6 else 0.0)
            synergy += inst_score
            reasons.append(f"服务建筑满足 {', '.join(db.t(n) for n in prov)}（覆盖 {matched_pop} 人次）")

        # 4. Farms / Gatherer Camps deposit & biome fit
        if btype in ("GathererHut", "FishingHut", "Camp", "Mine"):
            matched_raw = [r.get("producedGood") for r in recipes if r.get("producedGood") in avail_deposits]
            if matched_raw:
                synergy += 5.0
                reasons.append(f"匹配已发现资源: {', '.join(db.t(g) for g in matched_raw[:2])}")
            else:
                synergy -= 3.5
                reasons.append("当前已探索区暂无对应资源点（偏赌博）")
        elif btype == "Farm":
            synergy += 4.5 if snap.biome in ("Royal Woodlands", "Coral Forest") else 2.5

        # 4b. Archetype alignment bonus
        any_need_match = any(
            any(db.get_need(nid).get("referenceGood") == rec.get("producedGood") for nid in species_needs)
            for rec in recipes
        ) or (btype == "Institution" and any(n in species_needs for n in (binfo.get("providedNeeds") or [])))
        arch_b, arch_msg = _archetype_building_bonus(bname, btype, recipes, arch, any_need_match)
        if arch_b > 0:
            synergy += arch_b
            reasons.append(arch_msg)

        # 5. P6-scaled Construction Cost & Availability Penalty
        cost = binfo.get("cost") or {}
        total_cost_w = 0.0
        missing_cost_w = 0.0
        cost_parts: list[str] = []
        for g, amt in cost.items():
            req_amt = int(math.ceil(float(amt) * mods["building_cost_mult"]))
            w = _BUILD_COST_WEIGHTS.get(g, 0.5)
            total_cost_w += req_amt * w
            missing_cost_w += max(0, req_amt - int(snap.goods.get(g, 0))) * w
            if req_amt > 0:
                cost_parts.append(f"{db.t(g).split(' ')[0]}×{req_amt}")
        year_urgency = 1.35 if snap.year <= 2 else (1.05 if snap.year <= 4 else 0.75)
        cost_pen = min(9.5, total_cost_w * 0.24 * year_urgency + missing_cost_w * 0.22 * year_urgency)
        if total_cost_w >= 9.0:
            reasons.append(f"建造成本高（{'+'.join(cost_parts[:3])}，成本惩罚 -{cost_pen:.1f}）")

        total_score = round(lp_delta * 1.4 + synergy - cost_pen, 2)
        if not reasons:
            reasons.append(f"{db.t(bname)} ({btype})")

        scored_options.append({
            "id": bname,
            "label": db.t(bname),
            "set": opt.get("set", ""),
            "score": total_score,
            "lp_delta": round(lp_delta, 2),
            "synergy": round(synergy, 2),
            "cost_penalty": round(cost_pen, 2),
            "reasons": reasons[:4],
        })

    scored_options.sort(key=lambda x: -x["score"])
    best = scored_options[0]

    # Reroll EV check
    reroll_note = ""
    if bp.rerolls_left > 0:
        amber = snap.goods.get("[Valuable] Amber", 0)
        can_afford = (snap.prestige < 4) or (amber >= 10)
        if best["score"] < 4.5 and can_afford:
            reroll_note = f"当前最优得分偏低 ({best['score']})，且有 {bp.rerolls_left} 次重随机会，可考虑重随！"

    wait_note = ""
    if is_early and best["score"] < 12.0:
        wait_note = "⏳ 第1年雨季未开空地前建议先观望，开第一块危险空地后再定夺蓝图！"

    summary = wait_note or reroll_note or f"推荐选择 {best['label']}（综合分 {best['score']}）"
    return DecisionRecommendation(
        category="blueprint",
        title="蓝图三选一 / Blueprint Draft",
        best_option=best["label"],
        action_summary=summary,
        options=scored_options,
        meta={"is_wild": bp.is_wild, "rerolls_left": bp.rerolls_left, "wait_recommended": bool(wait_note)},
    )


def _score_effect_value(
    effect_id: str,
    snap: SettlementSnapshot,
    db: GameDB,
    shadow: dict[str, float],
    archetype: dict[str, Any] | None = None,
) -> tuple[float, list[str], str]:
    """Score a Cornerstone / Trader Perk using archetype, difficulty, remaining years, and bottlenecks."""
    eff = db.get_effect(effect_id)
    years_rem = max(1.5, 7.0 - snap.year)
    text = f"{effect_id} {eff.get('en','')} {eff.get('desc_en','')} {eff.get('desc_zh','')}".lower()
    score = 5.0
    reasons: list[str] = []

    if "hostility" in text and any(w in text for w in ("-", "reduc", "lower", "less", "decreas", "敌意", "降低", "减少")):
        mult = max(1.0, snap.hostility.multiplier)
        score += 14.0 + 4.0 * mult
        reasons.append("降敌意核心效果：高难度生存与冲刺神器")
    elif "hostility" in text and any(w in text for w in ("+", "gain", "increas", "增加")):
        score -= 4.0
        reasons.append("注意：附带增加敌意副作用")

    if any(w in text for w in ("reputation", "声望", "resolve", "满意度")):
        score += 11.0
        reasons.append("直接加速声望获取或全局满意度")

    for gid, gm in db.all_goods().items():
        gn = gm.get("en", "").lower()
        if gn and len(gn) > 3 and gn in text:
            sp_w = min(6.0, shadow.get(gid, 0.5) * 0.2)
            score += 4.0 + years_rem * 1.2 + sp_w
            reasons.append(f"强化物资 {db.t(gid)}（剩余约 {years_rem:.1f} 年复利）")
            break

    if any(w in text for w in ("amber", "trade", "trader", "琥珀", "贸易", "商人")):
        score += 8.0 + years_rem * 0.8
        reasons.append("增强贸易与琥珀经济滚雪球")

    if any(w in text for w in ("fuel", "burn", "woodcutter", "speed", "燃料", "伐木", "速度")):
        score += 6.5
        reasons.append("全局效率或燃料续航增益")

    if archetype is not None:
        ab, amsg = _archetype_effect_bonus(text, archetype)
        if ab > 0:
            score += ab
            reasons.append(amsg)

    desc = eff.get("desc_zh") or eff.get("desc_en") or ""
    if not reasons:
        reasons.append(desc or "通用被动增益")
    return score, reasons, desc


def evaluate_cornerstones(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
    archetype: dict[str, Any] | None = None,
) -> DecisionRecommendation | None:
    cs = snap.cornerstone_pick
    if not cs.options:
        return None

    arch = archetype or detect_settlement_archetype(snap, db, lp_base)
    shadow = lp_base.get("shadow_prices", {})
    scored: list[dict[str, Any]] = []

    for cid in cs.options:
        score, reasons, desc = _score_effect_value(cid, snap, db, shadow, archetype=arch)
        scored.append({
            "id": cid,
            "label": db.t(cid),
            "score": round(score, 2),
            "desc": desc,
            "reasons": reasons[:3],
        })

    scored.sort(key=lambda x: -x["score"])
    best = scored[0]
    decline_val = 9.0  # +10 Amber decline payoff benchmark
    action = f"推荐选择 {best['label']}"
    if best["score"] < decline_val:
        action = f"选项整体较弱（最高 {best['score']} < 拒绝基准 {decline_val}），建议【拒绝拿 +10 琥珀】" + (
            f" 或使用重随 ({cs.rerolls_left}次)" if cs.rerolls_left > 0 else ""
        )

    return DecisionRecommendation(
        category="cornerstone",
        title="基石选择 / Cornerstone Draft",
        best_option=best["label"],
        action_summary=action,
        options=scored,
        meta={"rerolls_left": cs.rerolls_left, "decline_benchmark": decline_val},
    )


def evaluate_orders(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
) -> DecisionRecommendation | None:
    ready_orders = [o for o in snap.orders if o.picked and not o.is_failed and o.can_complete]
    unpicked = [o for o in snap.orders if not o.picked and not o.is_failed and o.seen and o.picks]

    if not ready_orders and not unpicked:
        return None

    imp_info = impatience_forecast(snap)
    options: list[dict[str, Any]] = []
    summary_parts: list[str] = []

    for o in ready_orders:
        trap = imp_info["impatience_hostility_trap"] and snap.season == 2
        status = "⚠️ 先别交！风暴期交指令降焦躁会触发敌意升级" if trap else "✅ 可立即交付（+1 声望）"
        options.append({
            "id": o.model,
            "label": db.t(o.model),
            "type": "ready",
            "score": 5.0 if trap else 25.0,
            "reasons": [status, f"奖励: {', '.join(db.t(r) for r in o.rewards)}"],
        })
        if trap:
            summary_parts.append(f"暂停交付 {db.t(o.model)}（防降焦躁跳敌意）")
        else:
            summary_parts.append(f"立即交付 {db.t(o.model)}")

    for o in unpicked:
        # Score each pick inside this order slot
        for pk in o.picks:
            mname = str(pk.get("model", ""))
            rews = [str(r) for r in (pk.get("rewards") or [])]
            sc = 10.0
            reasons: list[str] = []
            # Reward value
            for rw in rews:
                low = rw.lower()
                if "parts" in low or "tools" in low or "hearth" in low:
                    sc += 4.5
                elif "villager" in low:
                    sc += 2.5 if snap.total_population < 22 else 1.0
                else:
                    sc += 2.0
            # Timed order penalty
            if o.should_be_failable or "timed" in mname.lower():
                sc -= 2.5
                reasons.append("限时指令：需确保可按时交付")
            reasons.append(f"槽位#{o.id} 奖励: {', '.join(rews)}")
            options.append({
                "id": mname,
                "label": db.t(mname),
                "type": f"slot_{o.id}",
                "score": round(sc, 2),
                "reasons": reasons,
            })

    options.sort(key=lambda x: -x["score"])
    best = options[0]
    return DecisionRecommendation(
        category="orders",
        title="女王指令 / Queen's Orders",
        best_option=best["label"],
        action_summary="；".join(summary_parts) if summary_parts else f"优先关注 {best['label']}",
        options=options[:8],
    )


def evaluate_newcomers(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
    archetype: dict[str, Any] | None = None,
) -> DecisionRecommendation | None:
    if not snap.newcomers:
        return None

    arch = archetype or detect_settlement_archetype(snap, db, lp_base)
    t_min = int(arch["target_pop_min"])
    t_max = int(arch["target_pop_max"])
    pop = snap.total_population
    food_sec = food_runway_seconds(snap, db)
    shadow = lp_base.get("shadow_prices", {})
    labor_val = max(2.5, float(lp_base.get("labor_shadow_value", 3.5)))
    h_mult = max(1.0, snap.hostility.multiplier)
    scored: list[dict[str, Any]] = []

    for grp in snap.newcomers:
        tot_ppl = sum(grp.races.values())
        synergy = 0.0
        for rname, cnt in grp.races.items():
            sp = snap.species.get(rname)
            if sp and sp.population > 0:
                synergy += cnt * 1.6  # reinforces existing species instead of diluting needs
            else:
                synergy += cnt * 0.7
        goods_val = sum(amt * min(2.5, max(0.3, shadow.get(g, 0.4) * 0.25)) for g, amt in grp.goods.items())
        # Hearth milestone & archetype expansion bonus so players don't stay stifled at ~16 pop
        milestone_bonus = 0.0
        if pop < 18:
            milestone_bonus = tot_ppl * 3.6
        elif pop < t_min:
            milestone_bonus = tot_ppl * 2.4
        elif pop < t_max:
            milestone_bonus = tot_ppl * 0.8

        host_cost = tot_ppl * 2.0 * h_mult * 0.25
        upkeep_cost = tot_ppl * (1.0 if snap.prestige >= 7 else 0.55)
        score = round(tot_ppl * min(5.5, labor_val * 0.9) + synergy + goods_val + milestone_bonus - host_cost - upkeep_cost, 2)

        race_str = " + ".join(f"{db.t(r)}×{c}" for r, c in grp.races.items())
        good_str = ", ".join(f"{db.t(g)}×{a}" for g, a in grp.goods.items())
        grp_reasons = [
            f"人口 +{tot_ppl} → 达 {pop + tot_ppl} 人（目标区间 {t_min}–{t_max}，20+ 人可冲 3 级火塘/副火塘 -40 敌意）",
            f"随行物资: {good_str}（永久敌意 +{int(round(tot_ppl * 2.0 * h_mult))}）" if good_str else f"永久敌意 +{int(round(tot_ppl * 2.0 * h_mult))}",
        ]
        scored.append({
            "id": f"caravan_{grp.index + 1}",
            "label": f"流民团 #{grp.index + 1}: {race_str}",
            "score": score,
            "population_gain": tot_ppl,
            "hostility_added": int(round(tot_ppl * 2.0 * h_mult)),
            "reasons": grp_reasons,
        })

    scored.sort(key=lambda x: -x["score"])
    best = scored[0]
    hold_note = ""
    if snap.season == 2:
        hold_note = "⏳ 当前处于风暴季，建议先暂缓接收流民——等风暴结束进入雨季立刻接下（避免风暴敌意陡增）！"
    elif food_sec < 240.0 and pop > 0:
        hold_note = f"⚠️ 当前口粮储备仅余 {int(food_sec)} 秒，建议暂缓接人、先补足食物再接流民！"
    elif pop >= t_max and best["score"] < 4.0:
        hold_note = f"⚠️ 当前人口 ({pop}) 已超过【{arch['primary']['name']}】建议上限 {t_max}，仅在急缺特定工位时接收。"

    return DecisionRecommendation(
        category="newcomers",
        title="流民接收 / Newcomers",
        best_option=best["label"],
        action_summary=hold_note or f"推荐接收 {best['label']}（向 {t_min}–{t_max} 目标扩编，净收益分 {best['score']}）",
        options=scored,
    )


def _parse_trader_effect(eff: Any) -> tuple[str, float]:
    if isinstance(eff, dict):
        eid = str(eff.get("name") or eff.get("effect") or eff.get("model") or eff.get("id") or "")
        px = float(eff.get("price") or eff.get("amberPrice") or eff.get("cost") or 15.0)
        return eid, max(1.0, px)
    return str(eff or ""), 15.0


_EVENT_COMMON_SOLVERS = {
    "[Crafting] Oil",
    "[Crafting] Coal",
    "[Crafting] Sea Marrow",
    "[Mat Raw] Stone",
    "[Mat Raw] Resin",
    "[Needs] Incense",
    "[Needs] Scrolls",
    "[Needs] Training Gear",
    "[Tools] Simple Tools",
}


def _evaluate_trader_buys(
    snap: SettlementSnapshot,
    db: GameDB,
    shadow: dict[str, float],
    arch: dict[str, Any],
    amber: int,
    a_scale: float,
) -> tuple[list[dict[str, Any]], list[tuple[float, float, float, str]]]:
    """Evaluate all 6 Trader BUY categories: Perks, Tools, Resolve Push, Orders/Events/Build, Workshop Inputs, Rescue."""
    buy_items: list[dict[str, Any]] = []
    buy_targets: list[tuple[float, float, float, str]] = []  # (roi, target_cost_amber, buy_val, label)

    aid = arch["primary"]["id"]
    rep_left = max(0.5, float(snap.reputation_to_win) - snap.reputation)
    food_sec = food_runway_seconds(snap, db)
    fuel_sec = fuel_runway_seconds(snap, db)
    blight_fc = blightrot_storm_forecast(snap)
    unresolved_relics = sum(1 for rel in snap.active_relics if not rel.investigation_finished)

    avail_service_needs: set[str] = set()
    workshop_inputs: dict[str, list[str]] = {}
    relic_missing = collect_active_relic_missing_goods(snap, db)
    seal_goods = collect_active_seal_goods(snap, db)
    for b in snap.buildings:
        binfo = db.get_building(b.model)
        if b.category == "institution":
            avail_service_needs.update(binfo.get("providedNeeds") or [])
        elif b.category in ("workshop", "mine", "farm"):
            for rec in binfo.get("recipes") or []:
                if int(rec.get("grade", 0)) >= 2:
                    for slot in rec.get("ingredients") or []:
                        for alt in slot:
                            gn = str(alt.get("good", ""))
                            if gn:
                                workshop_inputs.setdefault(gn, [])
                                blbl = db.t(b.model).split(" (")[0]
                                if blbl not in workshop_inputs[gn]:
                                    workshop_inputs[gn].append(blbl)

    order_needs: set[str] = set()
    for o in snap.orders:
        if o.picked and not o.is_failed and not o.can_complete:
            om = o.model.lower()
            for gid, gm in db.all_goods().items():
                en = gm.get("en", "").lower()
                if en and len(en) > 3 and en in om:
                    order_needs.add(gid)

    good_species_fit: dict[str, tuple[int, list[str], float]] = {}
    for rname, sp in snap.species.items():
        if sp.population <= 0:
            continue
        thr = species_resolve_threshold(rname, sp.reputation_gained, snap.prestige, db)
        for nid in db.get_race(rname).get("needs") or []:
            ninfo = db.get_need(nid)
            ref = ninfo.get("referenceGood")
            if not ref:
                continue
            if ninfo.get("requiresInstitution") and nid not in avail_service_needs:
                continue
            bonus = float(ninfo.get("resolveBonus", 4.0))
            pop_sum, push_list, _ = good_species_fit.get(ref, (0, [], bonus))
            if sp.target_resolve < thr <= sp.target_resolve + bonus:
                push_list.append(db.t(rname).split(" (")[0])
            good_species_fit[ref] = (pop_sum + sp.population, push_list, bonus)

    for eff_raw in snap.trader.offered_effects:
        eid, price = _parse_trader_effect(eff_raw)
        if not eid:
            continue
        eff_score, eff_reasons, _ = _score_effect_value(eid, snap, db, shadow, archetype=arch)
        if eff_score >= 9.0:
            roi = (eff_score - 4.0) / max(4.0, price)
            lbl = f"[买入特性] {db.t(eid)} (约 {price:.0f} 琥珀)"
            buy_targets.append((roi, price, eff_score * 0.9, db.t(eid)))
            buy_items.append({
                "id": f"buy_perk:{eid}",
                "kind": "trader_buy",
                "label": lbl,
                "score": round(roi * 8.0 + eff_score * 0.35, 2),
                "ready": amber >= price,
                "reasons": eff_reasons[:2],
            })

    for gname, amt in snap.trader.goods.items():
        if amt <= 0 or gname == "[Valuable] Amber":
            continue
        gm = db.get_good(gname)
        gcat = str(gm.get("category", ""))
        buy_px = max(0.2, float(gm.get("tradingBuyValue", 1.0)) / a_scale)
        stock = snap.goods.get(gname, 0)
        sp_val = float(shadow.get(gname, 0.0))

        best_val = 0.0
        tag = "[买入]"
        rec_qty = min(amt, 6)
        reasons: list[str] = []

        if gname in ("[Tools] Simple Tools", "[Tools] Infused Tools"):
            rec_qty = min(amt, 8)
            tools_val = 14.0 + (4.5 if aid == "tools_explorer" else 0.0) + (3.0 if (rep_left <= 6.0 or unresolved_relics > 0) else 0.0)
            if tools_val > best_val:
                best_val = tools_val
                tag = "[买入工具]"
                reasons = [f"开箱/事件直接拿声望神器（建议购入 {rec_qty} 个，约 {rec_qty * buy_px:.1f} 琥珀）"]

        if gname in good_species_fit:
            mpop, push_races, nbonus = good_species_fit[gname]
            is_need_or_cf = gcat in ("Needs", "FoodProcessed") or gname.startswith(("[Needs]", "[Food Processed]"))
            if is_need_or_cf and mpop > 0:
                if push_races and stock < mpop * 2:
                    rec_qty = min(amt, max(8, mpop * 2 - stock))
                    val = 15.0 + nbonus * 1.2 + (2.5 if aid == "resolve_service" else 0.0)
                    if val > best_val:
                        best_val = val
                        tag = "[买入冲声望]"
                        reasons = [f"🔥 买入后可助力 {'、'.join(push_races)} 突破声望阈值！（购 {rec_qty} 约 {rec_qty * buy_px:.1f} 琥珀）"]
                elif stock < mpop and (aid in ("trade_engine", "resolve_service") or amber >= 12):
                    rec_qty = min(amt, max(6, mpop))
                    val = 7.5 + nbonus * 0.6
                    if val > best_val:
                        best_val = val
                        tag = "[买入补满意度]"
                        reasons = [f"匹配 {mpop} 名居民需求（当前库存储备偏少：{stock}）"]

        if gname in order_needs and stock < 15:
            rec_qty = min(amt, max(6, 15 - stock))
            val = 12.5
            if val > best_val:
                best_val = val
                tag = "[买入交指令]"
                reasons = [f"加速完成进行中女王指令拿 +1 声望（补 {rec_qty} 个约 {rec_qty * buy_px:.1f} 琥珀）"]

        if gname in relic_missing:
            rm_info = relic_missing[gname]
            rec_qty = min(amt, max(2, int(rm_info["missing"])))
            val = 15.5 if rm_info.get("urgent") else 12.5
            if val > best_val:
                best_val = val
                tag = "[买入解当前事件]"
                reasons = [f"🚨 精确补齐【{rm_info['relic']}】所需物资（缺 {rm_info['missing']} 个，购 {rec_qty} 约 {rec_qty * buy_px:.1f} 琥珀）"]
        elif gname in seal_goods and stock < 18:
            rec_qty = min(amt, max(4, 15 - stock))
            val = 15.0
            if val > best_val:
                best_val = val
                tag = "[买入推封印]"
                reasons = [f"🔮 古老封印当前阶段任务所需物资（补 {rec_qty} 个约 {rec_qty * buy_px:.1f} 琥珀）"]

        if unresolved_relics > 0 and gname in _EVENT_COMMON_SOLVERS and stock < 12:
            rec_qty = min(amt, 8)
            val = 11.0
            if val > best_val:
                best_val = val
                tag = "[买入解事件]"
                reasons = [f"当前有 {unresolved_relics} 个未解决空地事件，常备关键解决物资"]

        if ((gname == "[Mat Processed] Parts" and stock < 8)
                or (gname == "[Mat Processed] Wildfire Essence" and stock < 2)
                or (gname in ("[Mat Processed] Planks", "[Mat Processed] Bricks", "[Mat Processed] Fabric") and stock < 10)):
            rec_qty = min(amt, 4 if "Parts" in gname or "Wildfire" in gname else 8)
            val = 9.5 + (2.0 if snap.prestige >= 6 else 0.0)
            if val > best_val:
                best_val = val
                tag = "[买入补基建]"
                reasons = [f"关键基建建材/核心件偏紧（当前仅 {stock}），直接补料提速建造"]

        if gname in workshop_inputs and stock < 12 and buy_px <= 1.5:
            rec_qty = min(amt, 10)
            val = 8.5 + (1.5 if aid in ("trade_engine", "resolve_service") else 0.0)
            if val > best_val:
                best_val = val
                tag = "[买入原料]"
                reasons = [f"单价低 ({buy_px:.1f} 琥珀)，直接喂给已建高星工坊: {', '.join(workshop_inputs[gname][:2])}"]

        emerg_food = food_sec < 420.0 and bool(gm.get("eatable"))
        emerg_fuel = fuel_sec < 420.0 and bool(gm.get("canBeBurned"))
        emerg_blight = blight_fc.get("purging_fire_needed", 0) > 0 and gname in ("[Crafting] Coal", "[Mat Raw] Wood")
        if emerg_food or emerg_fuel or emerg_blight:
            rec_qty = min(amt, 12)
            val = 16.0
            if val > best_val:
                best_val = val
                tag = "[买入应急]"
                reasons = [
                    "🚨 食物续航告急，紧急买粮防饥饿" if emerg_food
                    else ("🚨 燃料续航告急，防风暴灭灶" if emerg_fuel else "🚨 疫腐囊肿告急，急补燃料烧净化之火")
                ]
        elif sp_val >= 0.08:
            val = 6.0 + min(8.0, sp_val * 25.0)
            if val > best_val:
                best_val = val
                tag = "[买入瓶颈]"
                reasons = [f"LP 影子价较高 ({sp_val:.2f})，买入可直接打通当前供应链瓶颈"]

        if best_val <= 0.0:
            continue

        total_cost = round(rec_qty * buy_px, 1)
        roi = best_val / max(1.0, buy_px * 3.0)
        score = round(roi * 6.0 + best_val * 0.45, 2)
        buy_targets.append((roi, total_cost, best_val, f"{tag} {db.t(gname)}"))
        buy_items.append({
            "id": f"buy:{gname}",
            "kind": "trader_buy",
            "label": f"{tag} {db.t(gname)} ×{rec_qty} (单价 {buy_px:.1f} / 共 {total_cost:.1f} 琥珀, 商队库存 {amt})",
            "score": score,
            "ready": amber >= buy_px,
            "reasons": reasons[:2],
        })

    return buy_items, buy_targets


def evaluate_trade(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
    archetype: dict[str, Any] | None = None,
) -> DecisionRecommendation | None:
    """Difficulty-, Biome-, Archetype-, Reserve-aware Trade & 2-Ply Visiting Trader evaluator."""
    arch = archetype or detect_settlement_archetype(snap, db, lp_base)
    shadow = lp_base.get("shadow_prices", {})
    tmult = prestige_modifiers(snap.prestige)["trade_value_mult"]
    a_scale = amber_unit_scale(db)
    reserves = compute_strategic_reserves(snap, db, lp_base)
    bprof = biome_resource_profile(snap.biome, db)
    amber = snap.goods.get("[Valuable] Amber", 0)
    items: list[dict[str, Any]] = []

    # 1. Trade Routes (bypass P10+ trader nerf; strictly enforce strategic/survival reserves)
    prov_stock = snap.goods.get("[Packs] Pack of Provisions", 0)
    for r in snap.trade_routes:
        if r.accepted:
            continue
        stock = snap.goods.get(r.good_name, 0)
        rinfo = reserves.get(r.good_name, {
            "route_reserve": 0, "hard_locked": False, "strategic_unit_value": 0.5, "lock_reason": "",
        })
        has_stock = stock >= r.good_amount and prov_stock >= r.fuel_provisions
        post_stock = stock - r.good_amount
        route_floor = int(rinfo["route_reserve"])
        violates_reserve = has_stock and (bool(rinfo["hard_locked"]) or post_stock < route_floor)
        ready = has_stock and not violates_reserve

        opp_cost = r.good_amount * float(rinfo["strategic_unit_value"]) + r.fuel_provisions * 1.4
        amber_per_prov = r.price_amber / max(1.0, float(r.fuel_provisions))
        standing_bonus = (3.5 if snap.year <= 4 and r.standing_level <= 2 else 1.2) * (1.25 if snap.prestige >= 10 else 1.0)
        p10_route_bonus = 2.5 if snap.prestige >= 10 else 0.0
        net_score = (r.price_amber * 1.25 - opp_cost * 0.75) + amber_per_prov * 1.2 + standing_bonus + p10_route_bonus
        if violates_reserve:
            net_score -= 22.0
        elif not has_stock:
            net_score -= 8.0

        reasons = [
            f"每包供给换 {amber_per_prov:.1f} 琥珀 | 城镇好感 Lv.{r.standing_level}"
            + (" | P10+ 商路免减半优先" if snap.prestige >= 10 else "")
        ]
        if violates_reserve:
            reasons.append(f"⚠️ 发车将跌破战略保留线（需保留≥{route_floor}，当前{stock}：{rinfo['lock_reason']}）")
        elif ready:
            reasons.append(f"发车后余量安全（剩 {post_stock} ≥ 保留线 {route_floor}）")
        else:
            reasons.append(f"库存不足（需 {r.good_amount}，现有 {stock}；供给 {prov_stock}/{r.fuel_provisions}）")

        items.append({
            "id": f"route:{r.town_id}:{r.good_name}",
            "kind": "trade_route",
            "label": f"[商路] {db.t(r.good_name)}×{r.good_amount} → {r.price_amber} 琥珀 (耗供给×{r.fuel_provisions})",
            "score": round(net_score, 2),
            "ready": ready,
            "reasons": reasons,
        })

    # 2. Visiting Trader — Ply 2: Evaluate all 6 BUY categories + compute combo targets
    if snap.trader.present:
        buy_items, buy_targets = _evaluate_trader_buys(snap, db, shadow, arch, amber, a_scale)
        items.extend(buy_items)

        # Determine Amber Marginal Utility from immediate tactical sinks (unaffordable high-ROI buys + P19 tax)
        p19_tax_gap = max(0, (6 if snap.prestige >= 19 else 0) - amber)
        combo_candidates: list[tuple[str, float, float, float]] = []  # (label, gap, target_val, priority)
        for roi, cost_a, val, lbl in buy_targets:
            if cost_a > amber and roi >= 0.65:
                combo_candidates.append((lbl, cost_a - amber, val, roi * 10.0 + val))
        if p19_tax_gap > 0:
            combo_candidates.append((
                "P19+ 危险空地开地税储备 (6 琥珀)",
                float(p19_tax_gap),
                float(p19_tax_gap) * 2.6,
                13.5 + p19_tax_gap * 2.6,
            ))

        combo_target: tuple[str, float, float, float] | None = None
        if combo_candidates:
            combo_candidates.sort(key=lambda x: -x[3])
            combo_target = combo_candidates[0]
            amber_utility = min(1.85, 1.15 + combo_target[3] * 0.015)
        else:
            amber_utility = 0.75 if snap.prestige >= 10 else 0.95

        # 3. Visiting Trader — Ply 1: Evaluate surplus selling & 2-Ply Combo
        sell_candidates_count = 0
        blocked_core: list[str] = []
        for gname, stock in snap.goods.items():
            if gname == "[Valuable] Amber" or stock <= 0:
                continue
            rinfo = reserves.get(gname, {
                "reserve": 0, "sellable_surplus": stock, "hard_locked": False,
                "is_trade_pack": False, "strategic_unit_value": 0.5, "lock_reason": "",
            })
            if rinfo["hard_locked"] or int(rinfo["sellable_surplus"]) <= 0:
                if stock >= 5:
                    blocked_core.append(db.t(gname))
                continue

            surplus = int(rinfo["sellable_surplus"])
            reserve = int(rinfo["reserve"])
            gm = db.get_good(gname)
            cat = str(gm.get("category", ""))
            sval = (float(gm.get("tradingSellValue", 0.0)) / a_scale) * tmult
            if sval < 0.1:
                continue

            opp_unit = float(rinfo["strategic_unit_value"])
            # Trade packs have no survival/construction use; at P10+ their combo opportunity cost is only foregone route premium
            combo_opp_unit = opp_unit * (0.65 if rinfo["is_trade_pack"] else 1.10)

            # Check 2-Ply Combo first when there is a concrete tactical Amber sink
            if combo_target is not None:
                tgt_lbl, buy_gap, tgt_val, _ = combo_target
                if surplus * sval >= max(1.0, buy_gap * 0.45):
                    qty_needed = min(surplus, max(1, math.ceil(buy_gap / sval)))
                    amber_gain = qty_needed * sval
                    combo_gain = tgt_val - qty_needed * combo_opp_unit
                    if combo_gain > 1.5:
                        sell_candidates_count += 1
                        items.append({
                            "id": f"combo:{gname}",
                            "kind": "trader_combo",
                            "label": f"[买卖连招] 卖出盈余 {db.t(gname)}×{qty_needed} (换 {amber_gain:.1f} 琥珀) → 买入 {tgt_lbl}",
                            "score": round(combo_gain + (4.0 if rinfo["is_trade_pack"] else 0.0), 2),
                            "ready": True,
                            "reasons": [
                                f"安全保留线 {reserve}（总库存 {stock}，仅动用盈余 {qty_needed}/{surplus}）",
                                f"P{snap.prestige} 环境下折扣变现仅用于立刻换取高回报目标（净增益 +{combo_gain:.1f}）",
                            ],
                        })
                        continue

            # Standalone trader sell (blocked at A10-A20 unless Trade Pack / unreserved Valuable with clear net margin)
            unit_net = sval * amber_utility - opp_unit
            allow_standalone = (unit_net > 0.15) and (
                snap.prestige < 10 or rinfo["is_trade_pack"] or ((cat == "Valuable" or gname.startswith("[Valuable] ")) and reserve == 0)
            )
            if allow_standalone:
                sell_candidates_count += 1
                total_gain = surplus * sval
                items.append({
                    "id": f"sell:{gname}",
                    "kind": "trader_sell",
                    "label": f"[卖出盈余] {db.t(gname)}×{surplus} (留存 {reserve}, 收 {total_gain:.1f} 琥珀)",
                    "score": round(min(14.0, surplus * unit_net * 0.5 + (3.0 if rinfo["is_trade_pack"] else 0.0)), 2),
                    "ready": True,
                    "reasons": [
                        f"单价 {sval:.2f} 琥珀（{snap.prestige}级难度贸易系数 {tmult:.1f}x），扣除安全保留 {reserve} 后净赚",
                        "贸易包专为变现设计" if rinfo["is_trade_pack"] else f"当前群落 {bprof['biome']} 可持续再生盈余",
                    ],
                })

        # 4. Explicit Hold-Assets recommendation when selling to trader is unprofitable
        if sell_candidates_count == 0:
            p_note = f"当前 P{snap.prestige} 难度下商人收购价减半 (0.5x)，变现极亏；" if snap.prestige >= 10 else "当前无明显高于机会成本的变现需求；"
            prot_str = "、".join(blocked_core[:5]) if blocked_core else "当前所有基础与核心物资"
            items.append({
                "id": "hold_assets",
                "kind": "hold_assets",
                "label": "🛡️ 建议保留当前库存，不向商人贱卖物资",
                "score": 4.5,
                "ready": True,
                "reasons": [
                    f"{p_note}已跳过低价值折价变现，优先通过商路赚取琥珀。",
                    f"受多季安全线/核心资产保护物资: {prot_str}",
                ],
            })

    if not items:
        return None
    items.sort(key=lambda x: (-int(x.get("ready", False)), -x["score"]))
    best = items[0]
    if snap.trader.present:
        buys_sorted = sorted((i for i in items if i["kind"] == "trader_buy"), key=lambda x: -x["score"])
        sells_sorted = sorted((i for i in items if i["kind"] in ("trader_combo", "trader_sell", "hold_assets")), key=lambda x: -x["score"])
        parts_sum = []
        if buys_sorted:
            parts_sum.append("推荐买入: " + buys_sorted[0]["label"])
        if sells_sorted:
            parts_sum.append("出售决策: " + sells_sorted[0]["label"])
        action_summary = f"商人 {db.t(snap.trader.trader)} 在村中 | " + ("；".join(parts_sum) if parts_sum else best["label"])
    else:
        action_summary = best["label"]
    return DecisionRecommendation(
        category="trade",
        title="商路与商人套利 / Trade & Trader Arbitrage",
        best_option=best["label"],
        action_summary=action_summary,
        options=items[:12],
    )


def _simulate_storm_with_debuff(
    snap: SettlementSnapshot,
    db: GameDB,
    deb_imp: dict[str, Any],
) -> list[str]:
    """Simulate Storm resolve adding not-yet-applied temporary working debuffs."""
    extra_pts = int(deb_imp.get("hostility_delta", 0))
    new_lvl = max(0, (snap.hostility.points + extra_pts) // 100)
    proj = project_species_resolve(snap, db, season=2, hostility_level_override=new_lvl)
    gres = int(deb_imp.get("global_resolve_delta", 0))
    race_d = deb_imp.get("race_resolve_deltas") or {}
    crashes: list[str] = []
    for rname, sp in snap.species.items():
        if sp.population <= 0:
            continue
        val = proj.get(rname, 0.0) + gres + int(race_d.get(rname, 0))
        if val <= 0.0:
            crashes.append(db.t(rname).split(" (")[0])
    return crashes


def evaluate_glades_and_relics(
    snap: SettlementSnapshot,
    db: GameDB,
) -> DecisionRecommendation | None:
    h_info = hostility_level_info(snap)
    mods = prestige_modifiers(snap.prestige)
    storm_dur = snap.storm_duration if snap.storm_duration > 0 else 120.0 * mods["storm_duration_mult"]
    is_sealed = bool(snap.seal and snap.seal.is_sealed_biome)
    rep_mult = 0.35 if is_sealed else 1.0
    options: list[dict[str, Any]] = []

    has_urgent_relic = False

    # 1. Analyze every discovered unresolved glade event / relic
    for rel in snap.active_relics:
        if not rel.seen or rel.investigation_finished:
            continue
        rel_label = rel.display_name or db.t(rel.model)
        max_w = max(1, int(rel.max_workers or 2))

        if rel.investigation_started:
            work_need = float(rel.expected_work_time_left or 0.0)
            if work_need <= 0.0 and rel.full_work_time > 0.0:
                work_need = max(0.0, (1.0 - float(rel.work_progress or 0.0)) * float(rel.full_work_time))
        else:
            dec_times = [float(d.get("workingTime") or 0.0) for d in (rel.decisions or []) if float(d.get("workingTime") or 0.0) > 0.0]
            work_need = float(rel.work_time_max_workers or 0.0) or (min(dec_times) if dec_times else float(rel.full_work_time or 0.0))
            if work_need <= 0.0:
                work_need = 90.0 * (1.5 if snap.prestige >= 9 else 1.0)

        t_left = float(rel.next_effect_time_left)
        buffer_sec = (t_left - work_need) if t_left >= 0.0 else None

        if t_left >= 0.0:
            if (buffer_sec is not None and buffer_sec <= 35.0) or t_left <= 95.0:
                urgency = "CRITICAL"
            elif (buffer_sec is not None and buffer_sec <= 130.0) or t_left <= 190.0:
                urgency = "URGENT"
            elif buffer_sec is not None and buffer_sec <= 300.0:
                urgency = "MODERATE"
            else:
                urgency = "SAFE"
        else:
            urgency = "SAFE"

        if urgency in ("CRITICAL", "URGENT"):
            has_urgent_relic = True

        threat_imp = parse_effect_impacts(rel.threat_effects)
        threat_str = " / ".join(threat_imp["tags"]) if threat_imp["tags"] else ("持续惩罚" if rel.is_continuous else "爆发惩罚")

        scored_decs: list[dict[str, Any]] = []
        for d_idx, dec in enumerate(rel.decisions or []):
            if rel.investigation_started and rel.decision_index >= 0 and d_idx != rel.decision_index:
                continue
            dec_wt = float(dec.get("workingTime") or work_need or 60.0)
            # Goods availability & best slot path
            missing: dict[str, int] = {}
            goods_txt: list[str] = []
            for slot in dec.get("requiredGoods") or []:
                if not slot:
                    continue
                best_alt = min(
                    slot,
                    key=lambda a: (max(0, int(a.get("amount", 0)) - int(snap.goods.get(str(a.get("good", "")), 0))), int(a.get("amount", 0))),
                )
                gn = str(best_alt.get("good", ""))
                amt = int(best_alt.get("amount", 0))
                have = int(snap.goods.get(gn, 0))
                miss = max(0, amt - have)
                if miss > 0:
                    missing[gn] = missing.get(gn, 0) + miss
                goods_txt.append(f"{db.t(gn).split(' (')[0]}×{amt}(有{have})")

            deb_imp = parse_effect_impacts(dec.get("workingEffects") or [])
            overlaps_storm = (snap.season == 2) or (snap.season == 1 and dec_wt > float(snap.time_till_next_season or 0.0))
            crash_species: list[str] = []
            if (not rel.investigation_started) and overlaps_storm and (
                deb_imp["global_resolve_delta"] < 0 or deb_imp["hostility_delta"] > 0 or deb_imp["race_resolve_deltas"]
            ):
                crash_species = _simulate_storm_with_debuff(snap, db, deb_imp)

            can_wait_drizzle = (snap.season == 1) and (
                t_left < 0.0 or t_left > float(snap.time_till_next_season or 0.0) + storm_dur + dec_wt + 20.0
            )

            # Reward valuation
            rew_val = 0.0
            rew_tags: list[str] = []
            for reff in dec.get("rewards") or []:
                rtxt = f"{reff.get('id', '')} {reff.get('displayName', '')} {reff.get('description', '')}".lower()
                lbl = str(reff.get("displayName") or reff.get("id") or "")
                if lbl:
                    rew_tags.append(lbl)
                if "reputation" in rtxt or "声望" in rtxt:
                    rew_val += 7.0 * rep_mult
                elif any(k in rtxt for k in ("tool", "amber", "part", "工具", "琥珀", "零件")):
                    rew_val += 4.0
                else:
                    rew_val += 2.2

            miss_sum = sum(missing.values())
            sc = (6.0 if not missing else -min(12.0, miss_sum * 1.1)) + rew_val
            if crash_species:
                sc -= 14.0
            elif deb_imp["tags"] and overlaps_storm:
                sc -= 3.5
            if deb_imp["villager_risk"]:
                sc -= 4.0
            if deb_imp["blight_risk"]:
                sc -= 2.0

            scored_decs.append({
                "index": d_idx,
                "label": str(dec.get("label") or f"方案#{d_idx + 1}"),
                "score": round(sc, 2),
                "working_time": round(dec_wt, 0),
                "missing": missing,
                "goods_txt": goods_txt,
                "debuff_impacts": deb_imp,
                "overlaps_storm": overlaps_storm,
                "crash_species": crash_species,
                "can_wait_drizzle": can_wait_drizzle,
                "rewards_txt": rew_tags[:3],
            })

        scored_decs.sort(key=lambda x: -x["score"])
        best_dec = scored_decs[0] if scored_decs else None

        base_urg = {"CRITICAL": 36.0, "URGENT": 28.0, "MODERATE": 19.0, "SAFE": 12.0}[urgency]
        rel_score = base_urg + (4.0 if not rel.investigation_started else 0.0)
        if urgency in ("CRITICAL", "URGENT") and rel.assigned_workers < max_w:
            rel_score += 3.5
        wait_advised = bool(
            not rel.investigation_started
            and best_dec
            and best_dec["crash_species"]
            and best_dec["can_wait_drizzle"]
            and urgency not in ("CRITICAL", "URGENT")
        )
        if wait_advised:
            rel_score -= 5.0

        reasons: list[str] = []
        if t_left >= 0.0:
            buf_str = f"缓冲 {buffer_sec:.0f}s" if buffer_sec is not None else ""
            reasons.append(f"[{urgency}] 距惩罚爆发 {t_left:.0f}s · 预计耗时 {work_need:.0f}s ({buf_str}) · 威胁: {threat_str}")
        else:
            reasons.append(f"无爆发倒计时 · 预计处理耗时 {work_need:.0f}s（{'已开工 ' + str(int(rel.work_progress * 100)) + '%' if rel.investigation_started else '尚未开工'}）")

        if best_dec:
            opt_line = f"推荐方案【{best_dec['label']}】"
            if best_dec["goods_txt"]:
                opt_line += f" · 所需: {', '.join(best_dec['goods_txt'])}"
            if best_dec["rewards_txt"]:
                opt_line += f" · 奖励: {', '.join(best_dec['rewards_txt'])}"
            reasons.append(opt_line)

            dtags = best_dec["debuff_impacts"]["tags"]
            if dtags:
                if wait_advised:
                    reasons.append(
                        f"⏳ 警告：处理期间临时减益（{'、'.join(dtags)}）跨越风暴将导致 {'、'.join(best_dec['crash_species'])} 离村！爆发计时充裕，请等雨季再开工！"
                    )
                elif best_dec["crash_species"] and not rel.investigation_started:
                    reasons.append(
                        f"🚨 高危冲突：倒计时紧迫但临时减益（{'、'.join(dtags)}）会拖垮 {'、'.join(best_dec['crash_species'])}，需立刻开工并撤木工/偏袒/献祭兜底！"
                    )
                elif rel.investigation_started:
                    reasons.append(f"⚠️ 当前生效临时减益: {'、'.join(dtags)}（还需约 {work_need:.0f}s 解除）")
                else:
                    reasons.append(f"临时工作减益: {'、'.join(dtags)}")

        if urgency in ("CRITICAL", "URGENT") and rel.assigned_workers < max_w:
            reasons.append(f"👉 建议立刻派满 {max_w} 名侦察员（当前 {rel.assigned_workers}/{max_w}）抢在爆发前完成！")

        urg_badge = "🚨" if urgency == "CRITICAL" else ("⚠️" if urgency == "URGENT" else "▪")
        options.append({
            "id": f"relic:{rel.id}",
            "label": f"{urg_badge} {rel_label} (进度 {rel.work_progress*100:.0f}%)",
            "score": round(rel_score, 2),
            "urgency": urgency,
            "buffer_sec": round(buffer_sec, 1) if buffer_sec is not None else None,
            "next_effect_time_left": round(t_left, 1),
            "work_needed_sec": round(work_need, 1),
            "assigned_workers": rel.assigned_workers,
            "max_workers": max_w,
            "investigation_started": rel.investigation_started,
            "working_debuff_tags": best_dec["debuff_impacts"]["tags"] if best_dec else [],
            "storm_crash_species": best_dec["crash_species"] if best_dec else [],
            "can_wait_for_drizzle": best_dec["can_wait_drizzle"] if best_dec else False,
            "wait_advised": wait_advised,
            "best_decision_label": best_dec["label"] if best_dec else "",
            "missing_goods": best_dec["missing"] if best_dec else {},
            "threat_desc": threat_str,
            "reasons": reasons[:4],
        })

    # 2. Glade opening timing advisor
    if snap.season == 0:
        timing_ok = True
        timing_msg = "当前为雨季（最佳开地窗口），开危险空地后有完整晴季处理事件。"
    elif snap.season == 2 and snap.time_till_next_season <= 45.0:
        timing_ok = True
        timing_msg = f"风暴即将结束（剩 {snap.time_till_next_season:.0f}s），现在开空地可直接无缝衔接雨季解决事件！"
    elif snap.season == 1 and snap.time_till_next_season >= 120.0:
        timing_ok = True
        timing_msg = "晴季初期时间充裕，可开 1 个危险空地（避开小空地！）。"
    else:
        timing_ok = False
        timing_msg = "⏳ 当前临近风暴季，不建议新开空地（避免事件减益叠加风暴敌意）！"

    amber = snap.goods.get("[Valuable] Amber", 0)
    p19_ok = snap.prestige < 19 or amber >= 6
    headroom = h_info["pts_to_next_level"]
    dang_cost = int(round(15 * snap.hostility.multiplier))
    safe_host = headroom > dang_cost

    glade_score = (12.0 if timing_ok else 2.0) + (4.0 if safe_host else -4.0) + (2.0 if p19_ok else -6.0)
    glade_reasons = [
        timing_msg,
        f"开危险空地约 +{dang_cost} 敌意（距下一级还有 {headroom} 点缓冲）",
        "P19+ 需预留 6 琥珀开地税" if snap.prestige >= 19 else "随身备好 15+ 工具/琥珀/燃料再破雾",
    ]
    if has_urgent_relic:
        glade_score -= 6.0
        glade_reasons.insert(0, "⚠️ 场上尚有紧急/高危事件未解完，建议优先解决后再开新空地！")

    options.append({
        "id": "open_dangerous_glade",
        "label": "开荒策略：优先【危险空地】(避开小空地)",
        "score": round(glade_score, 2),
        "reasons": glade_reasons[:4],
    })

    options.sort(key=lambda x: -x["score"])
    return DecisionRecommendation(
        category="glades",
        title="空地开荒与事件 / Glades & Relics",
        best_option=options[0]["label"],
        action_summary=options[0]["reasons"][0],
        options=options,
    )


def _score_seal_option(
    opt: dict[str, Any],
    snap: SettlementSnapshot,
    db: GameDB,
) -> tuple[float, list[str]]:
    """Score one of the 3 options inside the active Seal stage."""
    name = str(opt.get("name") or opt.get("orderModel") or "封印任务选项")
    if opt.get("completed"):
        return -50.0, ["已完成此阶段任务"]
    if opt.get("canComplete"):
        return 42.0, ["✅ 所有目标均已达标！立即在古老封印面板点击完成交付，推进下一阶段！"]

    objs = opt.get("objectives") or []
    amber = snap.goods.get("[Valuable] Amber", 0)
    tools = snap.goods.get("[Tools] Simple Tools", 0) + snap.goods.get("[Tools] Infused Tools", 0)
    tablets = snap.goods.get("[Valuable] Ancient Tablet", 0)
    cysts = snap.blight.active_cysts
    pipes = snap.goods.get("[Mat Processed] Pipes", 0)

    ratios: list[float] = []
    fease_bonus = 0.0
    notes: list[str] = []

    for o in objs:
        otxt = f"{o.get('text', '')} {o.get('amountText', '')}"
        low = otxt.lower()
        if o.get("completed"):
            ratios.append(1.0)
            notes.append(f"✔ {o.get('text', '')}")
            continue

        m = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", otxt)
        ratio = 0.0
        if m and float(m.group(2)) > 0:
            ratio = min(1.0, float(m.group(1)) / float(m.group(2)))
        ratios.append(ratio)

        # Heuristic feasibility bonuses matching village assets
        if "amber" in low or "琥珀" in low or "trade" in low or "商路" in low:
            fease_bonus += 3.5 if (amber >= 20 or len(snap.trade_routes) >= 2) else 1.2
        elif "tablet" in low or "古碑" in low or "tool" in low or "工具" in low or "cache" in low or "货箱" in low:
            fease_bonus += 3.0 if (tools >= 10 or tablets >= 3) else 0.8
        elif "water" in low or "rain" in low or "雨水" in low or "雨朋克" in low:
            fease_bonus += 3.0 if pipes >= 4 else 1.0
        elif "resolve" in low or "满意度" in low or "reputation" in low or "声望" in low:
            fease_bonus += 2.5 if snap.total_population >= 18 else 1.0
        elif "cyst" in low or "blight" in low or "囊肿" in low or "净化" in low:
            fease_bonus += 2.0 if cysts >= 5 else -1.5
        elif "forbidden" in low or "禁忌" in low:
            fease_bonus -= 2.0
        else:
            fease_bonus += 1.0

        amt_s = f" ({o.get('amountText')})" if o.get("amountText") else ""
        notes.append(f"□ {o.get('text', '') or name}{amt_s}")

    avg_ratio = sum(ratios) / len(ratios) if ratios else 0.0
    score = round(10.0 + avg_ratio * 16.0 + fease_bonus, 2)
    if not notes and opt.get("description"):
        notes.append(str(opt["description"]))
    return score, notes[:4]


def evaluate_seal_quest(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
) -> DecisionRecommendation | None:
    """Evaluate Sealed Forest continuous 4-stage quest chain and active plagues."""
    seal = snap.seal
    if seal is None or not seal.is_sealed_biome:
        return None

    cur_p = seal.current_plague or {}
    next_p = seal.next_plague or {}
    plague_str = ""
    if cur_p.get("displayName") or cur_p.get("description"):
        plague_str = f"当前风暴瘟疫: {cur_p.get('displayName', '')} — {cur_p.get('description', '')}"
    elif next_p.get("displayName") or next_p.get("description"):
        plague_str = f"下季风暴瘟疫预告: {next_p.get('displayName', '')} — {next_p.get('description', '')}"

    if seal.is_seal_completed:
        return DecisionRecommendation(
            category="seal",
            title="🔮 古老封印连续任务链 (4/4 已完成)",
            best_option="✅ 古老封印已重铸！完成终局结算获胜",
            action_summary="全部 4 阶段封印任务已完成！",
            options=[{
                "id": "seal_done",
                "label": "✅ 4/4 古老封印已修复完成",
                "score": 50.0,
                "reasons": ["点击完成封印面板或等待胜利结算！"],
            }],
        )

    if not seal.seal_found:
        reasons = [
            "封印地图中声望条仅解锁蓝图与降焦躁，真正获胜必须找到并修复【古老封印】！",
            "沿【引导石 (Guiding Stone)】或灯塔指引方向直开危险/禁忌空地寻找封印。",
        ]
        if plague_str:
            reasons.append(plague_str)
        return DecisionRecommendation(
            category="seal",
            title=f"🔮 古老封印任务链 (尚未找到 · 0/{seal.total_stages} 阶段)",
            best_option="🧭 沿引导石方向破雾直奔古老封印",
            action_summary="封印关核心目标：沿引导石指引直奔古老封印，切勿在原地空刷声望！",
            options=[{
                "id": "find_seal",
                "label": "🧭 沿引导石追踪并开启古老封印空地",
                "score": 28.0,
                "reasons": reasons,
            }],
        )

    idx = max(0, min(seal.active_stage_index, max(0, len(seal.stages) - 1)))
    stage = seal.stages[idx] if seal.stages else {}
    scored_opts: list[dict[str, Any]] = []
    for opt in stage.get("options") or []:
        sc, notes = _score_seal_option(opt, snap, db)
        if plague_str:
            notes.append(plague_str)
        scored_opts.append({
            "id": str(opt.get("orderModel") or f"seal_s{idx}_p{opt.get('partIndex', 0)}"),
            "label": f"[阶段 {idx + 1}/{seal.total_stages}] {opt.get('name') or '封印分支'}",
            "score": sc,
            "can_complete": bool(opt.get("canComplete", False)),
            "reasons": notes,
        })

    if not scored_opts:
        scored_opts.append({
            "id": f"seal_stage_{idx + 1}",
            "label": f"🔮 正在推进第 {idx + 1}/{seal.total_stages} 阶段封印（请点击封印面板查看具体 3 选 1 指标）",
            "score": 22.0,
            "can_complete": False,
            "reasons": [
                "（当前处于存档回退或简化数据模式，重连实时插件 v1.3.0 可读取全部 3 条分支实时进度）",
                plague_str or "优先选择与当前流派/库存在手物资契合的分支，三选一完成任一即可进入下一阶段。",
            ],
        })

    scored_opts.sort(key=lambda x: -x["score"])
    best = scored_opts[0]
    summary = (
        f"✅ 第 {idx + 1}/{seal.total_stages} 阶段封印已可交付！立即点击完成【{best['label']}】！"
        if best.get("can_complete")
        else f"当前第 {idx + 1}/{seal.total_stages} 阶段（已完成 {seal.completed_stages}/{seal.total_stages}）：优先推进 {best['label']}"
    )
    return DecisionRecommendation(
        category="seal",
        title=f"🔮 古老封印连续任务链 ({seal.completed_stages}/{seal.total_stages} 阶段)",
        best_option=best["label"],
        action_summary=summary,
        options=scored_opts,
        meta={"stage": idx + 1, "completed_stages": seal.completed_stages, "total_stages": seal.total_stages},
    )


def evaluate_embarkation(
    embark: EmbarkationState | None,
    db: GameDB,
) -> DecisionRecommendation | None:
    if embark is None:
        return None

    # 1. Score caravans
    caravan_scores: list[dict[str, Any]] = []
    for idx, car in enumerate(embark.caravans):
        races = car.get("races") or []
        vils = car.get("villagers") or []
        egoods = car.get("embarkGoods") or []
        pop = len(vils)
        # Prefer larger starting pop + Amber/Parts/Food + low-decadence species (Harpy/Beaver/Human)
        sc = pop * 3.0 + len(races) * 1.5
        for r in races:
            if r in ("Harpy", "Foxes", "Beaver"):
                sc += 1.5
        for g in egoods:
            sc += float(g.get("amount", 0)) * 0.05
        caravan_scores.append({
            "id": f"caravan_{idx+1}",
            "label": f"商队 #{idx+1}: {pop}人 ({', '.join(db.t(r) for r in races)})",
            "score": round(sc, 2),
            "reasons": [f"初始人口 {pop}，包含物种: {', '.join(db.t(r) for r in races)}"],
        })
    caravan_scores.sort(key=lambda x: -x["score"])

    # 2. Exact 0-1 Knapsack via scipy.optimize.milp for Embarkation Points
    knapsack_items: list[dict[str, Any]] = []
    item_meta_values = {
        "Wood": 3.2,
        "Eggs": 2.4,
        "Roots": 2.4,
        "Stone": 2.6,
        "Clay": 2.6,
        "Amber": 4.5,
        "Provisions": 4.2,
        "Parts": 4.0,
        "Small Farm": 7.5,
        "Herb Garden": 7.0,
        "Plantation": 7.2,
        "NewRandomVillagers 3": 6.8,
        "Storage (buildable)": 2.5,
        "Temporary Hearth (buildable)": 2.5,
        "Path": 1.0,
    }

    for b in embark.buildings_options:
        nm = str(b.get("name", ""))
        cost = int(b.get("cost", 3))
        val = max(2.0, item_meta_values.get(nm, 5.0))
        knapsack_items.append({"name": nm, "label": db.t(nm), "cost": cost, "value": val, "kind": "建筑"})
    for e in embark.effects_options:
        nm = str(e.get("name", ""))
        cost = int(e.get("cost", 2))
        val = item_meta_values.get(nm, 5.5)
        knapsack_items.append({"name": nm, "label": db.t(nm), "cost": cost, "value": val, "kind": "效果"})
    for g in embark.goods_options:
        nm = str(g.get("name", ""))
        amt = int(g.get("amount", 0))
        cost = int(g.get("cost", 1))
        short = re.sub(r"^\[[^\]]+\]\s*", "", nm)
        val = item_meta_values.get(short, 2.5) + amt * 0.03
        knapsack_items.append({"name": nm, "label": f"{db.t(nm)} ×{amt}", "cost": cost, "value": val, "kind": "物资"})

    picked_items: list[dict[str, Any]] = []
    if knapsack_items:
        n = len(knapsack_items)
        c_obj = np.array([-it["value"] for it in knapsack_items], dtype=float)
        costs = np.array([[it["cost"] for it in knapsack_items]], dtype=float)
        res = milp(
            c=c_obj,
            integrality=np.ones(n),
            bounds=Bounds(0, 1),
            constraints=LinearConstraint(costs, -np.inf, float(embark.budget_points)),
        )
        if res.success:
            picked_items = [knapsack_items[i] for i in range(n) if res.x[i] > 0.5]

    pick_str = " + ".join(f"{it['label']}({it['cost']}点)" for it in picked_items)
    total_cost = sum(it["cost"] for it in picked_items)
    best_car = caravan_scores[0]["label"] if caravan_scores else "无可选商队"
    return DecisionRecommendation(
        category="embarkation",
        title="出发前商队与背包规划 / Embarkation Knapsack",
        best_option=f"{best_car} | 携带: {pick_str}",
        action_summary=f"预算 {embark.budget_points} 点最优组合（耗 {total_cost} 点）：{pick_str}",
        options=caravan_scores + [
            {"id": it["name"], "label": f"[携带] {it['label']} ({it['cost']}点)", "score": round(it["value"], 2), "reasons": [f"性价比 {it['value']/max(1,it['cost']):.2f}/点"]}
            for it in picked_items
        ],
    )

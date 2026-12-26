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
    _ORDER_LOGIC_TAG_MAP,
    NON_TRADEABLE_GOODS,
    amber_unit_scale,
    biome_resource_profile,
    blightrot_storm_forecast,
    build_settlement_context,
    building_gathering_grade,
    capital_perks_profile,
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
from ats_advisor.models import CapitalMetaState, DecisionRecommendation, EmbarkationState, SettlementSnapshot


def _has_building(snap: SettlementSnapshot, bname: str) -> bool:
    return any(b.model == bname for b in snap.buildings) or (bname in snap.unlocked_buildings)


_BUILD_COST_WEIGHTS: dict[str, float] = {
    "[Mat Processed] Planks": 1.0,
    "[Mat Processed] Bricks": 1.0,
    "[Mat Processed] Fabric": 1.0,
    "[Mat Processed] Parts": 2.8,
    "Hearth Parts": 4.0,
    "[Mat Processed] Wildfire Essence": 4.0,
    "Hearth Parts": 4.0,
    "[Mat Processed] Pipe": 1.6,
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

_INSTITUTION_PASSIVE_BONUS: dict[str, tuple[float, str]] = {
    "Guild House": (7.5, "行会福利（每交易75琥珀+1全局满意度）"),
    "Temple": (8.0, "火焰圣礼（火塘献祭永久降敌意）"),
    "Monastery": (7.5, "绿啤酒（常驻 -100 森林敌意）"),
    "Tavern": (6.5, "吟游诗人的传说（常驻 +3 全局满意度）"),
    "Tea Doctor": (6.0, "精制食物消耗叠加全局满意度"),
    "Forum": (6.0, "公共表演（+15% 全局双倍产出）"),
    "Clan Hall": (6.0, "古老传统（采集营地产量 +100%）"),
    "Market": (5.0, "市场推车（+10 全局运输能力）"),
    "Bath House": (5.5, "良好健康（+25% 全局生产速度）"),
    "Academy": (5.0, "探索/废墟联动收益"),
    "Explorers' Lodge": (5.0, "探索空地加满意度"),
    "Feast Hall": (4.5, "额外满意度增益"),
}


_ARCHETYPE_DEFS: list[tuple[str, str]] = [
    ("trade_engine", "💰贸易流"),
    ("tools_explorer", "🛠️工具流"),
    ("resolve_service", "😊满意度流"),
    ("hostility_rainpunk", "🔥控敌雨朋克"),
    ("orders_tempo", "📜指令农牧流"),
]


def _annotate_archetype_recommendations(
    options: list[dict[str, Any]],
    score_fn: Any,
    exclude_fn: Any | None = None,
) -> tuple[list[dict[str, str]], str]:
    """Annotate each option with which win archetypes prefer it #1, and build summary."""
    cands = [o for o in options if not (exclude_fn and exclude_fn(o))]
    if not cands:
        return [], ""

    picks: list[dict[str, str]] = []
    tags_by_id: dict[str, list[str]] = {}
    for aid, short_lbl in _ARCHETYPE_DEFS:
        best_opt = max(cands, key=lambda o: score_fn(o, aid))
        picks.append({
            "archetype_id": aid,
            "archetype_label": short_lbl,
            "option_id": str(best_opt.get("id", "")),
            "option_label": str(best_opt.get("label", "")),
        })
        tags_by_id.setdefault(str(best_opt.get("id", "")), []).append(short_lbl)

    unique_winners = list(dict.fromkeys(p["option_label"] for p in picks))
    for o in cands:
        tlist = tags_by_id.get(str(o.get("id", "")), [])
        if len(tlist) >= 4:
            o["archetype_tags"] = ["全流派共识"]
        elif tlist:
            o["archetype_tags"] = tlist[:2]

    if len(unique_winners) == 1:
        summary = f"全流派共识首选【{unique_winners[0]}】"
    else:
        parts = [f"{p['archetype_label']}→{p['option_label'].split(' (')[0]}" for p in picks]
        summary = "分流派推荐：" + " ｜ ".join(parts)
    return picks, summary


def _archetype_building_bonus(
    bname: str,
    btype: str,
    recipes: list[dict[str, Any]],
    arch: dict[str, Any],
    matched_species_needs: bool,
    no_fertile_soil: bool = False,
) -> tuple[float, str]:
    aid = arch["primary"]["id"]
    aname = arch["primary"]["name"]
    goods_str = " ".join(str(r.get("producedGood", "")) for r in recipes)
    if aid == "trade_engine":
        if any(k in bname for k in ("Guild House", "Market", "Forum", "Provisioner", "Supplier", "Scribe")) or "[Packs]" in goods_str:
            return 2.8, f"契合流派【{aname}】贸易/打包引擎"
    elif aid == "tools_explorer":
        if "[Tools]" in goods_str or "[Metal]" in goods_str or btype == "Mine" or "Explorers" in bname or "Academy" in bname:
            return 3.0, f"契合流派【{aname}】工具/金属线"
    elif aid == "hostility_rainpunk":
        if any(k in bname for k in ("Temple", "Monastery", "Kiln", "Druid")) or "[Crafting] Coal" in goods_str or "[Crafting] Oil" in goods_str:
            return 3.0, f"契合流派【{aname}】压敌意/燃料线"
    elif aid == "resolve_service":
        if (btype == "Institution" or any("[Food Processed]" in str(r.get("producedGood", "")) for r in recipes)) and matched_species_needs:
            return 2.5, f"契合流派【{aname}】满意度冲刺"
    elif aid == "orders_tempo":
        if (btype == "Farm" and not no_fertile_soil) or any(k in bname for k in ("Ranch", "Bakery", "Field Kitchen", "Provisioner")):
            return 2.2, f"契合流派【{aname}】农牧与稳定节奏"
    return 0.0, ""


def _archetype_effect_bonus(text_low: str, arch: dict[str, Any]) -> tuple[float, str]:
    aid = arch["primary"]["id"]
    aname = arch["primary"]["name"]
    if aid == "trade_engine" and any(k in text_low for k in ("trade", "amber", "guild", "prosper", "route", "pack", "贸易", "琥珀", "商路")):
        return 4.0, f"高度契合【{aname}】"
    if aid == "tools_explorer" and any(k in text_low for k in ("tool", "cache", "glade", "explor", "relic", "scout", "工具", "空地", "事件", "货箱")):
        return 4.0, f"高度契合【{aname}】"
    if aid == "hostility_rainpunk" and any(k in text_low for k in ("hostility", "baptism", "burnt", "flame", "blight", "sacrifice", "rain", "engine", "water", "敌意", "献祭", "腐化", "雨水", "引擎")):
        return 4.0, f"高度契合【{aname}】"
    if aid == "resolve_service" and any(k in text_low for k in ("resolve", "reputation", "满意度", "声望")):
        return 3.0, f"高度契合【{aname}】"
    if aid == "orders_tempo" and any(k in text_low for k in ("farm", "fertile", "grain", "newcomer", "food", "order", "农场", "流民", "食物", "指令")):
        return 3.0, f"高度契合【{aname}】"
    return 0.0, ""


def evaluate_blueprints(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
    archetype: dict[str, Any] | None = None,
    ctx: dict[str, Any] | None = None,
) -> DecisionRecommendation | None:
    bp = snap.blueprint_pick
    if bp is None or not bp.options:
        return None

    arch = archetype or detect_settlement_archetype(snap, db, lp_base)
    sctx = ctx or build_settlement_context(snap, db, lp_base, archetype=arch)
    mods = prestige_modifiers(snap.prestige)
    cp = sctx.get("meta_perks") or capital_perks_profile(snap)
    bprof = biome_resource_profile(snap.biome, db, live_biome_resources=snap.biome_resources)
    shadow = lp_base.get("shadow_prices", {})
    dep_grades = sctx.get("deposit_grades") or {}
    min_grade_by_good = dict(dep_grades.get("min_grade_by_good") or {})
    small_dep_goods = set(dep_grades.get("small_primary_goods") or set())
    large_dep_goods = set(dep_grades.get("large_primary_goods") or set())
    large_only_dep_goods = set(dep_grades.get("large_only_primary_goods") or set())
    avail_deposits = small_dep_goods | large_dep_goods if (small_dep_goods or large_dep_goods) else available_deposit_goods(snap, db)
    rep_left = max(1.0, float(snap.reputation_to_win) - snap.reputation)
    real_glades = [g for g in snap.discovered_glades if g.model != "Available Field Resources"]
    is_early = snap.year == 1 and snap.season == 0 and len(real_glades) == 0
    quest_demands = sctx.get("quest_good_demands") or {}
    quest_tags = sctx.get("quest_action_tags") or set()
    active_cs_text = str(sctx.get("active_cs_text") or "")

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

        # 1. Counterfactual LP gain (calibrated to exclude artificial -500 emergency slack explosion)
        cf = evaluate_candidate_building(snap, db, bname, lp_base)
        raw_econ = float(cf.get("delta_econ_obj", cf.get("delta_obj", 0.0)))
        food_rel = float(cf.get("food_relief", 0.0))
        fuel_rel = float(cf.get("fuel_relief", 0.0))
        lp_econ_pts = max(0.0, min(18.0, raw_econ * 1.4))
        lp_crisis_pts = min(10.0, food_rel * 65.0) + min(8.0, fuel_rel * 60.0)
        lp_pts = lp_econ_pts + lp_crisis_pts
        lp_delta = lp_pts / 1.4
        if lp_crisis_pts >= 2.0:
            reasons.append(f"LP 缓解生存紧缺并提升产线净收益 (+{lp_pts:.1f})")
        elif lp_delta > 0.5:
            reasons.append(f"LP供应链净收益 +{lp_delta:.1f}")

        # 2. Recipes: differentiated building-mat diminishing returns + win/survival engines
        synergy = 0.0
        recipes = binfo.get("recipes") or []
        mat_upgrades: list[tuple[float, str]] = []
        has_scaling_recipe = btype != "Workshop"

        is_gathering_b = btype in ("GathererHut", "FishingHut", "Camp", "Mine") and bname != "Woodcutters Camp"
        for rec in recipes:
            g = str(rec.get("producedGood", ""))
            grade = int(rec.get("grade", 1))
            if is_gathering_b and min_grade_by_good.get(g, 99) > grade:
                continue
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

            is_complex_food = gcat in ("FoodProcessed", "Food") and g.startswith("[Food Processed]")
            if is_complex_food:
                has_scaling_recipe = True
                if matched_need:
                    synergy += (1.8 if snap.prestige >= 7 else 1.0) * grade

            if g in quest_demands:
                synergy += 3.5
                reasons.append(f"🎯 产出当前指令/事件/封印急需物资 {db.t(g)}")

            g_en_tok = re.sub(r"^\[[^\]]+\]\s*", "", str(gm.get("en", g))).lower()
            if g_en_tok and len(g_en_tok) > 3 and active_cs_text and re.search(rf"\b{re.escape(g_en_tok)}\b", active_cs_text):
                synergy += 3.0
                reasons.append(f"🔗 与已持基石产线联动 ({db.t(g)})")

            # Building material upgrades: collect for diminishing-return slot contention scoring
            if g in mat_weights:
                if best_existing_grade.get(g, 0) < grade:
                    m_val = mat_star_vals.get(grade, 1.5 * grade) * mat_weights[g] * mat_stage_mult
                    mat_upgrades.append((m_val, f"升级建材 {grade}星 {db.t(g)}"))
                continue

            # Win-condition / survival / intermediate enabler engines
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
                prov_b = 1.4 * grade * (1.30 if snap.prestige >= 10 else 1.0)
                if cp["has_meta"] and not cp["trade_routes_enabled"]:
                    prov_b *= 0.4
                synergy += prov_b
            elif g == "[Crafting] Flour":
                has_scaling_recipe = True
                wants_flour_food = any(n in species_needs for n in ("Biscuits", "Pie"))
                synergy += (1.6 if wants_flour_food else 0.7) * grade
                if wants_flour_food:
                    reasons.append(f"烘焙链关键前置 {grade}星 {db.t(g)}")
            elif g in ("[Vessel] Barrels", "[Vessel] Pottery", "[Vessel] Waterskin"):
                has_scaling_recipe = True
                wants_vessel_good = any(n in species_needs for n in ("Pickled Goods", "Luxury", "Leisure", "Leasiure"))
                synergy += (1.2 if wants_vessel_good else 0.5) * grade
            elif g in ("[Metal] Copper Bar", "[Metal] Crystalized Dew"):
                has_scaling_recipe = True
                synergy += 1.4 * grade
                reasons.append(f"金属/工具链前置 {grade}星 {db.t(g)}")
            elif gcat == "FoodRaw" or g.startswith("[Food Raw] "):
                has_scaling_recipe = True
                synergy += 1.5 + (0.6 if g in ("[Food Raw] Mushrooms", "[Food Raw] Herbs", "[Food Raw] Meat", "[Food Raw] Eggs") else 0.0)
                reasons.append(f"稳定自产食物来源 {db.t(g)}")
            elif (
                gcat in ("Needs", "Consumable Items", "Tools", "Metal", "Vessel", "MatProcessed", "Building Materials", "Crafting", "Raw")
                or g.startswith(("[Needs]", "[Tools]", "[Metal]", "[Vessel]", "[Packs]", "[Crafting]"))
                or g in ("[Mat Processed] Pipe", "[Mat Processed] Pipes", "[Mat Raw] Clay", "[Mat Raw] Reeds", "[Mat Raw] Resin", "[Mat Raw] Leather")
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

        # 3. Institutions (needs coverage + passive effect valuation)
        if btype == "Institution":
            prov = binfo.get("providedNeeds") or []
            matched_pop = sum(species_needs.get(n, 0) for n in prov)
            inst_score = 4.0 + matched_pop * 0.8 + (3.0 if rep_left <= 6 else 0.0)
            if "need_resolve" in quest_tags:
                inst_score += 2.5
            clean_b = re.sub(r"^(?:Flawless|Haunted|Hallowed|Purified|Purged|Holy)\s+", "", bname)
            p_info = _INSTITUTION_PASSIVE_BONUS.get(clean_b)
            if p_info:
                p_val, p_desc = p_info
                if clean_b == "Guild House" and (arch["primary"]["id"] == "trade_engine" or sctx["amber_stock"] >= 15):
                    p_val += 2.0
                elif clean_b == "Temple" and snap.prestige >= 10:
                    p_val += 2.0
                elif clean_b == "Monastery" and snap.hostility.level >= 2:
                    p_val += 1.5
                inst_score += p_val
                reasons.append(f"✨ 被动特效：{p_desc}")
            synergy += inst_score
            reasons.append(f"服务建筑满足 {', '.join(db.t(n) for n in prov)}（覆盖 {matched_pop} 人次）")

        # 4. Farms / Gatherer Camps deposit size & grade compatibility + biome fit
        if btype in ("GathererHut", "FishingHut", "Camp", "Mine"):
            camp_grade = building_gathering_grade(bname, db)
            matched_large = [
                r.get("producedGood") for r in recipes
                if int(r.get("grade", 1)) >= 2 and r.get("producedGood") in large_dep_goods
            ]
            matched_small = [
                r.get("producedGood") for r in recipes
                if int(r.get("grade", 1)) >= 1 and r.get("producedGood") in small_dep_goods
            ]
            blocked_large = [
                r.get("producedGood") for r in recipes
                if int(r.get("grade", 1)) < 2 and r.get("producedGood") in large_only_dep_goods
            ]
            is_upgraded_gatherer = (
                btype in ("GathererHut", "FishingHut")
                and camp_grade >= 2
                and bname not in ("Stonecutter's Camp", "Harvester Camp")
            )
            if camp_grade < 2:
                if matched_small:
                    synergy += 4.5
                    reasons.insert(0, f"匹配小型资源点: {', '.join(db.t(g) for g in matched_small[:2])}")
                elif blocked_large:
                    synergy -= 4.0
                    reasons.insert(0, f"⚠️ 仅见大型资源点 ({', '.join(db.t(g) for g in blocked_large[:2])})，小型营地无法采集")
                else:
                    synergy -= 3.5
                    reasons.insert(0, "当前已探索区暂无对应小型资源点")
            elif is_upgraded_gatherer:
                if matched_large:
                    synergy += 7.5
                    reasons.insert(0, f"📍 匹配大型资源点（小型营地无法采集）: {', '.join(db.t(g) for g in matched_large[:2])}")
                elif matched_small:
                    synergy += 2.2
                    reasons.insert(0, f"目前仅见小型资源点: {', '.join(db.t(g) for g in matched_small[:2])}（后续大空地可发挥大型营地优势）")
                else:
                    synergy -= 3.5
                    reasons.insert(0, "当前已探索区暂无对应资源点（偏赌博）")
            else:
                matched_any = list(dict.fromkeys(matched_large + matched_small))
                if not matched_any:
                    matched_any = [r.get("producedGood") for r in recipes if r.get("producedGood") in avail_deposits]
                if matched_any:
                    synergy += 5.5 if matched_large else 5.0
                    reasons.insert(0, f"匹配已发现资源: {', '.join(db.t(g) for g in matched_any[:2])}")
                else:
                    synergy -= 3.5
                    reasons.insert(0, "当前已探索区暂无对应资源点（偏赌博）")
            if btype == "Mine" and cp["has_meta"] and cp["mine_upgrades_enabled"]:
                synergy += 1.0
                reasons.append("✨ 火山城已解锁矿井深层升级")
        elif btype == "Farm":
            if bprof["no_fertile_soil"]:
                synergy -= 12.0
                reasons.append("⚠️ 当前生态无沃土（如沼泽地），农场几乎无法建造！")
            else:
                synergy += 4.5 if snap.biome in ("Royal Woodlands", "Coral Forest", "Forest", "Bamboo Flats", "Poro Biome") else 2.5
        elif btype in ("RainCatcher", "Extractor") and cp["has_meta"] and not cp["rainpunk_enabled"]:
            synergy -= 6.0
            reasons.append("⚠️ 火山城尚未解锁雨朋克发动机（黑曜石档案 Lv.6）")

        # 4b. Archetype alignment bonus
        any_need_match = any(
            any(db.get_need(nid).get("referenceGood") == rec.get("producedGood") for nid in species_needs)
            for rec in recipes
        ) or (btype == "Institution" and any(n in species_needs for n in (binfo.get("providedNeeds") or [])))
        arch_b, arch_msg = _archetype_building_bonus(
            bname, btype, recipes, arch, any_need_match, no_fertile_soil=bprof["no_fertile_soil"],
        )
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
        if btype == "Institution" and (snap.year >= 3 or rep_left <= 8.0):
            cost_pen *= 0.72
        if total_cost_w >= 9.0:
            reasons.append(f"建造成本高（{'+'.join(cost_parts[:3])}，成本惩罚 -{cost_pen:.1f}）")

        total_score = round(lp_pts + synergy - cost_pen, 2)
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
            "_base_no_arch": total_score - arch_b,
            "_btype": btype,
            "_recipes": recipes,
            "_need_match": any_need_match,
        })

    scored_options.sort(key=lambda x: -x["score"])
    arch_picks, arch_summary = _annotate_archetype_recommendations(
        scored_options,
        lambda o, aid: o["_base_no_arch"] + _archetype_building_bonus(
            o["id"], o["_btype"], o["_recipes"], {"primary": {"id": aid, "name": aid}}, o["_need_match"],
            no_fertile_soil=bprof["no_fertile_soil"],
        )[0],
    )
    for o in scored_options:
        for pk in ("_base_no_arch", "_btype", "_recipes", "_need_match"):
            o.pop(pk, None)

    best = scored_options[0]

    # Reroll EV check (use remaining free rerolls OR amber cost = (10 at P4+ else 5) + 5 * rerolls_used)
    reroll_note = ""
    amber = snap.goods.get("[Valuable] Amber", 0)
    reroll_cost = (10 if snap.prestige >= 4 else 5) + 5 * bp.rerolls_used
    can_reroll = (bp.rerolls_left > 0) or (cp["blueprint_reroll_enabled"] and amber >= reroll_cost)
    if best["score"] < 4.5 and can_reroll:
        if bp.rerolls_left > 0:
            reroll_note = f"当前最优得分偏低 ({best['score']})，且有 {bp.rerolls_left} 次免费重随机会，可考虑重随！"
        else:
            reroll_note = f"当前最优得分偏低 ({best['score']})，重随需 {reroll_cost} 琥珀（当前 {amber}），可考虑重随！"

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
        meta={
            "is_wild": bp.is_wild,
            "rerolls_left": bp.rerolls_left,
            "wait_recommended": bool(wait_note),
            "archetype_picks": arch_picks,
            "archetype_summary": arch_summary,
        },
    )


_RACE_TEXT_TOKENS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "Human": (("human", "humans"), ("人类",)),
    "Beaver": (("beaver", "beavers"), ("海狸",)),
    "Lizard": (("lizard", "lizards"), ("蜥蜴",)),
    "Harpy": (("harpy", "harpies"), ("鸟身女妖", "鹰身女妖", "女妖")),
    "Foxes": (("fox", "foxes"), ("狐狸", "狐人")),
    "Frog": (("frog", "frogs"), ("青蛙", "蛙人")),
    "Bat": (("bat", "bats"), ("蝙蝠",)),
}

_CORNERSTONE_COMBO_FAMILIES: list[tuple[str, tuple[str, ...], float]] = [
    ("贸易/琥珀雪球链", ("trade", "route", "amber", "prosper", "pack", "provision", "贸易", "琥珀", "商路"), 4.5),
    ("献祭/控敌/疫腐链", ("sacrifice", "burn", "hostility", "cyst", "blight", "flame", "coal", "oil", "献祭", "敌意", "囊肿", "腐化"), 4.5),
    ("探险/开箱/事件链", ("glade", "cache", "tool", "relic", "explor", "scout", "空地", "货箱", "工具", "事件"), 4.5),
    ("雨朋克/管道引擎链", ("rain", "geyser", "engine", "water", "pipe", "雨水", "喷泉", "引擎", "管道"), 4.0),
]

_CAMP_GATHER_GOODS: list[tuple[tuple[str, ...], set[str]]] = [
    (("stonecutter", "石匠"), {"[Mat Raw] Stone", "[Mat Raw] Clay", "[Crafting] Sea Marrow"}),
    (("harvester", "收割者", "收割营地"), {"[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre", "[Mat Raw] Reeds"}),
    (("herbalist", "草药医生", "草药营地"), {"[Food Raw] Herbs", "[Food Raw] Mushrooms", "[Food Raw] Berries"}),
    (("forager", "觅食者", "觅食营地"), {"[Food Raw] Grain", "[Food Raw] Roots", "[Food Raw] Vegetables"}),
    (("trapper", "捕兽者", "设阱"), {"[Food Raw] Meat", "[Food Raw] Eggs", "[Food Raw] Insects"}),
    (("fishing", "fisher", "捕鱼", "渔夫", "渔网"), {"[Food Raw] Fish", "[Mat Raw] Algae", "[Mat Raw] Scales"}),
    (("mine", "miner", "矿井", "矿工", "矿车"), {"[Metal] Copper Ore", "[Crafting] Coal", "[Mat Raw] Salt", "[Crafting] Salt"}),
]

_GOOD_ZH_ALIASES: dict[str, tuple[str, ...]] = {
    "[Mat Raw] Clay": ("粘土", "黏土"),
    "[Mat Raw] Stone": ("石头", "石材"),
    "[Mat Raw] Reeds": ("芦苇",),
    "[Mat Raw] Plant Fiber": ("植物纤维", "亚麻"),
    "[Mat Raw] Plant Fibre": ("植物纤维", "亚麻"),
    "[Mat Raw] Algae": ("水藻",),
    "[Mat Raw] Scales": ("鳞片",),
    "[Mat Raw] Leather": ("皮革",),
    "[Mat Raw] Salt": ("盐",),
    "[Crafting] Salt": ("盐",),
    "[Food Raw] Herbs": ("草药", "香草"),
    "[Food Raw] Berries": ("浆果", "露莓"),
    "[Food Raw] Mushrooms": ("蘑菇",),
    "[Food Raw] Grain": ("谷物",),
    "[Food Raw] Roots": ("根茎",),
    "[Food Raw] Vegetables": ("蔬菜",),
    "[Food Raw] Meat": ("肉",),
    "[Food Raw] Eggs": ("蛋",),
    "[Food Raw] Insects": ("昆虫",),
    "[Food Raw] Fish": ("鱼",),
    "[Metal] Copper Ore": ("铜矿", "铜矿石"),
    "[Crafting] Coal": ("煤炭",),
    "[Crafting] Sea Marrow": ("海洋骨髓", "海骨髓", "海洋精华"),
}

_RAW_RESOURCE_GOODS: set[str] = {
    "[Mat Raw] Clay", "[Mat Raw] Stone", "[Mat Raw] Reeds", "[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre",
    "[Mat Raw] Algae", "[Mat Raw] Scales", "[Mat Raw] Leather", "[Mat Raw] Salt", "[Crafting] Salt",
    "[Food Raw] Herbs", "[Food Raw] Berries", "[Food Raw] Mushrooms", "[Food Raw] Grain",
    "[Food Raw] Roots", "[Food Raw] Vegetables", "[Food Raw] Meat", "[Food Raw] Eggs",
    "[Food Raw] Insects", "[Food Raw] Fish", "[Metal] Copper Ore", "[Crafting] Coal",
    "[Crafting] Sea Marrow",
}

_FERTILE_FARMABLE_GOODS: set[str] = {
    "[Food Raw] Grain", "[Food Raw] Vegetables", "[Food Raw] Herbs",
    "[Food Raw] Berries", "[Food Raw] Mushrooms", "[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre",
    "[Mat Raw] Reeds",
}

_SPRITE_TAG_RE = re.compile(r"<sprite\b[^>]*>", re.IGNORECASE)
_CONTRAST_SPLIT_RE = re.compile(
    r"(?:[，,。.;；]\s*但|但是|不过|然而|同时会|代价是|选择此基石后会|捡起这块基石后会|选择后|但从|\bbut\b|\bhowever\b|\balthough\b|\bexcept\b)",
    re.IGNORECASE,
)

_CURATED_P20_META_BONUSES: list[tuple[tuple[str, ...], float, str]] = [
    (("rebellious spirit", "反叛精神"), 9.5, "👑 P20神级基石：每点急躁提升全局满意度，高难度翻盘核心"),
    (("mist piercers", "迷雾穿刺"), 8.5, "👑 P20神级基石：透视未开空地内容，彻底规避空地盲开风险"),
    (("improvised tools", "临时工具"), 5.5, "高价值开箱/事件工具补给基石"),
    (("exploration expedition", "探索远征"), 5.5, "开地与事件联动加速基石"),
    (("frequent caravans", "频繁商队"), 5.0, "加速流民与补给循环"),
]

_NEED_PERK_TOKENS: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    (("brawling", "bloodthirst", "斗殴", "嗜血"), ("Brawling", "Bloodthirst")),
    (("leisure", "leasiure", "休闲", "麦芽酒", "酒馆"), ("Leisure", "Leasiure")),
    (("religion", "宗教", "焚香"), ("Religion",)),
    (("education", "教育", "卷轴"), ("Education",)),
    (("luxury", "奢华", "葡萄酒"), ("Luxury",)),
    (("treatment", "cleanliness", "治疗", "清洁", "茶"), ("Treatment",)),
    (("biscuits", "饼干"), ("Biscuits",)),
    (("jerky", "肉干"), ("Jerky",)),
    (("porridge", "粥"), ("Porridge",)),
    (("paste", "糊糊"), ("Paste",)),
    (("skewers", "skewer", "烤肉串"), ("Skewers", "Skewer")),
    (("pie", "馅饼"), ("Pie",)),
    (("pickled", "腌制"), ("Pickled Goods",)),
    (("boots", "靴子"), ("Boots",)),
    (("coats", "clothes", "外套", "衣物"), ("Coats", "Clothes")),
]


def _split_effect_clauses(text_low: str, is_pos: bool) -> tuple[str, str]:
    """Strip sprite markup and separate positive clause from penalty/drawback clause."""
    clean = _SPRITE_TAG_RE.sub(" ", text_low)
    clean = re.sub(r"\s+", " ", clean).strip()
    if not is_pos and any(w in clean for w in ("禁用", "disabled", "cannot", "无法", "降低", "减少", "失去", "lose", "penalty", "惩罚")):
        # Pure negative / map-modifier penalty effect: isolate positive heuristics
        if not any(w in clean for w in ("获得", "增加", "提升", "减少敌意", "敌意降低", "gain", "increase", "reputation", "声望")):
            return "", clean
    m = _CONTRAST_SPLIT_RE.search(clean)
    if not m:
        return clean, ""
    return clean[:m.start()].strip(), clean[m.start():].strip()


def _extract_effect_magnitude(pos_text: str, effect_id: str) -> float:
    """Extract calibrated magnitude tie-break (0.0..4.5) so stronger tiers outscore weaker tiers."""
    nums = [abs(int(n)) for n in re.findall(r"[+-]?\s*(\d+)\s*%?", f"{effect_id} {pos_text}")]
    if not nums:
        return 0.0
    top = max(nums)
    if "%" in pos_text or any(n >= 20 for n in nums):
        return min(4.5, top / 35.0)
    return min(4.0, top * 0.5)


def _find_goods_in_text(text_low: str, db: GameDB, raw_text: str = "") -> list[str]:
    """Find referenced game goods via English/Chinese names or aliases (avoiding false '工具' camp titles)."""
    found: list[str] = []
    clean_low = _SPRITE_TAG_RE.sub(" ", text_low)
    raw_low = raw_text.lower()
    for gid, gm in db.all_goods().items():
        clean_en = re.sub(r"^\[[^\]]+\]\s*", "", str(gm.get("en", ""))).lower()
        if clean_en and len(clean_en) > 3 and re.search(rf"\b{re.escape(clean_en)}\b", clean_low):
            found.append(gid)
            continue
        zh = str(gm.get("zh", "") or gm.get("displayName", "")).lower()
        if gid == "[Tools] Simple Tools":
            if "[tools]" in raw_low or "simple tools" in clean_low or (
                "工具" in clean_low
                and not any(bad in clean_low for bad in ("伐木工的工具", "强化工具", "采集工具", "挖矿工具", "营地中的物品产量"))
            ):
                found.append(gid)
            continue
        if zh and len(zh) >= 2 and zh in clean_low:
            found.append(gid)
            continue
        aliases = _GOOD_ZH_ALIASES.get(gid, ())
        if any((len(a) >= 2 and a in clean_low) for a in aliases):
            found.append(gid)
    return found


def _assess_effect_map_fit(
    effect_id: str,
    text: str,
    det: dict[str, Any],
    eff: dict[str, Any],
    snap: SettlementSnapshot,
    db: GameDB,
    sctx: dict[str, Any],
) -> dict[str, Any]:
    """Classify how an effect interacts with biome primary nodes, node byproducts, and discovered glades."""
    role = str(det.get("effectRole") or eff.get("effectRole") or "")
    target_goods = list(det.get("targetGoods") or eff.get("targetGoods") or [])
    target_buildings = list(det.get("targetBuildings") or eff.get("targetBuildings") or [])
    target_profs = list(det.get("targetProfessions") or eff.get("targetProfessions") or [])

    disc_primary = set(sctx.get("discovered_primary_goods") or sctx.get("discovered_raw_goods") or set())
    disc_byprod = set(sctx.get("discovered_byproduct_goods") or set())
    disc_bp_sources = dict(sctx.get("discovered_byproduct_sources") or {})
    confirmed_primary = (
        disc_primary
        | set(sctx.get("biome_tree_goods") or set())
        | set(sctx.get("producible_goods") or set())
    )
    biome_primary = set(sctx.get("biome_primary_raw_goods") or sctx.get("biome_native_raw_goods") or set())
    biome_byprod = set(sctx.get("biome_byproduct_raw_goods") or set())
    biome_bp_sources = dict(sctx.get("biome_byproduct_sources") or {})
    biome_native = biome_primary | biome_byprod
    bprof = sctx["biome_profile"]

    goods_in_text = _find_goods_in_text(text, db)
    all_target_goods = list(dict.fromkeys(target_goods + goods_in_text))
    raw_targets = [g for g in all_target_goods if g in _RAW_RESOURCE_GOODS]

    # 1. Direct supply (instant grants or X/min delivery lines) never depend on map deposits
    is_per_min = role == "per_min_grant" or bool(
        re.search(r"(\b\d+\s*pm\b|per\s+minute|每分钟)", text)
    )
    is_instant_grant = role == "instant_grant" or (
        bool(raw_targets)
        and bool(re.match(r"^[^\+\-%]+\s+\d+$", effect_id.strip()))
        and "speed" not in text
        and "gather" not in text
        and "速度" not in text
        and "采集" not in text
    )
    if is_per_min or is_instant_grant:
        return {
            "category": "direct_supply",
            "status": "direct_supply",
            "targets": all_target_goods,
            "is_scarce_or_missing": any(
                (g not in biome_native or g in bprof["scarce_goods"]) for g in all_target_goods
            ),
        }

    # Global gathering effects apply to all biome camps without targeting one missing resource
    is_global_gather = any(
        w in text for w in ("global gathering", "overall gathering", "总体采集", "所有采集营地", "all gathering camps")
    )
    if is_global_gather:
        return {"category": "global_gather", "status": "confirmed_on_map", "targets": []}

    # 2. Camp / Mine / Fishing / Farm effects (require actual primary deposits/veins/ponds)
    camp_probe = " ".join([effect_id, *target_buildings, *target_profs, text]).lower()
    matched_camp_goods: set[str] = set()
    camp_labels: list[str] = []
    for kws, gset in _CAMP_GATHER_GOODS:
        if any(kw in camp_probe for kw in kws):
            matched_camp_goods.update(gset)
            camp_labels.append(kws[-1])

    is_camp_effect = role in (
        "building_speed", "building_prod", "building_blueprint", "profession_speed"
    ) or (
        bool(matched_camp_goods)
        and any(w in text for w in ("speed", "yield", "production", "blueprint", "unlock", "速度", "产量", "产出", "蓝图", "解锁", "+", "%"))
    )
    if is_camp_effect and matched_camp_goods:
        has_confirmed = bool(matched_camp_goods & confirmed_primary)
        has_biome = bool(matched_camp_goods & biome_primary)
        tgt_list = sorted(matched_camp_goods)
        if has_confirmed:
            return {"category": "camp_or_farm", "status": "confirmed_on_map", "targets": tgt_list, "labels": camp_labels}
        if has_biome:
            return {"category": "camp_or_farm", "status": "biome_possible", "targets": tgt_list, "labels": camp_labels}
        return {"category": "camp_or_farm", "status": "dead_map_mismatch", "targets": tgt_list, "labels": camp_labels}

    is_farm_perk = role == "farm_speed" or any(w in text for w in ("farm", "fertile", "plough", "plow", "soil", "农场", "肥沃", "耕地"))
    if is_farm_perk:
        if sctx["has_farm"]:
            return {"category": "camp_or_farm", "status": "confirmed_on_map", "targets": []}
        if bprof["no_fertile_soil"]:
            return {"category": "camp_or_farm", "status": "dead_map_mismatch", "targets": []}
        return {"category": "camp_or_farm", "status": "biome_possible", "targets": []}

    # 3. Raw good gathering / production bonuses (accounts for primary deposits, trees, AND byproducts!)
    looks_like_raw_bonus = role == "raw_prod_bonus" or (
        bool(raw_targets)
        and any(
            w in text
            for w in ("gather", "speed", "yield", "production", "harvest", "采集", "采伐", "挖矿", "产出", "产量", "速度", "+1", "+2", "+3", "+5")
        )
    )
    if looks_like_raw_bonus and raw_targets:
        if any(g in confirmed_primary for g in raw_targets):
            return {"category": "raw_good_bonus", "status": "confirmed_on_map", "targets": raw_targets}
        disc_bp_hits = [g for g in raw_targets if g in disc_byprod]
        if disc_bp_hits:
            srcs = sorted({s for g in disc_bp_hits for s in disc_bp_sources.get(g, ())})
            return {"category": "raw_good_bonus", "status": "byproduct_confirmed", "targets": raw_targets, "byproduct_sources": srcs}
        if any(g in biome_primary for g in raw_targets):
            return {"category": "raw_good_bonus", "status": "biome_possible", "targets": raw_targets}
        biome_bp_hits = [g for g in raw_targets if g in biome_byprod]
        if biome_bp_hits:
            srcs = sorted({s for g in biome_bp_hits for s in biome_bp_sources.get(g, ())})
            return {"category": "raw_good_bonus", "status": "biome_byproduct", "targets": raw_targets, "byproduct_sources": srcs}
        has_farm_fallback = (not bprof["no_fertile_soil"]) and any(g in _FERTILE_FARMABLE_GOODS for g in raw_targets)
        if has_farm_fallback:
            return {"category": "raw_good_bonus", "status": "conditional_farm_only", "targets": raw_targets}
        return {"category": "raw_good_bonus", "status": "dead_map_mismatch", "targets": raw_targets}

    return {"category": "general", "status": "neutral", "targets": all_target_goods}


def _match_races_in_text(text_low: str, target_race: str = "") -> set[str]:
    matched: set[str] = set()
    if target_race and target_race in _RACE_TEXT_TOKENS:
        matched.add(target_race)
    for rname, (en_toks, zh_toks) in _RACE_TEXT_TOKENS.items():
        if any(re.search(rf"\b{tok}\b", text_low) for tok in en_toks) or any(zt in text_low for zt in zh_toks):
            matched.add(rname)
    return matched


def _score_effect_value(
    effect_id: str,
    snap: SettlementSnapshot,
    db: GameDB,
    shadow: dict[str, float],
    archetype: dict[str, Any] | None = None,
    ctx: dict[str, Any] | None = None,
    effect_detail: dict[str, Any] | None = None,
) -> tuple[float, list[str], str]:
    """Score a Cornerstone / Trader Perk across all 8 settlement dimensions."""
    eff = db.get_effect(effect_id)
    det = effect_detail or {}
    arch = archetype or detect_settlement_archetype(snap, db)
    sctx = ctx or build_settlement_context(snap, db, archetype=arch)
    cp = sctx.get("meta_perks") or capital_perks_profile(snap)
    buy_disc = max(0.5, 1.0 - max(0.0, cp["trader_buy_discount"]))

    years_rem = max(1.5, 7.0 - snap.year)
    if sctx["rep_left"] <= 2.5 and not sctx["is_sealed"]:
        years_rem = min(years_rem, 2.0)

    raw_text = " ".join([
        effect_id,
        str(eff.get("en", "")),
        str(eff.get("desc_en", "")),
        str(eff.get("zh", "")),
        str(eff.get("desc_zh", "")),
        str(det.get("displayName", "")),
        str(det.get("description", "")),
    ]).lower()
    is_pos = bool(det.get("isPositive", True))
    pos_text, neg_text = _split_effect_clauses(raw_text, is_pos)
    text = pos_text  # run positive heuristics ONLY on positive clause!

    score = 5.0
    reasons: list[str] = []

    rarity = str(det.get("rarity", "")).lower()
    if rarity in ("legendary", "mythic"):
        score += 2.0
    elif rarity == "epic":
        score += 1.0

    for m_toks, m_val, m_reason in _CURATED_P20_META_BONUSES:
        if any(tok in raw_text for tok in m_toks):
            score += m_val
            reasons.append(m_reason)
            break

    # 0. Downside / Trade-Block / Wipeout Penalties (evaluated on neg_text / raw_text)
    if neg_text or not is_pos:
        chk_neg = neg_text or raw_text
        if any(w in chk_neg for w in ("商人和贸易路线被禁用", "traders and trade routes are disabled", "trade disabled", "禁用贸易")):
            score -= 14.0
            reasons.append("⚠️ 禁用商人或贸易路线，严重损害P20经济")
        if any(w in chk_neg for w in ("失去所有储存的燃料", "lose all stored fuel")):
            fuel_sec = fuel_runway_seconds(snap, db)
            fpen = 6.5 if (snap.season == 2 or fuel_sec > 360.0) else 2.5
            score -= fpen
            reasons.append("⚠️ 选择后会清空所有库存燃料，风暴前高危")
        if any(w in chk_neg for w in ("失去所有储存的食物", "lose all stored food")):
            food_sec = food_runway_seconds(snap, db)
            fdpen = 7.0 if food_sec > 360.0 else 3.0
            score -= fdpen
            reasons.append("⚠️ 选择后会清空所有库存食物，谨防饥荒")
        if any(w in chk_neg for w in ("满意度.*减少", "满意度降低", "resolve is decreased", "resolve penalty", "下降的速度会加快")):
            score -= 2.5
            reasons.append("⚠️ 附带满意度负面代价")
        if any(w in chk_neg for w in ("速度降低", "速度减少", "slower")):
            score -= 1.8

    # 1. Difficulty, Hostility, Impatience, Blight & Wood/Fuel Relief
    h_delta = int(det.get("hostilityDelta", 0) or 0)
    has_hostility_kw = "hostility" in text or "敌意" in text
    is_host_red = h_delta < 0 or (
        has_hostility_kw
        and (
            bool(re.search(r"-\s*\d+|‑\s*\d+", text))
            or any(w in text for w in ("reduc", "lower", "less", "decreas", "slower", "stop", "敌意降低", "降低敌意", "减少敌意", "敌意减少", "降低", "减少", "减缓"))
        )
        and not re.search(r"\+\s*\d+\s*hostility", text)
    )
    is_host_inc = h_delta > 0 or (has_hostility_kw and bool(re.search(r"(\+|gain|increas)\s*[^.\n]*hostility|增加[^.\n]*敌意", text)))
    if is_host_red:
        mult = max(1.0, snap.hostility.multiplier)
        urg_b = 3.0 if sctx["is_storm_or_high_hostility"] else 0.0
        mag_b = _extract_effect_magnitude(text, effect_id) * 0.5
        score += 13.0 + 3.5 * mult + urg_b + mag_b
        reasons.append("降敌意核心效果：高难度生存与冲刺神器")
    elif is_host_inc:
        pen = 6.5 if sctx["is_storm_or_high_hostility"] else 4.0
        score -= pen
        reasons.append("⚠️ 附带增加敌意副作用")

    # Impatience immunity / slowdown (Hidden From The Queen, Dark Secret, etc.)
    if any(w in text for w in ("hidden from the queen", "no impatience", "impatience doesn't grow", "impatience grows", "急躁值不会增长", "没有急躁值惩罚", "急躁值降低", "急躁值增长")):
        if any(w in text for w in ("no ", "doesn't", "不会", "没有", "slower", "减缓", "降低", "-0.")):
            imp_b = 16.5 if snap.prestige >= 14 else 12.5
            score += imp_b
            reasons.append("👑 高威望保命核心：免疫或大幅减缓女王急躁值惩罚")

    b_delta = int(det.get("blightRateDelta", 0) or 0)
    if any(w in text for w in ("blight", "cyst", "purging fire", "腐化", "囊肿", "净化之火")) and b_delta <= 0:
        b_bonus = 5.5 if sctx["blight_active"] else 2.0
        score += b_bonus
        if sctx["blight_active"]:
            reasons.append("缓解当前疫腐/囊肿压力")
    elif b_delta > 0:
        score -= 5.0 if sctx["blight_active"] else 2.5
        reasons.append("⚠️ 会加快疫腐囊肿积累")

    # 2. Species Presence / Absence / Resolve Gap / Need Coverage
    matched_races = _match_races_in_text(text, str(det.get("targetRace", "")))
    active_matched = [r for r in matched_races if r in sctx["active_species"]]
    absent_matched = [r for r in matched_races if r in sctx["absent_species"]]
    if absent_matched and not active_matched:
        score -= 10.0
        reasons.append("⚠️ 目标种族本局不在场，收益极低")
    elif active_matched:
        sp_bonus = 3.5 * min(2, len(active_matched))
        close_hits = [r for r in active_matched if r in sctx["close_to_rep_species"]]
        low_hits = [r for r in active_matched if r in sctx["low_resolve_species"]]
        if close_hits:
            sp_bonus += 5.5
            reasons.append(f"🎯 助力 {'、'.join(db.t(r).split(' ')[0] for r in close_hits)} 贴近声望阈值直冲声望")
        elif low_hits:
            sp_bonus += 3.0
            reasons.append(f"补强 {'、'.join(db.t(r).split(' ')[0] for r in low_hits)} 风暴保底满意度")
        else:
            reasons.append(f"精准强化在场种族 ({'、'.join(db.t(r).split(' ')[0] for r in active_matched)})")
        if "Bat" in active_matched:
            sp_bonus += 1.5
        score += sp_bonus

    # Check need-specific perks against active species' needs (skip if no active race wants that need!)
    active_race_needs: set[str] = set()
    for rname in sctx["active_species"]:
        active_race_needs.update(db.get_race(rname).get("needs") or [])
    need_mismatch = False
    if text and any(w in text for w in ("满足", "需求", "resolve", "满意度", "need", "service")):
        for toks, nid_opts in _NEED_PERK_TOKENS:
            if any((re.search(rf"\b{t}\b", text) if t.isascii() else t in text) for t in toks):
                if not any(nid in active_race_needs for nid in nid_opts):
                    need_mismatch = True
                    score -= 7.5
                    reasons.append("⚠️ 在场物种均无此消费需求，难以转化满意度")
                    break

    # Global Resolve / Direct Reputation (only on positive clause)
    res_delta = int(det.get("resolveDelta", 0) or 0)
    race_res_delta = int(det.get("raceResolveDelta", 0) or 0)
    if (res_delta > 0 or race_res_delta > 0 or (bool(text) and any(w in text for w in ("resolve", "reputation", "声望", "满意度")))) and not (absent_matched and not active_matched) and not need_mismatch:
        rep_boost = 11.5 if ("reputation" in text or "声望" in text) else 9.5
        if sctx["close_to_rep_species"] or sctx["low_resolve_species"]:
            rep_boost += 2.5
        if sctx["is_sealed"] and ("reputation" in text or "声望" in text):
            rep_boost += 1.5
        score += rep_boost + _extract_effect_magnitude(text, effect_id) * 0.35
        reasons.append("直接加速声望获取或全村满意度")
    elif res_delta < 0 or race_res_delta < 0:
        score -= 4.5
        reasons.append("⚠️ 含负满意度代价")

    # 3. Map Resource Fit, Biome, Farming, Gathering & Rainpunk Linkage
    bprof = sctx["biome_profile"]
    map_fit = _assess_effect_map_fit(effect_id, text, det, eff, snap, db, sctx)
    fit_status = map_fit["status"]
    fit_cat = map_fit["category"]

    if fit_cat == "camp_or_farm":
        mag_cf = _extract_effect_magnitude(text, effect_id) * 0.25
        if fit_status == "confirmed_on_map":
            score += 5.5 + mag_cf
            reasons.append("匹配当前已发现资源/已建农场或渔矿，立即生效")
        elif fit_status == "biome_possible":
            score += (3.0 if snap.year <= 3 else 1.5) + mag_cf
            reasons.append("契合本群落可刷出资源，后续开空地或建农场可吃满")
        elif fit_status == "dead_map_mismatch":
            tgt_txt = "、".join(db.t(g).split(" ")[0] for g in (map_fit.get("targets") or [])[:3]) or "耕地/对应矿点"
            score -= 8.0
            reasons.append(f"⚠️ 地图群落缺乏对应资源节点（{tgt_txt}），该加成几乎无效")
    elif fit_cat == "global_gather":
        score += 5.5 + (1.5 if snap.year <= 4 else 0.0)
        reasons.append("全局采集加速：全营地通用增益")
    elif fit_cat == "raw_good_bonus":
        tgt_txt = "、".join(db.t(g).split(" ")[0] for g in (map_fit.get("targets") or [])[:2])
        src_txt = "、".join(db.t(g).split(" ")[0] for g in (map_fit.get("byproduct_sources") or [])[:2]) or "资源点"
        mag_rg = _extract_effect_magnitude(text, effect_id) * 0.25
        if fit_status == "confirmed_on_map":
            score += 4.5 + mag_rg
            reasons.append(f"🎯 本图已确认有 {tgt_txt} 产出/矿点，加成收益实在")
        elif fit_status == "byproduct_confirmed":
            score += 3.0 + mag_rg * 0.5
            reasons.append(f"🌿 已发现资源点副产品（{src_txt}）可掉落 {tgt_txt}，具备协同收益")
        elif fit_status == "biome_possible":
            score += (2.5 if snap.year <= 3 else 1.0) + mag_rg
            reasons.append(f"本群落可刷新 {tgt_txt}（当前已开区尚未直接见到）")
        elif fit_status == "biome_byproduct":
            score += 1.8 if snap.year <= 3 else 0.8
            reasons.append(f"🌿 本群落可通过 {src_txt} 副产品少量产出 {tgt_txt}（按副产物折算）")
        elif fit_status == "conditional_farm_only":
            score -= 1.0
            reasons.append(f"⚠️ 地图无 {tgt_txt} 自然节点（仅能靠后续农场/牧场获取），收益受限")
        elif fit_status == "dead_map_mismatch":
            score -= 8.0
            reasons.append(f"⚠️ 地图群落缺乏对应资源节点（{tgt_txt}），该采集/产出加成几乎无效")
    elif fit_cat == "direct_supply":
        tgt_txt = "、".join(db.t(g).split(" ")[0] for g in (map_fit.get("targets") or [])[:2])
        sup_b = 5.5 + (3.0 if map_fit.get("is_scarce_or_missing") else 0.0)
        score += sup_b
        reasons.append(
            f"✨ 稳定直接供给本图稀缺物资 {tgt_txt}" if (map_fit.get("is_scarce_or_missing") and tgt_txt) else (f"直接供给 {tgt_txt}" if tgt_txt else "直接物资供给")
        )

    cp = sctx.get("meta_perks") or capital_perks_profile(snap)
    if any(w in text for w in ("rain", "geyser", "engine", "water", "pipe", "雨水", "喷泉", "引擎", "管道")):
        if cp["has_meta"] and not cp["rainpunk_enabled"]:
            score -= 4.5
            reasons.append("⚠️ 火山城尚未解锁雨朋克发动机，雨泵效果无法发挥")
        else:
            score += 5.0 if sctx["has_rainpunk"] else 2.0
            if sctx["has_rainpunk"]:
                reasons.append("联动雨朋克引擎")
    if cp["has_meta"] and not cp["trade_routes_enabled"] and any(w in text for w in ("trade route", "standing", "商路", "贸易路线")):
        score -= 4.5
        reasons.append("⚠️ 火山城尚未解锁贸易路线（昏暗广场 Lv.1）")

    role = str(det.get("effectRole") or eff.get("effectRole") or "")
    is_global_or_logistics_speed = role == "global_speed" or (
        bool(text)
        and fit_status != "dead_map_mismatch"
        and fit_cat not in ("camp_or_farm", "raw_good_bonus")
        and any(
            w in text
            for w in (
                "fuel", "burn", "woodcutter", "global", "all workers", "all production",
                "hauler", "villager speed", "villagers move", "scout", "trade route", "trader",
                "燃料", "伐木", "全部生产", "总体生产", "搬运", "移动速度", "侦察", "商路", "商人",
            )
        )
    )
    if is_global_or_logistics_speed:
        w_bonus = 6.5 + (3.0 if (bprof["wood_scarce"] or snap.prestige >= 8) else 0.0) + _extract_effect_magnitude(text, effect_id) * 0.45
        score += w_bonus
        reasons.append("全局效率或燃料续航增益")

    # 4. Population & Newcomers
    if any(w in text for w in ("newcomer", "villager", "citizen", "流民", "居民", "人口")):
        if sctx["pop_deficit"] > 0:
            score += 4.5
            reasons.append("加快补齐流派目标人口")
        else:
            score += 1.5

    # 5. Goods / Supply Chain / Orders & Seal Good Demand (skip loop for dead map-dependent raw bonuses)
    if fit_status != "dead_map_mismatch" and text:
        matched_goods = 0
        for gid in _find_goods_in_text(text, db, raw_text=raw_text):
            if gid == "[Valuable] Amber":
                continue
            sp_w = min(6.0, shadow.get(gid, 0.5) * 0.2)
            chain_b = 3.5 if (gid in sctx["producible_goods"] or gid in sctx["species_needs"]) else 0.0
            quest_b = 5.0 if gid in sctx["quest_good_demands"] else 0.0
            g_base = 3.0 if fit_status != "conditional_farm_only" else 1.0
            y_mult = (
                0.25 if fit_status == "conditional_farm_only"
                else (0.35 if fit_status == "biome_byproduct"
                else (0.55 if fit_status == "byproduct_confirmed"
                else (1.15 if fit_status == "confirmed_on_map" else 0.9)))
            )
            score += g_base + years_rem * y_mult + sp_w + chain_b + quest_b
            if fit_cat not in ("raw_good_bonus", "direct_supply"):
                tag = "🎯 直击指令/事件需求" if quest_b > 0 else ("产线协同" if chain_b > 0 else f"剩余约 {years_rem:.1f} 年复利")
                reasons.append(f"强化物资 {db.t(gid)}（{tag}）")
            matched_goods += 1
            if matched_goods >= 2:
                break

    if fit_status == "dead_map_mismatch" and not is_host_red and res_delta <= 0 and race_res_delta <= 0 and "reputation" not in text and "声望" not in text:
        score = min(score, 1.0)

    # 6. Trade / P9-P10 Economy (strictly positive clause only)
    if text and any(w in text for w in ("amber", "trade", "trader", "route", "琥珀", "贸易", "商人", "商路")):
        p9_bonus = 2.5 if snap.prestige >= 9 else 0.0
        score += 7.0 + years_rem * 0.7 + p9_bonus
        if "trade_route" in sctx["quest_action_tags"] or "trade" in sctx["seal_stage_text"]:
            score += 3.5
            reasons.append("贸易琥珀滚雪球并加速贸易指令/封印")
        else:
            reasons.append("增强贸易与琥珀经济滚雪球")

    # 7. Orders / Glade / Seal Action Tag Linkage
    if (("glade" in text or "relic" in text or "cache" in text or "空地" in text or "事件" in text)
            and ({"glade", "relic"} & sctx["quest_action_tags"] or any(k in sctx["seal_stage_text"] for k in ("glade", "relic", "cache")))):
        score += 4.5
        reasons.append("联动空地探索/事件指令或封印目标")

    # 8. Active Cornerstone Combo Synergy
    active_cs = sctx["active_cs_text"]
    if active_cs and text:
        combo_hits = 0
        for fname, kws, cbonus in _CORNERSTONE_COMBO_FAMILIES:
            if any(k in text for k in kws) and any(k in active_cs for k in kws):
                score += cbonus
                reasons.append(f"🔗 与已持基石构成【{fname}】联动")
                combo_hits += 1
                if combo_hits >= 2:
                    break

    ab, amsg = _archetype_effect_bonus(text, arch)
    if ab > 0:
        score += ab
        reasons.append(amsg)

    desc = str(det.get("description") or eff.get("desc_zh") or eff.get("desc_en") or "")
    if not reasons:
        reasons.append(desc or "通用被动增益")
    return score, reasons, desc


def evaluate_cornerstones(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
    archetype: dict[str, Any] | None = None,
    ctx: dict[str, Any] | None = None,
) -> DecisionRecommendation | None:
    cs = snap.cornerstone_pick
    if not cs.options:
        return None

    arch = archetype or detect_settlement_archetype(snap, db, lp_base)
    sctx = ctx or build_settlement_context(snap, db, lp_base, archetype=arch)
    shadow = lp_base.get("shadow_prices", {})
    scored: list[dict[str, Any]] = []

    for cid in cs.options:
        det = cs.option_details.get(cid)
        score, reasons, desc = _score_effect_value(
            cid, snap, db, shadow, archetype=arch, ctx=sctx, effect_detail=det,
        )
        eff_db = db.get_effect(cid)
        eff_text = " ".join([
            cid, str(eff_db.get("en", "")), str(eff_db.get("desc_en", "")),
            str(eff_db.get("desc_zh", "")), str((det or {}).get("displayName", "")),
            str((det or {}).get("description", "")),
        ]).lower()
        ab_cur, _ = _archetype_effect_bonus(eff_text, arch)
        lbl = str((det or {}).get("displayName") or db.t(cid))
        scored.append({
            "id": cid,
            "label": lbl,
            "score": round(score, 2),
            "desc": desc,
            "reasons": reasons[:4],
            "_base_no_arch": score - ab_cur,
            "_eff_text": eff_text,
        })

    scored.sort(key=lambda x: -x["score"])
    best = scored[0]

    arch_picks, arch_summary = _annotate_archetype_recommendations(
        scored,
        lambda o, aid: o["_base_no_arch"] + _archetype_effect_bonus(
            o["_eff_text"], {"primary": {"id": aid, "name": aid}}
        )[0],
    )
    for o in scored:
        o.pop("_base_no_arch", None)
        o.pop("_eff_text", None)

    # Dynamic Decline (+N Amber) comparison across economy, trader, prestige & horizon
    payoff = cs.decline_payoff_amount if cs.decline_payoff_amount > 0 else 10
    amber = sctx["amber_stock"]
    decline_val = 8.5 * (payoff / 10.0)
    if snap.year <= 2 or amber < 8 or snap.trader.present:
        decline_val += 1.5
    if snap.prestige >= 10 or any(k in sctx["active_cs_text"] for k in ("amber", "trade", "prosper")):
        decline_val += 1.0
    if sctx["rep_left"] <= 2.5 and not sctx["is_sealed"]:
        decline_val -= 2.0
    decline_val = round(max(5.5, decline_val), 2)

    decline_reason = (
        f"拒绝全部选项可直接获得 +{payoff} 琥珀"
        + ("（当前商人已到访/资金紧张，现金流折现高）" if (snap.trader.present or amber < 10) else "")
    )
    scored.append({
        "id": "__decline__",
        "label": f"放弃三选一 → 领取 +{payoff} 琥珀",
        "score": decline_val,
        "is_decline": True,
        "desc": decline_reason,
        "reasons": [decline_reason, f"仅当最佳基石分 < {decline_val} 时推荐拒绝"],
    })
    scored.sort(key=lambda x: -x["score"])
    top_pick = scored[0]

    if top_pick.get("is_decline"):
        action = f"选项整体较弱（最高基石 {best['score']} < 拒绝基准 {decline_val}），建议【拒绝拿 +{payoff} 琥珀】" + (
            f" 或使用重随 ({cs.rerolls_left}次)" if cs.rerolls_left > 0 else ""
        )
    else:
        action = f"推荐选择 {best['label']}（{best['score']} 分 > 拒绝 +{payoff} 琥珀 {decline_val} 分）"

    return DecisionRecommendation(
        category="cornerstone",
        title="基石选择 / Cornerstone Draft",
        best_option=top_pick["label"],
        action_summary=action,
        options=scored,
        meta={
            "rerolls_left": cs.rerolls_left,
            "decline_benchmark": decline_val,
            "decline_payoff": payoff,
            "can_extend": cs.can_extend,
            "archetype_picks": arch_picks,
            "archetype_summary": arch_summary,
        },
    )


def _score_order_pick(
    pk: dict[str, Any],
    slot_id: int,
    should_be_failable: bool,
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
    arch: dict[str, Any],
    sctx: dict[str, Any],
) -> dict[str, Any]:
    """Score one candidate Order pick inside an unpicked Queen's Order slot."""
    mname = str(pk.get("model") or "")
    olabel = str(pk.get("displayName") or db.t(mname))
    pk_objs = pk.get("objectives") or []
    pk_rews = [str(r) for r in (pk.get("rewards") or [])]
    pk_rew_dets = [d for d in (pk.get("rewardDetails") or []) if isinstance(d, dict)]
    shadow = lp_base.get("shadow_prices", {})
    aid = arch["primary"]["id"]

    is_timed = bool(pk.get("canBeFailed") or should_be_failable or any(ob.get("timed") for ob in pk_objs) or "timed" in mname.lower())
    time_to_fail = float(pk.get("timeToFail", 0.0) or 0.0)

    feasibility = 0.0
    reasons: list[str] = []
    pick_tags: set[str] = set()
    bprof = sctx["biome_profile"]

    if pk_objs:
        for ob in pk_objs:
            otype = str(ob.get("type") or "")
            tag = _ORDER_LOGIC_TAG_MAP.get(otype)
            if tag:
                pick_tags.add(tag)
            gname = str(ob.get("goodName") or "")
            gamt = int(ob.get("goodAmount", 0) or 0)
            otext = " ".join([
                str(ob.get("displayName", "")),
                str(ob.get("description", "")),
                str(ob.get("amountText", "")),
                str(ob.get("objectiveText", "")),
            ]).lower()

            # Check absent race traps
            ob_races = _match_races_in_text(otext)
            if ob_races and (ob_races & sctx["absent_species"]) and not (ob_races & set(sctx["active_species"].keys())):
                feasibility -= 12.0
                reasons.append("⚠️ 任务目标包含不在场种族")

            if otype == "Good" or gname:
                stock = int(snap.goods.get(gname, 0))
                if gamt > 0 and stock >= gamt:
                    feasibility += 6.5
                    reasons.append(f"✅ 库存已达标 {db.t(gname)} ({stock}/{gamt})")
                elif gname in sctx["producible_goods"]:
                    feasibility += 4.0
                    reasons.append(f"可稳定自产 {db.t(gname)} ({stock}/{gamt})")
                elif gname in bprof["scarce_goods"]:
                    pen = 7.0 if is_timed else 4.0
                    feasibility -= pen
                    reasons.append(f"⚠️ 本生态稀缺 {db.t(gname)} ({stock}/{gamt})")
                else:
                    feasibility += 1.0
                    if gamt > 0:
                        reasons.append(f"需备货 {db.t(gname)} ({stock}/{gamt})")
                if gname in ("[Mat Processed] Parts", "[Tools] Simple Tools") and stock < max(6, gamt):
                    feasibility -= 2.5
                    reasons.append("注意：需消耗紧缺战略物资")
            elif tag == "trade_route":
                prov = snap.goods.get("[Packs] Pack of Provisions", 0)
                if aid == "trade_engine" or prov >= 4:
                    feasibility += 4.0
                    reasons.append("商路/贸易条件顺手（补给充足）")
                else:
                    feasibility += 1.0
            elif tag in ("glade", "relic"):
                if snap.season == 2 and is_timed:
                    feasibility -= 4.5
                    reasons.append("⚠️ 风暴期限时开空地压力大")
                else:
                    feasibility += 3.5 if (snap.year <= 2 or not is_timed) else 1.5
                    reasons.append("开危险空地/解事件常规路线可顺带完成")
            elif tag == "need_resolve":
                if "Resolve" in otype:
                    active_hits = [r for r in ob_races if r in sctx["active_species"]]
                    best_gap = min((sctx["species_gaps"].get(r, 15.0) for r in active_hits), default=10.0)
                    if best_gap <= 5.5:
                        feasibility += 5.0
                        reasons.append("🎯 目标种族满意度已接近达标线")
                    elif best_gap > 12.0 and is_timed:
                        feasibility -= 5.5
                        reasons.append("⚠️ 限时满意度要求距当前缺口较大")
                elif "institution" not in sctx["built_cats"]:
                    feasibility -= 6.5 if is_timed else 3.5
                    reasons.append("⚠️ 需服务建筑或高级补给，当前尚未建成")
                else:
                    feasibility += 3.0
            elif tag == "blight":
                if sctx["blight_active"]:
                    feasibility += 3.5
                else:
                    feasibility -= 3.5
                    reasons.append("⚠️ 当前无囊肿压力，刻意刷疫腐代价高")
            elif tag == "water_engine":
                feasibility += 4.0 if sctx["has_rainpunk"] else -2.0
    else:
        # Fallback for Save.save / synthetic data without live OrderLogic
        low_m = mname.lower()
        if any(k in low_m for k in ("trade", "route", "amber")):
            pick_tags.add("trade_route")
            feasibility += 2.5 if aid == "trade_engine" else 1.0
        if any(k in low_m for k in ("glade", "relic", "cache")):
            pick_tags.add("glade")
            feasibility += 2.5
        if any(k in low_m for k in ("cyst", "blight")):
            pick_tags.add("blight")
            feasibility += 2.0 if sctx["blight_active"] else -2.5

    # Timed EV adjustment
    if is_timed:
        if feasibility >= 4.0 and snap.season != 2:
            feasibility += 3.5
            reasons.append("⏱️ 限时高回报且条件接近就绪，抢先拿下")
        else:
            feasibility -= 4.0
            t_txt = f" ({int(time_to_fail)}s)" if time_to_fail > 0 else ""
            reasons.append(f"⏳ 限时指令{t_txt}尚缺关键条件，谨防超时失败")

    # Reward valuation
    rew_score = 0.0
    rew_labels: list[str] = []
    for idx, rw in enumerate(pk_rews):
        det = pk_rew_dets[idx] if idx < len(pk_rew_dets) else None
        lbl = str((det or {}).get("displayName") or db.t(rw))
        rew_labels.append(lbl)
        low = f"{rw} {lbl} {(det or {}).get('description', '')}".lower()
        if any(k in low for k in ("parts", "零件", "hearth", "wildfire", "野火")):
            rew_score += 5.5 if (snap.year <= 4 or snap.goods.get("[Mat Processed] Parts", 0) < 8) else 3.0
        elif any(k in low for k in ("tool", "工具")):
            rew_score += 6.0 if (aid == "tools_explorer" or sctx["rep_left"] <= 6.0) else 4.2
        elif any(k in low for k in ("villager", "流民", "居民")):
            rew_score += 4.5 if sctx["pop_deficit"] > 0 else (1.5 if snap.total_population < 34 else -1.0)
        elif any(k in low for k in ("amber", "琥珀", "pack", "包")):
            rew_score += 4.8 if (aid == "trade_engine" or snap.prestige >= 9) else 3.2
        else:
            eff_sc, eff_reasons, _ = _score_effect_value(
                rw, snap, db, shadow, archetype=arch, ctx=sctx, effect_detail=det,
            )
            rew_score += max(0.0, min(9.5, eff_sc * 0.42))
            if any("地图群落缺乏" in r for r in eff_reasons):
                reasons.append(f"⚠️ 奖励【{lbl}】与地图资源失配（本图无对应节点）")

    # Double-dip synergy with active orders, Seal stage & Archetype
    synergy = 0.0
    if pick_tags & sctx["quest_action_tags"]:
        synergy += 3.8
        reasons.append("🔥 一鱼多吃：与进行中指令同步推进")
    if sctx["seal_stage_text"] and any(t in sctx["seal_stage_text"] for t in ("glade" if "glade" in pick_tags else "", "trade" if "trade_route" in pick_tags else "", "blight" if "blight" in pick_tags else "") if t):
        synergy += 3.0
        reasons.append("🔮 同步推进古老封印当前阶段")
    if (aid == "trade_engine" and "trade_route" in pick_tags) or (aid == "tools_explorer" and ({"glade", "relic"} & pick_tags)) or (aid == "hostility_rainpunk" and ({"blight", "water_engine"} & pick_tags)) or (aid == "resolve_service" and "need_resolve" in pick_tags):
        synergy += 2.5

    total = round(10.0 + feasibility + rew_score + synergy, 2)
    rew_str = "、".join(rew_labels) if rew_labels else "无额外奖励"
    reasons.append(f"槽位#{slot_id} 奖励: {rew_str}")

    return {
        "id": mname,
        "label": olabel,
        "type": f"slot_{slot_id}",
        "slot_id": slot_id,
        "score": total,
        "timed": is_timed,
        "rewards": rew_labels,
        "reasons": reasons[:4],
        "_pick_tags": pick_tags,
        "_feasibility": feasibility,
        "_rew_low": " ".join(rew_labels + pk_rews).lower(),
    }


def _order_arch_delta(o: dict[str, Any], aid: str) -> float:
    tags = o.get("_pick_tags") or set()
    rlow = o.get("_rew_low") or ""
    delta = 0.0
    if aid == "trade_engine" and ("trade_route" in tags or any(k in rlow for k in ("amber", "pack", "琥珀", "包"))):
        delta += 3.0
    elif aid == "tools_explorer" and (({"glade", "relic"} & tags) or any(k in rlow for k in ("tool", "工具"))):
        delta += 3.2
    elif aid == "hostility_rainpunk" and ({"blight", "water_engine"} & tags):
        delta += 3.0
    elif aid == "resolve_service" and "need_resolve" in tags:
        delta += 3.0
    elif aid == "orders_tempo" and float(o.get("_feasibility", 0.0)) >= 3.0:
        delta += 2.5
    return delta


def evaluate_orders(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
    archetype: dict[str, Any] | None = None,
    ctx: dict[str, Any] | None = None,
) -> DecisionRecommendation | None:
    arch = archetype or detect_settlement_archetype(snap, db, lp_base)
    sctx = ctx or build_settlement_context(snap, db, lp_base, archetype=arch)
    ready_orders = [o for o in snap.orders if o.picked and not o.is_failed and not o.completed and o.can_complete]
    unpicked = [
        o for o in snap.orders
        if not o.picked and not o.is_failed and not o.completed and (o.started or o.seen) and o.picks
    ]

    if not ready_orders and not unpicked:
        return None

    imp_info = impatience_forecast(snap)
    options: list[dict[str, Any]] = []
    summary_parts: list[str] = []

    for o in ready_orders:
        trap = imp_info["impatience_hostility_trap"] and (snap.season == 2 or (snap.season == 1 and snap.time_till_next_season <= 30.0))
        hold_meta = (
            not trap
            and sctx["rep_left"] > 1.5
            and snap.reputation >= 5.0
            and 1.5 <= snap.impatience < float(snap.impatience_limit) * 0.65
            and (snap.season == 2 or snap.hostility.level >= 2)
        )
        if trap:
            status = "⚠️ 先别交！风暴期/前夕交指令降焦躁会触发敌意升级"
            o_score = 5.0
        elif hold_meta:
            status = "⏳ 可暂缓交付：保留焦躁值压低森林敌意，待雨季或冲刺收尾再集中交单"
            o_score = 14.0
        else:
            status = "✅ 可立即交付（+1 声望）"
            o_score = 32.0
        rew_names = [
            str(rd.get("displayName") or db.t(str(rd.get("id") or "")))
            for rd in (o.reward_details or [])
        ] or [db.t(r) for r in o.rewards]
        olabel = o.display_name or db.t(o.model)
        options.append({
            "id": o.model,
            "label": olabel,
            "type": "ready",
            "score": o_score,
            "reasons": [status, f"奖励: {', '.join(rew_names) or '声望 +1'}"],
        })
        if trap:
            summary_parts.append(f"暂停交付 {olabel}（防降焦躁跳敌意）")
        elif hold_meta:
            summary_parts.append(f"可暂存 {olabel}（控焦躁压敌意）")
        else:
            summary_parts.append(f"立即交付 {olabel}")

    # Per-slot A vs B comparison
    slot_winners: list[dict[str, Any]] = []
    slot_arch_summaries: list[str] = []
    all_slot_picks: list[dict[str, str]] = []
    for o in unpicked:
        slot_cands = [
            _score_order_pick(pk, o.id, o.should_be_failable, snap, db, lp_base, arch, sctx)
            for pk in o.picks
        ]
        slot_cands.sort(key=lambda x: -x["score"])
        if not slot_cands:
            continue
        spicks, ssummary = _annotate_archetype_recommendations(
            slot_cands,
            lambda item, aid: item["score"] + _order_arch_delta(item, aid),
        )
        if spicks:
            all_slot_picks.extend(spicks)
        if ssummary:
            slot_arch_summaries.append(f"槽#{o.id}: {ssummary}")
        for sc in slot_cands:
            for pk in ("_pick_tags", "_feasibility", "_rew_low"):
                sc.pop(pk, None)
        winner = slot_cands[0]
        winner["slot_best"] = True
        if len(slot_cands) > 1:
            runner = slot_cands[1]
            diff = round(winner["score"] - runner["score"], 1)
            winner["reasons"].insert(0, f"⭐ 槽位#{o.id} 优选（领先备选【{runner['label']}】+{diff} 分）")
            runner["reasons"].insert(0, f"槽位#{o.id} 备选（落后首选 -{diff} 分）")
        else:
            winner["reasons"].insert(0, f"⭐ 槽位#{o.id} 唯一可选")
        slot_winners.append(winner)
        options.extend(slot_cands)

    for w in slot_winners:
        summary_parts.append(f"槽位#{w['slot_id']} 选【{w['label']}】")

    options.sort(key=lambda x: (0 if x.get("type") == "ready" else (1 if x.get("slot_best") else 2), -x["score"]))
    best = options[0]
    return DecisionRecommendation(
        category="orders",
        title="女王指令 / Queen's Orders",
        best_option=best["label"],
        action_summary="；".join(summary_parts) if summary_parts else f"优先关注 {best['label']}",
        options=options[:10],
        meta={
            "ready_count": len(ready_orders),
            "unpicked_slots": len(unpicked),
            "archetype_picks": all_slot_picks,
            "archetype_summary": " ｜ ".join(slot_arch_summaries[:2]),
        },
    )


_SPECIAL_BUILDING_PREFIXES = (
    "Flawless ", "Haunted ", "Hallowed ", "Purified ", "Purged ", "Holy ",
)
_PRIMITIVE_CAMP_UPGRADE = {
    "Primitive Forager's Camp": "Forager's Camp",
    "Primitive Herbalist's Camp": "Herbalist's Camp",
    "Primitive Trapper's Camp": "Trapper's Camp",
    "Primitive Fishing Hut": "Fishing Hut",
}
_CONSTRUCTIBLE_TYPES = {
    "Workshop", "Camp", "GathererHut", "FishingHut", "Farm",
    "Mine", "RainCatcher", "Institution", "BlightPost", "TradingPost",
}
_CAMP_BUILDING_GOODS: dict[str, set[str]] = {
    "Stonecutter's Camp": {"[Mat Raw] Stone", "[Mat Raw] Clay", "[Crafting] Sea Marrow"},
    "Harvester Camp": {"[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre", "[Mat Raw] Reeds", "[Mat Raw] Leather"},
    "Primitive Herbalist's Camp": {"[Food Raw] Herbs", "[Food Raw] Mushrooms", "[Food Raw] Berries"},
    "Herbalist's Camp": {"[Food Raw] Herbs", "[Food Raw] Mushrooms", "[Food Raw] Berries"},
    "Primitive Forager's Camp": {"[Food Raw] Grain", "[Food Raw] Roots", "[Food Raw] Vegetables"},
    "Forager's Camp": {"[Food Raw] Grain", "[Food Raw] Roots", "[Food Raw] Vegetables"},
    "Primitive Trapper's Camp": {"[Food Raw] Meat", "[Food Raw] Eggs", "[Food Raw] Insects"},
    "Trapper's Camp": {"[Food Raw] Meat", "[Food Raw] Eggs", "[Food Raw] Insects"},
    "Primitive Fishing Hut": {"[Food Raw] Fish", "[Mat Raw] Algae", "[Mat Raw] Scales"},
    "Fishing Hut": {"[Food Raw] Fish", "[Mat Raw] Algae", "[Mat Raw] Scales"},
    "Mine": {"[Metal] Copper Ore", "[Crafting] Coal", "[Mat Raw] Salt", "[Crafting] Salt"},
}


def evaluate_construction(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
    archetype: dict[str, Any] | None = None,
    ctx: dict[str, Any] | None = None,
) -> DecisionRecommendation | None:
    """Recommend which unlocked, unbuilt production/economy buildings should be built now."""
    arch = archetype or detect_settlement_archetype(snap, db, lp_base)
    sctx = ctx or build_settlement_context(snap, db, lp_base, archetype=arch)
    mods = sctx["mods"]
    cp = sctx.get("meta_perks") or capital_perks_profile(snap)
    bprof = sctx["biome_profile"]
    blight_fc = blightrot_storm_forecast(snap)

    built_models = {b.model for b in snap.buildings}
    building_now = set(snap.under_construction or [])
    excluded = built_models | building_now
    unlocked_set = set(snap.unlocked_buildings or [])

    if not unlocked_set:
        return None

    dep_grades = sctx.get("deposit_grades") or {}
    min_grade_by_good: dict[str, int] = dict(dep_grades.get("min_grade_by_good") or {})
    large_primary_goods: set[str] = set(dep_grades.get("large_primary_goods") or set())
    disc_primary = set(sctx.get("discovered_primary_goods") or sctx.get("discovered_raw_goods") or set())
    if not min_grade_by_good and disc_primary:
        min_grade_by_good = {g: 1 for g in disc_primary}
    quest_demands = sctx.get("quest_good_demands") or {}
    rep_left = sctx["rep_left"]

    species_needs: dict[str, int] = {}
    for rname, sp in snap.species.items():
        if sp.population <= 0:
            continue
        for nid in db.get_race(rname).get("needs") or []:
            species_needs[nid] = species_needs.get(nid, 0) + sp.population

    # Best existing grade per building mat so we don't suggest redundant Crude Workstation late
    has_2star_bmat = sum(
        1 for g in ("[Mat Processed] Planks", "[Mat Processed] Bricks", "[Mat Processed] Fabric")
        if any(
            rec.get("producedGood") == g and int(rec.get("grade", 0)) >= 2
            for b in snap.buildings
            for rec in (db.get_building(b.model).get("recipes") or [])
        )
    ) >= 2

    candidates: list[str] = []
    for bname in sorted(unlocked_set):
        if bname in excluded:
            continue
        if any(bname.startswith(pfx) for pfx in _SPECIAL_BUILDING_PREFIXES):
            continue
        upg = _PRIMITIVE_CAMP_UPGRADE.get(bname)
        if upg and (upg in built_models or upg in unlocked_set or upg in building_now):
            continue
        if bname == "Crude Workstation" and has_2star_bmat:
            continue
        binfo = db.get_building(bname)
        btype = str(binfo.get("type", ""))
        if btype not in _CONSTRUCTIBLE_TYPES:
            continue
        if btype == "Farm" and bprof["no_fertile_soil"]:
            continue
        if btype in ("RainCatcher", "Extractor") and cp["has_meta"] and not cp["rainpunk_enabled"]:
            continue
        if bname == "Woodcutters Camp":
            if sum(1 for b in snap.buildings if "Woodcutters" in b.model) >= 2 or snap.year > 2:
                continue
        elif bname in _CAMP_BUILDING_GOODS:
            camp_grade = building_gathering_grade(bname, db)
            harvestable = {
                g for g in _CAMP_BUILDING_GOODS[bname]
                if min_grade_by_good.get(g, 99) <= camp_grade
            }
            if not harvestable:
                continue
        candidates.append(bname)

    if not candidates:
        return None

    scored: list[dict[str, Any]] = []
    for bname in candidates:
        binfo = db.get_building(bname)
        btype = str(binfo.get("type", "Workshop"))
        recipes = binfo.get("recipes") or []
        reasons: list[str] = []
        base_score = 0.0

        # Survival / Infrastructure imperatives
        if btype == "BlightPost" and blight_fc["danger"]:
            base_score += 28.0
            reasons.append(f"🚨 预计风暴 {blight_fc['projected_cysts']} 个囊肿，急需修建防腐站防腐化爆炸")
        elif btype == "TradingPost" and not any(b.category == "trading_post" for b in snap.buildings):
            base_score += 13.0
            reasons.append(
                "尚未建造贸易站，无法召唤/交易商人"
                if (cp["has_meta"] and not cp["trade_routes_enabled"])
                else "尚未建造贸易站，无法发车商路与召唤/交易商人"
            )
        elif bname == "Crude Workstation" and not has_2star_bmat:
            base_score += 9.5
            reasons.append("前期基础建材（木板/砖/布）加工必建")
        elif bname == "Makeshift Post":
            base_score += 7.0 if (cp["has_meta"] and not cp["trade_routes_enabled"]) else 8.0
            reasons.append(
                "制作货物包备战指令与商人交易（贸易路线待火山城昏暗广场 Lv.1 解锁）"
                if (cp["has_meta"] and not cp["trade_routes_enabled"])
                else "初期制作补给品与货包开启商路收益"
            )

        # LP counterfactual delta (calibrated to exclude artificial -500 emergency slack explosion)
        if btype in ("Workshop", "Farm", "Mine", "RainCatcher", "Camp", "GathererHut", "FishingHut"):
            cf = evaluate_candidate_building(snap, db, bname, lp_base)
            raw_econ = float(cf.get("delta_econ_obj", cf.get("delta_obj", 0.0)))
            lp_pts = max(0.0, min(16.0, raw_econ * 1.35)) + min(8.0, float(cf.get("food_relief", 0.0)) * 55.0) + min(6.0, float(cf.get("fuel_relief", 0.0)) * 50.0)
            if lp_pts > 0.5:
                base_score += lp_pts
                reasons.append(f"LP 预计提升产线净价值 +{lp_pts:.1f}")

        # Recipe synergy: species needs, active quests, tools/fuel/packs
        any_need_match = False
        for rec in recipes:
            g = str(rec.get("producedGood", ""))
            grade = int(rec.get("grade", 1))
            for nid, pcnt in species_needs.items():
                if db.get_need(nid).get("referenceGood") == g:
                    any_need_match = True
                    base_score += (1.2 + 0.5 * grade) * (pcnt / 5.0)
                    reasons.append(f"产 {grade}星 {db.t(g)}（满足 {pcnt} 名居民需求）")
                    break
            if g in quest_demands:
                base_score += 4.5
                reasons.append(f"🎯 急需自产 {db.t(g)} 推进指令/事件/封印")
            if g in ("[Crafting] Coal", "[Crafting] Oil"):
                base_score += 2.2 * grade
                reasons.append(f"稳定燃料线 {grade}星 {db.t(g)}")
            elif g == "[Tools] Simple Tools":
                base_score += 2.4 * grade
                reasons.append(f"工具开箱产线 {grade}星 {db.t(g)}")

        if btype == "Institution":
            prov = binfo.get("providedNeeds") or []
            mpop = sum(species_needs.get(n, 0) for n in prov)
            if mpop > 0:
                any_need_match = True
                base_score += 4.5 + mpop * 0.7 + (3.0 if rep_left <= 6.0 else 0.0)
                reasons.append(f"服务建筑满足 {', '.join(db.t(n) for n in prov)}（覆盖 {mpop} 人次）")

        if bname in _CAMP_BUILDING_GOODS:
            camp_grade = building_gathering_grade(bname, db)
            harvestable = sorted(
                g for g in _CAMP_BUILDING_GOODS[bname]
                if min_grade_by_good.get(g, 99) <= camp_grade
            )
            if harvestable:
                hit_large = [g for g in harvestable if g in large_primary_goods]
                if camp_grade >= 2 and hit_large:
                    base_score += 8.0
                    reasons.append(f"📍 空地已发现大型 {', '.join(db.t(g).split(' ')[0] for g in hit_large[:2])} 资源点（需大型营地采集）")
                else:
                    base_score += 6.0
                    reasons.append(f"📍 空地已发现小型 {', '.join(db.t(g).split(' ')[0] for g in harvestable[:2])} 资源点，可直接采集")

        # Cost & Material Readiness (P6 scales construction costs)
        cost = binfo.get("cost") or {}
        missing_parts: list[str] = []
        cost_parts: list[str] = []
        for g, amt in cost.items():
            req_amt = int(math.ceil(float(amt) * mods["building_cost_mult"]))
            if req_amt <= 0:
                continue
            stock = int(snap.goods.get(g, 0))
            cost_parts.append(f"{db.t(g).split(' ')[0]}×{req_amt}")
            if stock < req_amt:
                missing_parts.append(f"{db.t(g).split(' ')[0]} 缺 {req_amt - stock}")

        ready = len(missing_parts) == 0
        if ready:
            base_score += 3.5
            reasons.append(f"✅ 建材齐全 ({'+'.join(cost_parts) or '免费'})，可立刻动工")
        else:
            base_score -= min(5.0, len(missing_parts) * 2.0)
            reasons.append(f"⏳ 暂缺建材: {'、'.join(missing_parts[:3])}")

        arch_b, arch_msg = _archetype_building_bonus(bname, btype, recipes, arch, any_need_match)
        if arch_b > 0:
            base_score += arch_b
            reasons.append(arch_msg)

        if base_score < 4.5:
            continue

        scored.append({
            "id": bname,
            "label": db.t(bname),
            "kind": "build_ready" if ready else "build_need_mats",
            "ready": ready,
            "cost_text": "+".join(cost_parts),
            "missing_goods": missing_parts,
            "score": round(base_score, 2),
            "reasons": reasons[:4],
            "_base_no_arch": base_score - arch_b,
            "_btype": btype,
            "_recipes": recipes,
            "_need_match": any_need_match,
        })

    if not scored:
        return None

    scored.sort(key=lambda x: (-int(x["ready"]), -x["score"]))
    arch_picks, arch_summary = _annotate_archetype_recommendations(
        scored,
        lambda o, aid: o["_base_no_arch"] + _archetype_building_bonus(
            o["id"], o["_btype"], o["_recipes"], {"primary": {"id": aid, "name": aid}}, o["_need_match"]
        )[0],
    )
    for o in scored:
        for pk in ("_base_no_arch", "_btype", "_recipes", "_need_match"):
            o.pop(pk, None)

    best = scored[0]
    action = (
        f"立刻动工修建 {best['label']}（{best['cost_text'] or '建材齐全'}）"
        if best["ready"]
        else f"优先凑齐建材修建 {best['label']}（{'、'.join(best['missing_goods'][:2])}）"
    )
    return DecisionRecommendation(
        category="construction",
        title="建议修建生产建筑 / Production Buildings",
        best_option=best["label"],
        action_summary=action,
        options=scored[:8],
        meta={"archetype_picks": arch_picks, "archetype_summary": arch_summary},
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
    idle_total = sum(sp.idle for sp in snap.species.values())
    food_sec = food_runway_seconds(snap, db)
    shadow = lp_base.get("shadow_prices", {})
    labor_val = max(2.5, float(lp_base.get("labor_shadow_value", 3.5)))
    h_mult = max(1.0, snap.hostility.multiplier)
    bricks_stone = snap.goods.get("[Mat Processed] Bricks", 0) + snap.goods.get("[Mat Raw] Stone", 0)
    has_frog_house = any("Frog House" in b.model for b in snap.buildings) or ("Frog House" in snap.unlocked_buildings)
    idle_scale = 0.45 if idle_total >= 4 else (0.75 if idle_total >= 2 else 1.0)
    scored: list[dict[str, Any]] = []

    for grp in snap.newcomers:
        tot_ppl = sum(grp.races.values())
        synergy = 0.0
        spec_notes: list[str] = []
        for rname, cnt in grp.races.items():
            sp = snap.species.get(rname)
            if sp and sp.population > 0:
                synergy += cnt * 1.6  # reinforces existing species instead of diluting needs
            else:
                synergy += cnt * 0.5
                if rname == "Frog" and not has_frog_house and bricks_stone < 6:
                    synergy -= 3.5
                    spec_notes.append("⚠️ 蛙族无法住庇护所且当前缺砖石")
                if rname == "Bat" and snap.hostility.level >= 2 and snap.year <= 3:
                    synergy -= 1.8
                    spec_notes.append("⚠️ 蝙蝠不可偏袒，高敌意期需注意稳满意度")
        goods_val = sum(amt * min(2.5, max(0.3, shadow.get(g, 0.4) * 0.25)) for g, amt in grp.goods.items())
        # Hearth milestone & archetype expansion bonus (dampened if many villagers already sit idle)
        milestone_bonus = 0.0
        if pop < 18:
            milestone_bonus = tot_ppl * 3.6 * idle_scale
        elif pop < t_min:
            milestone_bonus = tot_ppl * 2.4 * idle_scale
        elif pop < t_max:
            milestone_bonus = tot_ppl * 0.8 * idle_scale

        host_cost = tot_ppl * 2.0 * h_mult * (0.35 if snap.prestige >= 10 else 0.25)
        upkeep_cost = tot_ppl * (1.2 if snap.prestige >= 7 else 0.55)
        score = round(tot_ppl * min(5.5, labor_val * 0.9) * idle_scale + synergy + goods_val + milestone_bonus - host_cost - upkeep_cost, 2)

        race_str = " + ".join(f"{db.t(r)}×{c}" for r, c in grp.races.items())
        good_str = ", ".join(f"{db.t(g)}×{a}" for g, a in grp.goods.items())
        grp_reasons = [
            f"人口 +{tot_ppl} → 达 {pop + tot_ppl} 人（目标区间 {t_min}–{t_max}，20+ 人可冲 3 级火塘/副火塘 -40 敌意）",
            f"随行物资: {good_str}（永久敌意 +{int(round(tot_ppl * 2.0 * h_mult))}）" if good_str else f"永久敌意 +{int(round(tot_ppl * 2.0 * h_mult))}",
        ] + spec_notes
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
    ctx: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[float, float, float, str]]]:
    """Evaluate all 6 Trader BUY categories: Perks, Tools, Resolve Push, Orders/Events/Build, Workshop Inputs, Rescue."""
    buy_items: list[dict[str, Any]] = []
    buy_targets: list[tuple[float, float, float, str]] = []  # (roi, target_cost_amber, buy_val, label)

    sctx = ctx or build_settlement_context(snap, db, archetype=arch)
    cp = sctx.get("meta_perks") or capital_perks_profile(snap)
    buy_disc = max(0.5, 1.0 - max(0.0, cp["trader_buy_discount"]))
    aid = arch["primary"]["id"]
    rep_left = max(0.5, float(snap.reputation_to_win) - snap.reputation)
    food_sec = food_runway_seconds(snap, db)
    fuel_sec = fuel_runway_seconds(snap, db)
    blight_fc = blightrot_storm_forecast(snap)
    unresolved_relics = sum(1 for rel in snap.active_relics if not rel.investigation_finished)

    avail_service_needs: set[str] = set()
    workshop_inputs: dict[str, list[str]] = {}
    relic_missing = sctx.get("relic_missing_map") or collect_active_relic_missing_goods(snap, db)
    seal_goods = sctx.get("seal_goods") or collect_active_seal_goods(snap, db)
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

    order_missing_map = sctx.get("order_missing_map") or {}
    order_needs: set[str] = set(order_missing_map.keys())
    for o in snap.orders:
        if o.picked and not o.is_failed and not o.can_complete and not o.completed:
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
        det = eff_raw if isinstance(eff_raw, dict) else None
        eff_score, eff_reasons, _ = _score_effect_value(
            eid, snap, db, shadow, archetype=arch, ctx=sctx, effect_detail=det,
        )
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
        buy_px = max(0.2, (float(gm.get("tradingBuyValue", 1.0)) / a_scale) * buy_disc)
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

        if gname in order_needs:
            miss_qty = int((order_missing_map.get(gname) or {}).get("missing", max(0, 15 - stock)))
            if miss_qty > 0:
                rec_qty = min(amt, max(2, miss_qty))
                val = 15.5 if (order_missing_map.get(gname) or {}).get("urgent") else 14.5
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
                or (gname in ("Hearth Parts", "[Mat Processed] Wildfire Essence") and stock < 2)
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
    ctx: dict[str, Any] | None = None,
) -> DecisionRecommendation | None:
    """Difficulty-, Biome-, Archetype-, Reserve-aware Trade & 2-Ply Visiting Trader evaluator."""
    arch = archetype or detect_settlement_archetype(snap, db, lp_base)
    sctx = ctx or build_settlement_context(snap, db, lp_base, archetype=arch)
    cp = sctx.get("meta_perks") or capital_perks_profile(snap)
    shadow = lp_base.get("shadow_prices", {})
    tmult = prestige_modifiers(snap.prestige)["trade_value_mult"] * (1.0 + max(0.0, cp["trader_sell_bonus"]))
    a_scale = amber_unit_scale(db)
    reserves = compute_strategic_reserves(snap, db, lp_base)
    bprof = biome_resource_profile(snap.biome, db)
    amber = snap.goods.get("[Valuable] Amber", 0)
    items: list[dict[str, Any]] = []

    # 1. Trade Routes (bypass P10+ trader nerf; strictly enforce strategic/survival reserves)
    prov_stock = snap.goods.get("[Packs] Pack of Provisions", 0)
    for r in snap.trade_routes:
        if r.accepted or r.good_name in NON_TRADEABLE_GOODS:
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
        buy_items, buy_targets = _evaluate_trader_buys(snap, db, shadow, arch, amber, a_scale, ctx=ctx)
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
        rejected_by_trader: list[str] = []
        desired_set = set(snap.trader.desired_goods or [])
        for gname, stock in snap.goods.items():
            if gname == "[Valuable] Amber" or stock <= 0:
                continue
            if gname in NON_TRADEABLE_GOODS or (desired_set and gname not in desired_set):
                if stock >= 3:
                    rejected_by_trader.append(db.t(gname))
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
            hold_reasons = [
                f"{p_note}已跳过低价值折价变现，优先通过商路赚取琥珀。",
                f"受多季安全线/核心资产保护物资: {prot_str}",
            ]
            if rejected_by_trader:
                hold_reasons.append(f"当前商人拒收/不可交易物资（已过滤）: {'、'.join(rejected_by_trader[:4])}")
            items.append({
                "id": "hold_assets",
                "kind": "hold_assets",
                "label": "🛡️ 建议保留当前库存，不向商人贱卖物资",
                "score": 4.5,
                "ready": True,
                "reasons": hold_reasons,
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
    cp = capital_perks_profile(snap)
    relic_spd = 1.0 + max(0.0, cp["relic_speed_bonus"])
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
                work_need = (90.0 * (1.5 if snap.prestige >= 9 else 1.0)) / relic_spd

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
    pipes = snap.goods.get("[Mat Processed] Pipe", 0) or snap.goods.get("[Mat Processed] Pipes", 0)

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


_EMBARK_BLUEPRINT_META_VALUES: dict[str, float] = {
    "Small Farm": 7.8,
    "SmallFarm": 7.8,
    "Herb Garden": 7.2,
    "Plantation": 7.4,
    "Grove": 6.8,
    "Herbalist's Camp": 6.8,
    "Forager's Camp": 6.8,
    "Trapper's Camp": 6.8,
    "Fishing Hut": 6.5,
    "NewRandomVillagers 3": 6.8,
    "NewRandomVillagers 2": 4.8,
}


def _embark_effect_base_value(name: str, bprof: dict[str, Any]) -> float:
    low = name.lower()
    if bprof["no_fertile_soil"] and any(f in low for f in ("small farm", "smallfarm", "herb garden", "plantation", "grove", "brineworks", "homestead", "farm")):
        return 0.5
    if name in _EMBARK_BLUEPRINT_META_VALUES:
        return _EMBARK_BLUEPRINT_META_VALUES[name]
    if "forager" in low or "herbalist" in low or "trapper" in low:
        return 6.8
    if "fishing" in low:
        return 6.5
    if "small farm" in low or "smallfarm" in low:
        return 7.8
    if "plantation" in low:
        return 7.4
    if "herb garden" in low:
        return 7.2
    if "villager" in low:
        m = re.search(r"(\d+)", name)
        return 2.2 * int(m.group(1)) if m else 6.0
    if "3pm" in low or "per min" in low:
        return 6.0
    return 5.5


def evaluate_embarkation(
    embark: EmbarkationState | None,
    db: GameDB,
    fair_play_mode: bool = True,
    capital: CapitalMetaState | None = None,
) -> DecisionRecommendation | None:
    if embark is None:
        return None

    bprof = biome_resource_profile(embark.biome, db)
    good_weight_map = {
        "Amber": 0.16, "Parts": 0.50, "Coal": 0.10, "Oil": 0.10,
        "Provisions": 0.12, "Planks": 0.15, "Bricks": 0.15, "Fabric": 0.15,
        "Pipe": 0.18, "Pipes": 0.18, "Simple Tools": 0.35, "Wood": 0.04,
        "Stone": 0.05, "Clay": 0.05, "Roots": 0.07, "Berries": 0.07,
        "Eggs": 0.07, "Meat": 0.07, "Reeds": 0.05, "Boots": 0.09,
    }
    revealed_passives = set((capital.perks or {}).get("racesWithRevealEffect") or []) if capital else set()

    # 1. Score caravans strictly matching CaravanPickSlot (revealed villagers, bonusEmbarkGoods, bonusEmbarkEffects)
    caravan_scores: list[dict[str, Any]] = []
    for idx, car in enumerate(embark.caravans):
        all_races = [str(r) for r in (car.get("races") or []) if r]
        vils = [str(v) for v in (car.get("villagers") or []) if v]
        rev_n = int(car.get("revealedRaces", 0) or 0)

        # Exact in-game race breakdown from villagers (CaravanPickSlot.GetRevealedRaces = villagers.Distinct())
        revealed_counts: list[tuple[str, int]] = []
        if vils:
            counts_map: dict[str, int] = {}
            for v in vils:
                counts_map[v] = counts_map.get(v, 0) + 1
            revealed_counts = list(counts_map.items())
        elif all_races:
            shown = rev_n if rev_n > 0 else len(all_races)
            for r in all_races[:shown]:
                revealed_counts.append((r, 0))

        revealed_race_set = {r for r, _ in revealed_counts}
        unknown_slots = max(0, 3 - len(revealed_counts))
        base_pop = len(vils)

        # Differentiating caravan goods & effects shown on the card (CaravanPickSlot uses bonusEmbarkGoods/bonusEmbarkEffects)
        bonus_goods = list(car.get("bonusEmbarkGoods") or [])
        if not bonus_goods and "bonusEmbarkGoods" not in car:
            bonus_goods = list(car.get("embarkGoods") or [])
        bonus_effects = list(car.get("bonusEmbarkEffects") or [])
        if not bonus_effects and "bonusEmbarkEffects" not in car:
            bonus_effects = list(car.get("embarkEffects") or [])

        extra_pop = 0
        eff_labels: list[str] = []
        eff_bonus_score = 0.0
        for eff in bonus_effects:
            ename = str(eff)
            m_vil = re.search(r"NewRandomVillagers\s+(\d+)", ename)
            if m_vil:
                cnt = int(m_vil.group(1))
                extra_pop += cnt
                eff_labels.append(f"额外随机村民 ×{cnt}")
                eff_bonus_score += cnt * 2.8
            else:
                eff_labels.append(db.t(ename))
                eff_bonus_score += 3.0

        total_pop = base_pop + extra_pop
        sc = total_pop * 3.0 + len(revealed_counts) * 1.6 + eff_bonus_score

        score_races = revealed_race_set if fair_play_mode else set(all_races or revealed_race_set)
        for r in score_races:
            if r in ("Harpy", "Foxes", "Beaver"):
                sc += 1.5
            if r == "Human" and not bprof["no_fertile_soil"]:
                sc += 1.0
            if r in ("Lizard", "Foxes") and bprof["no_fertile_soil"]:
                sc += 1.0
            if r in revealed_passives:
                sc += 1.0

        goods_labels: list[str] = []
        for g in bonus_goods:
            raw_g = str(g.get("name", ""))
            gshort = re.sub(r"^\[[^\]]+\]\s*", "", raw_g)
            amt = float(g.get("amount", 0))
            sc += amt * good_weight_map.get(gshort, 0.06)
            if raw_g:
                goods_labels.append(f"{db.t(raw_g).split(' (')[0]}×{int(amt)}")

        race_parts = [
            f"{db.t(r).split(' (')[0]}×{cnt}" if cnt > 0 else db.t(r).split(" (")[0]
            for r, cnt in revealed_counts
        ]
        race_parts.extend(["?"] * unknown_slots)
        pop_note = f"{base_pop}+{extra_pop}人" if extra_pop > 0 else f"{base_pop}人"
        car_label = f"商队 #{idx+1}: {' + '.join(race_parts)}（{pop_note}）"

        reasons = [
            f"初始人口 {pop_note} · 已知物种: {', '.join(db.t(r).split(' (')[0] for r, _ in revealed_counts)}"
            + (f"（含 {unknown_slots} 未知）" if unknown_slots else "")
        ]
        if goods_labels:
            reasons.append(f"附加物资: {'、'.join(goods_labels)}")
        if eff_labels:
            reasons.append(f"附加效果: {'、'.join(eff_labels)}")
        if not fair_play_mode:
            hidden = [r for r in all_races if r not in revealed_race_set]
            if hidden:
                reasons.append(f"🔓 [透视] 隐藏物种: {', '.join(db.t(r) for r in hidden)}")

        caravan_scores.append({
            "id": f"caravan_{idx+1}",
            "kind": "caravan",
            "label": car_label,
            "score": round(sc, 2),
            "reasons": reasons,
        })
    caravan_scores.sort(key=lambda x: -x["score"])

    # 2. Exact 0-1 Knapsack via scipy.optimize.milp for Embarkation Points (biome-aware!)
    knapsack_items: list[dict[str, Any]] = []
    dead_buildings = {"Path", "Storage (buildable)", "Temporary Hearth (buildable)"}
    item_meta_values = {
        "Wood": 4.2 if bprof["wood_scarce"] else 3.2,
        "Coal": 4.8 if bprof["wood_scarce"] else 3.4,
        "Oil": 4.6 if bprof["wood_scarce"] else 3.2,
        "Eggs": 2.4,
        "Roots": 2.4,
        "Stone": 3.4 if "[Mat Raw] Stone" in bprof["scarce_goods"] else 2.6,
        "Clay": 3.4 if "[Mat Raw] Clay" in bprof["scarce_goods"] else 2.6,
        "Amber": 4.8,
        "Provisions": 4.4,
        "Parts": 4.2,
    }

    for b in embark.buildings_options:
        nm = str(b.get("name", ""))
        if not nm or nm in dead_buildings:
            continue
        cost = int(b.get("cost", 3))
        val = max(0.5 if bprof["no_fertile_soil"] else 2.0, _embark_effect_base_value(nm, bprof))
        knapsack_items.append({"name": nm, "label": db.t(nm), "cost": cost, "value": val, "kind": "建筑"})
    for e in embark.effects_options:
        nm = str(e.get("name", ""))
        if not nm:
            continue
        cost = int(e.get("cost", 2))
        val = _embark_effect_base_value(nm, bprof)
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
    biome_note = f"（参考上次群落 {db.t(embark.biome).split(' (')[0]}，进地图选格后以实际群落为准）" if embark.biome_is_reference else ""
    return DecisionRecommendation(
        category="embarkation",
        title="出发前商队与背包规划 / Embarkation Knapsack",
        best_option=f"{best_car} | 携带: {pick_str}",
        action_summary=f"预算 {embark.budget_points} 点最优组合（耗 {total_cost} 点）：{pick_str}{biome_note}",
        options=caravan_scores + [
            {
                "id": it["name"],
                "kind": "embark_pick",
                "label": f"[携带] {it['label']} ({it['cost']}点)",
                "score": round(it["value"], 2),
                "reasons": [f"性价比 {it['value']/max(1,it['cost']):.2f}/点"],
            }
            for it in picked_items
        ],
    )


_CAPITAL_CURRENCY_WEIGHTS: dict[str, float] = {
    "Food Stockpiles": 1.0,
    "Machinery": 3.5,
    "Artifacts": 4.0,
}
_CAPITAL_CURRENCY_ZH: dict[str, str] = {
    "Food Stockpiles": "食物储备",
    "Machinery": "机械零件",
    "Artifacts": "古代遗物",
}
_CAPITAL_REWARD_VALUES: dict[str, float] = {
    "Rainpunk": 32.0,
    "TradeRoutes": 28.0,
    "ConsumptionControl": 28.0,
    "EssentialBuilding": 28.0,
    "CaravanSlot": 26.0,
    "ReputationRewardsReroll": 24.0,
    "ReputationRewardPicks": 24.0,
    "HubTier": 24.0,
    "PreparationPoints": 24.0,
    "SeasonRewardsAmount": 22.0,
    "BonusVillagers": 22.0,
    "CornerstonesRerolls": 22.0,
    "TradeRoutesLimitMetaReward": 20.0,
    "CurrencyMultiplayer": 20.0,
    "MainStorageHaulers": 19.0,
    "RevealEffect": 18.0,
    "EssentialRacialBuilding": 18.0,
    "MineUpgradesUnlock": 18.0,
    "HearthServices": 18.0,
    "TraderMerchAmount": 18.0,
    "TradersDiscounts": 18.0,
    "TimedOrders": 17.5,
    "EmbarkEffect": 17.0,
    "CaravanGood": 16.5,
    "EmbarkGoodsAmount": 16.5,
    "HouseUpgradesUnlock": 16.0,
    "GoalsUnlock": 14.0,
    "BlightPostUpgradesUnlock": 13.5,
    "FactionsActivation": 13.0,
    "TraderSellPrice": 13.0,
    "TraderMerchandisePriceReduction": 12.0,
    "EmbarkGood": 11.0,
    "GlobalExtraProductionChance": 11.0,
    "SecondaryStorageHaulers": 11.0,
    "BonusEmbarkRange": 11.0,
    "BonusFarmArea": 11.0,
    "GlobalProductionSpeed": 10.5,
    "RawDepositsCharges": 10.5,
    "GlobalCapacity": 10.5,
    "FuelRate": 10.0,
    "VillagersSpeed": 10.0,
    "GlobalBuildingStorage": 10.0,
    "TraderInterval": 10.0,
    "NewcommersGoodsRate": 10.0,
    "ReputationPenaltyRate": 9.5,
    "GracePeriod": 9.5,
    "HearthSacraficeTimeRate": 9.0,
    "TownsVisionRange": 9.0,
    "CustomGame": 8.0,
    "DailyChallenge": 8.0,
    "CapitalVisionRange": 7.0,
}


def _score_capital_upgrade_rewards(rewards: list[dict[str, Any]]) -> tuple[float, list[str]]:
    total = 0.0
    labels: list[str] = []
    seen_multi: dict[str, int] = {}
    for rw in rewards:
        rtype = str(rw.get("type", ""))
        rzh = str(rw.get("zh") or rw.get("displayName") or rw.get("id") or rtype)
        base_v = _CAPITAL_REWARD_VALUES.get(rtype, 8.0)
        if rtype == "EssentialBuilding" and "Field Kitchen" in str(rw.get("id", "")):
            base_v = 29.0
        if rtype in ("EmbarkGood", "EmbarkEffect"):
            cnt = seen_multi.get(rtype, 0)
            seen_multi[rtype] = cnt + 1
            if cnt > 0:
                base_v *= 0.35
        total += base_v
        if rzh and rzh not in labels:
            labels.append(rzh)
    return total, labels


def evaluate_capital_upgrades(
    capital: CapitalMetaState | None,
    db: GameDB,
) -> DecisionRecommendation | None:
    """Recommend next Smoldering City (Citadel) upgrades using level, DLC, currencies, and 1-step lookahead."""
    if capital is None:
        return None
    structs = db.all_capital_structures()
    upgs_db = db.all_capital_upgrades()
    if not structs or not upgs_db:
        return None

    unlocked = set(capital.unlocked_upgrades or [])
    owned_dlcs = set(capital.owned_dlcs or [0])
    currencies = dict(capital.currencies or {})
    options: list[dict[str, Any]] = []

    for sname, sinfo in structs.items():
        upg_ids = list(sinfo.get("upgrades") or [])
        accessible_pending: list[dict[str, Any]] = []
        for uid in upg_ids:
            u = upgs_db.get(uid)
            if not u or uid in unlocked:
                continue
            dlc = int(u.get("dlc", 0) or 0)
            if dlc != 0 and (dlc not in owned_dlcs or u.get("hasAccess") is False):
                continue
            accessible_pending.append(u)

        if not accessible_pending:
            continue

        cur_u = accessible_pending[0]
        next_u = accessible_pending[1] if len(accessible_pending) > 1 else None
        req_lvl = int(cur_u.get("required_level", 1) or 1)
        price = {str(k): int(v) for k, v in (cur_u.get("price") or {}).items()}
        rewards = list(cur_u.get("rewards") or [])

        val_now, rew_labels = _score_capital_upgrade_rewards(rewards)
        lookahead_val = 0.0
        lookahead_note = ""
        if next_u is not None:
            next_val, next_labels = _score_capital_upgrade_rewards(list(next_u.get("rewards") or []))
            if next_val >= 28.0:
                lookahead_val = next_val * 0.35
                lookahead_note = f"🔓 解锁后紧接开启核心前置: {next_u['id']}（{'、'.join(next_labels[:2])}）"

        cost_w = sum(amt * _CAPITAL_CURRENCY_WEIGHTS.get(c, 1.5) for c, amt in price.items())
        roi_score = round((val_now + lookahead_val) / (1.0 + cost_w * 0.025), 2)

        missing: dict[str, int] = {}
        cost_parts: list[str] = []
        miss_parts: list[str] = []
        for c, amt in price.items():
            czh = _CAPITAL_CURRENCY_ZH.get(c, c)
            have = int(currencies.get(c, 0))
            cost_parts.append(f"{czh}×{amt}")
            if have < amt:
                diff = amt - have
                missing[c] = diff
                miss_parts.append(f"{czh}差{diff}")

        reached = capital.level >= req_lvl
        if reached and not missing:
            kind = "buy_now"
            status_bucket = 0
        elif reached:
            kind = "save_currency"
            status_bucket = 1
        else:
            kind = "need_level"
            status_bucket = 2

        szh = str(cur_u.get("structure_zh") or sinfo.get("zh") or sname)
        lvl_idx = int(cur_u.get("level_index", 1) or 1)
        reasons = [
            f"奖励: {' + '.join(rew_labels[:3])}" if rew_labels else "永久属性加成",
            f"花费: {' + '.join(cost_parts) or '免费'} · 要求等级 Lv.{req_lvl}（当前 Lv.{capital.level}）",
        ]
        if lookahead_note:
            reasons.append(lookahead_note)
        if missing:
            reasons.append(f"⏳ 暂缺资源: {'、'.join(miss_parts)}")
        elif not reached:
            reasons.append(f"🔒 需升至 Lv.{req_lvl} 后解锁")

        options.append({
            "id": cur_u["id"],
            "kind": kind,
            "structure": sname,
            "label": f"{szh} Lv.{lvl_idx} ({cur_u['id']})",
            "score": roi_score,
            "status_bucket": status_bucket,
            "missing_cost_w": sum(amt * _CAPITAL_CURRENCY_WEIGHTS.get(c, 1.5) for c, amt in missing.items()),
            "missing_text": "、".join(miss_parts),
            "cost_text": "+".join(cost_parts),
            "reasons": reasons[:4],
        })

    if not options:
        return None

    options.sort(key=lambda o: (o["status_bucket"], -o["score"]))
    best = options[0]
    save_cand = next((o for o in options if o["kind"] == "save_currency"), None)
    if best["kind"] == "buy_now":
        if save_cand and save_cand["score"] >= best["score"] + 4.0 and save_cand["missing_cost_w"] <= 14.0:
            action = f"可立刻解锁【{best['label']}】；或再攒 {save_cand['missing_text']} 冲刺更高收益【{save_cand['label']}】！"
        else:
            action = f"当前资源充足，推荐立刻解锁【{best['label']}】（{best['cost_text']}）"
    elif best["kind"] == "save_currency":
        action = f"当前暂无足够货币解锁分支，建议下局攒齐 {best['missing_text']} 优先拿下【{best['label']}】"
    else:
        action = f"当前可购分支已升至等级上限，升级到下一级后优先解锁【{best['label']}】"

    for o in options:
        o.pop("status_bucket", None)
        o.pop("missing_cost_w", None)

    return DecisionRecommendation(
        category="capital_upgrades",
        title="火山城升级推荐 / Smoldering City Upgrades",
        best_option=best["label"],
        action_summary=action,
        options=options,
        meta={"citadel_level": capital.level, "unlocked_count": len(unlocked), "total_count": len(upgs_db)},
    )

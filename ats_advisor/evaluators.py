"""Strategic decision evaluators for Blueprints, Cornerstones, Orders, Newcomers, Trade, Glades, and Embarkation."""
from __future__ import annotations

import re
from typing import Any

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

from ats_advisor.game_db import GameDB
from ats_advisor.lp_optimizer import available_deposit_goods, evaluate_candidate_building
from ats_advisor.mechanics import hostility_level_info, impatience_forecast, prestige_modifiers
from ats_advisor.models import DecisionRecommendation, EmbarkationState, SettlementSnapshot


def _has_building(snap: SettlementSnapshot, bname: str) -> bool:
    return any(b.model == bname for b in snap.buildings) or (bname in snap.unlocked_buildings)


def evaluate_blueprints(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
) -> DecisionRecommendation | None:
    bp = snap.blueprint_pick
    if bp is None or not bp.options:
        return None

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

    scored_options: list[dict[str, Any]] = []
    for opt in bp.options:
        bname = opt.get("building", "")
        binfo = db.get_building(bname)
        btype = binfo.get("type", "Workshop")
        reasons: list[str] = []

        # 1. Counterfactual LP gain
        cf = evaluate_candidate_building(snap, db, bname, lp_base)
        lp_delta = float(cf.get("delta_obj", 0.0))
        if lp_delta > 0.5:
            reasons.append(f"LP供应链净收益 +{lp_delta:.1f}")

        # 2. Species complex food / clothing / service synergy
        synergy = 0.0
        recipes = binfo.get("recipes") or []
        for rec in recipes:
            g = rec.get("producedGood", "")
            grade = int(rec.get("grade", 1))
            # Check if g directly satisfies a species need
            for nid, pop_cnt in species_needs.items():
                ninfo = db.get_need(nid)
                if ninfo.get("referenceGood") == g:
                    gain = (1.5 + 0.6 * grade) * (pop_cnt / 4.0)
                    if best_existing_grade.get(g, -1) < grade:
                        synergy += gain
                        reasons.append(f"提供 {grade}星 {db.t(g)}（匹配 {pop_cnt} 名居民需求）")
                    else:
                        synergy += gain * 0.25
            # Upgrade over 0-star Crude Workstation for Planks/Bricks/Fabric
            if g in ("[Mat Processed] Planks", "[Mat Processed] Bricks", "[Mat Processed] Fabric") and best_existing_grade.get(g, 0) < grade:
                mat_bonus = (3.5 if snap.year <= 3 else 1.8) * grade
                synergy += mat_bonus
                reasons.append(f"升级建材 {grade}星 {db.t(g)}")
            # Tools / Provisions / Oil / Coal high-tier utility
            if g in ("[Tools] Simple Tools", "[Packs] Pack of Provisions", "[Crafting] Oil", "[Crafting] Coal"):
                synergy += 1.5 * grade
            # Shadow-price bottleneck relief
            if g in shadow and shadow[g] > 1.0:
                synergy += min(6.0, shadow[g] * 0.12)
                reasons.append(f"缓解瓶颈物资 {db.t(g)}")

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

        # 5. Build cost affordability penalty
        cost = binfo.get("cost") or {}
        missing_cost = sum(max(0, amt - snap.goods.get(g, 0)) for g, amt in cost.items())
        afford_pen = min(4.0, missing_cost * 0.25)

        total_score = round(lp_delta * 1.4 + synergy - afford_pen, 2)
        if not reasons:
            reasons.append(f"{db.t(bname)} ({btype})")

        scored_options.append({
            "id": bname,
            "label": db.t(bname),
            "set": opt.get("set", ""),
            "score": total_score,
            "lp_delta": round(lp_delta, 2),
            "synergy": round(synergy, 2),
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


def evaluate_cornerstones(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
) -> DecisionRecommendation | None:
    cs = snap.cornerstone_pick
    if not cs.options:
        return None

    years_rem = max(1.5, 7.0 - snap.year)
    shadow = lp_base.get("shadow_prices", {})
    scored: list[dict[str, Any]] = []

    for cid in cs.options:
        eff = db.get_effect(cid)
        label = db.t(cid)
        text = f"{cid} {eff.get('en','')} {eff.get('desc_en','')} {eff.get('desc_zh','')}".lower()
        score = 5.0
        reasons: list[str] = []

        # Hostility reduction (S-tier on high difficulty / Prestige)
        if "hostility" in text and any(w in text for w in ("-", "reduc", "lower", "less", "decreas", "敌意", "降低", "减少")):
            mult = max(1.0, snap.hostility.multiplier)
            bonus = 14.0 + 4.0 * mult
            score += bonus
            reasons.append("降敌意基石：高难度生存与冲刺核心！")
        elif "hostility" in text and any(w in text for w in ("+", "gain", "increas", "增加")):
            score -= 4.0
            reasons.append("注意：附带增加敌意副作用")

        # Reputation / Resolve
        if any(w in text for w in ("reputation", "声望", "resolve", "满意度")):
            score += 11.0
            reasons.append("直接加速声望获取或全局满意度")

        # Production bonuses (+X to good)
        for gid, gm in db.all_goods().items():
            gn = gm.get("en", "").lower()
            if gn and len(gn) > 3 and gn in text:
                sp_w = min(6.0, shadow.get(gid, 0.5) * 0.2)
                prod_score = 4.0 + years_rem * 1.2 + sp_w
                score += prod_score
                reasons.append(f"强化物资 {db.t(gid)}（剩余约 {years_rem:.1f} 年复利）")
                break

        # Trade / Amber
        if any(w in text for w in ("amber", "trade", "trader", "琥珀", "贸易", "商人")):
            score += 8.0 + years_rem * 0.8
            reasons.append("增强贸易与琥珀经济滚雪球")

        # Woodcutter / Blight / Fuel / Villager speed
        if any(w in text for w in ("fuel", "burn", "woodcutter", "speed", "燃料", "伐木", "速度")):
            score += 6.5
            reasons.append("全局效率或燃料续航增益")

        if not reasons:
            reasons.append(eff.get("desc_zh") or eff.get("desc_en") or "通用被动增益")

        scored.append({
            "id": cid,
            "label": label,
            "score": round(score, 2),
            "desc": eff.get("desc_zh") or eff.get("desc_en") or "",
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
) -> DecisionRecommendation | None:
    if not snap.newcomers:
        return None

    shadow = lp_base.get("shadow_prices", {})
    labor_val = max(2.0, float(lp_base.get("labor_shadow_value", 3.0)))
    h_mult = max(1.0, snap.hostility.multiplier)
    scored: list[dict[str, Any]] = []

    for grp in snap.newcomers:
        tot_ppl = sum(grp.races.values())
        # Labor + synergy
        synergy = 0.0
        for rname, cnt in grp.races.items():
            sp = snap.species.get(rname)
            if sp and sp.population > 0:
                synergy += cnt * 1.4  # reinforces existing species instead of diluting needs
            else:
                synergy += cnt * 0.6
        goods_val = sum(amt * min(2.5, max(0.3, shadow.get(g, 0.4) * 0.25)) for g, amt in grp.goods.items())
        # Permanent hostility cost (2 base * mult per villager)
        host_cost = tot_ppl * 2.0 * h_mult * 0.45
        # Housing & food upkeep
        upkeep_cost = tot_ppl * (1.2 if snap.prestige >= 7 else 0.7)
        score = round(tot_ppl * min(5.0, labor_val * 0.8) + synergy + goods_val - host_cost - upkeep_cost, 2)

        race_str = " + ".join(f"{db.t(r)}×{c}" for r, c in grp.races.items())
        good_str = ", ".join(f"{db.t(g)}×{a}" for g, a in grp.goods.items())
        scored.append({
            "id": f"caravan_{grp.index + 1}",
            "label": f"流民团 #{grp.index + 1}: {race_str}",
            "score": score,
            "population_gain": tot_ppl,
            "hostility_added": int(round(tot_ppl * 2.0 * h_mult)),
            "reasons": [
                f"人口 +{tot_ppl}（永久敌意 +{int(round(tot_ppl * 2.0 * h_mult))}）",
                f"随行物资: {good_str}" if good_str else "无额外随行物资",
            ],
        })

    scored.sort(key=lambda x: -x["score"])
    best = scored[0]
    hold_note = ""
    if snap.season == 2 or (snap.season == 1 and snap.time_till_next_season < 45.0):
        hold_note = "⏳ 当前临近/处于风暴季，建议先【暂缓接收流民】，等风暴结束进入雨季再接（避免风暴敌意与粮食压力骤增）！"
    elif snap.total_population >= 30 and best["score"] < 4.0:
        hold_note = "⚠️ 人口已较饱和，仅在急需劳动力时接收。"

    return DecisionRecommendation(
        category="newcomers",
        title="流民接收 / Newcomers",
        best_option=best["label"],
        action_summary=hold_note or f"推荐接收 {best['label']}（净收益分 {best['score']}）",
        options=scored,
    )


def evaluate_trade(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any],
) -> DecisionRecommendation | None:
    shadow = lp_base.get("shadow_prices", {})
    tmult = prestige_modifiers(snap.prestige)["trade_value_mult"]
    items: list[dict[str, Any]] = []

    # 1. Trade Routes ranked by Amber per Provision & net margin
    prov_stock = snap.goods.get("[Packs] Pack of Provisions", 0)
    for r in snap.trade_routes:
        if r.accepted:
            continue
        stock = snap.goods.get(r.good_name, 0)
        can_send = stock >= r.good_amount and prov_stock >= r.fuel_provisions
        cost_val = r.good_amount * float(db.get_good(r.good_name).get("tradingSellValue", 0.3)) * tmult
        amber_per_prov = r.price_amber / max(1.0, float(r.fuel_provisions))
        net_score = (r.price_amber - cost_val * 0.6) + amber_per_prov * 1.5 - (0.0 if can_send else 8.0)
        items.append({
            "id": f"route:{r.town_id}:{r.good_name}",
            "kind": "trade_route",
            "label": f"[商路] {db.t(r.good_name)}×{r.good_amount} → {r.price_amber} 琥珀 (耗供给×{r.fuel_provisions})",
            "score": round(net_score, 2),
            "ready": can_send,
            "reasons": [
                f"每包供给换 {amber_per_prov:.1f} 琥珀 | 城镇好感 Lv.{r.standing_level}",
                "库存充足可立即发车" if can_send else f"库存不足（需 {r.good_amount}，现有 {stock}；供给 {prov_stock}/{r.fuel_provisions}）",
            ],
        })

    # 2. Visiting Trader Sell/Buy Arbitrage
    if snap.trader.present:
        amber = snap.goods.get("[Valuable] Amber", 0)
        # Recommend buying scarce high-shadow goods / Tools / Perks
        for gname, amt in snap.trader.goods.items():
            if amt <= 0 or gname == "[Valuable] Amber":
                continue
            gm = db.get_good(gname)
            buy_px = max(0.2, float(gm.get("tradingBuyValue", 1.0)) / max(0.5, tmult))
            sp_val = shadow.get(gname, 0.0)
            is_tools = gname == "[Tools] Simple Tools"
            if sp_val > 2.0 or is_tools:
                roi = (sp_val * 0.35 + (10.0 if is_tools else 0.0)) / buy_px
                items.append({
                    "id": f"buy:{gname}",
                    "kind": "trader_buy",
                    "label": f"[买入] {db.t(gname)} (单价约 {buy_px:.1f} 琥珀, 商队库存 {amt})",
                    "score": round(roi, 2),
                    "ready": amber >= buy_px,
                    "reasons": [
                        "高性价比工具（开箱拿声望神器）" if is_tools else f"LP 影子价极高 ({sp_val:.1f})，买来直接解瓶颈/冲刺",
                    ],
                })
        # Recommend selling surplus low-shadow goods
        for gname, stock in snap.goods.items():
            if stock >= 15 and gname != "[Valuable] Amber":
                sp_val = shadow.get(gname, 0.0)
                sval = float(db.get_good(gname).get("tradingSellValue", 0.0)) * tmult
                if sval >= 0.3 and sp_val < 1.0:
                    items.append({
                        "id": f"sell:{gname}",
                        "kind": "trader_sell",
                        "label": f"[卖出] 富余 {db.t(gname)} (库存 {stock}, 单价 {sval:.2f} 琥珀)",
                        "score": round(sval * 6.0 - sp_val, 2),
                        "ready": True,
                        "reasons": [f"当前库存富余且边际影子价低 ({sp_val:.2f})，适合变现换琥珀"],
                    })

    if not items:
        return None
    items.sort(key=lambda x: (-int(x.get("ready", False)), -x["score"]))
    best = items[0]
    return DecisionRecommendation(
        category="trade",
        title="商路与商人套利 / Trade & Trader Arbitrage",
        best_option=best["label"],
        action_summary=f"商人 {db.t(snap.trader.trader)} 在村中：" + best["label"] if snap.trader.present else best["label"],
        options=items[:10],
    )


def evaluate_glades_and_relics(
    snap: SettlementSnapshot,
    db: GameDB,
) -> DecisionRecommendation | None:
    h_info = hostility_level_info(snap)
    options: list[dict[str, Any]] = []

    # 1. Glade opening timing advisor
    # Optimal glade opening window: late Storm (time_till_next <= 45s) or Drizzle (season == 0)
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
    options.append({
        "id": "open_dangerous_glade",
        "label": "开荒策略：优先【危险空地】(避开小空地)",
        "score": round(glade_score, 2),
        "reasons": [
            timing_msg,
            f"开危险空地约 +{dang_cost} 敌意（距下一级还有 {headroom} 点缓冲）",
            "P19+ 需预留 6 琥珀开地税" if snap.prestige >= 19 else "随身备好 15+ 工具/琥珀/燃料再破雾",
        ],
    })

    # 2. Active unresolved relics
    for rel in snap.active_relics:
        if rel.investigation_finished:
            continue
        options.append({
            "id": f"relic:{rel.id}",
            "label": f"待处理事件: {db.t(rel.model)} (进度 {rel.work_progress*100:.0f}%)",
            "score": 18.0 if not rel.investigation_started else 10.0,
            "reasons": [
                "尚未指派侦察员处理，建议立即指派2名工人避免惩罚爆发！" if not rel.investigation_started else "正在处理中",
                "优先对比左/右选项：缺声望选拿声望/工具开箱，缺经济选资源奖励。",
            ],
        })

    options.sort(key=lambda x: -x["score"])
    return DecisionRecommendation(
        category="glades",
        title="空地开荒与事件 / Glades & Relics",
        best_option=options[0]["label"],
        action_summary=options[0]["reasons"][0],
        options=options,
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

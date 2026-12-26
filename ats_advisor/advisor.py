"""Unified AdvisorEngine orchestrating mechanics, LP, storm solver, and all evaluators."""
from __future__ import annotations

import time
from typing import Any

from ats_advisor.evaluators import (
    evaluate_blueprints,
    evaluate_capital_upgrades,
    evaluate_construction,
    evaluate_cornerstones,
    evaluate_embarkation,
    evaluate_glades_and_relics,
    evaluate_newcomers,
    evaluate_orders,
    evaluate_seal_quest,
    evaluate_trade,
)
from ats_advisor.game_db import GameDB
from ats_advisor.lp_optimizer import solve_settlement_lp
from ats_advisor.mechanics import (
    blightrot_storm_forecast,
    build_settlement_context,
    capital_perks_profile,
    detect_settlement_archetype,
    food_runway_seconds,
    fuel_runway_seconds,
    hostility_level_info,
    impatience_forecast,
    species_resolve_threshold,
    species_rpm,
)
from ats_advisor.models import AdvisorReport, AlertItem, SettlementSnapshot
from ats_advisor.storm_solver import effective_resolve_threshold, solve_storm_and_micro

SEASON_NAMES = {0: "雨季 (Drizzle)", 1: "晴季 (Clearance)", 2: "风暴 (Storm)"}


def _build_citadel_summary(snap: SettlementSnapshot) -> dict[str, Any] | None:
    cp = capital_perks_profile(snap)
    if not cp["has_meta"]:
        return None
    tags: list[str] = []
    if cp["prod_speed_bonus"] > 0:
        tags.append(f"产速+{round(cp['prod_speed_bonus'] * 100)}%")
    if cp["double_yield_bonus"] > 0:
        tags.append(f"双倍+{round(cp['double_yield_bonus'] * 100)}%")
    if cp["fuel_burn_bonus"] < 0:
        tags.append(f"燃料{round(cp['fuel_burn_bonus'] * 100)}%")
    if cp["impatience_bonus"] < 0:
        tags.append(f"焦躁{round(cp['impatience_bonus'] * 100)}%")
    if not cp["rainpunk_enabled"]:
        tags.append("雨朋克未解锁")
    if not cp["trade_routes_enabled"]:
        tags.append("商路未解锁")
    return {
        "level": cp["level"],
        "unlocked_count": cp["unlocked_count"],
        "active_tags": tags[:5],
    }


class AdvisorEngine:
    def __init__(self, db: GameDB) -> None:
        self.db = db

    def analyze(self, snap: SettlementSnapshot) -> AdvisorReport:
        t0 = time.perf_counter()
        if snap.mode != "settlement":
            embark_rec = evaluate_embarkation(
                snap.embarkation,
                self.db,
                fair_play_mode=snap.fair_play_mode,
                capital=snap.capital,
            )
            cap_rec = evaluate_capital_upgrades(snap.capital, self.db)
            decs = [r for r in (embark_rec, cap_rec) if r is not None]
            world_alerts: list[AlertItem] = []
            if embark_rec:
                world_alerts.append(AlertItem(
                    severity="STRATEGY",
                    code="WORLD_EMBARK",
                    title="出发前商队与携带规划",
                    detail=f"基于当前可显现商队与 {snap.embarkation.budget_points if snap.embarkation else 3} 点出发预算生成最优组合。",
                    action=embark_rec.best_option,
                ))
            if cap_rec:
                world_alerts.append(AlertItem(
                    severity="DECISION" if any(o.get("kind") == "buy_now" for o in cap_rec.options) else "STRATEGY",
                    code="WORLD_CAPITAL",
                    title="火山城（Smoldering City）升级建议",
                    detail=cap_rec.action_summary,
                    action=f"优先目标: {cap_rec.best_option}",
                ))
            if not world_alerts:
                world_alerts.append(AlertItem(
                    severity="STRATEGY",
                    code="WORLD_MODE",
                    title="当前位于世界地图/准备界面",
                    detail="等待进入定居点或读取出发配置。",
                    action="开始定居点后将自动切换为实时局内优化模式。",
                ))

            cap = snap.capital
            total_upgs = len(self.db.all_capital_upgrades())
            world_summary: dict[str, Any] = {
                "status": "世界地图 / 火山城（等待进入定居点）",
                "biome": self.db.t(snap.embarkation.biome) if snap.embarkation else "",
                "biome_id": snap.embarkation.biome if snap.embarkation else "Royal Woodlands",
                "embark_budget_points": snap.embarkation.budget_points if snap.embarkation else 0,
                "caravan_count": len(snap.embarkation.caravans) if snap.embarkation else 0,
                "citadel_level": cap.level if cap else None,
                "meta_currencies": dict(cap.currencies) if cap else {},
                "unlocked_upgrades_count": len(cap.unlocked_upgrades) if cap else 0,
                "total_upgrades_count": total_upgs,
            }
            return AdvisorReport(
                source=snap.source,
                mode=snap.mode,
                timestamp_ms=snap.timestamp_ms,
                summary=world_summary,
                alerts=world_alerts,
                decisions=decs,
                diagnostics={"elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)},
            )

        # 1. Core Mechanics & Forecasts
        h_info = hostility_level_info(snap)
        blight_fc = blightrot_storm_forecast(snap)
        imp_fc = impatience_forecast(snap)
        fuel_sec = fuel_runway_seconds(snap, self.db)
        food_sec = food_runway_seconds(snap, self.db)

        # 2. HiGHS LP Supply-Chain & Workforce Optimization
        lp_base = solve_settlement_lp(snap, self.db)

        # 2b. Archetype & Multi-Channel Win Path Detection + 8-Way Cross-System Context
        archetype = detect_settlement_archetype(snap, self.db, lp_base)
        ctx = build_settlement_context(snap, self.db, lp_base, archetype=archetype)

        # 3. Storm Survival & Micro Solver
        micro_plan = solve_storm_and_micro(snap, self.db, lp_base)

        # 4. Strategic Evaluators
        decisions = []
        glades_rec = evaluate_glades_and_relics(snap, self.db)
        seal_rec = evaluate_seal_quest(snap, self.db, lp_base)
        build_rec = evaluate_construction(snap, self.db, lp_base, archetype=archetype, ctx=ctx)
        for rec in (
            seal_rec,
            evaluate_blueprints(snap, self.db, lp_base, archetype=archetype, ctx=ctx),
            evaluate_cornerstones(snap, self.db, lp_base, archetype=archetype, ctx=ctx),
            evaluate_orders(snap, self.db, lp_base, archetype=archetype, ctx=ctx),
            build_rec,
            evaluate_newcomers(snap, self.db, lp_base, archetype=archetype),
            evaluate_trade(snap, self.db, lp_base, archetype=archetype, ctx=ctx),
            glades_rec,
        ):
            if rec is not None:
                decisions.append(rec)

        # 5. Synthesize Prioritized Alerts
        alerts: list[AlertItem] = []

        # Critical survival alerts
        leaving_now = [r for r, sp in snap.species.items() if sp.population > 0 and (sp.is_leaving or sp.will_leave)]
        if leaving_now:
            sp_lbl = "、".join(self.db.t(r) for r in leaving_now)
            sp_plan = micro_plan.get("storm_plan") or {}
            fav = sp_plan.get("favor_race")
            pull = sp_plan.get("pull_woodcutters", 0)
            act_parts = []
            if pull > 0:
                act_parts.append(f"撤下 {pull} 名伐木工")
            if fav:
                act_parts.append(f"偏袒 {self.db.t(fav)}")
            sac = micro_plan.get("sacrifice_plan")
            if sac:
                act_parts.append(f"献祭 {sac['fuel_label']} ×{sac['stacks']}档")
            alerts.append(AlertItem(
                severity="CRITICAL",
                code="LEAVING_RISK",
                title=f"居民离村警报: {sp_lbl}",
                detail=f"{sp_lbl} 当前或目标满意度 ≤ 0，存在离村风险！",
                action="立即操作: " + (" + ".join(act_parts) if act_parts else "开启复合物资/建住所/停止砍树"),
            ))

        if snap.season == 1 and snap.time_till_next_season <= 60.0 and micro_plan.get("storm_plan", {}).get("leaving_species"):
            sp_plan = micro_plan["storm_plan"]
            alerts.append(AlertItem(
                severity="CRITICAL",
                code="STORM_PRECHECK",
                title="风暴前夕预警（≤60秒）",
                detail=f"若不调整，进入风暴后 {', '.join(self.db.t(r) for r in sp_plan['leaving_species'])} 满意度将跌破 0。",
                action=f"建议提前撤下 {sp_plan['pull_woodcutters']} 名伐木工" + (f" 并偏袒 {self.db.t(sp_plan['favor_race'])}" if sp_plan.get("favor_race") else ""),
            ))

        if blight_fc["danger"]:
            alerts.append(AlertItem(
                severity="CRITICAL",
                code="BLIGHTROT_DANGER",
                title=f"疫腐病危机（预计 {blight_fc['projected_cysts']} 囊肿 / 未处理腐化 {blight_fc['unmitigated_storm_corruption_pct']}%）",
                detail=f"净化之火库存 {blight_fc['purging_fire_stock']}，防腐站 {blight_fc['blight_posts_built']} 座。",
                action=f"需建造防腐站并指派 {blight_fc['recommended_fighters']} 名除疫员，补充净化之火至 {blight_fc['projected_cysts']}！",
            ))

        if fuel_sec < 180.0:
            alerts.append(AlertItem(
                severity="CRITICAL",
                code="LOW_FUEL",
                title=f"燃料告急（仅余约 {int(fuel_sec)} 秒）",
                detail="火塘熄灭将导致全村 -8 满意度！",
                action="立即增加伐木工或开启煤炭/油/海洋精华燃烧权限。",
            ))

        if food_sec < 180.0:
            alerts.append(AlertItem(
                severity="CRITICAL",
                code="LOW_FOOD",
                title=f"食物储备告急（仅余约 {int(food_sec)} 秒）",
                detail="缺粮将叠加饥饿惩罚导致暴跌满意度。",
                action="立即指派采集营地/捕鱼/农田生产食物或向商人购买粮食。",
            ))

        if imp_fc["impatience_hostility_trap"]:
            alerts.append(AlertItem(
                severity="CRITICAL",
                code="IMPATIENCE_TRAP",
                title="焦躁降敌意陷阱预警！",
                detail=f"当前距下一敌意等级仅差 {h_info['pts_to_next_level']} 点，获得 1 点声望会降低焦躁并导致敌意上升 {imp_fc['hostility_bump_on_rep_gain']} 点！",
                action="若正在风暴季，请暂缓交付可完成的指令，等进入雨季再交！",
            ))

        # Glade Event Urgency & Temporary Working Debuff Alerts
        if glades_rec is not None:
            for opt in glades_rec.options:
                if not str(opt.get("id", "")).startswith("relic:"):
                    continue
                urg = opt.get("urgency", "SAFE")
                t_left = opt.get("next_effect_time_left", -1.0)
                w_need = opt.get("work_needed_sec", 0.0)
                buf = opt.get("buffer_sec")
                if urg in ("CRITICAL", "URGENT") or (urg == "MODERATE" and not opt.get("investigation_started")):
                    sev = "CRITICAL" if urg == "CRITICAL" else "DECISION"
                    alerts.append(AlertItem(
                        severity=sev,
                        code="RELIC_URGENT",
                        title=f"空地事件倒计时警报 [{urg}]: {opt['label']}",
                        detail=f"距惩罚爆发仅剩 {t_left:.0f}s，预计处理仍需 {w_need:.0f}s（缓冲 {buf:.0f}s）· 威胁: {opt.get('threat_desc', '未知')}",
                        action=(
                            f"立即派满 {opt.get('max_workers', 2)} 名侦察员开工并选用【{opt.get('best_decision_label', '最优方案')}】！"
                            if opt.get("assigned_workers", 0) < opt.get("max_workers", 2)
                            else f"全力加速中（当前 {opt.get('assigned_workers')}/{opt.get('max_workers')} 人），保持交付完毕！"
                        ),
                    ))
                if opt.get("storm_crash_species") and not opt.get("investigation_started"):
                    crashes = "、".join(opt["storm_crash_species"])
                    dtags = "、".join(opt.get("working_debuff_tags") or ["临时减益"])
                    if opt.get("wait_advised"):
                        alerts.append(AlertItem(
                            severity="DECISION",
                            code="RELIC_DEBUFF_STORM",
                            title=f"事件临时减益防崩盘提示: {opt['label']}",
                            detail=f"工作期间减益（{dtags}）跨越风暴将导致 {crashes} 满意度跌破 0！当前爆发倒计时尚充裕。",
                            action="⏳ 切勿在晴季末/风暴前夕开工——等风暴结束进入雨季再派人！",
                        ))
                    else:
                        alerts.append(AlertItem(
                            severity="CRITICAL",
                            code="RELIC_DEBUFF_STORM",
                            title=f"事件临时减益冲突警报: {opt['label']}",
                            detail=f"爆发倒计时紧迫但工作减益（{dtags}）会拖垮 {crashes} 至离村！",
                            action="🚨 立即开工并做好【撤伐木工 + 偏袒 + 火塘献祭】兜底准备！",
                        ))

        act_deb = micro_plan.get("active_event_debuffs") or {}
        if act_deb.get("persists_into_storm") and act_deb.get("active_list"):
            e0 = act_deb["active_list"][0]
            alerts.append(AlertItem(
                severity="DECISION",
                code="RELIC_ACTIVE_DEBUFF",
                title=f"正在承受事件临时减益: {e0['label']} (约剩 {e0['time_left_sec']:.0f}s 解除)",
                detail=f"生效中惩罚: {'、'.join(e0['impacts'].get('tags') or ['持续负面效果'])}（将影响本次风暴）。",
                action="保持满编侦察员尽快解完以解除 Debuff，同步关注上方风暴预案。",
            ))

        # Sealed Forest Alerts
        if seal_rec is not None and snap.seal is not None:
            if any(o.get("can_complete") for o in seal_rec.options):
                alerts.append(AlertItem(
                    severity="DECISION",
                    code="SEAL_READY",
                    title=f"🔮 古老封印第 {snap.seal.completed_stages + 1}/{snap.seal.total_stages} 阶段已可交付！",
                    detail=seal_rec.action_summary,
                    action=f"立即打开封印面板交付: {seal_rec.best_option}",
                ))
            plg = snap.seal.current_plague if snap.season == 2 else snap.seal.next_plague
            if plg and (snap.season == 2 or (snap.season == 1 and snap.time_till_next_season <= 90.0)):
                alerts.append(AlertItem(
                    severity="CRITICAL" if snap.season == 2 else "STRATEGY",
                    code="SEAL_PLAGUE",
                    title=f"🔮 封印风暴瘟疫{'生效中' if snap.season == 2 else '预警'}: {plg.get('displayName', '封印瘟疫')}",
                    detail=str(plg.get("description") or "风暴期封印诅咒激活，注意提前留足对应对策资源。"),
                    action="结合风暴预案与当前封印阶段需求做针对性布防。",
                ))

        # Pending high-value decision alerts
        for d in decisions:
            if d.category in ("blueprint", "cornerstone", "orders", "newcomers"):
                alerts.append(AlertItem(
                    severity="DECISION",
                    code=f"DEC_{d.category.upper()}",
                    title=d.title,
                    detail=d.action_summary,
                    action=f"首选: {d.best_option}",
                ))
            elif d.category == "construction" and d.options:
                top_b = d.options[0]
                if top_b.get("ready") and (top_b.get("score", 0) >= 10.0 or "Blight" in str(top_b.get("id", ""))):
                    sev = "CRITICAL" if ("Blight" in str(top_b.get("id", "")) and blight_fc["danger"]) else "STRATEGY"
                    alerts.append(AlertItem(
                        severity=sev,
                        code="BUILD_RECOMMEND",
                        title=f"建议立刻修建生产建筑: {top_b['label']}",
                        detail="; ".join(top_b.get("reasons", [])[:2]),
                        action=d.action_summary,
                    ))

        # Resolve push alert
        pushes = micro_plan.get("resolve_push_opportunities") or []
        if pushes:
            p0 = pushes[0]
            alerts.append(AlertItem(
                severity="STRATEGY",
                code="RESOLVE_PUSH",
                title=f"声望冲刺窗口: {p0['species_label']}",
                detail=f"预期满意度 {p0['projected_push_resolve']} ≥ 阈值 {p0['threshold']}，预计增速 {p0['push_rpm']} 声望/分钟！",
                action=(
                    f"开启 {', '.join(p0['items_to_enable'])} " if p0["items_to_enable"] else "保持当前供应 "
                ) + ("+ 偏袒该物种" if p0["can_favor"] else "（注：蝙蝠不可偏袒）"),
            ))

        # Optimization alerts from LP
        for sub_msg in lp_base.get("suboptimal_alerts", []):
            alerts.append(AlertItem(
                severity="OPTIMIZE",
                code="SUBOPTIMAL_RECIPE",
                title="低星级配方提示",
                detail=sub_msg,
                action="关闭低效工作站的该配方，转移工人至高星建筑。",
            ))

        idle_total = sum(sp.idle for sp in snap.species.values())
        if idle_total >= 3 or (snap.year == 1 and idle_total >= 2):
            alerts.append(AlertItem(
                severity="OPTIMIZE",
                code="IDLE_WORKERS",
                title=f"发现 {idle_total} 名空闲居民",
                detail="可将空闲人力投入营地、工坊、开危险空地解事件或造副火塘。",
                action="按下方 LP 最优派工表指派至高收益建筑或扩建产线。",
            ))

        # 6. Species dashboard breakdown
        species_summary: list[dict[str, Any]] = []
        total_rpm = 0.0
        for rname, sp in snap.species.items():
            if sp.population <= 0:
                continue
            thr = effective_resolve_threshold(rname, sp, snap, self.db)
            cur_rpm = species_rpm(rname, sp.current_resolve, sp.population, thr, self.db)
            total_rpm += cur_rpm
            storm_proj = (micro_plan.get("storm_plan") or {}).get("projected_storm_resolve", {}).get(rname, sp.target_resolve)
            species_summary.append({
                "id": rname,
                "label": self.db.t(rname),
                "population": sp.population,
                "idle": sp.idle,
                "homeless": sp.homeless,
                "current_resolve": round(sp.current_resolve, 1),
                "target_resolve": round(sp.target_resolve, 1),
                "threshold": round(thr, 1),
                "reputation_gained": round(sp.reputation_gained, 2),
                "rpm": round(cur_rpm, 3),
                "storm_projected": storm_proj,
                "favored": snap.favorite_race == rname,
                "can_be_favored": sp.can_be_favored,
                "is_leaving": sp.is_leaving,
            })

        # 7. Win Path Roadmap (4-Channel: Orders + Events/Caches + Resolve + Trade/Tools + Population Target)
        rep_rem = max(0.0, float(snap.reputation_to_win) - snap.reputation)
        orders_picked_pending = sum(1 for o in snap.orders if o.picked and not o.is_failed)
        unpicked_orders = sum(1 for o in snap.orders if not o.picked and not o.is_failed)
        orders_potential = orders_picked_pending + min(4, unpicked_orders)
        tools_stock = snap.goods.get("[Tools] Simple Tools", 0) + snap.goods.get("[Tools] Infused Tools", 0)
        unresolved_relics = sum(1 for r in snap.active_relics if not r.investigation_finished)
        cache_rep_est = min(4.0, (tools_stock // 6) * 0.75 + unresolved_relics * 0.75)
        arch_name = archetype["primary"]["name"]
        is_sealed = bool(snap.seal and snap.seal.is_sealed_biome)
        if is_sealed and snap.seal is not None:
            if snap.seal.is_seal_completed or snap.has_won:
                rm_summary = "已修复古老封印并达成胜利！"
            else:
                st_done = snap.seal.completed_stages
                st_tot = snap.seal.total_stages
                rm_summary = (
                    f"🔮 封印关卡模式：已完成封印 {st_done}/{st_tot} 阶段（声望条仅解锁蓝图与降焦躁，完成 4 阶段封印即获胜） | "
                    f"流派【{arch_name}】（{archetype['population_guidance']}）"
                )
        elif snap.has_won or rep_rem <= 0.01:
            rm_summary = "已达成胜利条件！"
        else:
            rm_summary = (
                f"🧭 推荐流派【{arch_name}】（{archetype['population_guidance']}） | "
                f"还需 {rep_rem:.1f} 点声望：指令潜在 ~{orders_potential} 点、工具开箱/空地事件约 ~{cache_rep_est:.1f} 点，"
                f"主攻途径：{'；'.join(archetype['win_channels'][:2])}"
            )
        win_roadmap = {
            "reputation_current": round(snap.reputation, 2),
            "reputation_to_win": snap.reputation_to_win,
            "reputation_remaining": round(rep_rem, 2),
            "current_total_rpm": round(total_rpm, 3),
            "potential_order_rep": orders_potential,
            "potential_cache_rep_from_tools": round(cache_rep_est, 2),
            "recommended_resolve_targets": [p["species_label"] for p in pushes[:2]],
            "archetype": archetype,
            "reputation_channels": {
                "orders_pending": orders_potential,
                "events_and_caches": round(cache_rep_est, 2),
                "resolve_rpm": round(total_rpm, 3),
                "amber": snap.goods.get("[Valuable] Amber", 0),
            },
            "summary": rm_summary,
        }

        summary = {
            "biome": self.db.t(snap.biome),
            "biome_id": snap.biome,
            "trader_id": snap.trader.trader if snap.trader.present else "",
            "difficulty": self.db.t(snap.difficulty),
            "prestige": snap.prestige,
            "year": snap.year,
            "season": snap.season,
            "season_label": SEASON_NAMES.get(snap.season, str(snap.season)),
            "season_progress": round(snap.season_progress, 3),
            "time_till_next_season": round(snap.time_till_next_season, 1),
            "reputation": round(snap.reputation, 2),
            "reputation_to_win": snap.reputation_to_win,
            "impatience": round(snap.impatience, 2),
            "impatience_limit": snap.impatience_limit,
            "impatience_years_left": imp_fc["years_to_loss"],
            "hostility_points": snap.hostility.points,
            "hostility_level": snap.hostility.level,
            "pts_to_next_hostility": h_info["pts_to_next_level"],
            "pts_to_drop_hostility": h_info["pts_to_drop_level"],
            "population": snap.total_population,
            "idle_workers": idle_total,
            "amber": snap.goods.get("[Valuable] Amber", 0),
            "fuel_runway_sec": round(fuel_sec, 0),
            "food_runway_sec": round(food_sec, 0),
            "blight": blight_fc,
            "species": species_summary,
            "is_sealed_biome": is_sealed,
            "seal": (
                {
                    "seal_found": snap.seal.seal_found,
                    "completed_stages": snap.seal.completed_stages,
                    "total_stages": snap.seal.total_stages,
                    "is_seal_completed": snap.seal.is_seal_completed,
                    "current_plague": snap.seal.current_plague,
                    "next_plague": snap.seal.next_plague,
                }
                if is_sealed and snap.seal is not None
                else None
            ),
            "has_won": snap.has_won,
            "has_lost": snap.has_lost,
            "citadel": _build_citadel_summary(snap),
        }

        return AdvisorReport(
            source=snap.source,
            mode=snap.mode,
            timestamp_ms=snap.timestamp_ms,
            summary=summary,
            alerts=alerts,
            decisions=decisions,
            workforce_plan=lp_base,
            micro_plan=micro_plan,
            win_roadmap=win_roadmap,
            diagnostics={"elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)},
        )

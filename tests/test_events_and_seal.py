"""Tests for Glade Event urgency, temporary working debuffs, Trader relic/Seal buying, and Sealed Forest 4-stage quest chain."""
from __future__ import annotations

from ats_advisor.advisor import AdvisorEngine
from ats_advisor.game_db import GameDB
from ats_advisor.mechanics import compute_strategic_reserves, parse_effect_impacts
from ats_advisor.models import (
    BuildingInstance,
    HostilityState,
    RelicInfo,
    SealInfo,
    SettlementSnapshot,
    SpeciesState,
    TraderVisitState,
)


def _base_snap(**overrides) -> SettlementSnapshot:
    snap = SettlementSnapshot(
        biome="Royal Woodlands",
        difficulty="10 Prestige 10",
        prestige=10,
        year=3,
        season=1,  # Clearance
        time_till_next_season=100.0,
        drizzle_duration=240.0,
        clearance_duration=240.0,
        storm_duration=240.0,
        reputation=5.0,
        reputation_to_win=18,
        impatience=3.0,
        impatience_limit=14,
        hostility=HostilityState(points=150, level=1, multiplier=1.5),
        species={
            "Human": SpeciesState(name="Human", population=8, current_resolve=12.0, target_resolve=12.0, min_resolve_for_rep=30),
            "Beaver": SpeciesState(name="Beaver", population=7, current_resolve=11.0, target_resolve=11.0, min_resolve_for_rep=30),
            "Harpy": SpeciesState(name="Harpy", population=5, current_resolve=7.0, target_resolve=7.0, min_resolve_for_rep=24),
        },
        goods={
            "[Mat Raw] Wood": 60,
            "[Food Raw] Roots": 45,
            "[Valuable] Amber": 20,
        },
        buildings=[
            BuildingInstance(id=1, model="Hearth", category="hearth", workplaces=1, assigned_workers=1),
            BuildingInstance(id=2, model="Woodcutters Camp", category="camp", workplaces=3, assigned_workers=2),
        ],
    )
    for k, v in overrides.items():
        setattr(snap, k, v)
    return snap


def test_urgent_glade_event_triggers_critical_alert() -> None:
    db = GameDB()
    relic = RelicInfo(
        id=401,
        model="Damp Caravan",
        display_name="潮湿的商队",
        danger_level=2,
        is_dangerous=True,
        has_dynamic_effects=True,
        investigation_started=False,
        assigned_workers=0,
        max_workers=2,
        next_effect_time_left=100.0,
        work_time_max_workers=90.0,
        threat_effects=[{"id": "BlightThreat", "displayName": "爆发疫腐囊肿", "description": "Spawns 8 Blightrot Cysts", "isPositive": False}],
        decisions=[
            {
                "index": 0,
                "label": "抢救物资",
                "workingTime": 90.0,
                "requiredGoods": [[{"good": "[Mat Processed] Planks", "amount": 5}]],
                "workingEffects": [],
                "rewards": [{"id": "Reputation", "displayName": "声望 +0.75", "description": "+0.75 Reputation"}],
            }
        ],
    )
    snap = _base_snap(
        goods={"[Mat Raw] Wood": 60, "[Food Raw] Roots": 45, "[Mat Processed] Planks": 8, "[Valuable] Amber": 15},
        active_relics=[relic],
    )
    rep = AdvisorEngine(db).analyze(snap)
    urg_alerts = [a for a in rep.alerts if a.code == "RELIC_URGENT"]
    assert len(urg_alerts) == 1
    assert urg_alerts[0].severity == "CRITICAL"
    assert "90s" in urg_alerts[0].detail or "100s" in urg_alerts[0].detail

    glades_dec = next(d for d in rep.decisions if d.category == "glades")
    assert glades_dec.options[0]["id"] == "relic:401"
    assert glades_dec.options[0]["urgency"] == "CRITICAL"
    # Opening a new dangerous glade should warn when urgent relic exists
    open_opt = next(o for o in glades_dec.options if o["id"] == "open_dangerous_glade")
    assert any("紧急/高危事件" in r for r in open_opt["reasons"])


def test_working_debuff_crossing_storm_warns_wait_for_drizzle_or_mitigation() -> None:
    db = GameDB()
    # Harpy base Resolve ~7, Storm Lv1->3 hostility (+200 pts = +2 levels -> -8 resolve) plus -6 Global Resolve working debuff => crash <= 0!
    imp = parse_effect_impacts([
        {"resolveDelta": -6, "displayName": "黑暗低语", "description": "-6 to Global Resolve", "isPositive": False},
        {"hostilityDelta": 200, "displayName": "惊扰森林", "description": "+200 to Hostility", "isPositive": False},
    ])
    assert imp["global_resolve_delta"] == -6
    assert imp["hostility_delta"] == 200

    # Case A: threat timer long enough (500s) to safely wait until Drizzle after Storm (100 + 240 + 120 = 460 < 500)
    relic_safe_wait = RelicInfo(
        id=402,
        model="Obsidian Altar",
        display_name="黑曜石祭坛",
        has_dynamic_effects=True,
        investigation_started=False,
        max_workers=2,
        next_effect_time_left=520.0,
        work_time_max_workers=120.0,
        decisions=[
            {
                "index": 0,
                "label": "净化仪式",
                "workingTime": 120.0,
                "requiredGoods": [],
                "workingEffects": [
                    {"resolveDelta": -6, "displayName": "黑暗低语", "description": "-6 to Global Resolve", "isPositive": False},
                    {"hostilityDelta": 200, "displayName": "惊扰森林", "description": "+200 to Hostility", "isPositive": False},
                ],
                "rewards": [{"id": "Reputation", "displayName": "声望 +1", "description": "+1 Reputation"}],
            }
        ],
    )
    snap_wait = _base_snap(season=1, time_till_next_season=100.0, active_relics=[relic_safe_wait])
    rep_wait = AdvisorEngine(db).analyze(snap_wait)
    deb_alerts = [a for a in rep_wait.alerts if a.code == "RELIC_DEBUFF_STORM"]
    assert len(deb_alerts) == 1
    assert "雨季再派人" in deb_alerts[0].action

    # Case B: tight timer (130s) -> must start now AND mitigate
    relic_tight = RelicInfo(
        id=403,
        model="Obsidian Altar",
        display_name="黑曜石祭坛",
        has_dynamic_effects=True,
        investigation_started=False,
        max_workers=2,
        next_effect_time_left=130.0,
        work_time_max_workers=120.0,
        decisions=relic_safe_wait.decisions,
    )
    snap_tight = _base_snap(season=1, time_till_next_season=100.0, active_relics=[relic_tight])
    rep_tight = AdvisorEngine(db).analyze(snap_tight)
    deb_tight = [a for a in rep_tight.alerts if a.code == "RELIC_DEBUFF_STORM"]
    assert len(deb_tight) == 1
    assert deb_tight[0].severity == "CRITICAL"
    assert "兜底" in deb_tight[0].action


def test_active_working_debuff_does_not_double_count_and_trader_buys_missing_relic_good() -> None:
    db = GameDB()
    relic_active = RelicInfo(
        id=404,
        model="Festering Hive",
        display_name="溃烂蜂巢",
        investigation_started=True,
        work_progress=0.4,
        decision_index=0,
        assigned_workers=2,
        max_workers=2,
        all_goods_delivered=False,
        expected_work_time_left=180.0,
        decisions=[
            {
                "index": 0,
                "label": "焚毁",
                "workingTime": 180.0,
                "requiredGoods": [[{"good": "[Crafting] Incense", "amount": 8}]],
                "workingEffects": [{"resolveDelta": -4, "displayName": "刺鼻毒烟", "description": "-4 to Global Resolve", "isPositive": False}],
                "rewards": [],
            }
        ],
    )
    # Match exact good id in DB: "[Needs] Incense"
    relic_active.decisions[0]["requiredGoods"] = [[{"good": "[Needs] Incense", "amount": 8}]]
    snap = _base_snap(
        season=1,
        time_till_next_season=60.0,
        active_relics=[relic_active],
        trader=TraderVisitState(
            present=True,
            trader="Zhorg",
            goods={"[Needs] Incense": 20},
        ),
    )
    rep = AdvisorEngine(db).analyze(snap)
    assert rep.micro_plan["active_event_debuffs"]["persists_into_storm"] is True
    assert any(a.code == "RELIC_ACTIVE_DEBUFF" for a in rep.alerts)

    trade_dec = next(d for d in rep.decisions if d.category == "trade")
    assert any("[买入解当前事件]" in o["label"] and "Incense" in o["id"] for o in trade_dec.options)


def test_sealed_forest_4_stage_quest_chain_plagues_and_reserves() -> None:
    db = GameDB()
    seal = SealInfo(
        is_sealed_biome=True,
        is_seal_completed=False,
        seal_found=True,
        active_stage_index=1,  # Stage 2 of 4 active
        total_stages=4,
        completed_stages=1,
        current_plague={
            "id": "Seal_Plague_Hostility",
            "displayName": "深林低语瘟疫",
            "description": "风暴期间木材消耗翻倍并提高敌意",
        },
        next_plague={
            "id": "Seal_Plague_Blight",
            "displayName": "菌丝漫延",
            "description": "风暴期间生成额外疫腐囊肿",
        },
        stages=[
            {"stageIndex": 0, "completed": True, "completedPartIndex": 0, "options": []},
            {
                "stageIndex": 1,
                "completed": False,
                "completedPartIndex": -1,
                "options": [
                    {
                        "partIndex": 0,
                        "name": "古代祭献（交付琥珀）",
                        "orderModel": "Seal_Amber",
                        "completed": False,
                        "canComplete": True,
                        "objectives": [{"text": "Deliver 30 Amber", "amountText": "30/30", "completed": True}],
                    },
                    {
                        "partIndex": 1,
                        "name": "探索传承（古碑与工具）",
                        "orderModel": "Seal_Tablets",
                        "completed": False,
                        "canComplete": False,
                        "objectives": [{"text": "Deliver 4 Ancient Tablet & Simple Tools", "amountText": "1/4", "completed": False}],
                    },
                    {
                        "partIndex": 2,
                        "name": "禁忌破雾",
                        "orderModel": "Seal_Forbidden",
                        "completed": False,
                        "canComplete": False,
                        "objectives": [{"text": "Open 2 Forbidden Glades", "amountText": "0/2", "completed": False}],
                    },
                ],
            },
            {"stageIndex": 2, "completed": False, "options": []},
            {"stageIndex": 3, "completed": False, "options": []},
        ],
    )
    snap = _base_snap(
        biome="Sealed Biome",
        season=2,  # Storm
        seal=seal,
        goods={"[Mat Raw] Wood": 60, "[Food Raw] Roots": 45, "[Valuable] Amber": 32, "[Valuable] Ancient Tablet": 1},
        trader=TraderVisitState(present=True, trader="Sahilda", goods={"[Valuable] Ancient Tablet": 4}),
    )

    rep = AdvisorEngine(db).analyze(snap)
    assert rep.summary["is_sealed_biome"] is True
    assert rep.summary["seal"]["completed_stages"] == 1
    assert "封印关卡模式：已完成封印 1/4 阶段" in rep.win_roadmap["summary"]

    # Alerts must surface SEAL_READY and active SEAL_PLAGUE
    codes = {a.code for a in rep.alerts}
    assert "SEAL_READY" in codes
    assert "SEAL_PLAGUE" in codes

    # First decision category should be Seal quest recommending the canComplete option
    assert rep.decisions[0].category == "seal"
    assert "古代祭献" in rep.decisions[0].best_option

    # Strategic reserves protect active Seal quest goods & Trader buys Ancient Tablet
    reserves = compute_strategic_reserves(snap, db, rep.workforce_plan)
    assert "古老封印当前阶段任务所需物资" in reserves["[Valuable] Ancient Tablet"]["lock_reason"]
    trade_dec = next(d for d in rep.decisions if d.category == "trade")
    assert any("[买入推封印]" in o["label"] for o in trade_dec.options)

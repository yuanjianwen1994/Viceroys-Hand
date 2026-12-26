"""Tests for 8-way cross-system Cornerstone Draft and Queen's Orders evaluators."""
from __future__ import annotations

from ats_advisor.advisor import AdvisorEngine
from ats_advisor.evaluators import (
    evaluate_blueprints,
    evaluate_cornerstones,
    evaluate_orders,
    evaluate_trade,
)
from ats_advisor.game_db import GameDB
from ats_advisor.lp_optimizer import solve_settlement_lp
from ats_advisor.mechanics import build_settlement_context, compute_strategic_reserves
from ats_advisor.models import (
    BlueprintPickState,
    BuildingInstance,
    CornerstonePickState,
    HostilityState,
    OrderInfo,
    SealInfo,
    SettlementSnapshot,
    SpeciesState,
    TraderVisitState,
)
from ats_advisor.telemetry import parse_live_dto


def test_parse_live_dto_extracts_enriched_cornerstones_and_orders() -> None:
    db = GameDB()
    dto = {
        "mode": "settlement",
        "conditions": {"biomeName": "Royal Woodlands", "difficulty": "5 Prestige 1", "prestige": 1},
        "calendar": {"year": 2, "season": 0},
        "cornerstones": {
            "rerollsLeft": 1,
            "declinesUsed": 0,
            "activeCornerstones": ["CS_TradeHub"],
            "currentPicks": [{"options": ["CS_OptionA", "CS_OptionB"]}],
        },
        "cornerstoneDetails": {
            "CS_OptionA": {
                "id": "CS_OptionA",
                "displayName": "Silent Hostility",
                "description": "-25 Hostility for every 2 trade routes finished",
                "isPositive": True,
                "rarity": "Legendary",
                "hostilityDelta": -25,
            },
        },
        "activeCornerstoneDetails": [
            {"id": "CS_TradeHub", "displayName": "Guild Support", "description": "+2 Amber per trade route"},
        ],
        "cornerstoneMeta": {
            "declinePayoffGood": "[Valuable] Amber",
            "declinePayoffAmount": 12,
            "canExtend": True,
        },
        "orders": [
            {
                "id": 1,
                "model": "",
                "tierModel": "Tier 1",
                "picked": False,
                "seen": False,
                "started": True,
                "completed": False,
                "isFailed": False,
                "shouldBeFailable": False,
                "resolvedPicks": [
                    {
                        "model": "Ord_A",
                        "displayName": "Deliver Planks",
                        "canBeFailed": False,
                        "timeToFail": 0.0,
                        "objectives": [
                            {"type": "Good", "goodName": "[Mat Processed] Planks", "goodAmount": 15, "currentAmount": 10},
                        ],
                        "rewards": ["Parts 3"],
                        "rewardDetails": [{"id": "Parts 3", "displayName": "Parts x3", "isPositive": True}],
                    }
                ],
            }
        ],
    }

    snap = parse_live_dto(dto, db)
    assert snap.cornerstone_pick.decline_payoff_amount == 12
    assert snap.cornerstone_pick.decline_payoff_good == "[Valuable] Amber"
    assert snap.cornerstone_pick.can_extend is True
    assert "CS_OptionA" in snap.cornerstone_pick.option_details
    assert len(snap.cornerstone_pick.active_details) == 1
    assert len(snap.orders) == 1
    o = snap.orders[0]
    assert o.started is True and o.seen is False and o.completed is False
    assert o.picks[0]["displayName"] == "Deliver Planks"
    assert o.picks[0]["objectives"][0]["goodName"] == "[Mat Processed] Planks"


def test_cornerstone_penalizes_absent_species_and_rewards_active_gap() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        year=3,
        season=0,
        species={
            "Human": SpeciesState(name="Human", population=6, current_resolve=16, target_resolve=18, min_resolve_for_rep=25),
            "Harpy": SpeciesState(name="Harpy", population=5, current_resolve=19, target_resolve=21, min_resolve_for_rep=24),
        },
        cornerstone_pick=CornerstonePickState(
            options=["CS_AbsentBat", "CS_HarpyPush"],
            option_details={
                "CS_AbsentBat": {
                    "id": "CS_AbsentBat",
                    "displayName": "Night Wing",
                    "description": "+4 Resolve for Bat villagers",
                    "targetRace": "Bat",
                    "raceResolveDelta": 4,
                    "isPositive": True,
                },
                "CS_HarpyPush": {
                    "id": "CS_HarpyPush",
                    "displayName": "Wind Feathers",
                    "description": "+3 Resolve for Harpies",
                    "targetRace": "Harpy",
                    "raceResolveDelta": 3,
                    "isPositive": True,
                },
            },
        ),
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_cornerstones(snap, db, lp)
    assert rec is not None
    by_id = {o["id"]: o for o in rec.options}
    assert by_id["CS_HarpyPush"]["score"] > by_id["CS_AbsentBat"]["score"] + 15.0
    assert by_id["CS_AbsentBat"]["score"] < by_id["__decline__"]["score"]


def test_cornerstone_biome_farm_combo_and_dynamic_decline() -> None:
    db = GameDB()
    # Marshlands without farm penalizes farm perk; weak perks lose to +10 Amber decline when broke & trader present
    snap_weak = SettlementSnapshot(
        biome="Marshlands",
        year=2,
        goods={"[Valuable] Amber": 2},
        trader=TraderVisitState(present=True, trader="Zhorg"),
        species={"Human": SpeciesState(name="Human", population=8)},
        cornerstone_pick=CornerstonePickState(
            options=["CS_WeakFarm", "CS_Generic"],
            decline_payoff_amount=10,
            option_details={
                "CS_WeakFarm": {
                    "id": "CS_WeakFarm",
                    "displayName": "Fertile Plough",
                    "description": "+50% Farm production on fertile soil",
                    "isPositive": True,
                },
                "CS_Generic": {
                    "id": "CS_Generic",
                    "displayName": "Minor Oddity",
                    "description": "Slightly prettier benches",
                    "isPositive": True,
                },
            },
        ),
    )
    lp_w = solve_settlement_lp(snap_weak, db)
    rec_w = evaluate_cornerstones(snap_weak, db, lp_w)
    assert rec_w is not None
    assert rec_w.options[0]["is_decline"] is True
    assert "拒绝" in rec_w.action_summary

    # With active Trade cornerstone + Trade order, Trade perk forms combo synergy
    snap_combo = SettlementSnapshot(
        biome="Royal Woodlands",
        prestige=10,
        year=2,
        species={"Human": SpeciesState(name="Human", population=8)},
        orders=[
            OrderInfo(
                id=1, model="Trade Pact", tier="I", picked=True, is_failed=False,
                should_be_failable=False, time_left=0.0, can_complete=False,
                objectives=[{"type": "TradeRouteFinished", "completed": False}],
            )
        ],
        cornerstone_pick=CornerstonePickState(
            active_cornerstones=["CS_AmberActive"],
            active_details=[
                {"id": "CS_AmberActive", "displayName": "Prosperous Routes", "description": "Gain Amber per trade route"}
            ],
            options=["CS_TradeCombo", "CS_Neutral"],
            option_details={
                "CS_TradeCombo": {
                    "id": "CS_TradeCombo",
                    "displayName": "Master Merchant",
                    "description": "Gain +2 Amber for every completed trade route",
                    "isPositive": True,
                },
                "CS_Neutral": {
                    "id": "CS_Neutral",
                    "displayName": "Sturdy Crates",
                    "description": "+2 carrying capacity for haulers",
                    "isPositive": True,
                },
            },
        ),
    )
    lp_c = solve_settlement_lp(snap_combo, db)
    rec_c = evaluate_cornerstones(snap_combo, db, lp_c)
    assert rec_c is not None
    assert rec_c.options[0]["id"] == "CS_TradeCombo"
    assert any("联动" in r for r in rec_c.options[0]["reasons"])


def test_orders_unpicked_started_not_seen_surfaces_and_compares_slot_options() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        biome="Marshlands",
        year=2,
        season=0,
        goods={"[Mat Processed] Planks": 22, "[Crafting] Flour": 0},
        species={"Human": SpeciesState(name="Human", population=8)},
        orders=[
            OrderInfo(
                id=2,
                model="",
                tier="OrderTier2",
                picked=False,
                seen=False,      # Unlocked in game UI before player clicked Order icon!
                started=True,
                completed=False,
                is_failed=False,
                should_be_failable=False,
                time_left=0.0,
                can_complete=False,
                picks=[
                    {
                        "model": "Ord_ReadyPlanks",
                        "displayName": "Timed Planks",
                        "canBeFailed": True,
                        "timeToFail": 240.0,
                        "objectives": [
                            {"type": "Good", "goodName": "[Mat Processed] Planks", "goodAmount": 18, "timed": True},
                        ],
                        "rewards": ["Tools 8"],
                    },
                    {
                        "model": "Ord_MissingService",
                        "displayName": "Timed Pies & Service",
                        "canBeFailed": True,
                        "timeToFail": 180.0,
                        "objectives": [
                            {"type": "Good", "goodName": "[Food Processed] Pie", "goodAmount": 25, "timed": True},
                            {"type": "NeedServed", "displayName": "Serve Religion", "timed": True},
                        ],
                        "rewards": ["Amber 10"],
                    },
                ],
            )
        ],
    )
    rep = AdvisorEngine(db).analyze(snap)
    ord_decs = [d for d in rep.decisions if d.category == "orders"]
    assert len(ord_decs) == 1
    od = ord_decs[0]
    assert od.options[0]["id"] == "Ord_ReadyPlanks"
    assert od.options[0].get("slot_best") is True
    assert od.options[0]["score"] > od.options[1]["score"] + 10.0
    assert any(a.code == "DEC_ORDERS" for a in rep.alerts)


def test_cross_system_linkage_order_reserves_blueprint_and_trader_buy() -> None:
    db = GameDB()
    snap = SettlementSnapshot(
        biome="Royal Woodlands",
        year=3,
        season=0,
        species={"Beaver": SpeciesState(name="Beaver", population=8)},
        buildings=[BuildingInstance(id=1, model="Small Hearth", category="hearth", workplaces=1)],
        goods={"[Valuable] Amber": 25, "[Mat Processed] Bricks": 18},
        orders=[
            OrderInfo(
                id=1,
                model="Ord_Bricks_Quest",
                tier="OrderTier2",
                picked=True,
                is_failed=False,
                should_be_failable=False,
                time_left=0.0,
                can_complete=False,
                objectives=[
                    {"type": "Good", "goodName": "[Mat Processed] Bricks", "goodAmount": 24, "currentAmount": 18, "completed": False},
                ],
                rewards=["Parts 3"],
            )
        ],
        blueprint_pick=BlueprintPickState(options=[
            {"building": "Brickyard", "set": "Set I"},
            {"building": "Weavers", "set": "Set I"},
        ]),
        trader=TraderVisitState(
            present=True,
            trader="Trader 1 - Zhorg",
            goods={"[Mat Processed] Bricks": 12, "[Mat Raw] Clay": 10},
        ),
        seal=SealInfo(
            is_sealed_biome=True,
            seal_found=True,
            active_stage_index=0,
            stages=[{"completed": False, "options": [{"name": "Trade Mission", "description": "Complete trade routes"}]}],
        ),
    )
    lp = solve_settlement_lp(snap, db)
    ctx = build_settlement_context(snap, db, lp)
    assert "[Mat Processed] Bricks" in ctx["quest_good_demands"]

    reserves = compute_strategic_reserves(snap, db, lp)
    # 24 required - 18 in stock = 6 missing order reserve + building reserve
    assert reserves["[Mat Processed] Bricks"]["reserve"] >= 14

    bp_rec = evaluate_blueprints(snap, db, lp, ctx=ctx)
    assert bp_rec is not None
    by_bp = {o["id"]: o for o in bp_rec.options}
    assert any("指令" in r or "封印" in r for r in by_bp["Brickyard"]["reasons"])

    tr_rec = evaluate_trade(snap, db, lp, ctx=ctx)
    assert tr_rec is not None
    brick_buys = [o for o in tr_rec.options if o["id"] == "buy:[Mat Processed] Bricks"]
    assert len(brick_buys) == 1
    assert "买入交指令" in brick_buys[0]["label"]


def test_order_reward_penalizes_absent_map_resource_gathering_speed() -> None:
    db = GameDB()
    # Royal Woodlands has NO Copper Ore / Coal / Salt mines, whereas Berries & Clay exist natively
    snap_rw = SettlementSnapshot(
        biome="Royal Woodlands",
        year=2,
        season=0,
        species={"Human": SpeciesState(name="Human", population=8)},
        orders=[
            OrderInfo(
                id=1,
                model="",
                tier="I",
                picked=False,
                seen=True,
                started=True,
                is_failed=False,
                should_be_failable=False,
                time_left=0.0,
                can_complete=False,
                picks=[
                    {
                        "model": "Ord_CopperMineReward",
                        "displayName": "Clear 2 Glades (Mine Reward)",
                        "objectives": [{"type": "GladeDiscovery"}],
                        "rewards": ["Mine +30"],
                        "rewardDetails": [{
                            "id": "Mine +30",
                            "displayName": "Mining Drills",
                            "description": "Copper Ore gathering speed +30% in Mines",
                            "effectRole": "building_speed",
                            "targetGoods": ["[Metal] Copper Ore"],
                            "targetBuildings": ["Mine"],
                            "isPositive": True,
                        }],
                    },
                    {
                        "model": "Ord_BerriesReward",
                        "displayName": "Clear 2 Glades (Berries Reward)",
                        "objectives": [{"type": "GladeDiscovery"}],
                        "rewards": ["Berries +1"],
                        "rewardDetails": [{
                            "id": "Berries +1",
                            "displayName": "Berry Baskets",
                            "description": "Berries production increased by +1 from gathering",
                            "effectRole": "raw_prod_bonus",
                            "targetGoods": ["[Food Raw] Berries"],
                            "isPositive": True,
                        }],
                    },
                ],
            )
        ],
    )
    lp = solve_settlement_lp(snap_rw, db)
    rec = evaluate_orders(snap_rw, db, lp)
    assert rec is not None
    by_id = {o["id"]: o for o in rec.options}
    assert by_id["Ord_BerriesReward"]["score"] > by_id["Ord_CopperMineReward"]["score"] + 2.5
    assert any("失配" in r or "缺乏" in r for r in by_id["Ord_CopperMineReward"]["reasons"])


def test_order_reward_per_min_delivery_line_not_penalized_when_absent_on_map() -> None:
    db = GameDB()
    # Coral Forest has NO natural Salt (primary or byproduct), so Salt 3pm is awesome while Salt +1 raw bonus is dead
    snap = SettlementSnapshot(
        biome="Coral Forest",
        year=2,
        season=0,
        species={"Beaver": SpeciesState(name="Beaver", population=8)},
        orders=[
            OrderInfo(
                id=1,
                model="",
                tier="I",
                picked=False,
                seen=True,
                started=True,
                is_failed=False,
                should_be_failable=False,
                time_left=0.0,
                can_complete=False,
                picks=[
                    {
                        "model": "Ord_SaltDelivery",
                        "displayName": "Trade Goods (Salt Delivery)",
                        "objectives": [{"type": "TradeRouteFinished"}],
                        "rewards": ["Salt 3pm"],
                        "rewardDetails": [{
                            "id": "Salt 3pm",
                            "displayName": "Salt Delivery Line",
                            "description": "每分钟产出 3 盐",
                            "effectRole": "per_min_grant",
                            "targetGoods": ["[Mat Raw] Salt"],
                            "isPositive": True,
                        }],
                    },
                    {
                        "model": "Ord_SaltGatherBonus",
                        "displayName": "Trade Goods (Salt Gathering Speed)",
                        "objectives": [{"type": "TradeRouteFinished"}],
                        "rewards": ["Salt +1"],
                        "rewardDetails": [{
                            "id": "Salt +1",
                            "displayName": "Salt Spades",
                            "description": "盐采集速度提高 +25%，产量 +1",
                            "effectRole": "raw_prod_bonus",
                            "targetGoods": ["[Mat Raw] Salt"],
                            "isPositive": True,
                        }],
                    },
                ],
            )
        ],
    )
    lp = solve_settlement_lp(snap, db)
    rec = evaluate_orders(snap, db, lp)
    assert rec is not None
    by_id = {o["id"]: o for o in rec.options}
    assert by_id["Ord_SaltDelivery"]["score"] > by_id["Ord_SaltGatherBonus"]["score"] + 3.5
    assert not any("失配" in r or "缺乏" in r for r in by_id["Ord_SaltDelivery"]["reasons"])


def test_cornerstone_absent_map_resource_loses_to_decline_and_live_biome_override() -> None:
    db = GameDB()
    # Coral Forest has NO natural Salt (neither primary nor byproduct nor farmable): loses to +10 Amber decline
    cs_state = CornerstonePickState(
        options=["CS_SaltGather"],
        decline_payoff_amount=10,
        option_details={
            "CS_SaltGather": {
                "id": "CS_SaltGather",
                "displayName": "Deep Salt",
                "description": "Salt gathering speed +50% and +1 yield",
                "effectRole": "raw_prod_bonus",
                "targetGoods": ["[Mat Raw] Salt"],
                "isPositive": True,
            }
        },
    )
    snap_absent = SettlementSnapshot(
        biome="Coral Forest",
        year=2,
        species={"Human": SpeciesState(name="Human", population=8)},
        cornerstone_pick=cs_state,
    )
    lp_a = solve_settlement_lp(snap_absent, db)
    rec_a = evaluate_cornerstones(snap_absent, db, lp_a)
    assert rec_a is not None
    assert rec_a.options[0]["is_decline"] is True
    by_id_a = {o["id"]: o for o in rec_a.options}
    assert any("缺乏" in r for r in by_id_a["CS_SaltGather"]["reasons"])

    # When live biome_resources reports Salt in oreGoods, the same cornerstone jumps above Decline
    snap_present = SettlementSnapshot(
        biome="Coral Forest",
        year=2,
        species={"Human": SpeciesState(name="Human", population=8)},
        cornerstone_pick=cs_state,
        biome_resources={
            "id": "Coral Forest",
            "treeGoods": ["[Mat Raw] Wood"],
            "depositGoods": ["[Mat Raw] Stone"],
            "oreGoods": ["[Crafting] Coal", "[Mat Raw] Salt"],
            "hasFertileSoil": True,
        },
    )
    lp_p = solve_settlement_lp(snap_present, db)
    rec_p = evaluate_cornerstones(snap_present, db, lp_p)
    assert rec_p is not None
    assert rec_p.options[0]["id"] == "CS_SaltGather"


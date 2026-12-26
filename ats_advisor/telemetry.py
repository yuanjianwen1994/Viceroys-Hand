"""Dual-mode telemetry: Live Unity Doorstop Bridge + Save.save / MetaSave.save watcher."""
from __future__ import annotations

from dataclasses import replace
import json
import pathlib
import time
import urllib.request
from typing import Any

from ats_advisor.config import AdvisorConfig
from ats_advisor.game_db import GameDB, parse_prestige_from_difficulty
from bridge.bridge_manager import EXPECTED_BRIDGE_VERSION
from ats_advisor.models import (
    BlightState,
    BlueprintPickState,
    BuildingInstance,
    CapitalMetaState,
    CornerstonePickState,
    EmbarkationState,
    GladeInfo,
    HostilityState,
    NewcomerGroup,
    OrderInfo,
    RelicInfo,
    SealInfo,
    SettlementSnapshot,
    SpeciesState,
    TraderVisitState,
    TradeRouteOffer,
)

HOSTILITY_KEY_MAP = {
    10: "Year",
    20: "Glade",
    30: "DangerousGlade",
    40: "ForbiddenGlade",
    50: "Villager",
    70: "Woodcutter",
    80: "BurningHearth",
    90: "ReputationPenalty",
    100: "NaturalResourceRemoved",
    1000: "EffectsNegative",
    1001: "EffectsPositive",
}


def _read_json_safe(path: pathlib.Path, retries: int = 3) -> dict[str, Any] | None:
    if not path.exists():
        return None
    for i in range(retries):
        try:
            raw = path.read_text(encoding="utf-8-sig")
            return json.loads(raw)
        except Exception:
            if i + 1 < retries:
                time.sleep(0.05)
    return None


def _parse_allowed_fuels(val: Any) -> dict[str, bool]:
    if isinstance(val, dict):
        return {str(k): bool(v) for k, v in val.items()}
    if isinstance(val, list):
        all_fuels = ["[Mat Raw] Wood", "[Crafting] Coal", "[Crafting] Oil", "[Crafting] Sea Marrow", "[Mat Raw] Algae"]
        allowed = {str(x) for x in val}
        out = {f: (f in allowed) for f in all_fuels}
        for f in allowed:
            out[f] = True
        return out
    return {"[Mat Raw] Wood": True, "[Crafting] Coal": True, "[Crafting] Oil": True, "[Crafting] Sea Marrow": True}


def _http_get_json(url: str, timeout: float = 0.35) -> dict[str, Any] | None:
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _parse_buildings_from_dict(
    bstate: dict[str, Any],
    goods_map: dict[str, int],
    game_time: float = 0.0,
) -> tuple[list[BuildingInstance], list[int], float, list[RelicInfo], list[str]]:
    instances: list[BuildingInstance] = []
    hub_levels: list[int] = []
    burning_left = 0.0
    active_relics: list[RelicInfo] = []
    under_construction: list[str] = []

    def count_workers(arr: Any) -> int:
        if not isinstance(arr, list):
            return 0
        return sum(1 for w in arr if isinstance(w, int) and w > 0)

    def active_recipe_names(b: dict[str, Any]) -> list[str]:
        out: list[str] = []
        for r in b.get("recipes") or []:
            if isinstance(r, dict) and r.get("active", True):
                m = r.get("model")
                if m:
                    out.append(m)
        return out

    mapping = [
        ("workshops", "workshop"),
        ("camps", "camp"),
        ("gathererHuts", "gatherer"),
        ("fishingHuts", "fishing"),
        ("farms", "farm"),
        ("mines", "mine"),
        ("rainCatchers", "rain_catcher"),
        ("hearths", "hearth"),
        ("houses", "house"),
        ("institutions", "institution"),
        ("blightPosts", "blight_post"),
        ("storages", "storage"),
        ("tradingPosts", "trading_post"),
        ("extractors", "extractor"),
        ("shrines", "shrine"),
        ("ports", "port"),
        ("blackMarkets", "black_market"),
        ("perkCrafters", "perk_crafter"),
    ]
    for key, cat in mapping:
        for item in bstate.get(key) or []:
            if not isinstance(item, dict):
                continue
            if item.get("finished") is False:
                uc_model = str(item.get("model", ""))
                if uc_model:
                    under_construction.append(uc_model)
                continue
            workers = item.get("workers") or []
            wcount = count_workers(workers)
            engines = [int(e.get("level", 0)) for e in (item.get("engines") or []) if isinstance(e, dict)]
            extra: dict[str, Any] = {}
            if cat == "hearth":
                hub = int(item.get("hubIndex", 0))
                hub_levels.append(hub)
                burning_left += float(item.get("burningTimeLeft", 0.0))
                extra["hubIndex"] = hub
                extra["corruption"] = float(item.get("corruption", 0.0))
                extra["burningTimeLeft"] = float(item.get("burningTimeLeft", 0.0))
                extra["sacrificeRecipes"] = [
                    sr for sr in (item.get("sacrificeRecipes") or []) if isinstance(sr, dict)
                ]
            elif cat == "extractor":
                wobj = item.get("water") or item.get("deposit") or ""
                extra["waterType"] = str(wobj)
                extra["automatons"] = count_workers(item.get("automatons"))
            elif cat == "house":
                extra["residents"] = len(item.get("residents") or [])
                extra["bonusCapacity"] = int(item.get("bonusCapacity", 0))
            elif cat == "blight_post":
                extra["activeCysts"] = int((item.get("blight") or {}).get("activeCysts", 0))
            instances.append(
                BuildingInstance(
                    id=int(item.get("id", 0)),
                    model=str(item.get("model", "")),
                    category=cat,
                    workplaces=len(workers) if isinstance(workers, list) else 0,
                    assigned_workers=wcount,
                    active_recipes=active_recipe_names(item),
                    rainpunk_unlocked=bool(item.get("rainpunkUnlocked", False)),
                    engines=engines,
                    extra=extra,
                )
            )

    for r in bstate.get("relics") or []:
        if not isinstance(r, dict):
            continue
        workers_arr = r.get("workers") or []
        next_chg = float(r.get("nextDynamicEffectChange", 0.0) or 0.0)
        has_dyn = next_chg > 0.0
        if has_dyn and game_time > 0.0 and next_chg > game_time:
            next_left = next_chg - game_time
        elif has_dyn and next_chg > 0.0 and game_time == 0.0:
            next_left = next_chg
        else:
            next_left = -1.0
        ri = RelicInfo(
            id=int(r.get("id", 0)),
            model=str(r.get("model", "")),
            seen=bool(r.get("seen", True)),
            investigation_started=bool(r.get("investigationStarted", False)),
            investigation_finished=bool(r.get("investigationFinished", False)),
            work_progress=float(r.get("workProgress", 0.0)),
            decision_index=int(r.get("decisionIndex", -1)),
            assigned_workers=count_workers(workers_arr),
            max_workers=len(workers_arr) if isinstance(workers_arr, list) and len(workers_arr) > 0 else 2,
            has_dynamic_effects=has_dyn,
            next_effect_time_left=next_left,
            current_dynamic_effect=int(r.get("currentDynamicEffect", -1)),
        )
        active_relics.append(ri)

    return instances, hub_levels, burning_left, active_relics, under_construction


def _parse_live_relics(raw_relics: Any) -> list[RelicInfo]:
    out: list[RelicInfo] = []
    if not isinstance(raw_relics, list):
        return out
    for r in raw_relics:
        if not isinstance(r, dict):
            continue
        out.append(
            RelicInfo(
                id=int(r.get("id", 0)),
                model=str(r.get("model", "")),
                seen=True,
                investigation_started=bool(r.get("investigationStarted", False)),
                investigation_finished=bool(r.get("investigationFinished", False)),
                work_progress=float(r.get("workProgress", 0.0)),
                decision_index=int(r.get("decisionIndex", -1)),
                display_name=str(r.get("displayName", "")),
                danger_level=int(r.get("dangerLevel", 0)),
                is_dangerous=bool(r.get("isDangerous", False)),
                is_negative=bool(r.get("isNegative", False)),
                is_continuous=bool(r.get("isContinuous", False)),
                has_dynamic_effects=bool(r.get("hasDynamicEffects", False)),
                assigned_workers=int(r.get("assignedWorkers", 0)),
                max_workers=max(1, int(r.get("maxWorkers", 2) or 2)),
                all_goods_delivered=bool(r.get("allGoodsDelivered", True)),
                full_work_time=float(r.get("fullWorkTime", 0.0)),
                expected_work_time_left=float(r.get("expectedWorkTimeLeft", 0.0)),
                work_time_max_workers=float(r.get("workTimeMaxWorkers", 0.0)),
                next_effect_time_left=float(r.get("nextEffectTimeLeft", -1.0)),
                current_dynamic_effect=int(r.get("currentDynamicEffect", -1)),
                threat_effects=list(r.get("threatEffects") or []),
                decisions=list(r.get("decisions") or []),
            )
        )
    return out


def _parse_seal_from_save(
    s: dict[str, Any],
    bstate: dict[str, Any],
    biome: str,
    db: GameDB,
) -> SealInfo | None:
    seal_game = s.get("sealGame") or {}
    seals = bstate.get("seals") or []
    is_sealed = ("sealed" in (biome or "").lower()) or bool(seals) or bool(seal_game.get("currentEffect") or seal_game.get("nextEffect"))
    if not is_sealed:
        return None

    def _eff_dict(eid: str) -> dict[str, Any]:
        if not eid:
            return {}
        em = db.get_effect(eid)
        return {
            "id": eid,
            "displayName": em.get("zh") or em.get("en") or eid,
            "description": em.get("desc_zh") or em.get("desc_en") or "",
            "isPositive": False,
        }

    stages: list[dict[str, Any]] = []
    completed_stages = 0
    seal_found = False
    is_completed = False
    if seals and isinstance(seals[0], dict):
        st0 = seals[0]
        kits = st0.get("kits") or []
        for ki, k in enumerate(kits):
            if not isinstance(k, dict):
                continue
            comp_idx = int(k.get("completedIndex", -1))
            k_comp = comp_idx >= 0
            if k_comp:
                completed_stages += 1
            opts: list[dict[str, Any]] = []
            for pi, o in enumerate(k.get("orders") or []):
                if not isinstance(o, dict):
                    continue
                if o.get("seen") or o.get("started") or o.get("completed"):
                    seal_found = True
                opts.append({
                    "partIndex": pi,
                    "name": db.t(str(o.get("model", ""))),
                    "description": "",
                    "orderModel": str(o.get("model", "")),
                    "completed": bool(o.get("completed", False)),
                    "canComplete": False,
                    "objectives": [],
                })
            stages.append({
                "stageIndex": ki,
                "completed": k_comp,
                "completedPartIndex": comp_idx,
                "reward": {},
                "options": opts,
            })
        if kits and completed_stages >= len(kits):
            is_completed = True

    total_stages = len(stages) if stages else 4
    active_idx = min(completed_stages, max(0, total_stages - 1))
    return SealInfo(
        is_sealed_biome=True,
        is_seal_completed=is_completed,
        seal_found=seal_found,
        active_stage_index=active_idx,
        total_stages=total_stages,
        completed_stages=completed_stages,
        current_plague=_eff_dict(str(seal_game.get("currentEffect") or "")),
        next_plague=_eff_dict(str(seal_game.get("nextEffect") or "")),
        stages=stages,
    )


def _parse_live_seal(raw_seal: Any) -> SealInfo | None:
    if not isinstance(raw_seal, dict) or not raw_seal.get("isSealedBiome"):
        return None
    return SealInfo(
        is_sealed_biome=True,
        is_seal_completed=bool(raw_seal.get("isSealCompleted", False)),
        seal_found=bool(raw_seal.get("sealFound", False)),
        active_stage_index=int(raw_seal.get("activeStageIndex", 0)),
        total_stages=max(1, int(raw_seal.get("totalStages", 4) or 4)),
        completed_stages=int(raw_seal.get("completedStages", 0)),
        current_plague=dict(raw_seal.get("currentPlague") or {}),
        next_plague=dict(raw_seal.get("nextPlague") or {}),
        stages=list(raw_seal.get("stages") or []),
    )


def parse_save_dict(
    s: dict[str, Any],
    db: GameDB,
    meta: dict[str, Any] | None = None,
    fair_play_mode: bool = True,
    world_effects: dict[str, Any] | None = None,
) -> SettlementSnapshot:
    cond = s.get("conditions") or {}
    gp = s.get("gameplay") or {}
    obj = s.get("gameObjectives") or {}
    eng = s.get("engine") or {}
    diff_name = str(cond.get("difficulty", "0 Normal"))
    diff_info = db.get_difficulty(diff_name)

    # Goods
    goods_map: dict[str, int] = {}
    raw_goods = ((s.get("goods") or {}).get("goods") or {}).get("goods") or []
    for entry in raw_goods:
        if isinstance(entry, dict) and "Key" in entry:
            goods_map[entry["Key"]] = int(entry.get("Value", 0))

    # Hostility
    h_raw = s.get("hostility") or {}
    h_sources: dict[str, dict[str, int]] = {}
    for entry in h_raw.get("sources") or []:
        if not isinstance(entry, dict):
            continue
        kname = HOSTILITY_KEY_MAP.get(int(entry.get("Key", 0)), str(entry.get("Key")))
        val = entry.get("Value") or {}
        h_sources[kname] = {
            "points": int(val.get("points", 0)),
            "amount": int(val.get("sourceAmount", 0)),
        }
    h_pts = int(h_raw.get("points", 0))
    h_lvl = int(h_raw.get("level", 0))
    pts_next = (h_lvl + 1) * 100
    hostility = HostilityState(
        points=h_pts,
        level=h_lvl,
        points_for_next_level=pts_next,
        points_left_to_next=max(0, pts_next - h_pts),
        multiplier=float(diff_info.get("hostilityMultiplier", 1.0)),
        points_per_woodcutter=4,
        points_per_villager=2,
        sources=h_sources,
    )

    # Buildings
    bstate = s.get("buildings") or {}
    gtime_val = float(eng.get("time", 0.0))
    instances, hub_levels, burning_left, active_relics, under_construction = _parse_buildings_from_dict(bstate, goods_map, game_time=gtime_val)
    seal_info = _parse_seal_from_save(s, bstate, str(cond.get("biomeName", "")), db)
    total_active_cysts = 0
    hearth_corruption = 0.0
    for bcat in ("houses", "workshops", "storages", "institutions", "farms", "mines", "rainCatchers", "blightPosts"):
        for item in bstate.get(bcat) or []:
            if isinstance(item, dict) and isinstance(item.get("blight"), dict):
                total_active_cysts += int(item["blight"].get("activeCysts", 0))
    for h in bstate.get("hearths") or []:
        if isinstance(h, dict):
            hearth_corruption = max(hearth_corruption, float(h.get("corruption", 0.0)))

    blight_act = s.get("blightActivation") or {}
    blight = BlightState(
        is_blight_active=bool(cond.get("isBlightActive", False)),
        cysts_active=bool(blight_act.get("active", False)),
        active_cysts=total_active_cysts,
        free_cysts=total_active_cysts,
        corruption_per_sec=total_active_cysts * 0.16 * float(diff_info.get("blightRate", 1.0)),
        hearth_corruption=hearth_corruption,
        purging_fire_stock=int(goods_map.get("Blight Fuel", 0) or goods_map.get("Purging Fire", 0)),
    )

    # Actors & Species
    actors = s.get("actors") or {}
    villagers = actors.get("villagers") or []
    cur_res = actors.get("currentRacesResolve") or {}
    tgt_res = actors.get("targetRacesResolve") or {}
    lv_prog = actors.get("leavingProgress") or {}
    rep_gains = actors.get("racesReputationGains") or {}
    species_map: dict[str, SpeciesState] = {}
    for rname in cond.get("races") or list(cur_res.keys()):
        rmodel = db.get_race(rname)
        rvils = [v for v in villagers if isinstance(v, dict) and v.get("race") == rname and int(v.get("lossType", 0)) == 0]
        idle_cnt = sum(1 for v in rvils if int(v.get("lastWorkId", 0)) <= 0)
        homeless_cnt = sum(1 for v in rvils if int(v.get("house", 0)) <= 0)
        gained = float(rep_gains.get(rname, 0.0))
        dec = float(rmodel.get("decadence", 4.0)) + (1.0 if int(diff_info.get("prestige", 0)) >= 15 else 0.0)
        thresh = int(round(float(rmodel.get("minResolveForReputation", 25)) + int(gained) * dec))
        c_res = float(cur_res.get(rname, 0.0))
        species_map[rname] = SpeciesState(
            name=rname,
            population=len(rvils),
            idle=idle_cnt,
            homeless=homeless_cnt,
            current_resolve=c_res,
            target_resolve=float(tgt_res.get(rname, c_res)),
            min_resolve_for_rep=thresh,
            reputation_gained=gained,
            leaving_progress=float(lv_prog.get(rname, 0.0)),
            is_leaving=c_res <= 0.0,
            will_leave=float(tgt_res.get(rname, c_res)) <= 0.0,
            can_be_favored=bool(rmodel.get("canBeFavored", True)),
        )

    # Blueprints
    rep_rew = s.get("reputationRewards") or {}
    cp = rep_rew.get("currentPick")
    bp_pick = None
    if isinstance(cp, dict) and cp.get("options"):
        bp_pick = BlueprintPickState(
            is_wild=bool(cp.get("isWild", False)),
            options=[
                {"building": str(o.get("building", "")), "set": str(o.get("set", ""))}
                for o in cp["options"] if isinstance(o, dict)
            ],
            rerolls_left=0,
            rerolls_used=int(rep_rew.get("currentRerolls", 0)),
            extended_options=int(rep_rew.get("extendedOptions", 0)),
            wild_picks_left=int(rep_rew.get("wildPicksLeft", 0)),
        )

    # Cornerstones
    cs = s.get("cornerstones") or {}
    cs_picks_raw = cs.get("currentPicks") or []
    cs_options: list[str] = []
    if cs_picks_raw and isinstance(cs_picks_raw[0], dict):
        cs_options = [str(x) for x in (cs_picks_raw[0].get("options") or [])]
    cs_pick = CornerstonePickState(
        options=cs_options,
        rerolls_left=int(cs.get("rerollsLeft", 0)),
        declines_used=int(cs.get("declinesUsed", 0)),
        active_cornerstones=[str(x) for x in (cs.get("activeCornerstones") or [])],
    )

    # Orders
    orders: list[OrderInfo] = []
    for o in (s.get("orders") or {}).get("currentOrders") or []:
        if not isinstance(o, dict):
            continue
        omodel = str(o.get("model") or "")
        orders.append(
            OrderInfo(
                id=int(o.get("id", 0)),
                model=omodel,
                tier=str(o.get("tierModel") or ""),
                picked=bool(o.get("picked", False)),
                is_failed=bool(o.get("isFailed", False)),
                should_be_failable=bool(o.get("shouldBeFailable", False)),
                time_left=float(o.get("timeLeft", 0.0)),
                can_complete=False,
                seen=bool(o.get("seen", False)),
                started=bool(o.get("started", False)),
                completed=bool(o.get("completed", False)),
                display_name=omodel,
                rewards=[str(r) for r in (o.get("rewards") or [])],
                picks=list(o.get("picks") or []),
            )
        )

    # Newcomers
    nc = s.get("newcomers") or {}
    nc_groups: list[NewcomerGroup] = []
    for idx, g in enumerate(nc.get("current") or []):
        if not isinstance(g, dict):
            continue
        gmap = {x["name"]: int(x.get("amount", 0)) for x in (g.get("goods") or []) if isinstance(x, dict) and "name" in x}
        nc_groups.append(
            NewcomerGroup(
                index=idx,
                races={str(k): int(v) for k, v in (g.get("races") or {}).items()},
                goods=gmap,
            )
        )

    # Trade & Trade Routes
    tr = s.get("trade") or {}
    vis = tr.get("visit")
    trader_state = TraderVisitState()
    if isinstance(vis, dict) and vis.get("trader"):
        tname_str = str(vis.get("trader", ""))
        tgoods = {x["name"]: int(x.get("amount", 0)) for x in (vis.get("goods") or []) if isinstance(x, dict) and "name" in x}
        tdesired = list(((db.db.get("traders") or {}).get(tname_str) or {}).get("desiredGoods") or [])
        trader_state = TraderVisitState(
            present=float(vis.get("travelProgress", 0.0)) >= 0.999,
            trader=tname_str,
            travel_progress=float(vis.get("travelProgress", 0.0)),
            arrival_time=float(vis.get("arrivalTime", 0.0)),
            goods=tgoods,
            offered_effects=list(vis.get("offeredEffects") or []),
            desired_goods=tdesired,
        )
    routes: list[TradeRouteOffer] = []
    for town in tr.get("tradeTowns") or []:
        if not isinstance(town, dict):
            continue
        tid = int(town.get("id", 0))
        tname = str(town.get("townName", f"Town {tid}"))
        st_lvl = int(town.get("standingLevel", 0))
        for off in town.get("offers") or []:
            if not isinstance(off, dict):
                continue
            gd = off.get("good") or {}
            routes.append(
                TradeRouteOffer(
                    town_id=tid,
                    town_name=tname,
                    standing_level=st_lvl,
                    good_name=str(gd.get("name", "")),
                    good_amount=int(gd.get("amount", 0)),
                    price_amber=int(off.get("price", 0)),
                    fuel_provisions=int(off.get("fuel", 0)),
                    travel_time=float(off.get("travelTime", 0.0)),
                    accepted=bool(off.get("accpeted", False)),
                )
            )

    # Seasonal Effects
    se_list: list[dict[str, Any]] = []
    for k, v in ((s.get("seasonalEffects") or {}).get("effects") or {}).items():
        if isinstance(v, dict):
            se_list.append(v)

    # Glades & available field deposits/lakes (Fair-Play Fog-of-War respected!)
    disc_glades: list[GladeInfo] = []
    undisc_counts = {"small": 0, "dangerous": 0, "forbidden": 0}
    world_obj = s.get("world") or {}
    for gl in world_obj.get("glades") or []:
        if not isinstance(gl, dict):
            continue
        dl = int(gl.get("dangerLevel", 0))
        if gl.get("wasDiscovered") or not fair_play_mode:
            disc_glades.append(
                GladeInfo(
                    model=str(gl.get("model", "")),
                    danger_level=dl,
                    deposits=[str(x.get("model", x)) if isinstance(x, dict) else str(x) for x in (gl.get("deposits") or [])],
                    ore=[str(x.get("model", x)) if isinstance(x, dict) else str(x) for x in (gl.get("ore") or [])],
                    lakes=[str(x.get("model", x)) if isinstance(x, dict) else str(x) for x in (gl.get("lakes") or [])],
                    springs=[str(x.get("model", x)) if isinstance(x, dict) else str(x) for x in (gl.get("springs") or [])],
                    relics=list(gl.get("relics") or []),
                )
            )
        else:
            if dl <= 1:
                undisc_counts["small"] += 1
            elif dl == 2:
                undisc_counts["dangerous"] += 1
            else:
                undisc_counts["forbidden"] += 1

    # Also synthesize currently accessible field resources (isAvailable=True)
    avail_deposits = [
        str((x.get("Value") or {}).get("model", ""))
        for x in (world_obj.get("resourcesDeposits") or [])
        if isinstance(x, dict) and isinstance(x.get("Value"), dict)
        and x["Value"].get("isAvailable") and x["Value"].get("isActive", True)
        and int(x["Value"].get("chargesLeft", 1)) > 0
    ]
    avail_lakes = [
        str((x.get("Value") or {}).get("model", ""))
        for x in (world_obj.get("lakes") or [])
        if isinstance(x, dict) and isinstance(x.get("Value"), dict)
        and x["Value"].get("isAvailable") and x["Value"].get("hasAnyCharges", True)
        and int(x["Value"].get("chargesLeft", 1)) > 0
    ]
    if avail_deposits or avail_lakes:
        disc_glades.append(
            GladeInfo(
                model="Available Field Resources",
                danger_level=0,
                deposits=avail_deposits,
                lakes=avail_lakes,
            )
        )

    # Season progress calculation
    season = int(gp.get("season", 0))
    d_dur = float(gp.get("drizzleDuration", cond.get("baseDrizzleDuration", 240.0)))
    c_dur = float(gp.get("clearanceDuration", cond.get("baseClearanceDuration", 240.0)))
    s_dur = float(gp.get("stormDuration", cond.get("baseStormDuration", 120.0)))
    cur_dur = [d_dur, c_dur, s_dur][min(2, max(0, season))]
    gtime = float(eng.get("time", 0.0))
    elapsed = max(0.0, gtime - float(gp.get("lastSeasonChange", gtime)))
    s_prog = min(1.0, elapsed / max(1.0, cur_dur))
    t_left = max(0.0, cur_dur - elapsed)

    embark = parse_embarkation(meta, db, world_effects=world_effects) if meta else None
    capital = parse_capital_meta(meta, db=db) if meta else None

    return SettlementSnapshot(
        source="save_file",
        mode="settlement",
        timestamp_ms=int(time.time() * 1000),
        version=str(s.get("version", "1.11.5R")),
        biome=str(cond.get("biomeName", "Royal Woodlands")),
        map_name=str(cond.get("mapName", "")),
        difficulty=diff_name,
        prestige=parse_prestige_from_difficulty(diff_name, diff_info),
        year=int(gp.get("year", 1)),
        season=season,
        quarter=int(gp.get("quarter", 0)),
        season_progress=s_prog,
        time_till_next_season=t_left,
        drizzle_duration=d_dur,
        clearance_duration=c_dur,
        storm_duration=s_dur,
        game_time=gtime,
        time_scale=float(eng.get("timeScale", 1.0)),
        finished=bool(obj.get("finished", False)),
        has_won=bool(obj.get("hasWon", False)),
        has_lost=bool(obj.get("hasLost", False)),
        reputation=float(obj.get("reputation", 0.0)),
        reputation_to_win=int(cond.get("reputationToWin", 14)),
        impatience=float(obj.get("reputationPenalty", 0.0)),
        impatience_limit=int(cond.get("reputationPenaltyToLoose", 14)),
        impatience_per_sec=float(cond.get("reputationPenaltyPerSec", 0.005)) * float(obj.get("reputationPenaltyRate", 1.0)),
        reputation_sources=[float(x) for x in (obj.get("reputationSources") or [0.0, 0.0, 0.0, 0.0])],
        hostility=hostility,
        blight=blight,
        species=species_map,
        favorite_race=actors.get("favoriteRace"),
        consumption_permits=dict(actors.get("consumptionPermits") or {}),
        raw_food_permits=dict(actors.get("rawFoodConsumptionPermits") or {}),
        allowed_fuels=_parse_allowed_fuels((s.get("prefs") or {}).get("allowedFuels")),
        goods=goods_map,
        buildings=instances,
        unlocked_buildings=[str(x) for x in ((s.get("content") or {}).get("buildings") or [])],
        building_recipes=dict(bstate.get("recipes") or {}),
        blueprint_pick=bp_pick,
        cornerstone_pick=cs_pick,
        orders=orders,
        newcomers=nc_groups,
        trader=trader_state,
        trade_routes=routes,
        seasonal_effects=se_list,
        discovered_glades=disc_glades,
        undiscovered_glades=undisc_counts,
        active_relics=active_relics,
        hub_levels=hub_levels,
        hearth_burning_time_left=burning_left,
        embarkation=embark,
        capital=capital,
        seal=seal_info,
        under_construction=under_construction,
        fair_play_mode=fair_play_mode,
    )


_DEAD_EMBARK_BUILDINGS = {"Path", "Storage (buildable)", "Temporary Hearth (buildable)"}


def parse_capital_meta(
    primary: dict[str, Any] | None,
    fallback_meta: dict[str, Any] | None = None,
    db: GameDB | None = None,
) -> CapitalMetaState | None:
    p = primary if isinstance(primary, dict) else {}
    fb = fallback_meta if isinstance(fallback_meta, dict) else {}
    if not p and not fb:
        return None

    lvl_obj = p.get("level") or fb.get("level")
    econ_obj = p.get("economy") or fb.get("economy")
    cap_obj = p.get("capitalState") or fb.get("capitalState")
    perks_obj = p.get("perks") or fb.get("perks")
    if not any(isinstance(x, dict) for x in (lvl_obj, econ_obj, cap_obj, perks_obj)):
        return None

    lvl_d = lvl_obj if isinstance(lvl_obj, dict) else {}
    econ_d = econ_obj if isinstance(econ_obj, dict) else {}
    cap_d = cap_obj if isinstance(cap_obj, dict) else {}
    perks_d = perks_obj if isinstance(perks_obj, dict) else {}
    content_d = (p.get("content") if isinstance(p.get("content"), dict) else None) or (
        fb.get("content") if isinstance(fb.get("content"), dict) else {}
    )

    unlocked = [str(x) for x in (cap_d.get("unlockedUpgrades") or [])]
    races = {str(x) for x in (content_d.get("races") or [])}
    buildings = {str(x) for x in (content_d.get("buildings") or [])}
    owned_dlcs: list[int] = [0]
    has_frog = "Frog" in races or "Frog House" in buildings or any("Frog" in u for u in unlocked)
    has_bat = "Bat" in races or "Bat House" in buildings or any("Bat" in u for u in unlocked)
    if db is not None:
        cap_upgs = db.all_capital_upgrades()
        if cap_upgs.get("Brass Forge Level 07", {}).get("hasAccess") is True:
            has_frog = True
        if cap_upgs.get("Brass Forge Level 10", {}).get("hasAccess") is True:
            has_bat = True
    if has_frog:
        owned_dlcs.append(1)
    if has_bat:
        owned_dlcs.append(2)

    currencies = {str(k): int(v) for k, v in (econ_d.get("metaCurrencies") or {}).items()}
    is_ironman = bool(p.get("isIronman") if "isIronman" in p else fb.get("isIronman", False))
    return CapitalMetaState(
        level=max(1, int(lvl_d.get("level", 1) or 1)),
        exp=int(lvl_d.get("exp", 0) or 0),
        target_exp=max(1, int(lvl_d.get("targetExp", 100) or 100)),
        is_ironman=is_ironman,
        currencies=currencies,
        unlocked_upgrades=unlocked,
        owned_dlcs=owned_dlcs,
        perks=dict(perks_d),
    )


def parse_embarkation(
    meta: dict[str, Any] | None,
    db: GameDB,
    world_effects: dict[str, Any] | None = None,
    live_dto: dict[str, Any] | None = None,
) -> EmbarkationState | None:
    ld = live_dto if isinstance(live_dto, dict) else {}
    mt = meta if isinstance(meta, dict) else {}
    eb = ld.get("embarkBonuses") if isinstance(ld.get("embarkBonuses"), dict) else mt.get("embarkBonuses")
    if not isinstance(eb, dict):
        return None
    gc = ld.get("gameConditions") or mt.get("gameConditions") or {}
    perks = ld.get("perks") or mt.get("perks") or {}
    we = ld.get("worldEffects") or world_effects or {}

    world_bonus = int(ld.get("bonusPreparationPoints") if ld.get("bonusPreparationPoints") is not None else we.get("bonusPreparationPoints", 0))
    raw_pts = eb.get("points") or eb.get("preparationPoints") or gc.get("preparationPoints")
    if ld.get("basePreparationPoints") is not None:
        total_pts = int(ld["basePreparationPoints"]) + world_bonus
    elif raw_pts is not None:
        total_pts = int(raw_pts)
    else:
        # Verified from EmbarkConfig.preparationPoints == 3
        total_pts = 3 + int(perks.get("bonusPreparationPoints", 0)) + world_bonus

    raw_caravans = list(eb.get("caravans") or [])
    if ld.get("caravansAmount") is not None:
        car_limit = max(1, int(ld["caravansAmount"]))
    elif perks:
        # Verified from EmbarkConfig.initialCaravans == 2
        car_limit = max(1, 2 + int(perks.get("bonusCaravans", 0)))
    else:
        car_limit = len(raw_caravans)
    caravans = raw_caravans[:car_limit] if raw_caravans else []

    raw_buildings = list(eb.get("buildingsOptions") or [])
    buildings_opts = [
        b for b in raw_buildings
        if isinstance(b, dict) and str(b.get("name", "")) not in _DEAD_EMBARK_BUILDINGS
    ]

    return EmbarkationState(
        caravans=caravans,
        goods_options=list(eb.get("goodsOptions") or []),
        buildings_options=buildings_opts,
        effects_options=list(eb.get("effectsOptions") or []),
        budget_points=max(2, total_pts),
        difficulty=str(gc.get("difficulty", "0 Normal")),
        biome=str(gc.get("biome", "Royal Woodlands")),
        world_bonus_points=world_bonus,
        biome_is_reference=bool(gc.get("biome")) and not bool(ld.get("hoveredBiome")),
    )


def parse_live_dto(
    dto: dict[str, Any],
    db: GameDB,
    meta: dict[str, Any] | None = None,
    fair_play_mode: bool = True,
    world_effects: dict[str, Any] | None = None,
) -> SettlementSnapshot:
    mode = dto.get("mode", "world_or_menu")
    if mode != "settlement":
        embark = parse_embarkation(meta, db, world_effects=world_effects, live_dto=dto)
        capital = parse_capital_meta(dto, fallback_meta=meta, db=db)
        return SettlementSnapshot(
            source="live_bridge",
            mode=mode,
            timestamp_ms=int(dto.get("timestamp", time.time() * 1000)),
            embarkation=embark,
            capital=capital,
            fair_play_mode=fair_play_mode,
        )

    cond = dto.get("conditions") or {}
    cal = dto.get("calendar") or {}
    obj = dto.get("objectives") or {}
    h_raw = dto.get("hostility") or {}
    bl_raw = dto.get("blight") or {}
    diff_name = str(cond.get("difficulty", "0 Normal"))
    diff_info = db.get_difficulty(diff_name)

    goods_map = {str(k): int(v) for k, v in (dto.get("goods") or {}).items()}
    hostility = HostilityState(
        points=int(h_raw.get("points", 0)),
        level=int(h_raw.get("level", 0)),
        points_for_next_level=int(h_raw.get("pointsForNextLevel", 100)),
        points_left_to_next=int(h_raw.get("pointsLeftToNextLevel", 100)),
        multiplier=float(h_raw.get("multiplier", diff_info.get("hostilityMultiplier", 1.0))),
        points_per_woodcutter=int(h_raw.get("pointsPerWoodcutter", 4)),
        points_per_villager=int(h_raw.get("pointsPerVillager", 2)),
        sources=dict(h_raw.get("sources") or {}),
    )

    bstate = dto.get("buildings") or {}
    cal_gtime = float(cal.get("gameTime", 0.0))
    instances, hub_levels, burning_left, active_relics, under_construction = _parse_buildings_from_dict(bstate, goods_map, game_time=cal_gtime)
    if isinstance(dto.get("liveRelics"), list):
        active_relics = _parse_live_relics(dto.get("liveRelics"))
    seal_info = _parse_live_seal(dto.get("seal"))
    if seal_info is None and "sealed" in str(cond.get("biomeName", "")).lower():
        seal_info = SealInfo(is_sealed_biome=True)
    hearth_corruption = max([float(b.extra.get("corruption", 0.0)) for b in instances if b.category == "hearth"], default=0.0)

    blight = BlightState(
        is_blight_active=bool(cond.get("isBlightActive", False)),
        cysts_active=bool(bl_raw.get("cystsActive", False)),
        active_cysts=int(bl_raw.get("activeCysts", 0)),
        free_cysts=int(bl_raw.get("freeCysts", 0)),
        corruption_per_sec=float(bl_raw.get("corruptionPerSec", 0.0)),
        predicted_pct=float(bl_raw.get("predictedPct", 0.0)),
        hearth_corruption=hearth_corruption,
        purging_fire_stock=int(goods_map.get("Blight Fuel", 0) or goods_map.get("Purging Fire", 0)),
    )

    species_map: dict[str, SpeciesState] = {}
    for rname, sv in (dto.get("species") or {}).items():
        if not isinstance(sv, dict):
            continue
        species_map[rname] = SpeciesState(
            name=rname,
            population=int(sv.get("population", 0)),
            idle=int(sv.get("idle", 0)),
            homeless=int(sv.get("homeless", 0)),
            current_resolve=float(sv.get("currentResolve", 0.0)),
            target_resolve=float(sv.get("targetResolve", 0.0)),
            min_resolve_for_rep=int(sv.get("minResolveForReputation", 25)),
            reputation_gained=float(sv.get("reputationGain", 0.0)),
            leaving_progress=float(sv.get("leavingProgress", 0.0)),
            leaving_time_left=float(sv.get("leavingTimeLeft", 0.0)),
            is_leaving=bool(sv.get("isLeaving", False)),
            will_leave=bool(sv.get("willLeave", False)),
            can_be_favored=bool(sv.get("canBeFavored", True)),
            needs_impact=dict(sv.get("needsImpact") or {}),
        )

    rep_rew = dto.get("reputationRewards") or {}
    cp = rep_rew.get("currentPick")
    bp_pick = None
    if isinstance(cp, dict) and cp.get("options"):
        bp_pick = BlueprintPickState(
            is_wild=bool(cp.get("isWild", False)),
            options=[{"building": str(o.get("building", "")), "set": str(o.get("set", ""))} for o in cp["options"] if isinstance(o, dict)],
            rerolls_left=0,
            rerolls_used=int(rep_rew.get("currentRerolls", 0)),
            extended_options=int(rep_rew.get("extendedOptions", 0)),
            wild_picks_left=int(rep_rew.get("wildPicksLeft", 0)),
        )

    cs = dto.get("cornerstones") or {}
    cs_picks_raw = cs.get("currentPicks") or []
    cs_options = [str(x) for x in cs_picks_raw[0].get("options", [])] if cs_picks_raw and isinstance(cs_picks_raw[0], dict) else []
    cs_meta = dto.get("cornerstoneMeta") or {}
    cs_details_raw = dto.get("cornerstoneDetails") or {}
    cs_pick = CornerstonePickState(
        options=cs_options,
        rerolls_left=int(cs.get("rerollsLeft", 0)),
        declines_used=int(cs.get("declinesUsed", 0)),
        active_cornerstones=[str(x) for x in (cs.get("activeCornerstones") or [])],
        option_details={str(k): dict(v) for k, v in cs_details_raw.items() if isinstance(v, dict)},
        active_details=[dict(x) for x in (dto.get("activeCornerstoneDetails") or []) if isinstance(x, dict)],
        decline_payoff_amount=int(cs_meta.get("declinePayoffAmount", 0) or 0),
        decline_payoff_good=str(cs_meta.get("declinePayoffGood") or ""),
        can_extend=bool(cs_meta.get("canExtend", False)),
    )

    orders = [
        OrderInfo(
            id=int(o.get("id", 0)),
            model=str(o.get("model") or ""),
            tier=str(o.get("tierModel") or ""),
            picked=bool(o.get("picked", False)),
            is_failed=bool(o.get("isFailed", False)),
            should_be_failable=bool(o.get("shouldBeFailable", False)),
            time_left=float(o.get("timeLeft", 0.0)),
            can_complete=bool(o.get("canComplete", False)),
            seen=bool(o.get("seen", True)),
            started=bool(o.get("started", False)),
            completed=bool(o.get("completed", False)),
            display_name=str(o.get("displayName") or o.get("model") or ""),
            can_be_failed=bool(o.get("canBeFailed", False)),
            time_to_fail=float(o.get("timeToFail", 0.0) or 0.0),
            objectives=[dict(ob) for ob in (o.get("objectives") or []) if isinstance(ob, dict)],
            rewards=[str(r) for r in (o.get("rewards") or [])],
            reward_details=[dict(rd) for rd in (o.get("rewardDetails") or []) if isinstance(rd, dict)],
            picks=[dict(pk) for pk in (o.get("resolvedPicks") or o.get("picks") or []) if isinstance(pk, dict)],
        )
        for o in (dto.get("orders") or []) if isinstance(o, dict)
    ]

    nc = dto.get("newcomers") or {}
    nc_groups = [
        NewcomerGroup(
            index=idx,
            races={str(k): int(v) for k, v in (g.get("races") or {}).items()},
            goods={x["name"]: int(x.get("amount", 0)) for x in (g.get("goods") or []) if isinstance(x, dict) and "name" in x},
        )
        for idx, g in enumerate(nc.get("current") or []) if isinstance(g, dict)
    ]

    tr = dto.get("trade") or {}
    vis = tr.get("visit")
    trader_state = TraderVisitState()
    if isinstance(vis, dict) and vis.get("trader"):
        tname_str = str(vis.get("trader", ""))
        tdesired = [str(x) for x in (dto.get("traderDesiredGoods") or []) if x]
        if not tdesired:
            tdesired = list(((db.db.get("traders") or {}).get(tname_str) or {}).get("desiredGoods") or [])
        trader_state = TraderVisitState(
            present=float(vis.get("travelProgress", 0.0)) >= 0.999,
            trader=tname_str,
            travel_progress=float(vis.get("travelProgress", 0.0)),
            arrival_time=float(vis.get("arrivalTime", 0.0)),
            goods={x["name"]: int(x.get("amount", 0)) for x in (vis.get("goods") or []) if isinstance(x, dict) and "name" in x},
            offered_effects=list(vis.get("offeredEffects") or []),
            desired_goods=tdesired,
        )
    routes: list[TradeRouteOffer] = []
    for town in tr.get("tradeTowns") or []:
        if not isinstance(town, dict):
            continue
        tid = int(town.get("id", 0))
        tname = str(town.get("townName", f"Town {tid}"))
        st_lvl = int(town.get("standingLevel", 0))
        for off in town.get("offers") or []:
            if not isinstance(off, dict):
                continue
            gd = off.get("good") or {}
            routes.append(
                TradeRouteOffer(
                    town_id=tid, town_name=tname, standing_level=st_lvl,
                    good_name=str(gd.get("name", "")), good_amount=int(gd.get("amount", 0)),
                    price_amber=int(off.get("price", 0)), fuel_provisions=int(off.get("fuel", 0)),
                    travel_time=float(off.get("travelTime", 0.0)), accepted=bool(off.get("accpeted", False)),
                )
            )

    se_list = [v for v in ((dto.get("seasonalEffects") or {}).get("effects") or {}).values() if isinstance(v, dict)]
    gl_raw = dto.get("glades") or {}
    disc_glades = [
        GladeInfo(
            model=str(g.get("model", "")),
            danger_level=int(g.get("dangerLevel", 0)),
            deposits=[str(x.get("model", x)) if isinstance(x, dict) else str(x) for x in (g.get("deposits") or [])],
            ore=[str(x.get("model", x)) if isinstance(x, dict) else str(x) for x in (g.get("ore") or [])],
            lakes=[str(x.get("model", x)) if isinstance(x, dict) else str(x) for x in (g.get("lakes") or [])],
            springs=[str(x.get("model", x)) if isinstance(x, dict) else str(x) for x in (g.get("springs") or [])],
            relics=list(g.get("relics") or []),
        )
        for g in (gl_raw.get("discovered") or []) if isinstance(g, dict)
    ]

    diff_prestige = parse_prestige_from_difficulty(diff_name, diff_info)
    raw_prestige = int(cond.get("prestige", diff_prestige) or 0)
    resolved_prestige = diff_prestige if diff_prestige > 0 else max(0, raw_prestige)

    return SettlementSnapshot(
        source="live_bridge",
        mode="settlement",
        timestamp_ms=int(dto.get("timestamp", time.time() * 1000)),
        biome=str(cond.get("biomeName", "Royal Woodlands")),
        map_name=str(cond.get("mapName", "")),
        difficulty=diff_name,
        prestige=resolved_prestige,
        year=int(cal.get("year", 1)),
        season=int(cal.get("season", 0)),
        quarter=int(cal.get("quarter", 0)),
        season_progress=float(cal.get("seasonProgress", 0.0)),
        time_till_next_season=float(cal.get("timeTillNextSeasonChange", 240.0)),
        drizzle_duration=float(cond.get("baseDrizzleDuration", 240.0)),
        clearance_duration=float(cond.get("baseClearanceDuration", 240.0)),
        storm_duration=float(cond.get("baseStormDuration", 120.0)),
        game_time=float(cal.get("gameTime", 0.0)),
        time_scale=float(cal.get("timeScale", 1.0)),
        finished=bool(obj.get("finished", False)),
        has_won=bool(obj.get("hasWon", False)),
        has_lost=bool(obj.get("hasLost", False)),
        reputation=float(obj.get("reputation", 0.0)),
        reputation_to_win=int(cond.get("reputationToWin", 14)),
        impatience=float(obj.get("reputationPenalty", 0.0)),
        impatience_limit=int(cond.get("reputationPenaltyToLoose", 14)),
        impatience_per_sec=float(obj.get("reputationPenaltyPerSec", 0.005)),
        reputation_sources=[float(x) for x in (obj.get("reputationSources") or [0.0, 0.0, 0.0, 0.0])],
        hostility=hostility,
        blight=blight,
        species=species_map,
        favorite_race=dto.get("favoriteRace"),
        consumption_permits=dict(dto.get("consumptionPermits") or {}),
        raw_food_permits=dict(dto.get("rawFoodConsumptionPermits") or {}),
        allowed_fuels=_parse_allowed_fuels((dto.get("prefs") or {}).get("allowedFuels")),
        goods=goods_map,
        buildings=instances,
        unlocked_buildings=[str(x) for x in ((dto.get("content") or {}).get("buildings") or [])],
        building_recipes=dict(bstate.get("recipes") or {}),
        blueprint_pick=bp_pick,
        cornerstone_pick=cs_pick,
        orders=orders,
        newcomers=nc_groups,
        trader=trader_state,
        trade_routes=routes,
        seasonal_effects=se_list,
        discovered_glades=disc_glades,
        undiscovered_glades=dict(gl_raw.get("undiscoveredCounts") or {}),
        active_relics=active_relics,
        hub_levels=hub_levels,
        hearth_burning_time_left=burning_left,
        embarkation=parse_embarkation(meta, db, world_effects=world_effects, live_dto=dto) if meta else None,
        capital=parse_capital_meta(dto.get("meta") if isinstance(dto.get("meta"), dict) else None, fallback_meta=meta, db=db),
        seal=seal_info,
        biome_resources=dict(dto.get("biomeResources") or {}),
        under_construction=under_construction,
        fair_play_mode=fair_play_mode,
    )


class TelemetryManager:
    def __init__(self, config: AdvisorConfig, db: GameDB) -> None:
        self.config = config
        self.db = db
        self._live_db_synced = False
        self._last_save_sig: tuple[int, int, int, int, int, int] | None = None
        self._cached_save_snapshot: SettlementSnapshot | None = None
        self._cached_meta: dict[str, Any] | None = None
        self._last_world_sig: tuple[int, int] | None = None
        self._cached_world_effects: dict[str, Any] | None = None
        self._last_live_ts: int = 0
        self._last_live_change_wall: float = 0.0

    def _read_world_effects(self) -> dict[str, Any] | None:
        wpath = self.config.save_dir / "WorldSave.save"
        if not wpath.exists():
            return None
        try:
            st = wpath.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return None
        if self._cached_world_effects is not None and sig == self._last_world_sig:
            return self._cached_world_effects
        wdata = _read_json_safe(wpath)
        eff = dict(wdata.get("effects") or {}) if isinstance(wdata, dict) else {}
        self._cached_world_effects = eff
        self._last_world_sig = sig
        return eff

    def _active_recent_save(self, max_age_sec: float = 14400.0) -> SettlementSnapshot | None:
        save_path = self.config.save_dir / "Save.save"
        if not save_path.exists():
            return None
        try:
            age = time.time() - save_path.stat().st_mtime
        except OSError:
            return None
        if age > max_age_sec:
            return None
        save_snap = self._read_save_snapshot()
        if save_snap is not None and save_snap.mode == "settlement" and not save_snap.finished:
            return save_snap
        return None

    def poll(self) -> SettlementSnapshot | None:
        # 1. Try Live Bridge first (sub-second live telemetry)
        health = _http_get_json(f"{self.config.live_bridge_url}/api/health", timeout=0.35)
        live_state = _http_get_json(f"{self.config.live_bridge_url}/api/state", timeout=0.35)
        if live_state and isinstance(live_state, dict) and live_state.get("mode") in ("settlement", "world_or_menu"):
            if not self._live_db_synced:
                live_db = _http_get_json(f"{self.config.live_bridge_url}/api/db", timeout=1.0)
                if live_db and self.db.merge_live_db(live_db):
                    self._live_db_synced = True

            ts = int(live_state.get("timestamp") or 0)
            now_wall = time.monotonic()
            if ts != self._last_live_ts:
                self._last_live_ts = ts
                self._last_live_change_wall = now_wall
            bridge_frozen = bool(self._last_live_change_wall > 0 and (now_wall - self._last_live_change_wall) > 15.0)
            bridge_ver = str(health.get("bridgeVersion") or "") if isinstance(health, dict) else ""
            bridge_outdated = bool(health and bridge_ver != EXPECTED_BRIDGE_VERSION)

            meta = _read_json_safe(self.config.save_dir / "MetaSave.save")
            world_eff = self._read_world_effects()
            snap = parse_live_dto(
                live_state,
                self.db,
                meta=meta,
                fair_play_mode=self.config.fair_play_mode,
                world_effects=world_eff,
            )

            # Outdated or frozen bridge: fall back to active recent save
            if bridge_frozen or bridge_outdated:
                active_save = self._active_recent_save()
                if active_save is not None:
                    return replace(active_save, source="save_fallback")

            # Healthy live bridge in Main Menu / World Map: optionally preview unfinished save cleanly
            if snap.mode == "world_or_menu":
                active_save = self._active_recent_save()
                if active_save is not None:
                    return replace(active_save, source="live_menu_preview")
                if snap.embarkation is None:
                    save_snap = self._read_save_snapshot()
                    if save_snap is not None:
                        return save_snap
            return snap

        # 2. Fallback: Save.save + MetaSave.save watcher (zero-install mode)
        self._live_db_synced = False
        return self._read_save_snapshot()

    def _read_save_snapshot(self) -> SettlementSnapshot | None:
        save_path = self.config.save_dir / "Save.save"
        meta_path = self.config.save_dir / "MetaSave.save"
        world_path = self.config.save_dir / "WorldSave.save"
        s_stat = save_path.stat() if save_path.exists() else None
        m_stat = meta_path.stat() if meta_path.exists() else None
        w_stat = world_path.stat() if world_path.exists() else None
        sig = (
            s_stat.st_mtime_ns if s_stat else 0,
            s_stat.st_size if s_stat else 0,
            m_stat.st_mtime_ns if m_stat else 0,
            m_stat.st_size if m_stat else 0,
            w_stat.st_mtime_ns if w_stat else 0,
            w_stat.st_size if w_stat else 0,
        )
        if self._cached_save_snapshot is not None and sig == self._last_save_sig:
            return self._cached_save_snapshot

        meta = _read_json_safe(meta_path)
        self._cached_meta = meta
        world_eff = self._read_world_effects()
        s = _read_json_safe(save_path)
        if s is not None:
            snap = parse_save_dict(
                s,
                self.db,
                meta=meta,
                fair_play_mode=self.config.fair_play_mode,
                world_effects=world_eff,
            )
            # If the settlement save is already finished and MetaSave exists, transition to World Map mode
            if snap.finished and meta is not None:
                snap = SettlementSnapshot(
                    source="save_file",
                    mode="world_or_menu",
                    timestamp_ms=int(time.time() * 1000),
                    embarkation=parse_embarkation(meta, self.db, world_effects=world_eff),
                    capital=parse_capital_meta(meta, db=self.db),
                    fair_play_mode=self.config.fair_play_mode,
                )
            self._cached_save_snapshot = snap
            self._last_save_sig = sig
            return snap
        if meta is not None:
            snap = SettlementSnapshot(
                source="save_file",
                mode="world_or_menu",
                timestamp_ms=int(time.time() * 1000),
                embarkation=parse_embarkation(meta, self.db, world_effects=world_eff),
                capital=parse_capital_meta(meta, db=self.db),
                fair_play_mode=self.config.fair_play_mode,
            )
            self._cached_save_snapshot = snap
            self._last_save_sig = sig
            return snap
        return None

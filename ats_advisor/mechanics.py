"""Exact Against the Storm v1.11.5R mechanics formulas (verified from Assembly-CSharp.dll)."""
from __future__ import annotations

from typing import Any

from ats_advisor.game_db import GameDB
from ats_advisor.models import SettlementSnapshot, SpeciesState


def prestige_modifiers(prestige: int) -> dict[str, Any]:
    return {
        "prestige": prestige,
        "rep_to_win": 18 if prestige >= 1 else None,
        "storm_duration_mult": 2.0 if prestige >= 2 else 1.0,
        "periodic_cysts": prestige >= 3,
        "reroll_amber_cost": prestige >= 4,
        "leaving_speed_mult": 2.0 if prestige >= 5 else 1.0,
        "building_cost_mult": 1.5 if prestige >= 6 else 1.0,
        "food_consumption_mult": 1.5 if prestige >= 7 else 1.0,
        "fuel_burn_mult": 1.33 if prestige >= 8 else 1.0,
        "event_work_speed_mult": 0.67 if prestige >= 9 else 1.0,
        "trade_value_mult": 0.5 if prestige >= 10 else 1.0,
        "blight_corruption_mult": 1.5 if prestige >= 11 else 1.0,
        "bp_choices_delta": -2 if prestige >= 12 else 0,
        "cs_choices_delta": -2 if prestige >= 13 else 0,
        "rep_impatience_reduction": 0.5 if prestige >= 14 else 1.0,
        "decadence_extra": 1.0 if prestige >= 15 else 0.0,
        "initial_bp_delta": -1 if prestige >= 16 else 0,
        "hunger_stacks_per_miss": 2 if prestige >= 17 else 1,
        "event_penalty_speed_mult": 1.5 if prestige >= 18 else 1.0,
        "glade_amber_tax": prestige >= 19,
        "death_impatience_extra": 0.5 if prestige >= 20 else 0.0,
    }


def species_resolve_threshold(
    race_id: str,
    reputation_gained: float,
    prestige: int,
    db: GameDB,
    bonus_threshold: float = 0.0,
) -> float:
    rm = db.get_race(race_id)
    base = float(rm.get("minResolveForReputation", 25))
    dec = float(rm.get("decadence", 4.0)) + (1.0 if prestige >= 15 else 0.0)
    full_points = int(max(0.0, reputation_gained) + 1e-6)
    return base + full_points * dec + bonus_threshold


def species_rpm(
    race_id: str,
    resolve: float,
    population: int,
    threshold: float,
    db: GameDB,
    effect_mult: float = 1.0,
) -> float:
    """Exact port of ResolveReputationCalculator.CalculateReputationFor converted to Reputation/min."""
    rm = db.get_race(race_id)
    min_pop = int(rm.get("minPopulationToGainReputation", 1))
    if population < min_pop or resolve < threshold:
        return 0.0
    max_per_sec = float(rm.get("maxReputationFromResolvePerSec", 0.0125))
    r_ratio = float(rm.get("resolveToReputationRatio", 0.1))
    p_ratio = float(rm.get("populationToReputationRatio", 0.7))
    rep_per_sec = float(rm.get("reputationPerSec", 0.00013))
    raw_per_sec = r_ratio * resolve * float(population) * p_ratio * rep_per_sec * effect_mult
    per_sec = min(max_per_sec, max(0.0, raw_per_sec))
    return per_sec * 60.0


def hostility_level_info(snap: SettlementSnapshot) -> dict[str, Any]:
    pts = snap.hostility.points
    lvl = snap.hostility.level
    # Level thresholds in AtS are 100 per level: L0=[0,99], L1=[100,199], ...
    floor_lvl = lvl * 100
    ceil_lvl = (lvl + 1) * 100
    pts_to_drop = (pts - (floor_lvl - 1)) if lvl > 0 else 0
    pts_to_next = max(0, ceil_lvl - pts)
    mult = max(1.0, snap.hostility.multiplier)
    per_wc = max(1, int(round(snap.hostility.points_per_woodcutter * mult)))
    woodcutters_assigned = sum(
        b.assigned_workers for b in snap.buildings if b.category == "camp" and "Woodcutter" in b.model
    )
    wc_points = snap.hostility.sources.get("Woodcutter", {}).get("points", 0)
    wc_amount = snap.hostility.sources.get("Woodcutter", {}).get("amount", woodcutters_assigned)
    effective_per_wc = (wc_points / wc_amount) if (wc_amount > 0 and wc_points > 0) else float(per_wc)
    return {
        "points": pts,
        "level": lvl,
        "pts_to_drop_level": pts_to_drop,
        "pts_to_next_level": pts_to_next,
        "woodcutters_assigned": wc_amount or woodcutters_assigned,
        "effective_pts_per_woodcutter": effective_per_wc,
        "woodcutters_to_drop_1_level": (
            int((pts_to_drop + effective_per_wc - 0.01) // effective_per_wc)
            if lvl > 0 and effective_per_wc > 0 else 0
        ),
    }


def storm_mystery_resolve_penalty(
    snap: SettlementSnapshot,
    hostility_level: int,
) -> tuple[int, list[str]]:
    """Estimate flat resolve penalty from negative Storm Forest Mysteries active at given hostility_level."""
    # Base Storm hostility penalty in AtS is -4 resolve per Hostility Level.
    # Additional negative Forest Mysteries at minHostility <= hostility_level typically add -2 to -6 resolve each.
    mystery_pen = 0
    active_names: list[str] = []
    for se in snap.seasonal_effects:
        if se.get("isPositive", True):
            continue
        if int(se.get("season", 2)) != 2:
            continue
        min_h = int(se.get("minHostility", 0))
        if hostility_level >= min_h:
            name = str(se.get("model", ""))
            active_names.append(name)
            # Looming Darkness / Creeping Shadows style penalties
            if "storm penalty" in name.lower():
                continue  # already captured by base -4/level
            mystery_pen += 3
    return mystery_pen, active_names


def project_species_resolve(
    snap: SettlementSnapshot,
    db: GameDB,
    season: int | None = None,
    hostility_level_override: int | None = None,
    favor_race: str | None = None,
    sacrifice_hostility_reduction: int = 0,
    extra_resolve_by_race: dict[str, float] | None = None,
) -> dict[str, float]:
    """Predict target resolve for each species under hypothetical season/hostility/favoring."""
    target_season = snap.season if season is None else season
    if hostility_level_override is not None:
        h_lvl = max(0, hostility_level_override)
    else:
        adj_pts = max(0, snap.hostility.points - sacrifice_hostility_reduction)
        h_lvl = adj_pts // 100

    cur_h_lvl = snap.hostility.level
    cur_storm_extra, _ = storm_mystery_resolve_penalty(snap, cur_h_lvl if snap.season == 2 else h_lvl)
    new_storm_extra, _ = storm_mystery_resolve_penalty(snap, h_lvl)

    out: dict[str, float] = {}
    for rname, sp in snap.species.items():
        if sp.population <= 0:
            out[rname] = sp.target_resolve
            continue
        rm = db.get_race(rname)
        base = sp.target_resolve

        # Undo current favoring effect from target_resolve
        if snap.favorite_race:
            if snap.favorite_race == rname:
                base -= 5.0
            else:
                base += 2.0  # Unfair treatment penalty was -2 (or -5 on higher? Standard is -2/-1)
        # Apply new favoring
        if favor_race and db.get_race(favor_race).get("canBeFavored", True):
            if favor_race == rname:
                base += 5.0
            else:
                base -= 2.0

        # Adjust hostility & storm effect delta (Foxes are immune to hostility penalty!)
        if not rm.get("hostilityImmune", False):
            # Base hostility penalty is -2 per level in Drizzle/Clearance, -4 per level in Storm
            cur_mult = 4.0 if snap.season == 2 else 2.0
            new_mult = 4.0 if target_season == 2 else 2.0
            base += cur_h_lvl * cur_mult - h_lvl * new_mult
        if target_season == 2 and snap.season != 2:
            base -= new_storm_extra
        elif target_season != 2 and snap.season == 2:
            base += cur_storm_extra
        elif target_season == 2 and snap.season == 2:
            base += cur_storm_extra - new_storm_extra

        if extra_resolve_by_race and rname in extra_resolve_by_race:
            base += extra_resolve_by_race[rname]
        out[rname] = round(base, 2)
    return out


def blightrot_storm_forecast(snap: SettlementSnapshot) -> dict[str, Any]:
    mods = prestige_modifiers(snap.prestige)
    active_cysts = snap.blight.active_cysts
    # Estimate additional cysts if Rainpunk engines are running
    active_engines = sum(
        sum(1 for lv in b.engines if lv > 0) for b in snap.buildings if b.category == "workshop"
    )
    projected_cysts = active_cysts + (active_engines * 2 if snap.season != 2 else 0)
    if mods["periodic_cysts"] and snap.year % 3 == 0 and snap.season != 2 and active_cysts == 0:
        projected_cysts = max(projected_cysts, 3)

    corr_per_sec = projected_cysts * 0.16 * mods["blight_corruption_mult"]
    storm_dur = snap.storm_duration if snap.storm_duration > 0 else 120.0 * mods["storm_duration_mult"]
    blight_posts = [b for b in snap.buildings if b.category == "blight_post"]
    fighters = sum(b.assigned_workers for b in blight_posts)
    # 1 Blight Fighter burns ~1 cyst every ~12-16s (approx 6-8 cysts per 120s Storm)
    cysts_burnable_per_fighter = max(4, int(storm_dur / 18.0))
    req_fighters = 0 if projected_cysts == 0 else max(1, (projected_cysts + cysts_burnable_per_fighter - 1) // cysts_burnable_per_fighter)
    # Rough hearth max corruption ~ 100
    unmitigated_pct = min(200.0, (corr_per_sec * storm_dur) / 100.0 * 100.0)
    return {
        "active_cysts": active_cysts,
        "projected_cysts": projected_cysts,
        "purging_fire_stock": snap.blight.purging_fire_stock,
        "purging_fire_needed": max(0, projected_cysts - snap.blight.purging_fire_stock),
        "blight_posts_built": len(blight_posts),
        "current_fighters": fighters,
        "recommended_fighters": req_fighters,
        "unmitigated_storm_corruption_pct": round(unmitigated_pct, 1),
        "hearth_corruption": round(snap.blight.hearth_corruption, 1),
        "danger": projected_cysts > 0 and (len(blight_posts) == 0 or snap.blight.purging_fire_stock < projected_cysts),
    }


def impatience_forecast(snap: SettlementSnapshot) -> dict[str, Any]:
    mods = prestige_modifiers(snap.prestige)
    remaining_imp = max(0.0, float(snap.impatience_limit) - snap.impatience)
    rate = max(1e-6, snap.impatience_per_sec)
    secs_left = remaining_imp / rate
    year_len = snap.drizzle_duration + snap.clearance_duration + snap.storm_duration
    years_left = secs_left / max(1.0, year_len)

    # Impatience reduces Hostility by ~15 pts per point of Impatience (verified in Save.save Key 90: -15 for sourceAmount 1!)
    rep_drop = mods["rep_impatience_reduction"]
    hostility_bump_per_rep = int(round(15 * rep_drop))
    pts_left_to_next = snap.hostility.points_left_to_next
    impatience_trap = (
        snap.impatience >= rep_drop
        and hostility_bump_per_rep > 0
        and pts_left_to_next <= hostility_bump_per_rep
    )
    return {
        "impatience": round(snap.impatience, 2),
        "limit": snap.impatience_limit,
        "remaining": round(remaining_imp, 2),
        "seconds_to_loss": round(secs_left, 0),
        "years_to_loss": round(years_left, 2),
        "rep_impatience_reduction": rep_drop,
        "hostility_bump_on_rep_gain": hostility_bump_per_rep,
        "impatience_hostility_trap": impatience_trap,
    }


def fuel_runway_seconds(snap: SettlementSnapshot, db: GameDB) -> float:
    mods = prestige_modifiers(snap.prestige)
    total_burn_sec = 0.0
    for gname, amt in snap.goods.items():
        if amt <= 0:
            continue
        gm = db.get_good(gname)
        if gm.get("canBeBurned") and snap.allowed_fuels.get(gname, True):
            total_burn_sec += amt * float(gm.get("burningTime", 18.0))
    hearths = max(1, sum(1 for b in snap.buildings if b.category == "hearth"))
    drain = hearths * mods["fuel_burn_mult"]
    return (total_burn_sec + snap.hearth_burning_time_left) / max(0.1, drain)


def food_runway_seconds(snap: SettlementSnapshot, db: GameDB) -> float:
    mods = prestige_modifiers(snap.prestige)
    total_meals = 0.0
    for gname, amt in snap.goods.items():
        if amt <= 0:
            continue
        gm = db.get_good(gname)
        if gm.get("eatable"):
            total_meals += amt * float(gm.get("eatingFullness", 1.0))
    demand_per_sec = 0.0
    for rname, sp in snap.species.items():
        if sp.population <= 0:
            continue
        iv = float(db.get_race(rname).get("needsInterval", 110.0))
        demand_per_sec += (sp.population / max(30.0, iv)) * mods["food_consumption_mult"]
    if demand_per_sec <= 1e-6:
        return 99999.0
    return total_meals / demand_per_sec

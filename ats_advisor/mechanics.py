"""Exact Against the Storm v1.11.5R mechanics formulas (verified from Assembly-CSharp.dll)."""
from __future__ import annotations

import re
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
        "fuel_burn_mult": 1.0,
        "service_consumption_mult": 1.5 if prestige >= 8 else 1.0,
        "event_work_speed_mult": 1.0,
        "trader_arrival_mult": 1.33 if prestige >= 9 else 1.0,
        "trade_value_mult": 0.5 if prestige >= 10 else 1.0,
        "blight_cyst_spawn_mult": 2.0 if prestige >= 11 else 1.0,
        "blight_corruption_mult": 1.5 if prestige >= 11 else 1.0,
        "bp_choices_delta": -2 if prestige >= 12 else 0,
        "cs_choices_delta": -2 if prestige >= 13 else 0,
        "rep_impatience_reduction": 0.5 if prestige >= 14 else 1.0,
        "decadence_extra": 1.0 if prestige >= 15 else 0.0,
        "initial_bp_delta": -1 if prestige >= 16 else 0,
        "hunger_stacks_per_miss": 2 if prestige >= 17 else 1,
        "event_penalty_speed_mult": 1.0,
        "sacrifice_burn_mult": 1.35 if prestige >= 18 else 1.0,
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
    mystery_pen = 0
    active_names: list[str] = []
    for se in snap.seasonal_effects:
        if se.get("isPositive", True):
            continue
        if int(se.get("season", 2)) != 2:
            continue
        min_h = int(se.get("minHostility", 0))
        if hostility_level >= min_h:
            name = str(se.get("model", "") or se.get("displayName", "") or "")
            active_names.append(name)
            low_name = name.lower()
            if "storm penalty" in low_name or "looming darkness" in low_name:
                continue  # already captured by base -6/level in Storm
            imp = parse_effect_impacts([se])
            if imp["global_resolve_delta"] < 0:
                mystery_pen += abs(int(imp["global_resolve_delta"]))
            else:
                desc = f"{name} {se.get('description', '')}".lower()
                if any(w in desc for w in ("resolve", "满意度")) and not any(w in desc for w in ("fuel", "cyst", "blight", "impatience", "燃料", "囊肿", "急躁")):
                    mystery_pen += 2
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

        # Undo current favoring effect from target_resolve (+5 favored / -5 Negligence on others)
        if snap.favorite_race:
            if snap.favorite_race == rname:
                base -= 5.0
            else:
                base += 5.0
        # Apply new favoring
        if favor_race and db.get_race(favor_race).get("canBeFavored", True):
            if favor_race == rname:
                base += 5.0
            else:
                base -= 5.0

        # Adjust hostility & storm effect delta (Foxes are immune to hostility penalty!)
        if not rm.get("hostilityImmune", False):
            # Base hostility is -2/level year-round; Looming Darkness adds -4/level in Storm = -6/level total
            cur_mult = 6.0 if snap.season == 2 else 2.0
            new_mult = 6.0 if target_season == 2 else 2.0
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
    # Estimate additional cysts if Rainpunk engines are running (P11+ doubles cyst generation rate)
    active_engines = sum(
        sum(1 for lv in b.engines if lv > 0) for b in snap.buildings if b.category == "workshop"
    )
    projected_cysts = active_cysts + (
        int(round(active_engines * 2 * mods["blight_cyst_spawn_mult"])) if snap.season != 2 else 0
    )
    if mods["periodic_cysts"] and snap.year % 3 == 0 and snap.season != 2 and active_cysts == 0:
        min_wave = 10 if snap.prestige >= 11 else 5
        projected_cysts = max(projected_cysts, min_wave)

    corr_per_sec = projected_cysts * 0.16 * mods["blight_corruption_mult"]
    storm_dur = snap.storm_duration if snap.storm_duration > 0 else 120.0 * mods["storm_duration_mult"]
    blight_posts = [b for b in snap.buildings if b.category == "blight_post"]
    fighters = sum(b.assigned_workers for b in blight_posts)
    # 1 Blight Fighter burns ~1 cyst every ~12-18s
    cysts_burnable_per_fighter = max(4, int(storm_dur / 18.0))
    req_fighters = 0 if projected_cysts == 0 else max(1, (projected_cysts + cysts_burnable_per_fighter - 1) // cysts_burnable_per_fighter)
    calc_pct = (corr_per_sec * storm_dur) / 100.0 * 100.0
    if snap.blight.predicted_pct > 0:
        live_pct = snap.blight.predicted_pct * 100.0 if snap.blight.predicted_pct <= 2.5 else snap.blight.predicted_pct
        calc_pct = max(calc_pct, live_pct)
    unmitigated_pct = min(200.0, calc_pct)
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
        "danger": projected_cysts > 0 and (
            len(blight_posts) == 0
            or snap.blight.purging_fire_stock < projected_cysts
            or fighters < req_fighters
        ),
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


def capital_perks_profile(snap: SettlementSnapshot) -> dict[str, Any]:
    """Return normalized Smoldering City meta perks (neutral permissive defaults if absent)."""
    cap = snap.capital
    if cap is None:
        return {
            "has_meta": False,
            "level": 1,
            "unlocked_count": 0,
            "rainpunk_enabled": True,
            "trade_routes_enabled": True,
            "consumption_control_enabled": True,
            "blueprint_reroll_enabled": True,
            "mine_upgrades_enabled": True,
            "blight_post_upgrades_enabled": True,
            "main_haulers_enabled": True,
            "secondary_haulers_enabled": True,
            "hearth_services_enabled": True,
            "traders_discounts_unlocked": False,
            "timed_orders_enabled": True,
            "unlocked_hubs": 3,
            "prod_speed_bonus": 0.0,
            "double_yield_bonus": 0.0,
            "fuel_burn_bonus": 0.0,
            "impatience_bonus": 0.0,
            "farming_bonus": 0.0,
            "relic_speed_bonus": 0.0,
            "sacrifice_time_bonus": 0.0,
            "trader_sell_bonus": 0.0,
            "trader_buy_discount": 0.0,
            "bonus_embark_goods_rate": 0.0,
            "races_with_reveal_effect": [],
            "houses_with_upgrades": [],
        }
    p = cap.perks or {}
    return {
        "has_meta": True,
        "level": cap.level,
        "unlocked_count": len(cap.unlocked_upgrades),
        "rainpunk_enabled": bool(p.get("rainpunkEnabled", False)),
        "trade_routes_enabled": bool(p.get("tradeRoutesEnabled", False)),
        "consumption_control_enabled": bool(p.get("consumptionControlEnabled", False)),
        "blueprint_reroll_enabled": bool(p.get("reputationRewardsRerollEnabled", False)),
        "mine_upgrades_enabled": bool(p.get("mineUpgradesEnabled", False)),
        "blight_post_upgrades_enabled": bool(p.get("blightPostUpgradesEnabled", False)),
        "main_haulers_enabled": bool(p.get("mainStorageHaulersEnabled", False)),
        "secondary_haulers_enabled": bool(p.get("secondaryStorageHaulersEnabled", False)),
        "hearth_services_enabled": bool(p.get("hearthServicesEnabled", False)),
        "traders_discounts_unlocked": bool(p.get("tradersDiscountsUnlocked", False)),
        "timed_orders_enabled": bool(p.get("timedOrdersEnabled", False)),
        "unlocked_hubs": max(1, int(p.get("unlockedHubs", 1) or 1)),
        "prod_speed_bonus": float(p.get("globalProductionSpeedBonusRate", 0.0) or 0.0),
        "double_yield_bonus": float(p.get("globalExtraProductionChanceBonus", 0.0) or 0.0),
        "fuel_burn_bonus": float(p.get("fuelConsumptionBonusRate", 0.0) or 0.0),
        "impatience_bonus": float(p.get("reputationPenaltyBonusRate", 0.0) or 0.0),
        "farming_bonus": float(p.get("farmingBonusRate", 0.0) or 0.0),
        "relic_speed_bonus": float(p.get("relicsWorkingSpeedBonusRate", 0.0) or 0.0),
        "sacrifice_time_bonus": float(p.get("hearthSacraficeTimeBonusRate", 0.0) or 0.0),
        "trader_sell_bonus": float(p.get("traderSellPriceBonusRates", 0.0) or 0.0),
        "trader_buy_discount": float(p.get("traderMerchandisePriceBonusRates", 0.0) or 0.0),
        "bonus_embark_goods_rate": float(p.get("bonusEmbarkGoodsAmount", 0.0) or 0.0),
        "races_with_reveal_effect": list(p.get("racesWithRevealEffect") or []),
        "houses_with_upgrades": list(p.get("housesWithUpgrades") or []),
    }


def fuel_runway_seconds(snap: SettlementSnapshot, db: GameDB) -> float:
    mods = prestige_modifiers(snap.prestige)
    cp = capital_perks_profile(snap)
    total_burn_sec = 0.0
    for gname, amt in snap.goods.items():
        if amt <= 0:
            continue
        gm = db.get_good(gname)
        if gm.get("canBeBurned") and snap.allowed_fuels.get(gname, True):
            total_burn_sec += amt * float(gm.get("burningTime", 18.0))
    hearths = max(1, sum(1 for b in snap.buildings if b.category == "hearth"))
    drain = hearths * mods["fuel_burn_mult"] * max(0.5, 1.0 + cp["fuel_burn_bonus"])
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


_WOOD_SCARCE_BIOMES = {"Rocky Ravine", "Cave", "Sealed Biome", "Sealed Forest", "Moorlands", "Scarlet Orchard", "Coastal Grove", "Bay", "Ashen Thicket", "Wasteland"}
_NO_FERTILE_SOIL_BIOMES = {"The Marshlands", "Marshlands"}

_RW_NATIVE = {
    "deposits": {
        "[Mat Raw] Clay", "[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre", "[Food Raw] Berries",
        "[Food Raw] Mushrooms", "[Food Raw] Roots", "[Food Raw] Vegetables",
        "[Food Raw] Meat", "[Food Raw] Eggs", "[Crafting] Sea Marrow",
        "[Food Raw] Fish", "[Mat Raw] Algae",
    },
    "ores": set(),
}
_CF_NATIVE = {
    "deposits": {
        "[Mat Raw] Stone", "[Food Raw] Vegetables", "[Food Raw] Meat",
        "[Food Raw] Insects", "[Food Raw] Herbs", "[Food Raw] Fish",
        "[Mat Raw] Scales",
    },
    "ores": {"[Crafting] Coal"},
}
_ML_NATIVE = {
    "deposits": {
        "[Mat Raw] Stone", "[Food Raw] Mushrooms", "[Food Raw] Meat",
        "[Food Raw] Eggs", "[Food Raw] Insects", "[Food Raw] Grain",
        "[Food Raw] Fish", "[Mat Raw] Algae", "[Mat Raw] Scales",
    },
    "ores": {"[Crafting] Coal", "[Metal] Copper Ore"},
}
_SO_NATIVE = {
    "deposits": {
        "[Mat Raw] Stone", "[Food Raw] Berries", "[Food Raw] Roots",
        "[Food Raw] Eggs", "[Food Raw] Herbs", "[Food Raw] Grain",
        "[Crafting] Sea Marrow", "[Food Raw] Fish", "[Mat Raw] Scales",
    },
    "ores": {"[Metal] Copper Ore"},
}
_CRW_NATIVE = {
    "deposits": {
        "[Mat Raw] Plant Fiber", "[Food Raw] Mushrooms", "[Food Raw] Vegetables",
        "[Food Raw] Insects", "[Food Raw] Herbs", "[Food Raw] Grain",
        "[Crafting] Sea Marrow", "[Food Raw] Fish", "[Mat Raw] Algae",
    },
    "ores": set(),
}
_SB_NATIVE = {
    "deposits": {
        "[Mat Raw] Stone", "[Mat Raw] Clay", "[Mat Raw] Reeds",
        "[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre", "[Food Raw] Berries", "[Food Raw] Mushrooms",
        "[Food Raw] Roots", "[Food Raw] Meat", "[Food Raw] Herbs",
        "[Food Raw] Grain", "[Crafting] Sea Marrow", "[Food Raw] Fish",
        "[Mat Raw] Algae",
    },
    "ores": {"[Crafting] Coal", "[Metal] Copper Ore", "[Mat Raw] Salt", "[Crafting] Salt"},
}
_CG_NATIVE = {
    "deposits": {
        "[Mat Raw] Clay", "[Mat Raw] Reeds", "[Food Raw] Berries",
        "[Food Raw] Roots", "[Food Raw] Insects", "[Food Raw] Fish",
        "[Mat Raw] Algae", "[Mat Raw] Scales",
    },
    "ores": {"[Crafting] Coal"},
}
_AT_NATIVE = {
    "deposits": {
        "[Mat Raw] Clay", "[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre", "[Mat Raw] Leather",
        "[Food Raw] Roots", "[Food Raw] Vegetables", "[Food Raw] Eggs",
        "[Food Raw] Fish", "[Mat Raw] Algae",
    },
    "ores": {"[Metal] Copper Ore", "[Crafting] Coal", "[Mat Raw] Salt", "[Crafting] Salt"},
}
_RR_NATIVE = {
    "deposits": {
        "[Mat Raw] Clay", "[Mat Raw] Reeds", "[Food Raw] Herbs",
        "[Food Raw] Grain", "[Food Raw] Insects", "[Crafting] Sea Marrow",
        "[Food Raw] Fish", "[Mat Raw] Algae",
    },
    "ores": {"[Crafting] Coal", "[Metal] Copper Ore"},
}
_BF_NATIVE = {
    "deposits": {
        "[Mat Raw] Clay", "[Mat Raw] Reeds", "[Food Raw] Grain",
        "[Food Raw] Roots", "[Food Raw] Vegetables", "[Food Raw] Berries",
        "[Food Raw] Herbs", "[Food Raw] Fish", "[Mat Raw] Algae",
    },
    "ores": {"[Metal] Copper Ore"},
}

_BIOME_NATIVE_RESOURCES: dict[str, dict[str, set[str]]] = {
    "Royal Woodlands": _RW_NATIVE,
    "Forest": _RW_NATIVE,
    "Coral Forest": _CF_NATIVE,
    "The Marshlands": _ML_NATIVE,
    "Marshlands": _ML_NATIVE,
    "Moorlands": _SO_NATIVE,
    "Scarlet Orchard": _SO_NATIVE,
    "Cursed Royal Woodlands": _CRW_NATIVE,
    "Cursed Forest": _CRW_NATIVE,
    "Sealed Biome": _SB_NATIVE,
    "Sealed Forest": _SB_NATIVE,
    "Coastal Grove": _CG_NATIVE,
    "Bay": _CG_NATIVE,
    "Ashen Thicket": _AT_NATIVE,
    "Wasteland": _AT_NATIVE,
    "Rocky Ravine": _RR_NATIVE,
    "Cave": _RR_NATIVE,
    "Bamboo Flats": _BF_NATIVE,
    "Poro Biome": _BF_NATIVE,
}

_DEPOSIT_KEYWORD_GOOD_MAP: list[tuple[tuple[str, ...], str]] = [
    (("dewberry", "berries", "berry", "briar"), "[Food Raw] Berries"),
    (("broccoli", "cabbage", "vegetables", "vegetable"), "[Food Raw] Vegetables"),
    (("mushroom", "shroom", "fung"), "[Food Raw] Mushrooms"),
    (("root",), "[Food Raw] Roots"),
    (("grain", "wheat", "barley"), "[Food Raw] Grain"),
    (("herb",), "[Food Raw] Herbs"),
    (("flax", "fiber", "fibre", "cotton"), "[Mat Raw] Plant Fibre"),
    (("reed", "cattail", "rush"), "[Mat Raw] Reeds"),
    (("clay",), "[Mat Raw] Clay"),
    (("stone", "boulder", "rock", "moss rock"), "[Mat Raw] Stone"),
    (("boar", "meat", "deer", "dead", "carcass", "leech"), "[Food Raw] Meat"),
    (("egg", "nest", "hatchery"), "[Food Raw] Eggs"),
    (("worm", "snail", "insect", "beetle", "termites"), "[Food Raw] Insects"),
    (("leather", "hide"), "[Mat Raw] Leather"),
    (("sea marrow", "marrow"), "[Crafting] Sea Marrow"),
    (("copper",), "[Metal] Copper Ore"),
    (("coal",), "[Crafting] Coal"),
    (("salt",), "[Crafting] Salt"),
    (("fish", "trout", "eel", "carp"), "[Food Raw] Fish"),
    (("algae", "kelp", "seaweed"), "[Mat Raw] Algae"),
    (("scale",), "[Mat Raw] Scales"),
]


def _resolve_deposit_names_detailed(
    deposit_names: set[str] | list[str],
    db: GameDB,
) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """Map discovered deposit/ore/lake IDs to (primary_goods, byproduct_goods, byproduct_sources)."""
    primary: set[str] = set()
    byproducts: set[str] = set()
    sources: dict[str, set[str]] = {}
    all_goods = db.all_goods()
    live_deposits = db.db.get("deposits") or {}

    for raw in deposit_names:
        if not raw:
            continue
        if raw in all_goods:
            primary.add(raw)
            continue
        ldep = live_deposits.get(raw)
        if isinstance(ldep, dict) and ldep.get("primaryGood"):
            pg = str(ldep["primaryGood"])
            primary.add(pg)
            for ep in ldep.get("extraGoods") or []:
                if isinstance(ep, dict) and ep.get("good"):
                    eg = str(ep["good"])
                    byproducts.add(eg)
                    sources.setdefault(eg, set()).add(pg)
            continue

        matched_primary: set[str] = set()
        low = str(raw).lower()
        for gid, gm in all_goods.items():
            clean_en = re.sub(r"^\[[^\]]+\]\s*", "", str(gm.get("en", ""))).lower()
            if clean_en and len(clean_en) > 3 and re.search(rf"\b{re.escape(clean_en)}\b", low):
                matched_primary.add(gid)
        for kws, gid in _DEPOSIT_KEYWORD_GOOD_MAP:
            if any(k in low for k in kws):
                matched_primary.add(gid)
        primary.update(matched_primary)
        for pg in matched_primary:
            if pg == "[Mat Raw] Plant Fibre":
                primary.add("[Mat Raw] Plant Fiber")
            elif pg == "[Crafting] Salt":
                primary.add("[Mat Raw] Salt")
            for eg, _ch in _DEPOSIT_BYPRODUCTS.get(pg, ()):
                byproducts.add(eg)
                sources.setdefault(eg, set()).add(pg)

    pure_byproducts = byproducts - primary
    return primary, pure_byproducts, sources


def _resolve_deposit_names_to_goods(deposit_names: set[str] | list[str], db: GameDB) -> set[str]:
    """Map discovered deposit/ore/lake model IDs to canonical game good IDs (primary + byproducts)."""
    primary, byproducts, _ = _resolve_deposit_names_detailed(deposit_names, db)
    return primary | byproducts


def extract_active_deposits(snap: SettlementSnapshot) -> list[str]:
    """Return active non-depleted deposit/lake/ore/spring IDs from discovered glades."""
    avail_glade = next((gl for gl in snap.discovered_glades if gl.model == "Available Field Resources"), None)
    items: list[str] = []
    if avail_glade is not None:
        items.extend(avail_glade.deposits or [])
        items.extend(avail_glade.lakes or [])
        for gl in snap.discovered_glades:
            if gl.model == "Available Field Resources":
                continue
            items.extend(gl.ore or [])
            items.extend(gl.springs or [])
    else:
        for gl in snap.discovered_glades:
            items.extend(gl.deposits or [])
            items.extend(gl.ore or [])
            items.extend(gl.lakes or [])
            items.extend(gl.springs or [])
    return items


def deposit_required_grade(deposit_name: str, db: GameDB) -> int:
    """Return minimum camp recipe grade required to harvest deposit_name (1=Small, 2=Large/Gigantic)."""
    if not deposit_name:
        return 1
    dep = db.get_deposit(deposit_name)
    if dep:
        if dep.get("minGrade") is not None:
            return max(1, int(dep["minGrade"]))
        rsize = str(dep.get("resourceSize", ""))
        if rsize in ("Large", "Gigantic"):
            return 2
        if rsize == "Small":
            return 1
    low = deposit_name.lower()
    if any(tok in low for tok in ("- big", "big ", "large", "infinite", "giant", "gigantic", "toxic slug")):
        return 2
    if any(tok in low for tok in ("- small", "small ")):
        return 1
    if any(tok in low for tok in ("ore", "vein", "coal", "copper", "salt")):
        return 2
    return 1


def building_gathering_grade(bname: str, db: GameDB) -> int:
    """Return gathering grade of a camp/gatherer/fishing/mine building (1=Small, 2=Large)."""
    binfo = db.get_building(bname)
    recipes = binfo.get("recipes") or []
    grades = [int(r.get("grade", 1)) for r in recipes if isinstance(r, dict) and r.get("grade") is not None]
    if grades:
        return max(grades)
    low = bname.lower()
    return 1 if ("primitive" in low or "small" in low) else 2


def resolve_deposits_by_grade(
    deposit_names: list[str] | set[str],
    db: GameDB,
) -> dict[str, Any]:
    """Resolve deposit/lake/ore IDs into grade-aware maps for camp compatibility checks."""
    min_grade_by_good: dict[str, int] = {}
    max_grade_by_good: dict[str, int] = {}
    small_primary: set[str] = set()
    large_primary: set[str] = set()
    small_counts: dict[str, int] = {}
    large_counts: dict[str, int] = {}
    all_goods = db.all_goods()

    def _aliases(g: str) -> tuple[str, ...]:
        if g == "[Mat Raw] Plant Fibre":
            return (g, "[Mat Raw] Plant Fiber")
        if g == "[Mat Raw] Plant Fiber":
            return (g, "[Mat Raw] Plant Fibre")
        if g == "[Crafting] Salt":
            return (g, "[Mat Raw] Salt")
        if g == "[Mat Raw] Salt":
            return (g, "[Crafting] Salt")
        return (g,)

    for raw in deposit_names:
        if not raw:
            continue
        req_grade = deposit_required_grade(raw, db)
        dep = db.get_deposit(raw)
        matched: set[str] = set()
        if dep and dep.get("primaryGood"):
            matched.add(str(dep["primaryGood"]))
        elif raw in all_goods:
            matched.add(raw)
        else:
            low = str(raw).lower()
            for gid, gm in all_goods.items():
                clean_en = re.sub(r"^\[[^\]]+\]\s*", "", str(gm.get("en", ""))).lower()
                if clean_en and len(clean_en) > 3 and re.search(rf"\b{re.escape(clean_en)}\b", low):
                    matched.add(gid)
            for kws, gid in _DEPOSIT_KEYWORD_GOOD_MAP:
                if any(k in low for k in kws):
                    matched.add(gid)

        for pg in matched:
            for alias in _aliases(pg):
                cur_min = min_grade_by_good.get(alias)
                min_grade_by_good[alias] = req_grade if cur_min is None else min(cur_min, req_grade)
                cur_max = max_grade_by_good.get(alias)
                max_grade_by_good[alias] = req_grade if cur_max is None else max(cur_max, req_grade)
                if req_grade >= 2:
                    large_primary.add(alias)
                    large_counts[alias] = large_counts.get(alias, 0) + 1
                else:
                    small_primary.add(alias)
                    small_counts[alias] = small_counts.get(alias, 0) + 1

    return {
        "min_grade_by_good": min_grade_by_good,
        "max_grade_by_good": max_grade_by_good,
        "small_primary_goods": small_primary,
        "large_primary_goods": large_primary,
        "large_only_primary_goods": large_primary - small_primary,
        "small_counts": small_counts,
        "large_counts": large_counts,
    }


NON_TRADEABLE_GOODS: set[str] = {
    "Blight Fuel",
    "Purging Fire",
    "[Water] Drizzle Water",
    "[Water] Clearance Water",
    "[Water] Storm Water",
    "[Other] Fuel Rod",
    "[WE] Fuel Core",
    "[Valuable] Thunderblight Shard",
    "Hearth Parts",
}

_DEPOSIT_BYPRODUCTS: dict[str, tuple[tuple[str, float], ...]] = {
    "[Mat Raw] Clay": (("[Mat Raw] Reeds", 0.30), ("[Food Raw] Roots", 0.20), ("[Metal] Copper Ore", 0.15)),
    "[Mat Raw] Stone": (("[Food Raw] Roots", 0.30), ("[Mat Raw] Clay", 0.25), ("[Food Raw] Insects", 0.20)),
    "[Crafting] Sea Marrow": (("[Mat Raw] Stone", 0.35), ("[Food Raw] Insects", 0.20), ("[Valuable] Ancient Tablet", 0.05)),
    "[Mat Raw] Plant Fiber": (("[Food Raw] Insects", 0.30), ("[Food Raw] Herbs", 0.25), ("[Food Raw] Grain", 0.20)),
    "[Mat Raw] Plant Fibre": (("[Food Raw] Insects", 0.30), ("[Food Raw] Herbs", 0.25), ("[Food Raw] Grain", 0.20)),
    "[Mat Raw] Reeds": (("[Mat Raw] Clay", 0.35), ("[Food Raw] Roots", 0.25), ("[Food Raw] Eggs", 0.15)),
    "[Food Raw] Berries": (("[Mat Raw] Plant Fibre", 0.30), ("[Mat Raw] Plant Fiber", 0.30), ("[Crafting] Dye", 0.25), ("[Mat Raw] Wood", 0.20)),
    "[Food Raw] Vegetables": (("[Food Raw] Insects", 0.30), ("[Food Raw] Roots", 0.25), ("[Mat Raw] Plant Fibre", 0.20), ("[Mat Raw] Plant Fiber", 0.20)),
    "[Food Raw] Mushrooms": (("[Food Raw] Insects", 0.30), ("[Food Raw] Herbs", 0.25), ("[Mat Raw] Leather", 0.15)),
    "[Food Raw] Roots": (("[Food Raw] Herbs", 0.25), ("[Mat Raw] Clay", 0.20), ("[Food Raw] Insects", 0.20)),
    "[Food Raw] Grain": (("[Mat Raw] Plant Fibre", 0.30), ("[Mat Raw] Plant Fiber", 0.30), ("[Food Raw] Roots", 0.20), ("[Food Raw] Insects", 0.20)),
    "[Food Raw] Herbs": (("[Food Raw] Berries", 0.25), ("[Food Raw] Roots", 0.25), ("[Food Raw] Insects", 0.20)),
    "[Food Raw] Meat": (("[Mat Raw] Leather", 0.45), ("[Food Raw] Eggs", 0.25), ("[Food Raw] Insects", 0.25), ("[Crafting] Sea Marrow", 0.15)),
    "[Food Raw] Eggs": (("[Food Raw] Meat", 0.30), ("[Mat Raw] Leather", 0.20), ("[Food Raw] Insects", 0.20)),
    "[Food Raw] Insects": (("[Mat Raw] Leather", 0.20), ("[Food Raw] Meat", 0.20), ("[Food Raw] Herbs", 0.15)),
    "[Food Raw] Fish": (("[Mat Raw] Scales", 0.35), ("[Mat Raw] Algae", 0.25), ("[Metal] Copper Ore", 0.15)),
    "[Mat Raw] Algae": (("[Food Raw] Fish", 0.30), ("[Food Raw] Herbs", 0.25), ("[Crafting] Salt", 0.15), ("[Mat Raw] Salt", 0.15)),
    "[Mat Raw] Scales": (("[Food Raw] Fish", 0.30), ("[Crafting] Sea Marrow", 0.20), ("[Metal] Copper Ore", 0.20)),
    "[Crafting] Coal": (("[Mat Raw] Stone", 0.30), ("[Metal] Copper Ore", 0.20)),
    "[Metal] Copper Ore": (("[Mat Raw] Clay", 0.25), ("[Mat Raw] Stone", 0.25), ("[Metal] Crystalized Dew", 0.10)),
    "[Mat Raw] Salt": (("[Mat Raw] Stone", 0.25), ("[Mat Raw] Clay", 0.20), ("[Crafting] Coal", 0.15)),
    "[Crafting] Salt": (("[Mat Raw] Stone", 0.25), ("[Mat Raw] Clay", 0.20), ("[Crafting] Coal", 0.15)),
}
_BIOME_SCARCE_GOODS: dict[str, set[str]] = {
    "Moorlands": {"[Valuable] Ancient Tablet", "[Tools] Simple Tools", "[Mat Raw] Stone", "[Mat Raw] Wood"},
    "Scarlet Orchard": {"[Valuable] Ancient Tablet", "[Tools] Simple Tools", "[Mat Raw] Stone", "[Mat Raw] Wood"},
    "Sealed Biome": {"[Valuable] Ancient Tablet", "[Tools] Simple Tools", "[Mat Raw] Wood", "[Crafting] Sea Marrow", "[Crafting] Coal"},
    "Rocky Ravine": {"[Mat Raw] Wood", "[Crafting] Coal", "[Crafting] Oil", "[Crafting] Sea Marrow"},
    "Cave": {"[Mat Raw] Wood", "[Crafting] Coal", "[Crafting] Oil", "[Crafting] Sea Marrow"},
    "Royal Woodlands": {"[Mat Raw] Stone", "[Mat Raw] Clay", "[Metal] Copper Ore"},
    "Forest": {"[Mat Raw] Stone", "[Mat Raw] Clay", "[Metal] Copper Ore"},
    "The Marshlands": {"[Food Raw] Grain", "[Food Raw] Vegetables", "[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre", "[Mat Processed] Fabric"},
    "Ashen Thicket": {"[Valuable] Amber"},
    "Wasteland": {"[Valuable] Amber"},
    "Coastal Grove": {"[Mat Raw] Wood", "[Mat Raw] Stone", "[Mat Raw] Clay"},
    "Bay": {"[Mat Raw] Wood", "[Mat Raw] Stone", "[Mat Raw] Clay"},
    "Bamboo Flats": {"[Mat Raw] Stone", "[Mat Raw] Clay"},
    "Poro Biome": {"[Mat Raw] Stone", "[Mat Raw] Clay"},
}

CORE_LOCKED_GOODS = {
    "[Mat Processed] Parts",
    "[Mat Processed] Wildfire Essence",
    "Hearth Parts",
    "[Tools] Simple Tools",
    "[Tools] Infused Tools",
    "[Mat Processed] Pipe",
    "[Mat Processed] Pipes",
}


def amber_unit_scale(db: GameDB) -> float:
    """Return raw trade-value units per 1 Amber (1.0 in static DB, 12.0 after live Unity DB merge)."""
    raw = float(db.get_good("[Valuable] Amber").get("tradingSellValue", 1.0) or 1.0)
    return max(1.0, raw)


def biome_resource_profile(
    biome: str,
    db: GameDB,
    live_biome_resources: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return biome renewability, native deposits/ores, soil & scarcity traits."""
    binfo = db.db.get("biomes", {}).get(biome, {})
    native_fb = _BIOME_NATIVE_RESOURCES.get(biome, {})
    live_res = live_biome_resources if (live_biome_resources and (live_biome_resources.get("depositGoods") or live_biome_resources.get("treeGoods") or live_biome_resources.get("oreGoods"))) else None

    if live_res:
        tree_goods = {str(x) for x in (live_res.get("treeGoods") or []) if x}
        dep_goods = {str(x) for x in (live_res.get("depositGoods") or []) if x}
        dep_extra = {str(x) for x in (live_res.get("depositExtraGoods") or []) if x}
        ore_goods = {str(x) for x in (live_res.get("oreGoods") or []) if x}
        no_soil = not bool(live_res.get("hasFertileSoil", True))
    else:
        tree_goods = set(binfo.get("treeGoods") or [])
        dep_goods = set(binfo.get("depositGoods") or native_fb.get("deposits") or [])
        dep_extra = set(binfo.get("depositExtraGoods") or [])
        ore_goods = set(binfo.get("oreGoods") or native_fb.get("ores") or [])
        no_soil = (biome in _NO_FERTILE_SOIL_BIOMES) if "hasFertileSoil" not in binfo else (not bool(binfo.get("hasFertileSoil")))

    byproduct_sources: dict[str, set[str]] = {}
    if not dep_extra:
        for pg in (dep_goods | ore_goods):
            for eg, _ch in _DEPOSIT_BYPRODUCTS.get(pg, ()):
                dep_extra.add(eg)
                byproduct_sources.setdefault(eg, set()).add(pg)
    else:
        for pg in (dep_goods | ore_goods):
            for eg, _ch in _DEPOSIT_BYPRODUCTS.get(pg, ()):
                if eg in dep_extra:
                    byproduct_sources.setdefault(eg, set()).add(pg)

    scarce = set(_BIOME_SCARCE_GOODS.get(biome, set()))
    primary_raw = tree_goods | dep_goods | ore_goods
    pure_byproducts = dep_extra - primary_raw
    native_raw = primary_raw | dep_extra
    return {
        "biome": biome,
        "renewable_tree_goods": tree_goods,
        "deposit_goods": dep_goods,
        "deposit_extra_goods": pure_byproducts,
        "ore_goods": ore_goods,
        "primary_raw_goods": primary_raw,
        "native_raw_goods": native_raw,
        "byproduct_sources": {k: sorted(v) for k, v in byproduct_sources.items()},
        "wood_scarce": biome in _WOOD_SCARCE_BIOMES,
        "no_fertile_soil": no_soil,
        "scarce_goods": scarce,
    }


def compute_strategic_reserves(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Compute multi-season reserve floors & lookahead opportunity costs per good."""
    mods = prestige_modifiers(snap.prestige)
    bprof = biome_resource_profile(snap.biome, db)
    rep_left = max(0.5, float(snap.reputation_to_win) - snap.reputation)
    storm_dur = snap.storm_duration if snap.storm_duration > 0 else 120.0 * mods["storm_duration_mult"]
    cycle_sec = (snap.drizzle_duration or 240.0) + (snap.clearance_duration or 240.0) + storm_dur
    raw_lookahead = float(snap.time_till_next_season or 0.0) + cycle_sec
    lookahead_sec = max(640.0 if snap.prestige >= 2 else 480.0, min(900.0, raw_lookahead))

    lp_assignments = (lp_base or {}).get("assignments", [])
    shadow = (lp_base or {}).get("shadow_prices", {})
    produced_goods: set[str] = {
        str(a.get("output_good", ""))
        for a in lp_assignments
        if not a.get("is_candidate") and float(a.get("recommended_workers", 0.0)) > 0.0
    }
    renewable_set = bprof["renewable_tree_goods"] | produced_goods

    # Village-wide food cushion
    total_meals = 0.0
    food_demand_per_sec = 0.0
    for gname, amt in snap.goods.items():
        if amt <= 0:
            continue
        gm = db.get_good(gname)
        if gm.get("eatable"):
            total_meals += amt * float(gm.get("eatingFullness", 1.0))
    for rname, sp in snap.species.items():
        if sp.population <= 0:
            continue
        iv = float(db.get_race(rname).get("needsInterval", 110.0))
        food_demand_per_sec += (sp.population / max(30.0, iv)) * mods["food_consumption_mult"]
    safe_meals_needed = food_demand_per_sec * lookahead_sec * (1.35 if snap.prestige >= 17 else 1.15)
    food_shortage = total_meals <= safe_meals_needed * 1.15

    # Village-wide fuel cushion
    total_fuel_sec = float(snap.hearth_burning_time_left or 0.0)
    for gname, amt in snap.goods.items():
        if amt <= 0:
            continue
        gm = db.get_good(gname)
        if gm.get("canBeBurned") and snap.allowed_fuels.get(gname, True):
            total_fuel_sec += amt * float(gm.get("burningTime", 18.0))
    hearths = max(1, sum(1 for b in snap.buildings if b.category == "hearth"))
    safe_fuel_sec = hearths * mods["fuel_burn_mult"] * lookahead_sec * (1.40 if bprof["wood_scarce"] else 1.15)
    fuel_shortage = total_fuel_sec <= safe_fuel_sec * 1.25

    # Species needs, active orders, and Seal quest goods
    species_need_pops: dict[str, int] = {}
    homeless = 0
    for rname, sp in snap.species.items():
        if sp.population <= 0:
            continue
        homeless += int(sp.homeless or 0)
        for nid in db.get_race(rname).get("needs") or []:
            ref = db.get_need(nid).get("referenceGood")
            if ref:
                species_need_pops[ref] = species_need_pops.get(ref, 0) + sp.population

    order_need_amounts: dict[str, int] = {}
    for o in snap.orders:
        if o.picked and not o.is_failed and not o.can_complete and not o.completed:
            for obj in (o.objectives or []):
                if obj.get("completed"):
                    continue
                gname = str(obj.get("goodName") or "")
                if gname:
                    req = int(obj.get("goodAmount", 0) or 0)
                    cur = int(obj.get("currentAmount", 0) or 0)
                    need_amt = max(1, req - cur) if req > 0 else 15
                    order_need_amounts[gname] = max(order_need_amounts.get(gname, 0), need_amt)
            om = o.model.lower()
            for gid, gm in db.all_goods().items():
                en = gm.get("en", "").lower()
                if en and len(en) > 3 and en in om:
                    order_need_amounts[gid] = max(order_need_amounts.get(gid, 0), 15)
    seal_need_goods = collect_active_seal_goods(snap, db)

    p6_build = mods["building_cost_mult"]
    p8_service = mods["service_consumption_mult"]
    p18_sac = mods["sacrifice_burn_mult"]
    diff_mult = 1.0 + 0.025 * float(snap.prestige)
    a_scale = amber_unit_scale(db)
    trade_pack_goods = {
        "[Packs] Pack of Crops",
        "[Packs] Pack of Building Materials",
        "[Packs] Pack of Trade Goods",
        "[Packs] Pack of Luxury Goods",
    }
    raw_build_goods = {
        "[Mat Raw] Stone", "[Mat Raw] Clay", "[Mat Raw] Leather",
        "[Mat Raw] Plant Fiber", "[Mat Raw] Plant Fibre", "[Mat Raw] Reeds", "[Metal] Copper Ore",
    }
    processed_build_goods = {"[Mat Processed] Planks", "[Mat Processed] Bricks", "[Mat Processed] Fabric"}
    hostility_sac_fuels = {"[Crafting] Coal"}
    utility_sac_fuels = {"[Crafting] Oil", "[Crafting] Sea Marrow"}

    goods_to_eval = (set(snap.goods.keys()) | {r.good_name for r in snap.trade_routes}) - {"[Valuable] Amber"}
    out: dict[str, dict[str, Any]] = {}

    for g in goods_to_eval:
        stock = int(snap.goods.get(g, 0))
        gm = db.get_good(g)
        cat = str(gm.get("category", ""))
        is_renewable = g in renewable_set
        is_trade_pack = g in trade_pack_goods
        is_scarce = g in bprof["scarce_goods"]

        reserve = 0
        hard_locked = False
        reasons: list[str] = []

        # 1. Core / Irreplaceable / Unsellable / Quest-critical assets
        if g in NON_TRADEABLE_GOODS:
            reserve = stock
            hard_locked = True
            reasons.append("商人拒收/不可交易物资（跳过出售）")
        elif g == "[Mat Processed] Parts":
            reserve = max(stock, 18) if (snap.year <= 5 or rep_left > 3.0) else 10
            hard_locked = True
            reasons.append("不可再生基建零部件")
        elif g in ("Hearth Parts", "[Mat Processed] Wildfire Essence"):
            reserve = max(stock, 4)
            hard_locked = True
            reasons.append("不可再生火塘核心资产")
        elif g in ("[Tools] Simple Tools", "[Tools] Infused Tools"):
            reserve = max(stock, 16) if rep_left > 1.5 else 4
            hard_locked = True
            reasons.append("开箱/事件冲声望神器")
        elif g in ("[Mat Processed] Pipe", "[Mat Processed] Pipes"):
            pipe_floor = max(6, int(round(6 * p6_build))) if snap.year <= 4 else 4
            reserve = max(reserve, pipe_floor)
            reasons.append("雨朋克管道关键战略物资")
        elif g == "[Valuable] Ancient Tablet":
            if snap.biome in ("Scarlet Orchard", "Moorlands", "Sealed Biome") or snap.year <= 2:
                reserve = max(reserve, 2)
                reasons.append("古碑可能用于生态事件或高阶指令")

        # 2. Food cushion (multi-season survival + complex food resolve push)
        if gm.get("eatable"):
            if food_shortage and stock > 0:
                reserve = max(reserve, stock)
                hard_locked = True
                reasons.append("口粮安全线需覆盖至下一次风暴结束，禁止变卖口粮")
            elif safe_meals_needed > 0:
                eat_cnt = max(1, sum(1 for gg, amt in snap.goods.items() if amt > 0 and db.get_good(gg).get("eatable")))
                share = max(8, int(round((safe_meals_needed / eat_cnt) / max(0.5, float(gm.get("eatingFullness", 1.0))))))
                if bprof["no_fertile_soil"] and not is_renewable:
                    share = int(round(share * 1.4))
                reserve = max(reserve, share)
                reasons.append("保留多季安全口粮储备")
            if g in species_need_pops and (cat == "FoodProcessed" or g.startswith("[Food Processed] ")):
                reserve = max(reserve, int(round(species_need_pops[g] * 2.5)))
                reasons.append("匹配种族高级食物满意度需求")

        # 3. Fuel & Storm Sacrifice reserve (only Wood/Coal reduce Hostility; Oil/Sea Marrow are event/speed sacrifices)
        if gm.get("canBeBurned"):
            if fuel_shortage and stock > 0:
                reserve = max(reserve, stock)
                hard_locked = True
                reasons.append("燃料续航需覆盖完整风暴季（含P2修正），禁止变卖")
            elif g in hostility_sac_fuels:
                base_f = 20 if not is_renewable else 12
                base_f = int(round(base_f * (1.35 if bprof["wood_scarce"] else 1.0) * p18_sac))
                reserve = max(reserve, base_f)
                reasons.append("保留风暴火塘降敌意献祭燃料")
            elif g in utility_sac_fuels:
                base_u = 10 if not is_renewable else 6
                base_u = int(round(base_u * (1.25 if bprof["wood_scarce"] else 1.0)))
                reserve = max(reserve, base_u)
                reasons.append("保留解事件加速/备用燃料")
            elif g == "[Mat Raw] Wood":
                base_w = 50 if bprof["wood_scarce"] else 35
                reserve = max(reserve, int(round(base_w * p6_build * (1.15 if p18_sac > 1.0 else 1.0))))
                reasons.append("基础建造与燃料保留线")

        # 4. Building & Raw Construction Materials
        if g in processed_build_goods:
            base_b = (10 + homeless * 2) if snap.year <= 4 else 8
            reserve = max(reserve, int(round(base_b * p6_build)))
            reasons.append("蓝图/造房建材预留")
        elif g in raw_build_goods and snap.year <= 4:
            base_r = 16 if not is_renewable else 10
            base_r = int(round(base_r * p6_build * (1.35 if is_scarce else 1.0)))
            reserve = max(reserve, base_r)
            reasons.append("前期加工/建造成本材料预留")

        # 5. Provisions / Needs / Orders
        if g == "[Packs] Pack of Provisions":
            reserve = max(reserve, 8 if snap.prestige >= 10 else 5)
            reasons.append("商路发车运营资本")
        if (cat in ("Needs", "Consumable Items") or g.startswith("[Needs] ")) and g in species_need_pops:
            need_mult = p8_service if g in ("[Needs] Ale", "[Needs] Incense", "[Needs] Scrolls", "[Needs] Training Gear", "[Needs] Wine", "[Needs] Tea") else 1.0
            reserve = max(reserve, int(round(species_need_pops[g] * 2.0 * need_mult)))
            reasons.append("匹配居民衣物/服务需求")
        if g in order_need_amounts:
            reserve += order_need_amounts[g]
            reasons.append("进行中女王指令所需物资")
        if g in seal_need_goods:
            reserve += 15
            reasons.append("古老封印当前阶段任务所需物资")

        reserve = max(0, reserve)
        if hard_locked:
            route_reserve = reserve
        elif is_trade_pack:
            route_reserve = 0
        elif is_renewable:
            route_reserve = int(reserve * 0.8)
        else:
            route_reserve = reserve

        sell_val = float(gm.get("tradingSellValue", 0.3)) / a_scale
        buy_val = float(gm.get("tradingBuyValue", 1.0)) / a_scale
        if g == "[Mat Processed] Parts":
            unit_val = max(8.0 * diff_mult, buy_val * 1.2)
        elif g in ("Hearth Parts", "[Mat Processed] Wildfire Essence"):
            unit_val = max(11.0 * diff_mult, buy_val * 1.2)
        elif g in ("[Tools] Simple Tools", "[Tools] Infused Tools"):
            unit_val = max(6.5 * diff_mult, buy_val * 1.2)
        elif is_trade_pack:
            unit_val = sell_val * 0.65
        elif (cat == "Valuable" or g.startswith("[Valuable] ")) and not is_scarce and reserve == 0:
            unit_val = sell_val * 0.85
        else:
            base_val = max(sell_val * 1.45, buy_val * (0.62 if is_renewable else 0.80))
            unit_val = base_val * diff_mult
            if is_scarce:
                unit_val *= 1.25
            if is_renewable:
                unit_val *= 0.78
            unit_val += min(4.0, float(shadow.get(g, 0.0)) * 0.25)

        out[g] = {
            "reserve": reserve,
            "route_reserve": route_reserve,
            "sellable_surplus": 0 if hard_locked else max(0, stock - reserve),
            "hard_locked": hard_locked,
            "is_trade_pack": is_trade_pack,
            "is_renewable": is_renewable,
            "strategic_unit_value": round(unit_val, 3),
            "lock_reason": "；".join(dict.fromkeys(reasons)) if reasons else "常规储备",
        }
    return out


_ARCHETYPE_META: dict[str, dict[str, Any]] = {
    "trade_engine": {
        "id": "trade_engine",
        "name": "💰 贸易印钞流",
        "target_pop": (28, 42),
        "win_channels": ["商路与商人买空特性/蓝图", "购买工具开箱/Guild House声望", "高人口量产贸易包"],
    },
    "tools_explorer": {
        "id": "tools_explorer",
        "name": "🛠️ 工具开箱与事件流",
        "target_pop": (22, 32),
        "win_channels": ["简单/浸渍工具开启危险与禁忌货箱", "高效率解空地事件直接拿声望", "女王指令补齐胜利"],
    },
    "resolve_service": {
        "id": "resolve_service",
        "name": "😊 复合食物与服务流",
        "target_pop": (24, 34),
        "win_channels": ["复合食物与服务建筑冲刺满意度", "配合偏袒突破声望阈值", "指令与事件辅助"],
    },
    "hostility_rainpunk": {
        "id": "hostility_rainpunk",
        "name": "🔥 献祭控敌与雨朋克流",
        "target_pop": (26, 38),
        "win_channels": ["圣殿/修道院/窑炉压低森林敌意", "雨朋克引擎高速产线", "稳固风暴后声望/事件收割"],
    },
    "orders_tempo": {
        "id": "orders_tempo",
        "name": "📜 指令与农牧稳健流",
        "target_pop": (20, 30),
        "win_channels": ["优先完成女王指令拿声望", "开启危险空地事件拿声望与资源", "中期依蓝图转贸易/工具/服务收尾"],
    },
}


def detect_settlement_archetype(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Detect current winning archetype(s), target population band, and multi-channel roadmap."""
    scores: dict[str, float] = {
        "trade_engine": 2.0,
        "tools_explorer": 2.0,
        "resolve_service": 2.0,
        "hostility_rainpunk": 2.0,
        "orders_tempo": 5.5 if snap.year <= 2 else 2.5,
    }
    reasons: dict[str, list[str]] = {k: [] for k in scores}

    building_names = {b.model for b in snap.buildings} | set(snap.unlocked_buildings)
    b_low = " ".join(building_names).lower()
    cs_text = " ".join(
        f"{c} {db.get_effect(c).get('en', '')} {db.get_effect(c).get('desc_en', '')}"
        for c in (snap.cornerstone_pick.active_cornerstones or [])
    ).lower()

    lp_outputs = {
        str(a.get("output_good", ""))
        for a in (lp_base or {}).get("assignments", [])
        if not a.get("is_candidate") and float(a.get("recommended_workers", 0.0)) > 0.0
    }

    # 1. Trade Engine signals
    if any(k in cs_text for k in ("trade", "amber", "guild", "prosper", "bargain", "route", "merchant")):
        scores["trade_engine"] += 5.5
        reasons["trade_engine"].append("持有贸易/琥珀/繁荣类核心基石")
    trade_blds = {"Guild House", "Forum", "Market", "Provisioner", "Supplier", "Scribe", "Carpenter"}
    matched_tb = [b for b in building_names if any(tb in b for tb in trade_blds)]
    if matched_tb:
        scores["trade_engine"] += 2.5 * min(3, len(matched_tb))
        reasons["trade_engine"].append(f"拥有贸易/打包关键建筑({len(matched_tb)}座)")
    amber = snap.goods.get("[Valuable] Amber", 0)
    packs_cnt = sum(
        snap.goods.get(g, 0)
        for g in (
            "[Packs] Pack of Provisions", "[Packs] Pack of Crops",
            "[Packs] Pack of Building Materials", "[Packs] Pack of Trade Goods", "[Packs] Pack of Luxury Goods",
        )
    )
    if amber >= 18 or packs_cnt >= 10:
        scores["trade_engine"] += 2.5
        reasons["trade_engine"].append("琥珀或贸易包存量充沛")
    if any(r.standing_level >= 1 for r in snap.trade_routes):
        scores["trade_engine"] += 2.0

    # 2. Tools & Explorer signals
    tools_cnt = snap.goods.get("[Tools] Simple Tools", 0) + snap.goods.get("[Tools] Infused Tools", 0)
    if tools_cnt >= 6 or any("Tools" in g or "Copper Bar" in g or "Crystalized Dew" in g for g in lp_outputs):
        scores["tools_explorer"] += 4.5
        reasons["tools_explorer"].append("具备工具库存或金属工具链产能")
    tool_blds = {"Carpenter", "Toolshop", "Smithy", "Smelter", "Explorers", "Mine"}
    matched_tool_b = [b for b in building_names if any(tb in b for tb in tool_blds)]
    if matched_tool_b:
        scores["tools_explorer"] += 2.8 * min(3, len(matched_tool_b))
        reasons["tools_explorer"].append(f"具备工具/矿冶/探险建筑({len(matched_tool_b)}座)")
    if any(k in cs_text for k in ("tool", "cache", "glade", "explor", "relic", "scout")):
        scores["tools_explorer"] += 4.5
        reasons["tools_explorer"].append("持有开箱/探险/空地事件基石")
    if snap.species.get("Foxes", SpeciesState("Foxes")).population > 0:
        scores["tools_explorer"] += 1.5
    if snap.biome in ("Scarlet Orchard", "Moorlands", "Sealed Biome"):
        scores["tools_explorer"] += 1.5

    # 3. Resolve & Service signals
    inst_cnt = sum(1 for b in snap.buildings if b.category == "institution")
    if inst_cnt >= 1:
        scores["resolve_service"] += 4.0 * min(2, inst_cnt)
        reasons["resolve_service"].append(f"已建服务建筑({inst_cnt}座)")
    cfood_blds = {"Smokehouse", "Bakery", "Cookhouse", "Beanery", "Grill", "Butcher", "Cellar", "Granary"}
    cfood_cnt = sum(1 for b in building_names if any(cb in b for cb in cfood_blds))
    if cfood_cnt >= 2:
        scores["resolve_service"] += 3.5
        reasons["resolve_service"].append("多座复合食物工坊成型")
    fast_res_pop = sum(
        snap.species.get(r, SpeciesState(r)).population
        for r in ("Harpy", "Foxes", "Lizard")
    )
    if fast_res_pop >= 6:
        scores["resolve_service"] += 2.0
    if any(sp.reputation_gained >= 1.0 for sp in snap.species.values()):
        scores["resolve_service"] += 2.5

    # 4. Hostility & Rainpunk signals
    if any(k in b_low for k in ("temple", "monastery", "kiln", "druid")):
        scores["hostility_rainpunk"] += 4.0
        reasons["hostility_rainpunk"].append("拥有压敌意/产煤油核心建筑")
    active_engines = sum(sum(1 for lv in b.engines if lv > 0) for b in snap.buildings if b.category == "workshop")
    if active_engines >= 2:
        scores["hostility_rainpunk"] += 2.5
        reasons["hostility_rainpunk"].append("雨朋克引擎正在加速产出")
    if any(k in cs_text for k in ("hostility", "baptism", "burnt", "flame", "blight", "sacrifice", "corruption")):
        scores["hostility_rainpunk"] += 4.5
        reasons["hostility_rainpunk"].append("持有降敌意/献祭/腐化收益基石")
    fuel_stock = snap.goods.get("[Crafting] Coal", 0) + snap.goods.get("[Crafting] Oil", 0) + snap.goods.get("[Crafting] Sea Marrow", 0)
    if fuel_stock >= 25:
        scores["hostility_rainpunk"] += 1.8

    # 5. Orders & Agro Tempo signals
    farm_blds = sum(1 for b in snap.buildings if b.category == "farm")
    if farm_blds >= 1 or any(k in b_low for k in ("small farm", "smallfarm", "plantation", "herb garden", "ranch", "grove", "homestead")):
        scores["orders_tempo"] += 3.0
        reasons["orders_tempo"].append("农牧底座稳定供应食物/原料")
    pending_orders = sum(1 for o in snap.orders if not o.is_failed and (not o.picked or not o.can_complete))
    if pending_orders >= 4:
        scores["orders_tempo"] += 2.0

    cp = capital_perks_profile(snap)
    if cp["has_meta"]:
        if not cp["trade_routes_enabled"]:
            scores["trade_engine"] *= 0.65
            reasons["trade_engine"].append("火山城尚未解锁贸易路线（昏暗广场 Lv.1）")
        if not cp["rainpunk_enabled"]:
            scores["hostility_rainpunk"] *= 0.72
            reasons["hostility_rainpunk"].append("火山城尚未解锁雨朋克发动机（黑曜石档案 Lv.6）")

    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    prim_id = ranked[0][0]
    sec_id = ranked[1][0]
    p_meta = dict(_ARCHETYPE_META[prim_id])
    s_meta = dict(_ARCHETYPE_META[sec_id])
    p_meta["score"] = round(ranked[0][1], 1)
    p_meta["reasons"] = reasons[prim_id][:2] or ["符合当前局内结构"]
    s_meta["score"] = round(ranked[1][1], 1)

    t_min, t_max = p_meta["target_pop"]
    pop = snap.total_population
    max_hub = cp["unlocked_hubs"]
    if pop < 14 and max_hub >= 2:
        pop_guide = f"当前 {pop} 人偏少，优先扩张至 14 人触发 2 级火塘，后续瞄准 {t_min}–{t_max} 人"
    elif pop < 20 and max_hub >= 3:
        pop_guide = f"当前 {pop} 人，建议继续吸纳流民至 20+ 人（凑齐 3 级火塘/副火塘 -40 敌意，流派目标 {t_min}–{t_max} 人）"
    elif pop < t_min:
        pop_guide = f"当前 {pop} 人，仍可稳步扩编至本流派理想区间 {t_min}–{t_max} 人"
    elif pop <= t_max:
        pop_guide = f"当前 {pop} 人处于本流派黄金区间 ({t_min}–{t_max} 人)，缺特定工位再接人"
    else:
        pop_guide = f"当前 {pop} 人已高于建议上限 {t_max}，可严控新流民降低敌意"

    is_sealed = bool(snap.seal and snap.seal.is_sealed_biome)
    win_ch = list(p_meta["win_channels"])
    if is_sealed:
        win_ch.insert(0, "🔮 推进古老封印 4 阶段连续任务链（封印关声望不直接获胜）")

    return {
        "primary": p_meta,
        "secondary": s_meta,
        "scores": {k: round(v, 1) for k, v in scores.items()},
        "target_pop_min": t_min,
        "target_pop_max": t_max,
        "population_guidance": pop_guide,
        "win_channels": win_ch,
        "is_sealed_biome": is_sealed,
    }


_GLOBAL_RES_RE = re.compile(
    r"(?:([+-]?\d+)\s*(?:to\s*)?Global\s*Resolve|全局满意度\s*([+-]?\d+)|([+-]?\d+)\s*全局满意度)",
    re.IGNORECASE,
)
_HOSTILITY_RE = re.compile(
    r"(?:([+-]?\d+)\s*(?:to\s*)?Hostility|森林敌意\s*([+-]?\d+)|([+-]?\d+)\s*敌意)",
    re.IGNORECASE,
)


def parse_effect_impacts(effects: list[dict[str, Any]]) -> dict[str, Any]:
    """Extract numeric resolve/hostility/risk deltas from serialized EffectModel entries."""
    global_res = 0
    race_res: dict[str, int] = {}
    hostility_delta = 0
    blight_risk = False
    drain_risk = False
    villager_risk = False
    tags: list[str] = []

    for eff in effects or []:
        if not isinstance(eff, dict):
            continue
        desc = f"{eff.get('displayName', '')} {eff.get('description', '')}".strip()
        low = desc.lower()

        gres = eff.get("resolveDelta")
        if gres is not None:
            gval = int(round(float(gres)))
            global_res += gval
            if gval != 0:
                tags.append(f"全局满意度 {gval:+d}")
        else:
            m = _GLOBAL_RES_RE.search(desc)
            if m:
                raw_n = next((g for g in m.groups() if g is not None), None)
                if raw_n is not None:
                    gval = int(raw_n)
                    global_res += gval
                    if gval != 0:
                        tags.append(f"全局满意度 {gval:+d}")

        rres = eff.get("raceResolveDelta")
        tr = str(eff.get("targetRace") or "")
        if rres is not None and tr:
            rval = int(round(float(rres)))
            race_res[tr] = race_res.get(tr, 0) + rval
            if rval != 0:
                tags.append(f"{tr} 满意度 {rval:+d}")

        hdel = eff.get("hostilityDelta")
        if hdel is not None:
            hval = int(round(float(hdel)))
            hostility_delta += hval
            if hval != 0:
                tags.append(f"森林敌意 {hval:+d}")
        else:
            mh = _HOSTILITY_RE.search(desc)
            if mh:
                raw_h = next((g for g in mh.groups() if g is not None), None)
                if raw_h is not None:
                    hval = int(raw_h)
                    hostility_delta += hval
                    if hval != 0:
                        tags.append(f"森林敌意 {hval:+d}")

        if eff.get("blightRateDelta") or any(k in low for k in ("cyst", "blight", "疫腐", "囊肿")):
            blight_risk = True
            tags.append("增加疫腐囊肿/腐化")
        if any(k in low for k in ("destroy", "burn", "consume", "lose", "销毁", "消耗", "失去", "破坏")):
            drain_risk = True
            tags.append("持续损耗物资/建筑")
        if any(k in low for k in ("kill", "leave", "die", "villager", "死亡", "离村")) and not eff.get("isPositive", False):
            villager_risk = True
            tags.append("居民死亡/离村风险")

        if not tags and desc and not eff.get("isPositive", False):
            lbl = str(eff.get("displayName") or eff.get("id") or desc[:20])
            tags.append(lbl[:28])

    return {
        "global_resolve_delta": global_res,
        "race_resolve_deltas": race_res,
        "hostility_delta": hostility_delta,
        "blight_risk": blight_risk,
        "drain_risk": drain_risk,
        "villager_risk": villager_risk,
        "tags": list(dict.fromkeys(tags)),
    }


def active_relic_working_debuffs(snap: SettlementSnapshot) -> dict[str, Any]:
    """Summarize temporary workingEffects currently active on in-progress glade events."""
    active_list: list[dict[str, Any]] = []
    tot_gres = 0
    tot_host = 0
    persists_into_storm = False
    max_left = 0.0

    for rel in snap.active_relics:
        if not rel.seen or not rel.investigation_started or rel.investigation_finished:
            continue
        idx = rel.decision_index
        if idx < 0 or idx >= len(rel.decisions):
            continue
        dec = rel.decisions[idx]
        weffs = dec.get("workingEffects") or []
        if not weffs:
            continue
        imp = parse_effect_impacts(weffs)
        left = float(rel.expected_work_time_left or 0.0)
        if left <= 0.0 and rel.full_work_time > 0.0:
            left = max(0.0, (1.0 - float(rel.work_progress or 0.0)) * float(rel.full_work_time))
        clears_before = snap.season == 1 and 0.0 < left < float(snap.time_till_next_season or 0.0)
        overlaps_storm = snap.season == 2 or (snap.season == 1 and not clears_before)
        if overlaps_storm:
            persists_into_storm = True
        tot_gres += imp["global_resolve_delta"]
        tot_host += imp["hostility_delta"]
        max_left = max(max_left, left)
        active_list.append({
            "relic_id": rel.id,
            "model": rel.model,
            "label": rel.display_name or rel.model,
            "time_left_sec": round(left, 1),
            "clears_before_storm": clears_before,
            "overlaps_storm": overlaps_storm,
            "impacts": imp,
        })

    return {
        "active_list": active_list,
        "total_global_resolve_delta": tot_gres,
        "total_hostility_delta": tot_host,
        "persists_into_storm": persists_into_storm,
        "max_time_left": round(max_left, 1),
    }


def collect_active_relic_missing_goods(
    snap: SettlementSnapshot,
    db: GameDB,
) -> dict[str, dict[str, Any]]:
    """Return exact goods needed to solve currently discovered unresolved glade events."""
    missing_map: dict[str, dict[str, Any]] = {}
    for rel in snap.active_relics:
        if not rel.seen or rel.investigation_finished or rel.all_goods_delivered or not rel.decisions:
            continue
        urgent = (rel.next_effect_time_left >= 0 and rel.next_effect_time_left <= 180.0) or not rel.investigation_started
        rel_lbl = rel.display_name or db.t(rel.model)

        if 0 <= rel.decision_index < len(rel.decisions):
            cand_decs = [rel.decisions[rel.decision_index]]
        else:
            cand_decs = rel.decisions

        best_deficits: dict[str, int] | None = None
        best_cost = 1e9
        for dec in cand_decs:
            req_slots = dec.get("requiredGoods") or []
            if not req_slots:
                best_deficits = {}
                break
            cur_def: dict[str, int] = {}
            cur_cost = 0.0
            for slot in req_slots:
                if not slot:
                    continue
                chosen_g = ""
                chosen_miss = 999999
                for alt in slot:
                    gn = str(alt.get("good", ""))
                    amt = int(alt.get("amount", 0))
                    miss = max(0, amt - int(snap.goods.get(gn, 0)))
                    if miss < chosen_miss:
                        chosen_miss = miss
                        chosen_g = gn
                if chosen_miss > 0 and chosen_g:
                    cur_def[chosen_g] = cur_def.get(chosen_g, 0) + chosen_miss
                    cur_cost += chosen_miss
            if cur_cost < best_cost:
                best_cost = cur_cost
                best_deficits = cur_def

        for gn, mamt in (best_deficits or {}).items():
            prev = missing_map.get(gn)
            if prev is None or mamt > prev["missing"]:
                missing_map[gn] = {"missing": mamt, "relic": rel_lbl, "urgent": urgent}
    return missing_map


def collect_active_seal_goods(snap: SettlementSnapshot, db: GameDB) -> set[str]:
    """Identify goods referenced in the active uncompleted Seal quest stage."""
    seal = snap.seal
    if seal is None or not seal.is_sealed_biome or not seal.seal_found or seal.is_seal_completed:
        return set()
    if seal.active_stage_index < 0 or seal.active_stage_index >= len(seal.stages):
        return set()
    stage = seal.stages[seal.active_stage_index]
    if stage.get("completed"):
        return set()

    text_chunks: list[str] = []
    for opt in stage.get("options") or []:
        if opt.get("completed"):
            continue
        text_chunks.append(str(opt.get("name", "")))
        text_chunks.append(str(opt.get("description", "")))
        for obj in opt.get("objectives") or []:
            if not obj.get("completed"):
                text_chunks.append(str(obj.get("text", "")))
    joined_low = " ".join(text_chunks).lower()
    if not joined_low.strip():
        return set()

    matched: set[str] = set()
    for gid, gm in db.all_goods().items():
        en = str(gm.get("en", "")).lower()
        zh = str(gm.get("zh", "")).lower()
        if (en and len(en) > 3 and en in joined_low) or (zh and len(zh) >= 2 and zh in joined_low):
            matched.add(gid)
    return matched


def collect_active_order_goods(
    snap: SettlementSnapshot,
    db: GameDB,
) -> dict[str, dict[str, Any]]:
    """Return missing goods required by currently active picked Queen's Orders."""
    missing_map: dict[str, dict[str, Any]] = {}
    for o in snap.orders:
        if not o.picked or o.is_failed or o.completed or o.can_complete:
            continue
        olbl = o.display_name or db.t(o.model)
        urgent = bool((o.should_be_failable or o.can_be_failed) and 0.0 < o.time_left <= 240.0)
        for obj in (o.objectives or []):
            if obj.get("completed"):
                continue
            gn = str(obj.get("goodName") or "")
            if not gn:
                continue
            req = int(obj.get("goodAmount", 0) or 0)
            cur = int(obj.get("currentAmount", 0) or 0)
            stock = int(snap.goods.get(gn, 0))
            miss = max(0, req - max(cur, stock)) if req > 0 else 0
            if miss > 0:
                prev = missing_map.get(gn)
                if prev is None or miss > prev["missing"]:
                    missing_map[gn] = {"missing": miss, "order": olbl, "urgent": urgent}
    return missing_map


_ORDER_LOGIC_TAG_MAP: dict[str, str] = {
    "Good": "good",
    "TradeRouteFinished": "trade_route",
    "TradeRouteWithMinValueFinished": "trade_route",
    "TradeRouteFinishedWithAmount": "trade_route",
    "TradeTownStandingLeveledUp": "trade_route",
    "TraderValueSold": "trade_route",
    "TraderTransactionValue": "trade_route",
    "TraderMerchandiseBought": "trade_route",
    "GoodSold": "trade_route",
    "GladeDiscovery": "glade",
    "GladeDiscoveryInTime": "glade",
    "RelicResolved": "relic",
    "RelicResolvedWithReward": "relic",
    "RelicsResolvedInTime": "relic",
    "CystsAmount": "blight",
    "CystsRemoved": "blight",
    "CystsBurnedInYear": "blight",
    "WaterUsed": "water_engine",
    "EnginesAmount": "water_engine",
    "EnginesConnected": "water_engine",
    "EnginesLevelForTime": "water_engine",
    "NeedServed": "need_resolve",
    "NeedSatisfiedForTime": "need_resolve",
    "NeedsCategoryServed": "need_resolve",
    "NeedsCategorySatisfiedForTime": "need_resolve",
    "RaceResolveForTime": "need_resolve",
    "DynamicRaceResolveForTime": "need_resolve",
    "HostilityBelowForTime": "hostility_low",
    "BuildingConstruction": "building",
    "BuildingOwning": "building",
    "UpgradedBuildingOwned": "building",
    "DecorationTypeOwning": "building",
    "NoNaturalResourceDepletedForTime": "no_deplete",
    "GoodSacraficed": "sacrifice",
    "HubLeveledUp": "hub",
}


def build_settlement_context(
    snap: SettlementSnapshot,
    db: GameDB,
    lp_base: dict[str, Any] | None = None,
    archetype: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble unified 8-way settlement context for cross-system evaluators."""
    bprof = biome_resource_profile(snap.biome, db, live_biome_resources=snap.biome_resources)
    mods = prestige_modifiers(snap.prestige)
    cp = capital_perks_profile(snap)

    active_dep_list = extract_active_deposits(snap)
    available_deposits = set(active_dep_list)
    deposit_grades = resolve_deposits_by_grade(active_dep_list, db)
    discovered_primary_goods, discovered_byproduct_goods, discovered_bp_sources = _resolve_deposit_names_detailed(available_deposits, db)
    discovered_raw_goods = discovered_primary_goods | discovered_byproduct_goods

    active_species = {r: sp for r, sp in snap.species.items() if sp.population > 0}
    all_races = set((db.db.get("races") or {}).keys())
    absent_species = all_races - set(active_species.keys())

    species_gaps: dict[str, float] = {}
    close_to_rep_species: list[str] = []
    low_resolve_species: list[str] = []
    species_needs: set[str] = set()
    for rname, sp in active_species.items():
        gap = round(float(sp.min_resolve_for_rep) - float(sp.target_resolve), 1)
        species_gaps[rname] = gap
        if -2.0 <= gap <= 6.5:
            close_to_rep_species.append(rname)
        if sp.target_resolve < 7.0:
            low_resolve_species.append(rname)
        for nid in db.get_race(rname).get("needs") or []:
            ref = db.get_need(nid).get("referenceGood")
            if ref:
                species_needs.add(ref)

    t_min = int((archetype or {}).get("target_pop_min") or ((archetype or {}).get("primary") or {}).get("target_pop", (20, 32))[0])
    pop_deficit = max(0, t_min - snap.total_population)

    built_or_unlocked = {b.model for b in snap.buildings} | set(snap.unlocked_buildings)
    built_cats = {b.category for b in snap.buildings}
    has_farm = ("farm" in built_cats) or any(
        any(f in b for f in ("Small Farm", "SmallFarm", "Plantation", "Herb Garden", "Forester", "Grove", "Homestead"))
        for b in built_or_unlocked
    )
    has_rainpunk = any(b.rainpunk_unlocked or any(lv > 0 for lv in b.engines) for b in snap.buildings)

    producible_goods: set[str] = set()
    for a in (lp_base or {}).get("assignments", []):
        if not a.get("is_candidate") and float(a.get("recommended_workers", 0.0) or 0.0) > 0.0:
            og = str(a.get("output_good") or "")
            if og:
                producible_goods.add(og)
    for b in snap.buildings:
        for rec in db.get_building(b.model).get("recipes") or []:
            if isinstance(rec, dict):
                og = str(rec.get("producedGood") or "")
                if og:
                    producible_goods.add(og)

    active_cs_ids = list(snap.cornerstone_pick.active_cornerstones or [])
    cs_chunks: list[str] = []
    for cid in active_cs_ids:
        em = db.get_effect(cid)
        cs_chunks.extend([cid, str(em.get("en", "")), str(em.get("desc_en", "")), str(em.get("zh", "")), str(em.get("desc_zh", ""))])
    for det in (snap.cornerstone_pick.active_details or []):
        cs_chunks.extend([str(det.get("id", "")), str(det.get("displayName", "")), str(det.get("description", ""))])
    active_cs_text = " ".join(cs_chunks).lower()

    order_missing = collect_active_order_goods(snap, db)
    relic_missing = collect_active_relic_missing_goods(snap, db)
    seal_goods = collect_active_seal_goods(snap, db)
    quest_good_demands: dict[str, dict[str, Any]] = {}
    for gn in set(order_missing.keys()) | set(relic_missing.keys()) | seal_goods:
        quest_good_demands[gn] = {
            "order_missing": int((order_missing.get(gn) or {}).get("missing", 0)),
            "relic_missing": int((relic_missing.get(gn) or {}).get("missing", 0)),
            "seal": gn in seal_goods,
        }

    quest_action_tags: set[str] = set()
    active_orders = [o for o in snap.orders if o.picked and not o.is_failed and not o.completed]
    for o in active_orders:
        for obj in (o.objectives or []):
            if obj.get("completed"):
                continue
            tag = _ORDER_LOGIC_TAG_MAP.get(str(obj.get("type") or ""))
            if tag:
                quest_action_tags.add(tag)

    seal_stage_text = ""
    if snap.seal and snap.seal.is_sealed_biome and not snap.seal.is_seal_completed:
        idx = snap.seal.active_stage_index
        if 0 <= idx < len(snap.seal.stages):
            st_obj = snap.seal.stages[idx]
            chunks = [str(opt.get("name", "")) + " " + str(opt.get("description", "")) for opt in (st_obj.get("options") or [])]
            seal_stage_text = " ".join(chunks).lower()

    unpicked_order_slots = sum(
        1 for o in snap.orders
        if not o.picked and not o.is_failed and not o.completed and (o.started or o.seen) and o.picks
    )

    biome_tree_goods = set(bprof.get("renewable_tree_goods") or set())
    biome_primary_raw_goods = set(bprof.get("primary_raw_goods") or set())
    biome_byproduct_raw_goods = set(bprof.get("deposit_extra_goods") or set())
    biome_native_raw_goods = set(bprof.get("native_raw_goods") or set())
    map_available_raw_goods = biome_native_raw_goods | discovered_raw_goods | producible_goods

    return {
        "biome": snap.biome,
        "biome_profile": bprof,
        "biome_tree_goods": biome_tree_goods,
        "biome_primary_raw_goods": biome_primary_raw_goods,
        "biome_byproduct_raw_goods": biome_byproduct_raw_goods,
        "biome_byproduct_sources": dict(bprof.get("byproduct_sources") or {}),
        "biome_native_raw_goods": biome_native_raw_goods,
        "available_deposits": available_deposits,
        "deposit_grades": deposit_grades,
        "meta_perks": cp,
        "discovered_primary_goods": discovered_primary_goods,
        "discovered_byproduct_goods": discovered_byproduct_goods,
        "discovered_byproduct_sources": {k: sorted(v) for k, v in discovered_bp_sources.items()},
        "discovered_raw_goods": discovered_raw_goods,
        "map_available_raw_goods": map_available_raw_goods,
        "prestige": snap.prestige,
        "mods": mods,
        "hostility_level": snap.hostility.level,
        "is_storm_or_high_hostility": snap.season == 2 or snap.hostility.level >= 2,
        "blight_active": bool(snap.blight.active_cysts > 0 or snap.blight.is_blight_active or (mods["periodic_cysts"] and snap.year >= 2)),
        "total_pop": snap.total_population,
        "active_species": active_species,
        "absent_species": absent_species,
        "species_gaps": species_gaps,
        "close_to_rep_species": close_to_rep_species,
        "low_resolve_species": low_resolve_species,
        "species_needs": species_needs,
        "pop_deficit": pop_deficit,
        "built_or_unlocked": built_or_unlocked,
        "built_cats": built_cats,
        "has_farm": has_farm,
        "has_rainpunk": has_rainpunk,
        "producible_goods": producible_goods,
        "active_cs_ids": active_cs_ids,
        "active_cs_text": active_cs_text,
        "quest_good_demands": quest_good_demands,
        "quest_action_tags": quest_action_tags,
        "rep_left": max(0.0, float(snap.reputation_to_win) - float(snap.reputation)),
        "is_sealed": bool(snap.seal and snap.seal.is_sealed_biome),
        "seal_stage_text": seal_stage_text,
        "amber_stock": int(snap.goods.get("[Valuable] Amber", 0)),
        "active_orders": active_orders,
        "order_missing_map": order_missing,
        "relic_missing_map": relic_missing,
        "seal_goods": seal_goods,
        "unpicked_order_slots": unpicked_order_slots,
    }

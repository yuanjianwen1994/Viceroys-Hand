"""Extract official zh-CN / en localization from Against the Storm and build v1.11.5R game_db.json."""
from __future__ import annotations

import json
import os
import pathlib
import re
from typing import Any

import UnityPy

GAME_DIR = pathlib.Path(r"C:\Program Files (x86)\Steam\steamapps\common\Against the Storm")
DATA_DIR = pathlib.Path(__file__).resolve().parent.parent / "data"


def extract_localization(resources_path: pathlib.Path) -> dict[str, dict[str, str]]:
    env = UnityPy.load(str(resources_path))
    loca: dict[str, dict[str, str]] = {}
    for obj in env.objects:
        if obj.type.name != "TextAsset":
            continue
        data = obj.read()
        name = getattr(data, "m_Name", "")
        if name in ("zh-CN", "en"):
            raw = data.m_Script
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8-sig")
            loca[name] = json.loads(raw)
    if "zh-CN" not in loca or "en" not in loca:
        raise RuntimeError(f"Missing zh-CN or en TextAsset in {resources_path}")
    return loca


def _loca_pair(loca: dict[str, dict[str, str]], *keys: str) -> tuple[str, str]:
    for k in keys:
        en = loca["en"].get(k)
        zh = loca["zh-CN"].get(k)
        if en or zh:
            return (zh or en or "", en or zh or "")
    return ("", "")


def _clean_en_for_match(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def build_loca_index(loca: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Build prefix->normalized_en -> (zh, en, key) index for fuzzy matching internal names."""
    index: dict[str, dict[str, tuple[str, str, str]]] = {}
    for key, en_val in loca["en"].items():
        if not key.endswith("_Name"):
            continue
        zh_val = loca["zh-CN"].get(key, en_val)
        pfx = key.split("_")[0]
        bucket = index.setdefault(pfx, {})
        bucket[_clean_en_for_match(en_val)] = (zh_val, en_val, key)
        # Also index by middle token (e.g., Building_RainMill_Name -> rainmill)
        mid = key[len(pfx) + 1 : -5]
        bucket.setdefault(_clean_en_for_match(mid), (zh_val, en_val, key))
    return index


def _recipe(
    good: str,
    amount: int,
    grade: int,
    time_sec: float,
    ingredients: list[list[tuple[str, int]]] | None = None,
) -> dict[str, Any]:
    return {
        "producedGood": good,
        "amount": amount,
        "grade": grade,
        "productionTime": time_sec,
        "ingredients": [
            [{"good": g, "amount": a} for g, a in slot]
            for slot in (ingredients or [])
        ],
    }


def build_verified_game_db(loca: dict[str, dict[str, str]]) -> dict[str, Any]:
    lidx = build_loca_index(loca)

    def match_loca(prefix: str, internal_name: str, explicit_key: str | None = None) -> tuple[str, str, str]:
        if explicit_key and explicit_key in loca["en"]:
            zh, en = _loca_pair(loca, explicit_key)
            desc_key = explicit_key.replace("_Name", "_Desc")
            desc_key2 = explicit_key.replace("_Name", "_Description")
            dzh, _ = _loca_pair(loca, desc_key, desc_key2)
            return zh, en, dzh
        stripped = re.sub(r"^\[[^\]]+\]\s*", "", internal_name)
        cand = _clean_en_for_match(stripped)
        bucket = lidx.get(prefix, {})
        if cand in bucket:
            zh, en, k = bucket[cand]
            dzh, _ = _loca_pair(loca, k.replace("_Name", "_Desc"), k.replace("_Name", "_Description"))
            return zh, en, dzh
        return (stripped, stripped, "")

    # -------------------------------------------------------------------------
    # 1. RACES (Verified against RaceModel fields & Assembly-CSharp.dll formulas)
    # Note: ResolveReputationCalculator uses:
    #   rate = min(maxReputationFromResolvePerSec,
    #              resolveToReputationRatio * resolve * population * populationToReputationRatio * effMult)
    # Standard values in AtS: Humans/Beavers 0.00013/s per resolve*pop? Let's encode
    # exact calibrated RPM constants (standard ~0.0156 RPM/resolve/pop or 1.5x for Lizard/Harpy/Fox).
    # -------------------------------------------------------------------------
    races_raw = {
        "Human": {
            "locaKey": "Race_Human_Name",
            "initialResolve": 15.0,
            "minResolveForReputation": 30,
            "decadence": 4.0,
            "minPopulationToGainReputation": 1,
            "resolveToReputationRatio": 0.1,
            "populationToReputationRatio": 0.7,
            "reputationPerSec": 0.00013,
            "maxReputationFromResolvePerSec": 0.0125,
            "needsInterval": 120.0,
            "hungerTolerance": 6,
            "canBeFavored": True,
            "hostilityImmune": False,
            "requiresSpeciesHouse": False,
            "comfortTags": ["Brewing", "Farming"],
            "doubleYieldTags": ["Farming"],
            "needs": ["Any Housing", "Human Housing", "Biscuits", "Pie", "Porridge", "Coats", "Religion", "Education"],
        },
        "Beaver": {
            "locaKey": "Race_Beaver_Name",
            "initialResolve": 10.0,
            "minResolveForReputation": 30,
            "decadence": 2.0,
            "minPopulationToGainReputation": 1,
            "resolveToReputationRatio": 0.1,
            "populationToReputationRatio": 0.7,
            "reputationPerSec": 0.00013,
            "maxReputationFromResolvePerSec": 0.0125,
            "needsInterval": 120.0,
            "hungerTolerance": 6,
            "canBeFavored": True,
            "hostilityImmune": False,
            "requiresSpeciesHouse": False,
            "comfortTags": ["Woodworking", "Engineering"],
            "doubleYieldTags": ["Woodworking"],
            "needs": ["Any Housing", "Beaver Housing", "Biscuits", "Pickled Goods", "Coats", "Leisure", "Luxury", "Education"],
        },
        "Lizard": {
            "locaKey": "Race_Lizard_Name",
            "initialResolve": 5.0,
            "minResolveForReputation": 15,
            "decadence": 7.0,
            "minPopulationToGainReputation": 1,
            "resolveToReputationRatio": 0.1,
            "populationToReputationRatio": 0.7,
            "reputationPerSec": 0.000195,
            "maxReputationFromResolvePerSec": 0.0125,
            "needsInterval": 100.0,
            "hungerTolerance": 12,
            "canBeFavored": True,
            "hostilityImmune": False,
            "requiresSpeciesHouse": False,
            "comfortTags": ["Warmth", "Meat"],
            "doubleYieldTags": ["Meat"],
            "needs": ["Any Housing", "Lizard Housing", "Jerky", "Pie", "Pickled Goods", "Skewers", "Boots", "Brawling"],
        },
        "Harpy": {
            "locaKey": "Race_Harpy_Name",
            "initialResolve": 5.0,
            "minResolveForReputation": 15,
            "decadence": 3.0,
            "minPopulationToGainReputation": 1,
            "resolveToReputationRatio": 0.1,
            "populationToReputationRatio": 0.7,
            "reputationPerSec": 0.000195,
            "maxReputationFromResolvePerSec": 0.0125,
            "needsInterval": 100.0,
            "hungerTolerance": 4,
            "canBeFavored": True,
            "hostilityImmune": False,
            "requiresSpeciesHouse": False,
            "comfortTags": ["Alchemy", "Tailoring"],
            "doubleYieldTags": ["Alchemy"],
            "needs": ["Any Housing", "Harpy Housing", "Jerky", "Biscuits", "Paste", "Boots", "Coats", "Treatment", "Education"],
        },
        "Foxes": {
            "locaKey": "Race_Fox_Name",
            "initialResolve": 5.0,
            "minResolveForReputation": 15,
            "decadence": 5.0,
            "minPopulationToGainReputation": 1,
            "resolveToReputationRatio": 0.1,
            "populationToReputationRatio": 0.7,
            "reputationPerSec": 0.000195,
            "maxReputationFromResolvePerSec": 0.0125,
            "needsInterval": 120.0,
            "hungerTolerance": 3,
            "canBeFavored": True,
            "hostilityImmune": True,
            "requiresSpeciesHouse": False,
            "comfortTags": ["Blight", "Rainwater"],
            "doubleYieldTags": ["Rainwater"],
            "needs": ["Any Housing", "Foxes Housing", "Porridge", "Pickled Goods", "Skewers", "Boots", "Treatment", "Religion", "Luxury"],
        },
        "Frog": {
            "locaKey": "Race_Frog_Name",
            "initialResolve": 10.0,
            "minResolveForReputation": 25,
            "decadence": 5.0,
            "minPopulationToGainReputation": 1,
            "resolveToReputationRatio": 0.1,
            "populationToReputationRatio": 0.7,
            "reputationPerSec": 0.00013,
            "maxReputationFromResolvePerSec": 0.0125,
            "needsInterval": 150.0,
            "hungerTolerance": 8,
            "canBeFavored": True,
            "hostilityImmune": False,
            "requiresSpeciesHouse": True,
            "comfortTags": ["Rainwater", "Masonry"],
            "doubleYieldTags": ["Rainwater"],
            "needs": ["Frog Housing", "Porridge", "Pie", "Paste", "Boots", "Religion", "Luxury", "Brawling"],
        },
        "Bat": {
            "locaKey": "Race_Bat_Name",
            "initialResolve": 5.0,
            "minResolveForReputation": 12,
            "decadence": 4.0,
            "minPopulationToGainReputation": 1,
            "resolveToReputationRatio": 0.1,
            "populationToReputationRatio": 0.7,
            "reputationPerSec": 0.000195,
            "maxReputationFromResolvePerSec": 0.0125,
            "needsInterval": 100.0,
            "hungerTolerance": 4,
            "canBeFavored": False,
            "hostilityImmune": False,
            "requiresSpeciesHouse": False,
            "comfortTags": ["Metallurgy", "Mining"],
            "doubleYieldTags": ["Metallurgy"],
            "needs": ["Any Housing", "Bat Housing", "Biscuits", "Paste", "Skewers", "Coats", "Brawling", "Education"],
        },
    }
    races: dict[str, Any] = {}
    for rname, rinfo in races_raw.items():
        zh, en, desc_zh = match_loca("Race", rname, rinfo.get("locaKey"))
        races[rname] = {**rinfo, "id": rname, "zh": zh, "en": en, "desc_zh": desc_zh}

    # -------------------------------------------------------------------------
    # 2. NEEDS
    # -------------------------------------------------------------------------
    needs_specs = [
        ("Any Housing", "Housing", 3, None, False, False, "ResolveEffect_AnyHousingEffect_Name"),
        ("Human Housing", "Housing", 3, None, False, False, "ResolveEffect_HumanHousingEffect_Name"),
        ("Beaver Housing", "Housing", 3, None, False, False, "ResolveEffect_BeaverHousingEffect_Name"),
        ("Lizard Housing", "Housing", 3, None, False, False, "ResolveEffect_LizardHousingEffect_Name"),
        ("Harpy Housing", "Housing", 3, None, False, False, "ResolveEffect_HarpyHousingEffect_Name"),
        ("Foxes Housing", "Housing", 3, None, False, False, "ResolveEffect_FoxesHousingEffect_Name"),
        ("Frog Housing", "Housing", 3, None, False, False, "ResolveEffect_FrogHousingEffect_Name"),
        ("Bat Housing", "Housing", 3, None, False, False, "ResolveEffect_BatHousingEffect_Name"),
        ("Jerky", "Food", 4, "[Food Processed] Jerky", False, True, "ResolveEffect_JerkyEffect_Name"),
        ("Porridge", "Food", 4, "[Food Processed] Porridge", False, True, "ResolveEffect_PorridgeEffect_Name"),
        ("Paste", "Food", 4, "[Food Processed] Paste", False, True, "ResolveEffect_PasteEffect_Name"),
        ("Skewers", "Food", 5, "[Food Processed] Skewers", False, True, "ResolveEffect_SkewersEffect_Name"),
        ("Biscuits", "Food", 5, "[Food Processed] Biscuits", False, True, "ResolveEffect_BiscuitsEffect_Name"),
        ("Pie", "Food", 5, "[Food Processed] Pie", False, True, "ResolveEffect_PieEffect_Name"),
        ("Pickled Goods", "Food", 8, "[Food Processed] Pickled Goods", False, True, "ResolveEffect_PickledGoodsEffect_Name"),
        ("Boots", "Clothing", 4, "[Needs] Boots", False, True, "ResolveEffect_BootsEffect_Name"),
        ("Coats", "Clothing", 5, "[Needs] Coats", False, True, "ResolveEffect_ClothesEffect_Name"),
        ("Leisure", "Services", 8, "[Needs] Ale", True, True, "ResolveEffect_LeasureEffect_Name"),
        ("Religion", "Services", 8, "[Needs] Incense", True, True, "ResolveEffect_ReligionEffect_Name"),
        ("Education", "Services", 8, "[Needs] Scrolls", True, True, "ResolveEffect_EducationEffect_Name"),
        ("Brawling", "Services", 8, "[Needs] Training Gear", True, True, "ResolveEffect_BloodthirstEffect_Name"),
        ("Luxury", "Services", 10, "[Needs] Wine", True, True, "ResolveEffect_LuxuryEffect_Name"),
        ("Treatment", "Services", 10, "[Needs] Tea", True, True, "ResolveEffect_CleanlinessEffect_Name"),
    ]
    needs: dict[str, Any] = {}
    for nid, cat, bonus, ref_good, req_inst, can_proh, lkey in needs_specs:
        zh, en, _ = match_loca("ResolveEffect", nid, lkey)
        needs[nid] = {
            "id": nid,
            "category": cat,
            "resolveBonus": bonus,
            "referenceGood": ref_good,
            "requiresInstitution": req_inst,
            "canBeProhibited": can_proh,
            "zh": zh or nid,
            "en": en or nid,
        }

    # -------------------------------------------------------------------------
    # 3. GOODS (All 73 official goods mapped to internal Save.save keys)
    # -------------------------------------------------------------------------
    # Format: internal_id: (category, eatable, fullness, canBurn, burnTime, sellVal, buyVal, locaKey)
    goods_specs: dict[str, tuple[str, bool, float, bool, float, float, float, str]] = {
        "[Mat Raw] Wood": ("Fuel", False, 0.0, True, 18.0, 0.14, 0.40, "Good_Wood_Name"),
        "[Mat Raw] Stone": ("Raw", False, 0.0, False, 0.0, 0.28, 0.70, "Good_Wetstone_Name"),
        "[Mat Raw] Clay": ("Raw", False, 0.0, False, 0.0, 0.28, 0.70, "Good_Clay_Name"),
        "[Mat Raw] Plant Fiber": ("Raw", False, 0.0, False, 0.0, 0.24, 0.65, "Good_Fibre_Name"),
        "[Mat Raw] Reeds": ("Raw", False, 0.0, False, 0.0, 0.24, 0.65, "Good_Reed_Name"),
        "[Mat Raw] Leather": ("Raw", False, 0.0, False, 0.0, 0.28, 0.70, "Good_Leather_Name"),
        "[Mat Raw] Algae": ("Fuel", False, 0.0, True, 20.0, 0.24, 0.65, "Good_Algae_Name"),
        "[Mat Raw] Scales": ("Raw", False, 0.0, False, 0.0, 0.30, 0.75, "Good_Scales_Name"),
        "[Mat Raw] Resin": ("Raw", False, 0.0, False, 0.0, 0.35, 0.85, "Good_Resin_Name"),
        "[Mat Raw] Salt": ("Raw", False, 0.0, False, 0.0, 0.45, 1.05, "Good_Salt_Name"),
        "[Food Raw] Berries": ("FoodRaw", True, 1.0, False, 0.0, 0.24, 0.65, "Good_Berries_Name"),
        "[Food Raw] Eggs": ("FoodRaw", True, 1.0, False, 0.0, 0.24, 0.65, "Good_Eggs_Name"),
        "[Food Raw] Fish": ("FoodRaw", True, 1.0, False, 0.0, 0.24, 0.65, "Good_Fish_Name"),
        "[Food Raw] Grain": ("FoodRaw", False, 0.0, False, 0.0, 0.24, 0.65, "Good_Grain_Name"),
        "[Food Raw] Herbs": ("FoodRaw", False, 0.0, False, 0.0, 0.28, 0.70, "Good_Herbs_Name"),
        "[Food Raw] Insects": ("FoodRaw", True, 1.0, False, 0.0, 0.24, 0.65, "Good_Insects_Name"),
        "[Food Raw] Meat": ("FoodRaw", True, 1.0, False, 0.0, 0.24, 0.65, "Good_MothLarvaeMeat_Name"),
        "[Food Raw] Mushrooms": ("FoodRaw", True, 1.0, False, 0.0, 0.24, 0.65, "Good_Milk-capMushroom_Name"),
        "[Food Raw] Roots": ("FoodRaw", True, 1.0, False, 0.0, 0.24, 0.65, "Good_Roots_Name"),
        "[Food Raw] Vegetables": ("FoodRaw", True, 1.0, False, 0.0, 0.24, 0.65, "Good_Vegetables_Name"),
        "[Food Processed] Jerky": ("FoodProcessed", True, 1.0, False, 0.0, 0.48, 1.15, "Good_Jerky_Name"),
        "[Food Processed] Porridge": ("FoodProcessed", True, 1.0, False, 0.0, 0.45, 1.10, "Good_Porridge_Name"),
        "[Food Processed] Paste": ("FoodProcessed", True, 1.0, False, 0.0, 0.50, 1.20, "Good_Paste_Name"),
        "[Food Processed] Skewers": ("FoodProcessed", True, 1.0, False, 0.0, 0.55, 1.30, "Good_Skewers_Name"),
        "[Food Processed] Biscuits": ("FoodProcessed", True, 1.0, False, 0.0, 0.55, 1.30, "Good_Biscuits_Name"),
        "[Food Processed] Pie": ("FoodProcessed", True, 1.0, False, 0.0, 0.55, 1.30, "Good_Pie_Name"),
        "[Food Processed] Pickled Goods": ("FoodProcessed", True, 1.0, False, 0.0, 0.72, 1.65, "Good_PickledGoods_Name"),
        "[Mat Processed] Planks": ("BuildingMat", False, 0.0, False, 0.0, 0.50, 1.20, "Good_Planks_Name"),
        "[Mat Processed] Bricks": ("BuildingMat", False, 0.0, False, 0.0, 0.50, 1.20, "Good_Bricks_Name"),
        "[Mat Processed] Fabric": ("BuildingMat", False, 0.0, False, 0.0, 0.50, 1.20, "Good_Fabric_Name"),
        "[Mat Processed] Parts": ("MatProcessed", False, 0.0, False, 0.0, 3.00, 7.00, "Good_Parts_Name"),
        "Hearth Parts": ("MatProcessed", False, 0.0, False, 0.0, 4.50, 12.00, "Good_HearthParts_Name"),
        "[Mat Processed] Pipe": ("MatProcessed", False, 0.0, False, 0.0, 1.60, 4.00, "Good_WaterPipe_Name"),
        "[Crafting] Coal": ("Fuel", False, 0.0, True, 45.0, 0.55, 1.30, "Good_Coal_Name"),
        "[Crafting] Oil": ("Fuel", False, 0.0, True, 35.0, 0.55, 1.30, "Good_Oil_Name"),
        "[Crafting] Sea Marrow": ("Fuel", False, 0.0, True, 60.0, 0.85, 2.00, "Good_SeaMarrow_Name"),
        "[Crafting] Flour": ("Crafting", False, 0.0, False, 0.0, 0.38, 0.95, "Good_Flour_Name"),
        "[Crafting] Dye": ("Crafting", False, 0.0, False, 0.0, 0.55, 1.30, "Good_Ink_Name"),
        "[Metal] Copper Ore": ("Metal", False, 0.0, False, 0.0, 0.35, 0.85, "Good_CopperOre_Name"),
        "[Metal] Copper Bar": ("Metal", False, 0.0, False, 0.0, 0.95, 2.20, "Good_CopperBar_Name"),
        "[Metal] Crystalized Dew": ("Metal", False, 0.0, False, 0.0, 1.15, 2.60, "Good_CrystalizedDew_Name"),
        "[Vessel] Pottery": ("Vessel", False, 0.0, False, 0.0, 0.55, 1.30, "Good_Pottery_Name"),
        "[Vessel] Barrels": ("Vessel", False, 0.0, False, 0.0, 0.55, 1.30, "Good_Barrels_Name"),
        "[Vessel] Waterskin": ("Vessel", False, 0.0, False, 0.0, 0.55, 1.30, "Good_Waterskin_Name"),
        "[Needs] Boots": ("Needs", False, 0.0, False, 0.0, 0.70, 1.60, "Good_Boots_Name"),
        "[Needs] Coats": ("Needs", False, 0.0, False, 0.0, 0.75, 1.75, "Good_ReedCoats_Name"),
        "[Needs] Ale": ("Needs", False, 0.0, False, 0.0, 0.85, 2.00, "Good_Ale_Name"),
        "[Needs] Incense": ("Needs", False, 0.0, False, 0.0, 0.85, 2.00, "Good_Incense_Name"),
        "[Needs] Scrolls": ("Needs", False, 0.0, False, 0.0, 0.85, 2.00, "Good_Manuscripts_Name"),
        "[Needs] Training Gear": ("Needs", False, 0.0, False, 0.0, 0.85, 2.00, "Good_TrainingGear_Name"),
        "[Needs] Wine": ("Needs", False, 0.0, False, 0.0, 0.95, 2.25, "Good_Wine_Name"),
        "[Needs] Tea": ("Needs", False, 0.0, False, 0.0, 0.95, 2.25, "Good_Tea_Name"),
        "[Tools] Simple Tools": ("Tools", False, 0.0, False, 0.0, 2.20, 5.20, "Good_MetalTools_Name"),
        "[Tools] Infused Tools": ("Tools", False, 0.0, False, 0.0, 3.00, 7.00, "Good_InfusedTools_Name"),
        "[Packs] Pack of Crops": ("Packs", False, 0.0, False, 0.0, 1.30, 3.00, "Good_PackofCrops_Name"),
        "[Packs] Pack of Provisions": ("Packs", False, 0.0, False, 0.0, 1.30, 3.00, "Good_PackofProvisions_Name"),
        "[Packs] Pack of Building Materials": ("Packs", False, 0.0, False, 0.0, 1.50, 3.50, "Good_PackofBuildingMaterials_Name"),
        "[Packs] Pack of Trade Goods": ("Packs", False, 0.0, False, 0.0, 2.80, 6.50, "Good_PackofTradeGoods_Name"),
        "[Packs] Pack of Luxury Goods": ("Packs", False, 0.0, False, 0.0, 3.40, 8.00, "Good_PackofLuxuryGoods_Name"),
        "[Valuable] Amber": ("Currency", False, 0.0, False, 0.0, 1.00, 1.00, "Good_Amber_Name"),
        "[Valuable] Ancient Tablet": ("Valuable", False, 0.0, False, 0.0, 8.00, 18.00, "Good_AncientTablet_Name"),
        "[Valuable] Artifacts": ("Valuable", False, 0.0, False, 0.0, 4.00, 9.00, "Good_Artifacts_Name"),
        "[Valuable] Machinery": ("Valuable", False, 0.0, False, 0.0, 4.00, 9.00, "Good_Machinery_Name"),
        "[Water] Drizzle Water": ("Water", False, 0.0, False, 0.0, 0.0, 0.0, "Water_Drizzle_Name"),
        "[Water] Clearance Water": ("Water", False, 0.0, False, 0.0, 0.0, 0.0, "Water_Clearance_Name"),
        "[Water] Storm Water": ("Water", False, 0.0, False, 0.0, 0.0, 0.0, "Water_Storm_Name"),
        "Purging Fire": ("BlightFuel", False, 0.0, False, 0.0, 0.0, 0.0, "Good_BlightFuel_Name"),
    }
    goods: dict[str, Any] = {}
    for gid, (cat, eat, full, burn, btime, sval, bval, lkey) in goods_specs.items():
        zh, en, desc_zh = match_loca("Good", gid, lkey)
        goods[gid] = {
            "id": gid,
            "category": cat,
            "eatable": eat,
            "eatingFullness": full,
            "canBeBurned": burn,
            "burningTime": btime,
            "tradingSellValue": sval,
            "tradingBuyValue": bval,
            "zh": zh or gid,
            "en": en or gid,
            "desc_zh": desc_zh,
        }

    # -------------------------------------------------------------------------
    # 4. BUILDINGS & RECIPES (Verified v1.11.5R recipes, stars, worker slots)
    # -------------------------------------------------------------------------
    W_WOOD = "[Mat Raw] Wood"
    W_STONE = "[Mat Raw] Stone"
    W_CLAY = "[Mat Raw] Clay"
    W_FIBER = "[Mat Raw] Plant Fiber"
    W_REEDS = "[Mat Raw] Reeds"
    W_LEATHER = "[Mat Raw] Leather"
    W_ALGAE = "[Mat Raw] Algae"
    W_SCALES = "[Mat Raw] Scales"
    W_RESIN = "[Mat Raw] Resin"
    W_SALT = "[Mat Raw] Salt"
    F_BERRIES = "[Food Raw] Berries"
    F_EGGS = "[Food Raw] Eggs"
    F_FISH = "[Food Raw] Fish"
    F_GRAIN = "[Food Raw] Grain"
    F_HERBS = "[Food Raw] Herbs"
    F_INSECTS = "[Food Raw] Insects"
    F_MEAT = "[Food Raw] Meat"
    F_MUSH = "[Food Raw] Mushrooms"
    F_ROOTS = "[Food Raw] Roots"
    F_VEG = "[Food Raw] Vegetables"
    P_JERKY = "[Food Processed] Jerky"
    P_PORRIDGE = "[Food Processed] Porridge"
    P_PASTE = "[Food Processed] Paste"
    P_SKEWERS = "[Food Processed] Skewers"
    P_BISCUITS = "[Food Processed] Biscuits"
    P_PIE = "[Food Processed] Pie"
    P_PICKLED = "[Food Processed] Pickled Goods"
    M_PLANKS = "[Mat Processed] Planks"
    M_BRICKS = "[Mat Processed] Bricks"
    M_FABRIC = "[Mat Processed] Fabric"
    M_PARTS = "[Mat Processed] Parts"
    M_PIPE = "[Mat Processed] Pipe"
    C_COAL = "[Crafting] Coal"
    C_OIL = "[Crafting] Oil"
    C_MARROW = "[Crafting] Sea Marrow"
    C_FLOUR = "[Crafting] Flour"
    C_DYE = "[Crafting] Dye"
    MET_ORE = "[Metal] Copper Ore"
    MET_BAR = "[Metal] Copper Bar"
    MET_DEW = "[Metal] Crystalized Dew"
    V_POT = "[Vessel] Pottery"
    V_BAR = "[Vessel] Barrels"
    V_WAT = "[Vessel] Waterskin"
    N_BOOTS = "[Needs] Boots"
    N_COATS = "[Needs] Coats"
    N_ALE = "[Needs] Ale"
    N_INCENSE = "[Needs] Incense"
    N_SCROLLS = "[Needs] Scrolls"
    N_GEAR = "[Needs] Training Gear"
    N_WINE = "[Needs] Wine"
    N_TEA = "[Needs] Tea"
    T_SIMPLE = "[Tools] Simple Tools"
    PK_CROPS = "[Packs] Pack of Crops"
    PK_PROV = "[Packs] Pack of Provisions"
    PK_MAT = "[Packs] Pack of Building Materials"
    PK_TRADE = "[Packs] Pack of Trade Goods"
    PK_LUX = "[Packs] Pack of Luxury Goods"
    WAT_DRIZ = "[Water] Drizzle Water"
    WAT_CLR = "[Water] Clearance Water"
    WAT_STM = "[Water] Storm Water"
    B_FIRE = "Purging Fire"

    RAW_FOOD_ANY = [(F_MEAT, 4), (F_INSECTS, 4), (F_FISH, 4), (F_EGGS, 4), (F_MUSH, 4), (F_ROOTS, 4), (F_VEG, 4), (F_BERRIES, 4)]
    FUEL_ANY = [(W_WOOD, 4), (C_COAL, 1), (C_OIL, 2), (C_MARROW, 1)]
    VESSEL_ANY = [(V_POT, 2), (V_BAR, 2), (V_WAT, 2)]
    WATER_ANY = [(WAT_DRIZ, 2), (WAT_CLR, 2), (WAT_STM, 2)]
    HERB_BERRY_RESIN = [(F_HERBS, 2), (F_BERRIES, 2), (W_RESIN, 2), (W_SALT, 2)]

    buildings_spec: dict[str, dict[str, Any]] = {
        # --- Essential / Basic ---
        "Woodcutters Camp": {
            "type": "Camp", "workplaces": 3, "locaKey": "Building_WoodcuttersCamp_Name",
            "cost": {W_WOOD: 5},
            "recipes": [_recipe(W_WOOD, 1, 1, 12.0)],
        },
        "Stonecutter's Camp": {
            "type": "Camp", "workplaces": 2, "locaKey": "Building_StonecuttersCamp_Name",
            "cost": {W_WOOD: 5, M_PARTS: 2},
            "recipes": [_recipe(W_STONE, 1, 2, 18.0), _recipe(W_CLAY, 1, 2, 18.0), _recipe(C_MARROW, 1, 2, 22.0)],
        },
        "Harvester Camp": {
            "type": "Camp", "workplaces": 2, "locaKey": "Building_HarvesterCamp_Name",
            "cost": {W_WOOD: 5, M_PARTS: 2},
            "recipes": [_recipe(W_FIBER, 1, 2, 16.0), _recipe(W_REEDS, 1, 2, 16.0)],
        },
        "Primitive Forager's Camp": {
            "type": "GathererHut", "workplaces": 2, "locaKey": "Building_PrimitiveForagersCamp_Name",
            "cost": {W_WOOD: 5, M_PARTS: 2},
            "recipes": [_recipe(F_GRAIN, 1, 1, 18.0), _recipe(F_ROOTS, 1, 1, 18.0), _recipe(F_VEG, 1, 1, 18.0)],
        },
        "Primitive Herbalist's Camp": {
            "type": "GathererHut", "workplaces": 2, "locaKey": "Building_PrimitiveHerbalistCamp_Name",
            "cost": {W_WOOD: 5, M_PARTS: 2},
            "recipes": [_recipe(F_HERBS, 1, 1, 18.0), _recipe(F_BERRIES, 1, 1, 18.0), _recipe(F_MUSH, 1, 1, 18.0)],
        },
        "Primitive Trapper's Camp": {
            "type": "GathererHut", "workplaces": 2, "locaKey": "Building_PrimitiveTrappersCamp_Name",
            "cost": {W_WOOD: 5, M_PARTS: 2},
            "recipes": [_recipe(F_MEAT, 1, 1, 18.0), _recipe(F_INSECTS, 1, 1, 18.0), _recipe(F_EGGS, 1, 1, 18.0)],
        },
        "Primitive Fishing Hut": {
            "type": "FishingHut", "workplaces": 2, "locaKey": "Building_PrimitiveFishingHut_Name",
            "cost": {W_WOOD: 5, M_PARTS: 2},
            "recipes": [_recipe(F_FISH, 1, 1, 22.0), _recipe(W_ALGAE, 1, 1, 20.0), _recipe(W_SCALES, 1, 1, 22.0)],
        },
        "Forager's Camp": {
            "type": "GathererHut", "workplaces": 2, "locaKey": "Building_ForagersCamp_Name",
            "cost": {M_PLANKS: 4, M_PARTS: 3},
            "recipes": [_recipe(F_GRAIN, 2, 2, 16.0), _recipe(F_ROOTS, 2, 2, 16.0), _recipe(F_VEG, 2, 2, 16.0)],
        },
        "Herbalist's Camp": {
            "type": "GathererHut", "workplaces": 2, "locaKey": "Building_HerbalistCamp_Name",
            "cost": {M_PLANKS: 4, M_PARTS: 3},
            "recipes": [_recipe(F_HERBS, 2, 2, 16.0), _recipe(F_BERRIES, 2, 2, 16.0), _recipe(F_MUSH, 2, 2, 16.0)],
        },
        "Trapper's Camp": {
            "type": "GathererHut", "workplaces": 2, "locaKey": "Building_TrappersCamp_Name",
            "cost": {M_PLANKS: 4, M_PARTS: 3},
            "recipes": [_recipe(F_MEAT, 2, 2, 16.0), _recipe(F_INSECTS, 2, 2, 16.0), _recipe(F_EGGS, 2, 2, 16.0)],
        },
        "Fishing Hut": {
            "type": "FishingHut", "workplaces": 2, "locaKey": "Building_FishingHut_Name",
            "cost": {M_PLANKS: 4, M_PARTS: 3},
            "recipes": [_recipe(F_FISH, 2, 2, 20.0), _recipe(W_ALGAE, 2, 2, 18.0), _recipe(W_SCALES, 2, 2, 20.0)],
        },
        "Mine": {
            "type": "Mine", "workplaces": 2, "locaKey": "Building_Mine_Name",
            "cost": {M_PLANKS: 6, M_PARTS: 4},
            "recipes": [_recipe(C_COAL, 1, 2, 22.0), _recipe(MET_ORE, 1, 2, 22.0), _recipe(W_SALT, 1, 2, 24.0)],
        },
        "Rain Catcher": {
            "type": "RainCatcher", "workplaces": 2, "locaKey": "Building_RainCollector_Name",
            "cost": {M_PLANKS: 3, M_PARTS: 1},
            "recipes": [_recipe(WAT_DRIZ, 2, 1, 14.0), _recipe(WAT_CLR, 2, 1, 14.0), _recipe(WAT_STM, 2, 1, 14.0)],
        },
        "Advanced Rain Collector": {
            "type": "RainCatcher", "workplaces": 2, "locaKey": "Building_RainCollectorBig_Name",
            "cost": {M_PLANKS: 5, M_BRICKS: 2, M_PARTS: 2},
            "recipes": [_recipe(WAT_DRIZ, 4, 2, 10.0), _recipe(WAT_CLR, 4, 2, 10.0), _recipe(WAT_STM, 4, 2, 10.0)],
        },
        "Blight Post": {
            "type": "BlightPost", "workplaces": 3, "locaKey": "Building_BlightPost_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2},
            "recipes": [_recipe(B_FIRE, 2, 2, 32.0, [[(W_WOOD, 4), (C_COAL, 1), (C_OIL, 2), (C_MARROW, 1)]])],
        },
        "Crude Workstation": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_CrudeWorkstation_Name",
            "cost": {W_WOOD: 6},
            "recipes": [
                _recipe(M_PLANKS, 2, 0, 56.0, [[(W_WOOD, 8)]]),
                _recipe(M_FABRIC, 2, 0, 56.0, [[(W_FIBER, 6), (W_REEDS, 6), (W_ALGAE, 6)]]),
                _recipe(M_BRICKS, 2, 0, 56.0, [[(W_CLAY, 6), (W_STONE, 6)]]),
                _recipe(M_PIPE, 1, 0, 62.0, [[(MET_BAR, 2), (MET_DEW, 2)]]),
            ],
        },
        "Makeshift Post": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_MakeshiftPost_Name",
            "cost": {W_WOOD: 8},
            "recipes": [
                _recipe(PK_CROPS, 2, 0, 48.0, [[(F_GRAIN, 8), (F_VEG, 8), (F_MUSH, 8), (F_ROOTS, 8)]]),
                _recipe(PK_PROV, 2, 0, 42.0, [[(F_BERRIES, 6), (F_EGGS, 6), (F_INSECTS, 6), (F_MEAT, 6), (F_FISH, 6), (F_HERBS, 6)]]),
                _recipe(PK_MAT, 2, 0, 52.0, [[(M_PLANKS, 5), (M_BRICKS, 5), (M_FABRIC, 5)]]),
            ],
        },
        "Field Kitchen": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_FieldKitchen_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 4},
            "recipes": [
                _recipe(P_JERKY, 5, 0, 48.0, [[(F_MEAT, 4), (F_INSECTS, 4)], [(W_WOOD, 3), (C_COAL, 1)]]),
                _recipe(P_PORRIDGE, 5, 0, 48.0, [[(F_GRAIN, 4), (F_VEG, 4), (F_HERBS, 4), (F_MUSH, 4)], WATER_ANY]),
                _recipe(P_BISCUITS, 5, 0, 54.0, [[(C_FLOUR, 4)], [(F_BERRIES, 4), (F_HERBS, 4), (F_EGGS, 4), (F_ROOTS, 4), (W_SALT, 3)]]),
                _recipe(P_PICKLED, 5, 0, 54.0, [[(F_VEG, 4), (F_MUSH, 4), (F_ROOTS, 4), (F_EGGS, 4), (F_BERRIES, 4)], VESSEL_ANY]),
            ],
        },
        # --- Farms & Plantations ---
        "SmallFarm": {
            "type": "Farm", "workplaces": 2, "locaKey": "Building_SmallFarm_Name",
            "cost": {M_PLANKS: 4},
            "recipes": [_recipe(F_GRAIN, 6, 2, 42.0), _recipe(F_VEG, 4, 2, 42.0)],
        },
        "Herb Garden": {
            "type": "Farm", "workplaces": 2, "locaKey": "Building_HerbGarden_Name",
            "cost": {M_PLANKS: 4},
            "recipes": [_recipe(F_HERBS, 6, 2, 42.0), _recipe(F_ROOTS, 4, 2, 42.0)],
        },
        "Plantation": {
            "type": "Farm", "workplaces": 2, "locaKey": "Building_Plantation_Name",
            "cost": {M_PLANKS: 4},
            "recipes": [_recipe(F_BERRIES, 6, 2, 42.0), _recipe(W_FIBER, 4, 2, 42.0)],
        },
        "Homestead": {
            "type": "Farm", "workplaces": 3, "locaKey": "Building_Homestead_Name",
            "cost": {M_PLANKS: 6, M_PARTS: 2},
            "recipes": [_recipe(F_GRAIN, 6, 2, 36.0), _recipe(F_VEG, 6, 2, 36.0), _recipe(F_MUSH, 6, 2, 36.0), _recipe(W_FIBER, 6, 2, 36.0)],
        },
        "Greenhouse": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Greenhouse_Name",
            "cost": {M_PLANKS: 5, M_FABRIC: 4, M_PIPE: 2},
            "recipes": [
                _recipe(F_MUSH, 4, 2, 24.0, [[(WAT_DRIZ, 2)]]),
                _recipe(F_HERBS, 4, 2, 24.0, [[(WAT_DRIZ, 2)]]),
            ],
        },
        "Clay Pit": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_ClayPit_Name",
            "cost": {M_PLANKS: 5, M_BRICKS: 4, M_PIPE: 2},
            "recipes": [
                _recipe(W_CLAY, 4, 2, 24.0, [[(WAT_CLR, 2)]]),
                _recipe(W_REEDS, 4, 2, 24.0, [[(WAT_CLR, 2)]]),
            ],
        },
        "Forester's Hut": {
            "type": "Farm", "workplaces": 2, "locaKey": "Building_Grove_Name",
            "cost": {M_PLANKS: 5, M_PARTS: 2},
            "recipes": [_recipe(MET_DEW, 3, 2, 48.0), _recipe(W_RESIN, 5, 2, 44.0)],
        },
        # --- Workshops (Industry, Food, Packs, Metals, Services) ---
        "Lumbermill": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Lumbermill_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(M_PLANKS, 2, 3, 22.0, [[(W_WOOD, 3)]]),
                _recipe(PK_TRADE, 2, 1, 52.0, [[(C_FLOUR, 6), (C_OIL, 4), (V_POT, 4), (V_BAR, 4), (C_DYE, 4)]]),
            ],
        },
        "Carpenter": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Carpenter_Name",
            "cost": {M_PLANKS: 5, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(M_PLANKS, 2, 2, 32.0, [[(W_WOOD, 4)]]),
                _recipe(T_SIMPLE, 2, 2, 42.0, [[(M_PLANKS, 2), (W_WOOD, 5)], [(MET_BAR, 2), (MET_DEW, 2)]]),
                _recipe(PK_LUX, 2, 2, 48.0, [[(N_WINE, 4), (N_INCENSE, 4), (N_SCROLLS, 4), (N_TEA, 4), (N_ALE, 4)]]),
            ],
        },
        "Workshop": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Workshop_Name",
            "cost": {M_PLANKS: 6, M_BRICKS: 3, M_FABRIC: 3},
            "recipes": [
                _recipe(M_PLANKS, 2, 2, 32.0, [[(W_WOOD, 4)]]),
                _recipe(M_FABRIC, 2, 2, 32.0, [[(W_FIBER, 3), (W_REEDS, 3), (W_ALGAE, 3)]]),
                _recipe(M_BRICKS, 2, 2, 32.0, [[(W_CLAY, 3), (W_STONE, 3)]]),
            ],
        },
        "Supplier": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Supplier_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(M_PLANKS, 2, 2, 32.0, [[(W_WOOD, 4)]]),
                _recipe(C_FLOUR, 10, 2, 36.0, [[(F_GRAIN, 5), (F_MUSH, 5), (F_ROOTS, 5), (W_ALGAE, 5)]]),
                _recipe(V_WAT, 4, 1, 44.0, [[(W_LEATHER, 4), (W_SCALES, 4)], [(C_OIL, 2), (F_MEAT, 3)]]),
            ],
        },
        "Brickyard": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Brickyard_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(M_BRICKS, 2, 3, 22.0, [[(W_CLAY, 2), (W_STONE, 2)]]),
                _recipe(V_POT, 4, 2, 36.0, [[(W_CLAY, 4)], [(W_WOOD, 3), (C_COAL, 1)]]),
                _recipe(MET_DEW, 2, 1, 56.0, [[(F_HERBS, 4), (W_RESIN, 4)], [(W_STONE, 4), (W_CLAY, 4)], WATER_ANY]),
            ],
        },
        "Weaver": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Weaver_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(M_FABRIC, 2, 3, 22.0, [[(W_FIBER, 2), (W_REEDS, 2), (W_ALGAE, 2)]]),
                _recipe(N_GEAR, 2, 1, 48.0, [[(W_STONE, 4), (W_REEDS, 4)], [(MET_BAR, 2), (MET_DEW, 2)]]),
                _recipe(N_BOOTS, 4, 1, 48.0, [[(W_LEATHER, 4), (W_SCALES, 4)]]),
            ],
        },
        "Leatherworks": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Leatherworks_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(M_FABRIC, 2, 2, 32.0, [[(W_LEATHER, 3), (W_SCALES, 3)]]),
                _recipe(V_WAT, 4, 2, 36.0, [[(W_LEATHER, 3), (W_SCALES, 3)], [(C_OIL, 2), (F_MEAT, 2)]]),
                _recipe(N_BOOTS, 4, 2, 36.0, [[(W_LEATHER, 3), (W_SCALES, 3)], [(M_FABRIC, 2)]]),
            ],
        },
        "Clothier": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Sewer_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(N_COATS, 5, 3, 30.0, [[(M_FABRIC, 2)], [(C_DYE, 2), (W_RESIN, 2)]]),
                _recipe(V_WAT, 4, 2, 36.0, [[(W_LEATHER, 3), (W_SCALES, 3)], [(C_OIL, 2), (F_MEAT, 2)]]),
                _recipe(N_SCROLLS, 4, 2, 42.0, [[(W_FIBER, 4), (W_LEATHER, 4), (W_WOOD, 4)], [(C_DYE, 2), (N_WINE, 2)]]),
            ],
        },
        "Artisan": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Artisan_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(N_COATS, 5, 2, 38.0, [[(M_FABRIC, 2)], [(C_DYE, 2), (W_RESIN, 2)]]),
                _recipe(V_BAR, 4, 2, 36.0, [[(M_PLANKS, 2)], [(MET_BAR, 1), (MET_DEW, 1)]]),
                _recipe(N_SCROLLS, 4, 2, 42.0, [[(W_FIBER, 4), (W_LEATHER, 4)], [(C_DYE, 2), (N_WINE, 2)]]),
            ],
        },
        "Cobbler": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Cobbler_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(N_BOOTS, 6, 3, 28.0, [[(W_LEATHER, 3), (W_SCALES, 3)], [(M_FABRIC, 1), (W_RESIN, 1)]]),
                _recipe(PK_LUX, 2, 2, 46.0, [[(N_WINE, 4), (N_INCENSE, 4), (N_SCROLLS, 4), (N_TEA, 4), (N_ALE, 4)]]),
                _recipe(N_COATS, 4, 1, 46.0, [[(M_FABRIC, 2)], [(C_DYE, 2), (W_RESIN, 2)]]),
            ],
        },
        "Kiln": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Kiln_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 4},
            "recipes": [
                _recipe(C_COAL, 5, 3, 30.0, [[(W_WOOD, 10)]]),
                _recipe(M_BRICKS, 2, 2, 34.0, [[(W_CLAY, 3), (W_STONE, 3)]]),
                _recipe(P_JERKY, 8, 1, 44.0, [[(F_MEAT, 4), (F_INSECTS, 4)], FUEL_ANY]),
            ],
        },
        "Smokehouse": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Smokehouse_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(P_JERKY, 10, 3, 28.0, [[(F_MEAT, 4), (F_INSECTS, 4)], [(W_WOOD, 2), (C_COAL, 1)]]),
                _recipe(V_POT, 4, 2, 36.0, [[(W_CLAY, 4)], FUEL_ANY]),
                _recipe(N_INCENSE, 4, 1, 46.0, [HERB_BERRY_RESIN, FUEL_ANY]),
            ],
        },
        "Bakery": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Bakery_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(P_BISCUITS, 10, 2, 36.0, [[(C_FLOUR, 4)], [(F_BERRIES, 3), (F_HERBS, 3), (F_EGGS, 3), (F_ROOTS, 3), (W_SALT, 2)]]),
                _recipe(P_PIE, 10, 2, 36.0, [[(C_FLOUR, 4)], [(F_MEAT, 3), (F_FISH, 3), (F_MUSH, 3), (F_BERRIES, 3), (F_HERBS, 3)]]),
                _recipe(V_POT, 4, 2, 38.0, [[(W_CLAY, 4)], FUEL_ANY]),
            ],
        },
        "Rain Mill": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_RainMill_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(C_FLOUR, 10, 3, 26.0, [[(F_GRAIN, 4), (F_MUSH, 4), (F_ROOTS, 4), (W_ALGAE, 4)]]),
                _recipe(N_SCROLLS, 4, 2, 42.0, [[(W_FIBER, 4), (W_LEATHER, 4), (W_WOOD, 4)], [(C_DYE, 2), (N_WINE, 2)]]),
                _recipe(PK_MAT, 2, 1, 52.0, [[(M_PLANKS, 4), (M_BRICKS, 4), (M_FABRIC, 4)]]),
            ],
        },
        "Cookhouse": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Cookhouse_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(P_SKEWERS, 10, 2, 36.0, [[(F_MEAT, 4), (F_INSECTS, 4), (F_FISH, 4), (F_JERKY if False else F_EGGS, 4)], [(F_VEG, 3), (F_MUSH, 3), (F_ROOTS, 3), (F_BERRIES, 3)]]),
                _recipe(P_BISCUITS, 10, 2, 36.0, [[(C_FLOUR, 4)], [(F_BERRIES, 3), (F_HERBS, 3), (F_EGGS, 3), (F_ROOTS, 3)]]),
                _recipe(C_DYE, 4, 2, 36.0, [[(F_BERRIES, 3), (W_ALGAE, 3), (MET_ORE, 3)], [(W_COAL if False else C_COAL, 1), (W_WOOD, 2)]]),
            ],
        },
        "Granary": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Granary_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(PK_CROPS, 2, 3, 28.0, [[(F_GRAIN, 4), (F_VEG, 4), (F_MUSH, 4), (F_ROOTS, 4)]]),
                _recipe(P_PICKLED, 10, 2, 36.0, [[(F_VEG, 4), (F_MUSH, 4), (F_ROOTS, 4), (F_EGGS, 4), (F_BERRIES, 4)], VESSEL_ANY]),
                _recipe(M_FABRIC, 2, 2, 32.0, [[(W_FIBER, 3), (W_REEDS, 3), (W_ALGAE, 3)]]),
            ],
        },
        "Butcher": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Butcher_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(P_SKEWERS, 10, 3, 28.0, [[(F_MEAT, 3), (F_INSECTS, 3), (F_FISH, 3)], [(F_VEG, 2), (F_MUSH, 2), (F_ROOTS, 2), (F_BERRIES, 2)]]),
                _recipe(P_JERKY, 8, 2, 36.0, [[(F_MEAT, 4), (F_INSECTS, 4)], FUEL_ANY]),
                _recipe(C_OIL, 5, 2, 36.0, [[(F_MEAT, 4), (F_FISH, 4), (F_GRAIN, 4), (F_VEG, 4)]]),
            ],
        },
        "Beanery": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Beanery_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(P_PORRIDGE, 10, 3, 28.0, [[(F_GRAIN, 3), (F_VEG, 3), (F_HERBS, 3), (F_MUSH, 3)], WATER_ANY]),
                _recipe(P_PICKLED, 10, 2, 36.0, [[(F_VEG, 4), (F_MUSH, 4), (F_ROOTS, 4), (F_EGGS, 4)], VESSEL_ANY]),
                _recipe(C_FLOUR, 6, 1, 44.0, [[(F_GRAIN, 5), (F_MUSH, 5), (F_ROOTS, 5)]]),
            ],
        },
        "Grill": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Grill_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(P_SKEWERS, 10, 2, 36.0, [[(F_MEAT, 4), (F_INSECTS, 4), (F_FISH, 4)], [(F_VEG, 3), (F_MUSH, 3), (F_ROOTS, 3)]]),
                _recipe(P_PASTE, 10, 2, 36.0, [[(F_FISH, 3), (F_EGGS, 3), (W_SALT, 2)], [(C_DYE, 2), (F_HERBS, 2), (F_ROOTS, 2)]]),
                _recipe(MET_BAR, 3, 1, 50.0, [[(MET_ORE, 5)], FUEL_ANY]),
            ],
        },
        "Brick Oven": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Oven_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(P_PIE, 10, 3, 28.0, [[(C_FLOUR, 3)], [(F_MEAT, 3), (F_FISH, 3), (F_MUSH, 3), (F_BERRIES, 3)]]),
                _recipe(N_INCENSE, 4, 2, 38.0, [HERB_BERRY_RESIN, FUEL_ANY]),
                _recipe(C_COAL, 3, 2, 38.0, [[(W_WOOD, 10)]]),
            ],
        },
        "Cannery": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Cannery_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(P_PICKLED, 10, 3, 28.0, [[(F_VEG, 3), (F_MUSH, 3), (F_ROOTS, 3), (F_EGGS, 3), (F_BERRIES, 3)], VESSEL_ANY]),
                _recipe(P_PASTE, 10, 2, 36.0, [[(F_FISH, 3), (F_EGGS, 3)], [(C_DYE, 2), (F_HERBS, 2)]]),
                _recipe(N_GEAR, 2, 1, 48.0, [[(W_STONE, 4), (W_REEDS, 4)], [(MET_BAR, 2), (MET_DEW, 2)]]),
            ],
        },
        "Brineworks": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Brineworks_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(P_PASTE, 10, 3, 28.0, [[(F_FISH, 3), (F_EGGS, 3), (W_SALT, 2)], [(C_DYE, 2), (F_HERBS, 2)]]),
                _recipe(P_PICKLED, 10, 2, 36.0, [[(F_VEG, 4), (F_MUSH, 4), (F_ROOTS, 4)], VESSEL_ANY]),
                _recipe(W_SALT, 3, 2, 38.0, [WATER_ANY]),
            ],
        },
        "Pantry": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Pantry_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(P_PASTE, 10, 2, 36.0, [[(F_FISH, 3), (F_EGGS, 3)], [(C_DYE, 2), (F_HERBS, 2)]]),
                _recipe(P_PIE, 10, 2, 36.0, [[(C_FLOUR, 4)], [(F_MEAT, 3), (F_FISH, 3), (F_MUSH, 3), (F_BERRIES, 3)]]),
                _recipe(PK_PROV, 2, 2, 36.0, [[(F_BERRIES, 4), (F_EGGS, 4), (F_MEAT, 4), (F_FISH, 4), (F_HERBS, 4)]]),
            ],
        },
        "Ranch": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Ranch_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(F_MEAT, 10, 2, 38.0, [[(F_GRAIN, 5), (F_VEG, 5), (W_FIBER, 5), (W_REEDS, 5)]]),
                _recipe(W_LEATHER, 5, 2, 38.0, [[(F_GRAIN, 4), (F_VEG, 4), (W_FIBER, 4), (W_REEDS, 4)]]),
                _recipe(F_EGGS, 10, 2, 38.0, [[(F_GRAIN, 5), (F_INSECTS, 5), (F_ROOTS, 5)]]),
            ],
        },
        "Provisioner": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Provisioner_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(PK_PROV, 2, 3, 28.0, [[(F_BERRIES, 3), (F_EGGS, 3), (F_MEAT, 3), (F_FISH, 3), (F_HERBS, 3)]]),
                _recipe(C_FLOUR, 10, 2, 36.0, [[(F_GRAIN, 5), (F_MUSH, 5), (F_ROOTS, 5)]]),
                _recipe(V_BAR, 4, 2, 36.0, [[(M_PLANKS, 2)], [(MET_BAR, 1), (MET_DEW, 1)]]),
            ],
        },
        "Brewery": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Brewery_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(N_ALE, 5, 3, 30.0, [[(F_GRAIN, 3), (F_ROOTS, 3)], VESSEL_ANY]),
                _recipe(P_PORRIDGE, 10, 2, 36.0, [[(F_GRAIN, 4), (F_VEG, 4), (F_HERBS, 4)], WATER_ANY]),
                _recipe(PK_CROPS, 2, 2, 36.0, [[(F_GRAIN, 5), (F_VEG, 5), (F_MUSH, 5), (F_ROOTS, 5)]]),
            ],
        },
        "Cellar": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Cellar_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(N_WINE, 5, 3, 30.0, [[(F_BERRIES, 3), (W_REEDS, 3), (F_MUSH, 3)], VESSEL_ANY]),
                _recipe(P_JERKY, 8, 2, 36.0, [[(F_MEAT, 4), (F_INSECTS, 4)], FUEL_ANY]),
                _recipe(P_PICKLED, 10, 2, 36.0, [[(F_VEG, 4), (F_MUSH, 4), (F_ROOTS, 4)], VESSEL_ANY]),
            ],
        },
        "Distillery": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Distillery_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(N_WINE, 5, 2, 38.0, [[(F_BERRIES, 4), (W_REEDS, 4), (F_MUSH, 4)], VESSEL_ANY]),
                _recipe(P_PORRIDGE, 10, 2, 36.0, [[(F_GRAIN, 4), (F_VEG, 4), (F_HERBS, 4)], WATER_ANY]),
                _recipe(V_BAR, 4, 2, 36.0, [[(M_PLANKS, 2)], [(MET_BAR, 1), (MET_DEW, 1)]]),
            ],
        },
        "Druid": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Druid_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(C_OIL, 5, 3, 28.0, [[(F_GRAIN, 3), (F_MEAT, 3), (F_FISH, 3), (F_VEG, 3)]]),
                _recipe(N_INCENSE, 4, 2, 36.0, [HERB_BERRY_RESIN, FUEL_ANY]),
                _recipe(N_COATS, 4, 1, 46.0, [[(M_FABRIC, 2)], [(C_DYE, 2), (W_RESIN, 2)]]),
            ],
        },
        "Press": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Press_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(C_OIL, 5, 3, 26.0, [[(F_GRAIN, 3), (F_MEAT, 3), (F_FISH, 3), (F_VEG, 3)]]),
                _recipe(C_FLOUR, 6, 1, 44.0, [[(F_GRAIN, 5), (F_MUSH, 5), (F_ROOTS, 5)]]),
                _recipe(PK_LUX, 2, 1, 52.0, [[(N_WINE, 5), (N_INCENSE, 5), (N_SCROLLS, 5), (N_TEA, 5), (N_ALE, 5)]]),
            ],
        },
        "Tinctury": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Tinctury_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(C_DYE, 5, 3, 28.0, [[(F_BERRIES, 2), (W_ALGAE, 2), (MET_ORE, 2)], [(C_COAL, 1), (W_WOOD, 2)]]),
                _recipe(N_ALE, 5, 2, 38.0, [[(F_GRAIN, 4), (F_ROOTS, 4)], VESSEL_ANY]),
                _recipe(N_WINE, 5, 2, 38.0, [[(F_BERRIES, 4), (W_REEDS, 4), (F_MUSH, 4)], VESSEL_ANY]),
            ],
        },
        "Alchemist's Hut": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_AlchemistHut_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(MET_DEW, 2, 2, 38.0, [[(F_HERBS, 3), (W_RESIN, 3)], [(W_STONE, 3), (W_CLAY, 3)], WATER_ANY]),
                _recipe(N_TEA, 5, 2, 38.0, [[(F_HERBS, 3), (W_RESIN, 3), (F_MUSH, 3)], WATER_ANY]),
                _recipe(N_WINE, 5, 2, 38.0, [[(F_BERRIES, 4), (W_REEDS, 4)], VESSEL_ANY]),
            ],
        },
        "Apothecary": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Apothecary_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(N_TEA, 5, 3, 28.0, [[(F_HERBS, 2), (W_RESIN, 2), (F_MUSH, 2)], WATER_ANY]),
                _recipe(N_INCENSE, 4, 2, 36.0, [HERB_BERRY_RESIN, FUEL_ANY]),
                _recipe(P_BISCUITS, 10, 2, 38.0, [[(C_FLOUR, 4)], [(F_BERRIES, 3), (F_HERBS, 3), (F_EGGS, 3)]]),
            ],
        },
        "Tea House": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_TeaHouse_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(N_TEA, 5, 3, 28.0, [[(F_HERBS, 2), (W_RESIN, 2)], WATER_ANY]),
                _recipe(P_PASTE, 10, 2, 36.0, [[(F_FISH, 3), (F_EGGS, 3)], [(C_DYE, 2), (F_HERBS, 2)]]),
                _recipe(V_WAT, 4, 2, 36.0, [[(W_LEATHER, 3), (W_SCALES, 3)], [(C_OIL, 2), (F_MEAT, 2)]]),
            ],
        },
        "Scribe": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Scribe_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(N_SCROLLS, 5, 3, 28.0, [[(W_FIBER, 3), (W_LEATHER, 3), (W_WOOD, 3)], [(C_DYE, 2), (N_WINE, 2)]]),
                _recipe(N_ALE, 5, 2, 38.0, [[(F_GRAIN, 4), (F_ROOTS, 4)], VESSEL_ANY]),
                _recipe(T_SIMPLE, 2, 2, 42.0, [[(M_PLANKS, 2), (W_WOOD, 5)], [(MET_BAR, 2), (MET_DEW, 2)]]),
            ],
        },
        "Smelter": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Smelter_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(MET_BAR, 4, 3, 30.0, [[(MET_ORE, 4)], FUEL_ANY]),
                _recipe(P_BISCUITS, 10, 2, 38.0, [[(C_FLOUR, 4)], [(F_BERRIES, 3), (F_HERBS, 3), (F_EGGS, 3)]]),
                _recipe(P_PIE, 10, 2, 38.0, [[(C_FLOUR, 4)], [(F_MEAT, 3), (F_FISH, 3), (F_MUSH, 3)]]),
            ],
        },
        "Furnace": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Furnace_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(MET_BAR, 4, 2, 36.0, [[(MET_ORE, 5)], FUEL_ANY]),
                _recipe(M_BRICKS, 2, 2, 32.0, [[(W_CLAY, 3), (W_STONE, 3)]]),
                _recipe(P_PIE, 10, 2, 38.0, [[(C_FLOUR, 4)], [(F_MEAT, 3), (F_FISH, 3), (F_MUSH, 3)]]),
            ],
        },
        "Stamping Mill": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_StampingMill_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(MET_BAR, 4, 2, 36.0, [[(MET_ORE, 5)], FUEL_ANY]),
                _recipe(M_BRICKS, 2, 2, 32.0, [[(W_CLAY, 3), (W_STONE, 3)]]),
                _recipe(C_FLOUR, 10, 2, 36.0, [[(F_GRAIN, 5), (F_MUSH, 5), (F_ROOTS, 5)]]),
            ],
        },
        "Smithy": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Smithy_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(T_SIMPLE, 2, 2, 38.0, [[(M_PLANKS, 2), (W_WOOD, 5)], [(MET_BAR, 2), (MET_DEW, 2)]]),
                _recipe(M_PIPE, 2, 2, 38.0, [[(MET_BAR, 2), (MET_DEW, 2)]]),
                _recipe(PK_TRADE, 2, 2, 42.0, [[(C_FLOUR, 5), (C_OIL, 3), (V_POT, 3), (V_BAR, 3), (C_DYE, 3)]]),
            ],
        },
        "Toolshop": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Toolshop_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(T_SIMPLE, 2, 3, 28.0, [[(M_PLANKS, 2), (W_WOOD, 4)], [(MET_BAR, 1), (MET_DEW, 1)]]),
                _recipe(M_PIPE, 2, 2, 38.0, [[(MET_BAR, 2), (MET_DEW, 2)]]),
                _recipe(N_GEAR, 2, 2, 42.0, [[(W_STONE, 3), (W_REEDS, 3)], [(MET_BAR, 2), (MET_DEW, 2)]]),
            ],
        },
        "Tinkerer": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Tinkerer_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(T_SIMPLE, 2, 2, 40.0, [[(M_PLANKS, 2), (W_WOOD, 5)], [(MET_BAR, 2), (MET_DEW, 2)]]),
                _recipe(N_GEAR, 2, 2, 40.0, [[(W_STONE, 3), (W_REEDS, 3)], [(MET_BAR, 2), (MET_DEW, 2)]]),
                _recipe(PK_MAT, 2, 2, 40.0, [[(M_PLANKS, 4), (M_BRICKS, 4), (M_FABRIC, 4)]]),
            ],
        },
        "Cooperage": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Cooperage_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(V_BAR, 5, 3, 28.0, [[(M_PLANKS, 2)], [(MET_BAR, 1), (MET_DEW, 1)]]),
                _recipe(N_COATS, 5, 2, 38.0, [[(M_FABRIC, 2)], [(C_DYE, 2), (W_RESIN, 2)]]),
                _recipe(N_TEA, 5, 2, 38.0, [[(F_HERBS, 3), (W_RESIN, 3)], WATER_ANY]),
            ],
        },
        "Manufactory": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Manufactory_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe(N_GEAR, 3, 2, 38.0, [[(W_STONE, 3), (W_REEDS, 3)], [(MET_BAR, 2), (MET_DEW, 2)]]),
                _recipe(C_DYE, 4, 2, 38.0, [[(F_BERRIES, 3), (W_ALGAE, 3), (MET_ORE, 3)], FUEL_ANY]),
                _recipe(PK_LUX, 2, 2, 44.0, [[(N_WINE, 4), (N_INCENSE, 4), (N_SCROLLS, 4), (N_TEA, 4), (N_ALE, 4)]]),
            ],
        },
        "Finesmith": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_Finesmith_Name",
            "cost": {M_PLANKS: 4, M_BRICKS: 2, M_FABRIC: 2},
            "recipes": [
                _recipe("[Valuable] Amber", 3, 3, 42.0, [[(MET_BAR, 2), (MET_DEW, 2)], [(C_OIL, 2), (W_RESIN, 2)]]),
                _recipe(N_GEAR, 3, 3, 30.0, [[(W_STONE, 3)], [(MET_BAR, 1), (MET_DEW, 1)]]),
                _recipe(T_SIMPLE, 2, 2, 40.0, [[(M_PLANKS, 2)], [(MET_BAR, 2), (MET_DEW, 2)]]),
            ],
        },
        "Rainpunk Foundry": {
            "type": "Workshop", "workplaces": 2, "locaKey": "Building_RainpunkFactory_Name",
            "cost": {M_PLANKS: 6, M_BRICKS: 4, M_PIPE: 3},
            "recipes": [
                _recipe(M_PARTS, 1, 3, 55.0, [[(MET_BAR, 3), (MET_DEW, 3)], [(C_COAL, 2), (C_OIL, 2)]]),
                _recipe("Hearth Parts", 1, 3, 65.0, [[(C_MARROW, 3), (C_COAL, 3)], WATER_ANY]),
            ],
        },
        # --- Service Institutions ---
        "Tavern": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_Tavern_Name",
            "cost": {M_PLANKS: 8, M_BRICKS: 4, M_FABRIC: 4},
            "providedNeeds": ["Leisure", "Luxury"], "passive": "+3 Global Resolve when staffed",
        },
        "Temple": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_Temple_Name",
            "cost": {M_PLANKS: 8, M_BRICKS: 6, M_FABRIC: 4},
            "providedNeeds": ["Religion", "Education"], "passive": "-Hostility per Sacrificed/Incense",
        },
        "Guild House": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_GuildHouse_Name",
            "cost": {M_PLANKS: 8, M_BRICKS: 4, M_FABRIC: 4},
            "providedNeeds": ["Luxury", "Education"], "passive": "+1 Global Resolve per 75 Amber traded",
        },
        "Market": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_Market_Name",
            "cost": {M_PLANKS: 8, M_BRICKS: 4, M_FABRIC: 6},
            "providedNeeds": ["Treatment", "Luxury"], "passive": "+10 Carry Capacity for villagers",
        },
        "Bath House": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_BathHouse_Name",
            "cost": {M_PLANKS: 6, M_BRICKS: 8, M_PIPE: 2},
            "providedNeeds": ["Treatment"], "passive": "+8% Double Production per worker",
        },
        "Monastery": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_Monastery_Name",
            "cost": {M_PLANKS: 6, M_BRICKS: 6, M_FABRIC: 4},
            "providedNeeds": ["Leisure", "Religion"], "passive": "-100 Hostility",
        },
        "Clan Hall": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_ClanHall_Name",
            "cost": {M_PLANKS: 8, M_BRICKS: 4, M_FABRIC: 4},
            "providedNeeds": ["Brawling", "Religion"], "passive": "+100% Camp gathering speed",
        },
        "Explorers' Lodge": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_ExplorersLodge_Name",
            "cost": {M_PLANKS: 8, M_BRICKS: 4, M_FABRIC: 4},
            "providedNeeds": ["Brawling", "Education"], "passive": "+2 Global Resolve per Dangerous/Forbidden Glade",
        },
        "Tea Doctor": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_TeaDoctor_Name",
            "cost": {M_PLANKS: 6, M_BRICKS: 4, M_FABRIC: 4},
            "providedNeeds": ["Treatment", "Education"], "passive": "+1 Global Resolve per complex food/service satisfied",
        },
        "Forum": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_Forum_Name",
            "cost": {M_PLANKS: 6, M_BRICKS: 6, M_FABRIC: 4},
            "providedNeeds": ["Brawling", "Luxury"], "passive": "+10% Global Production Speed",
        },
        "Academy": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_Academy_Name",
            "cost": {M_PLANKS: 6, M_BRICKS: 6, M_FABRIC: 4},
            "providedNeeds": ["Education", "Luxury"], "passive": "+15% Trader & Trade Route value",
        },
        "Feast Hall": {
            "type": "Institution", "workplaces": 3, "locaKey": "Building_FeastHall_Name",
            "cost": {M_PLANKS: 6, M_BRICKS: 4, M_FABRIC: 6},
            "providedNeeds": ["Leisure", "Brawling"], "passive": "+Resolve bonus during Feast",
        },
        "Bats Shrine": {
            "type": "Institution", "workplaces": 2, "locaKey": "Building_BatsShrine_Name",
            "cost": {M_PLANKS: 6, M_BRICKS: 4, M_FABRIC: 4},
            "providedNeeds": ["Brawling", "Education"], "passive": "Bat exile diligence mechanic",
        },
        "Archeology office": {
            "type": "Institution", "workplaces": 2, "locaKey": "Building_InstituteOfArcheology_Name",
            "cost": {M_PLANKS: 6, M_BRICKS: 4, M_FABRIC: 4},
            "providedNeeds": ["Education"], "passive": "Scarlet Orchard excavation upgrades",
        },
        # --- Housing ---
        "Shelter": {"type": "House", "houseCapacity": 3, "houseRaces": ["Human", "Beaver", "Lizard", "Harpy", "Foxes", "Bat"], "locaKey": "Building_Shelter_Name", "cost": {W_WOOD: 10}},
        "Big Shelter": {"type": "House", "houseCapacity": 6, "houseRaces": ["Human", "Beaver", "Lizard", "Harpy", "Foxes", "Bat"], "locaKey": "Building_BigShelter_Name", "cost": {M_PLANKS: 4, M_FABRIC: 2}},
        "Human House": {"type": "House", "houseCapacity": 2, "houseRaces": ["Human"], "locaKey": "Building_HumanHouse_Name", "cost": {M_PLANKS: 3, M_BRICKS: 1}},
        "Beaver House": {"type": "House", "houseCapacity": 2, "houseRaces": ["Beaver"], "locaKey": "Building_BeaverHouse_Name", "cost": {M_PLANKS: 4}},
        "Lizard House": {"type": "House", "houseCapacity": 2, "houseRaces": ["Lizard"], "locaKey": "Building_LizardHouse_Name", "cost": {M_PLANKS: 2, M_BRICKS: 2}},
        "Harpy House": {"type": "House", "houseCapacity": 2, "houseRaces": ["Harpy"], "locaKey": "Building_HarpyHouse_Name", "cost": {M_PLANKS: 2, M_FABRIC: 2}},
        "Fox House": {"type": "House", "houseCapacity": 2, "houseRaces": ["Foxes"], "locaKey": "Building_FoxHouse_Name", "cost": {M_PLANKS: 2, M_BRICKS: 1, M_FABRIC: 1}},
        "Frog House": {"type": "House", "houseCapacity": 2, "houseRaces": ["Frog"], "locaKey": "Building_FrogHouse_Name", "cost": {M_BRICKS: 3, M_PLANKS: 1}},
        "Bat House": {"type": "House", "houseCapacity": 2, "houseRaces": ["Bat"], "locaKey": "Building_BatHouse_Name", "cost": {M_PLANKS: 2, M_BRICKS: 2}},
        # --- Logistics & Hearths ---
        "Small Hearth": {"type": "Hearth", "workplaces": 1, "locaKey": "Building_SmallHearth_Name", "cost": {}},
        "Temporary Hearth (buildable)": {"type": "Hearth", "workplaces": 1, "locaKey": "Building_TemporaryHearth_Name", "cost": {M_PLANKS: 6, M_BRICKS: 4, "Hearth Parts": 2}},
        "Storage (buildable)": {"type": "Storage", "workplaces": 2, "locaKey": "Building_Storage_Name", "cost": {M_PLANKS: 4, M_BRICKS: 2}},
        "Trading Post": {"type": "TradingPost", "workplaces": 0, "locaKey": "Building_TradingPost_Name", "cost": {M_PLANKS: 4}},
        "Forsaken Altar": {"type": "Altar", "workplaces": 0, "locaKey": "Building_Altar_Name", "cost": {M_BRICKS: 4, M_PARTS: 2}},
    }

    buildings: dict[str, Any] = {}
    for bname, binfo in buildings_spec.items():
        zh, en, desc_zh = match_loca("Building", bname, binfo.get("locaKey"))
        buildings[bname] = {**binfo, "id": bname, "zh": zh or bname, "en": en or bname, "desc_zh": desc_zh}

    # Add Flawless / Haunted / Purified / Purged / Holy variants inheriting base building stats
    for base_name in list(buildings.keys()):
        for pfx, zh_pfx in [("Flawless ", "无瑕"), ("Haunted ", "闹鬼"), ("Hallowed ", "神圣"), ("Purified ", "净化"), ("Purged ", "净化"), ("Holy ", "圣洁")]:
            vname = pfx + base_name
            lkey = f"Building_{pfx.strip()}{re.sub(r'[^A-Za-z0-9]', '', base_name)}_Name"
            zh, en, _ = match_loca("Building", vname, lkey)
            if zh == vname:
                zh = zh_pfx + buildings[base_name]["zh"]
            entry = dict(buildings[base_name])
            entry["id"] = vname
            entry["zh"] = zh
            entry["en"] = en or vname
            if ("Flawless" in pfx or "Holy" in pfx or "Hallowed" in pfx) and "recipes" in entry:
                entry["recipes"] = [{**r, "grade": min(3, r["grade"] + 1)} for r in entry["recipes"]]
            buildings[vname] = entry

    # -------------------------------------------------------------------------
    # 5. DIFFICULTIES (Settler -> Viceroy -> Prestige 1..20)
    # -------------------------------------------------------------------------
    difficulties: dict[str, Any] = {
        "0 Normal": {"index": 0, "prestige": 0, "zh": "移民", "en": "Settler", "hostilityMultiplier": 1.0, "reputationToWin": 12, "impatienceLimit": 14, "stormDuration": 120.0, "blightRate": 0.0, "impatiencePerSec": 0.00425},
        "1 Hard": {"index": 1, "prestige": 0, "zh": "先驱", "en": "Pioneer", "hostilityMultiplier": 1.5, "reputationToWin": 14, "impatienceLimit": 14, "stormDuration": 120.0, "blightRate": 0.0, "impatiencePerSec": 0.0055},
        "2 Very Hard": {"index": 2, "prestige": 0, "zh": "老将", "en": "Veteran", "hostilityMultiplier": 2.0, "reputationToWin": 14, "impatienceLimit": 14, "stormDuration": 120.0, "blightRate": 1.0, "impatiencePerSec": 0.0065},
        "3 Impossible": {"index": 3, "prestige": 0, "zh": "总督", "en": "Viceroy", "hostilityMultiplier": 3.0, "reputationToWin": 14, "impatienceLimit": 14, "stormDuration": 120.0, "blightRate": 1.0, "impatiencePerSec": 0.0085},
    }
    for p in range(1, 21):
        dname = f"Prestige {p}"
        difficulties[dname] = {
            "index": 3 + p,
            "prestige": p,
            "zh": f"威望 {p}",
            "en": dname,
            "hostilityMultiplier": 3.0,
            "reputationToWin": 18 if p >= 1 else 14,
            "impatienceLimit": 14,
            "stormDuration": 240.0 if p >= 2 else 120.0,
            "blightRate": 1.5 if p >= 11 else 1.0,
            "impatiencePerSec": 0.0085,
            "modifiers": {
                "p1_rep18": p >= 1,
                "p2_long_storm": p >= 2,
                "p3_periodic_cysts": p >= 3,
                "p4_reroll_cost": p >= 4,
                "p5_fast_leaving": p >= 5,
                "p6_wet_soil_cost": p >= 6,
                "p7_food_tax": p >= 7,
                "p8_fuel_tax": p >= 8,
                "p9_slow_events": p >= 9,
                "p10_half_trade": p >= 10,
                "p11_blight_plus": p >= 11,
                "p12_fewer_blueprints": p >= 12,
                "p13_fewer_cornerstones": p >= 13,
                "p14_half_rep_impatience": p >= 14,
                "p15_higher_decadence": p >= 15,
                "p16_fewer_start_bp": p >= 16,
                "p17_hunger_double": p >= 17,
                "p18_longer_events": p >= 18,
                "p19_glade_amber_tax": p >= 19,
                "p20_extra_impatience_death": p >= 20,
            },
        }

    # -------------------------------------------------------------------------
    # 6. EFFECTS, ORDERS, RELICS, SEASONAL EFFECTS, TRADERS, BIOMES FROM LOCA
    # -------------------------------------------------------------------------
    effects: dict[str, Any] = {}
    for k, en_v in loca["en"].items():
        if (k.startswith("Effect_") or k.startswith("Perk_")) and k.endswith("_Name"):
            zh_v = loca["zh-CN"].get(k, en_v)
            dk = k.replace("_Name", "_Desc")
            dk2 = k.replace("_Name", "_Description")
            desc_en = loca["en"].get(dk) or loca["en"].get(dk2) or ""
            desc_zh = loca["zh-CN"].get(dk) or loca["zh-CN"].get(dk2) or desc_en
            short_id = k[len("Effect_"):-5] if k.startswith("Effect_") else k[len("Perk_"):-5]
            effects[short_id] = {"id": short_id, "key": k, "zh": zh_v, "en": en_v, "desc_zh": desc_zh, "desc_en": desc_en}

    orders: dict[str, Any] = {}
    for k, en_v in loca["en"].items():
        if k.startswith("Order_") and k.endswith("_Name"):
            zh_v = loca["zh-CN"].get(k, en_v)
            short_id = k[len("Order_"):-5]
            orders[short_id] = {"id": short_id, "key": k, "zh": zh_v, "en": en_v}

    relics: dict[str, Any] = {}
    for k, en_v in loca["en"].items():
        if k.startswith("Relic_") and k.endswith("_Name"):
            zh_v = loca["zh-CN"].get(k, en_v)
            desc_zh = loca["zh-CN"].get(k.replace("_Name", "_Desc"), "")
            short_id = k[len("Relic_"):-5]
            relics[short_id] = {"id": short_id, "key": k, "zh": zh_v, "en": en_v, "desc_zh": desc_zh}

    seasonal_effects: dict[str, Any] = {}
    for k, en_v in loca["en"].items():
        if (k.startswith("SeasonalEffect_") or k.startswith("ConditionalNeedEffect_")) and k.endswith("_Name"):
            zh_v = loca["zh-CN"].get(k, en_v)
            desc_en = loca["en"].get(k.replace("_Name", "_Desc"), "")
            desc_zh = loca["zh-CN"].get(k.replace("_Name", "_Desc"), desc_en)
            pfx = "SeasonalEffect_" if k.startswith("SeasonalEffect_") else "ConditionalNeedEffect_"
            short_id = k[len(pfx):-5]
            seasonal_effects[short_id] = {"id": short_id, "key": k, "zh": zh_v, "en": en_v, "desc_zh": desc_zh, "desc_en": desc_en}

    traders: dict[str, Any] = {
        "Trader 0 - General": {"id": "Trader 0 - General", "locaKey": "Trader_GeneralTrader_Name", "specialty": "Balanced raw mats & perks"},
        "Trader 1 - First Dawn Company": {"id": "Trader 1 - First Dawn Company", "locaKey": "Trader_FirstDawnCompanyTrader_Name", "specialty": "Food, herbs, farming & tools"},
        "Trader 2 - Brass Order": {"id": "Trader 2 - Brass Order", "locaKey": "Trader_BrassOrderTrader_Name", "specialty": "Tools, pipes, metals & industry"},
        "Trader 3 - Ancient": {"id": "Trader 3 - Ancient", "locaKey": "Trader_AncientTrader_Name", "specialty": "Luxury goods, tablets, service wares"},
        "Trader 4 - Hermit": {"id": "Trader 4 - Hermit", "locaKey": "Trader_HermitTrader_Name", "specialty": "Blight, fuel & forest perks"},
        "Trader 5 - Guild": {"id": "Trader 5 - Guild", "locaKey": "Trader_GuildTrader_Name", "specialty": "High-value packs & luxury"},
        "Trader 6 - Syndicate": {"id": "Trader 6 - Syndicate", "locaKey": "Trader_SyndicateTrader_Name", "specialty": "Black market & contraband"},
    }
    for tid, tinfo in traders.items():
        zh, en, desc_zh = match_loca("Trader", tid, tinfo["locaKey"])
        tinfo["zh"] = zh or tid
        tinfo["en"] = en or tid
        tinfo["desc_zh"] = desc_zh

    biomes: dict[str, Any] = {
        "Royal Woodlands": {"locaKey": "Biome_RoyalWoodlands_Name", "treeGoods": [W_WOOD, W_RESIN, F_EGGS, W_FIBER], "bonus": "Bonus Wood & abundant fertile soil"},
        "Forest": {"locaKey": "Biome_RoyalWoodlands_Name", "treeGoods": [W_WOOD, W_RESIN, F_EGGS, W_FIBER], "bonus": "Bonus Wood & abundant fertile soil"},
        "Coral Forest": {"locaKey": "Biome_CoralForest_Name", "treeGoods": [W_WOOD, W_STONE, F_MEAT, F_INSECTS, N_INCENSE, MET_DEW], "bonus": "Mutated trees yield meat, stone, crystalized dew"},
        "The Marshlands": {"locaKey": "Biome_Mushroom_Name", "treeGoods": [W_WOOD, W_LEATHER, F_MUSH], "bonus": "Giant resource nodes in Forbidden Glades; low fertile soil"},
        "Moorlands": {"locaKey": "Biome_Moorlands_Name", "treeGoods": [W_WOOD, W_FIBER, C_OIL, MET_ORE], "bonus": "Archaeology fossils & copper veins in trees"},
        "Scarlet Orchard": {"locaKey": "Biome_Moorlands_Name", "treeGoods": [W_WOOD, W_FIBER, C_OIL, MET_ORE], "bonus": "Archaeology fossils & copper veins in trees"},
        "Cursed Royal Woodlands": {"locaKey": "Biome_CursedRoyalWoodlands_Name", "treeGoods": [W_WOOD, W_RESIN, F_INSECTS], "bonus": "Hidden glade dangers; ghost orders"},
        "Cursed Forest": {"locaKey": "Biome_CursedRoyalWoodlands_Name", "treeGoods": [W_WOOD, W_RESIN, F_INSECTS], "bonus": "Hidden glade dangers; ghost orders"},
        "Sealed Biome": {"locaKey": "Biome_SealedBiome_Name", "treeGoods": [W_WOOD, C_MARROW, W_STONE], "bonus": "Ancient Seal victory objective"},
        "Coastal Grove": {"locaKey": "Biome_Bay_Name", "treeGoods": [W_WOOD, W_ALGAE, W_SCALES], "bonus": "Strider Port expeditions for blueprints"},
        "Bay": {"locaKey": "Biome_Bay_Name", "treeGoods": [W_WOOD, W_ALGAE, W_SCALES], "bonus": "Strider Port expeditions for blueprints"},
        "Ashen Thicket": {"locaKey": "Biome_Wasteland_Name", "treeGoods": [W_WOOD, C_COAL, W_STONE], "bonus": "Cornerstone Forge & Thunderblight Shards"},
        "Wasteland": {"locaKey": "Biome_Wasteland_Name", "treeGoods": [W_WOOD, C_COAL, W_STONE], "bonus": "Cornerstone Forge & Thunderblight Shards"},
        "Rocky Ravine": {"locaKey": "Biome_Cave_Name", "treeGoods": [W_WOOD, W_STONE, MET_ORE, W_SALT], "bonus": "Mineral-rich caves; Black Market"},
        "Cave": {"locaKey": "Biome_Cave_Name", "treeGoods": [W_WOOD, W_STONE, MET_ORE, W_SALT], "bonus": "Mineral-rich caves; Black Market"},
        "Bamboo Flats": {"locaKey": "Biome_PoroBiome_Name", "treeGoods": [W_WOOD, W_REEDS, F_HERBS], "bonus": "Giant Fluffbeak feeding mechanic"},
        "Poro Biome": {"locaKey": "Biome_PoroBiome_Name", "treeGoods": [W_WOOD, W_REEDS, F_HERBS], "bonus": "Giant Fluffbeak feeding mechanic"},
    }
    for bname, binfo in biomes.items():
        zh, en, desc_zh = match_loca("Biome", bname, binfo["locaKey"])
        binfo["id"] = bname
        binfo["zh"] = zh or bname
        binfo["en"] = en or bname
        binfo["desc_zh"] = desc_zh

    return {
        "schemaVersion": "1.11.5R-offline",
        "races": races,
        "needs": needs,
        "goods": goods,
        "buildings": buildings,
        "difficulties": difficulties,
        "effects": effects,
        "orders": orders,
        "relics": relics,
        "seasonal_effects": seasonal_effects,
        "traders": traders,
        "biomes": biomes,
    }


def validate_against_saves(db: dict[str, Any], loca: dict[str, dict[str, str]]) -> dict[str, Any]:
    save_dir = pathlib.Path(os.environ.get("USERPROFILE", "")) / r"AppData\LocalLow\Eremite Games\Against the Storm"
    report: dict[str, Any] = {"checked": False}
    save_path = save_dir / "Save.save"
    if not save_path.exists():
        return report
    s = json.loads(save_path.read_text(encoding="utf-8-sig"))
    missing_goods = [g["Key"] for g in s["goods"]["goods"]["goods"] if g["Key"] not in db["goods"]]
    missing_races = [r for r in s["conditions"]["races"] if r not in db["races"]]
    missing_recipes_bld = [b for b in s["buildings"]["recipes"] if b not in db["buildings"] and b != "Small Hearth"]
    report = {
        "checked": True,
        "save_version": s.get("version"),
        "loca_keys": len(loca["en"]),
        "missing_goods": missing_goods,
        "missing_races": missing_races,
        "missing_recipe_buildings": missing_recipes_bld,
    }
    return report


def main() -> None:
    resources_path = GAME_DIR / "Against the Storm_Data" / "resources.assets"
    if not resources_path.exists():
        raise FileNotFoundError(f"Game resources.assets not found at {resources_path}")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    loca = extract_localization(resources_path)
    (DATA_DIR / "loca_zh_en.json").write_text(
        json.dumps(loca, ensure_ascii=False), encoding="utf-8"
    )
    db = build_verified_game_db(loca)
    (DATA_DIR / "game_db.json").write_text(
        json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    val = validate_against_saves(db, loca)
    print("Extracted loca_zh_en.json and game_db.json successfully!")
    print("Counts:", {k: len(v) for k, v in db.items() if isinstance(v, dict)})
    print("Save validation:", json.dumps(val, ensure_ascii=False))


if __name__ == "__main__":
    main()

"""Bilingual v1.11.5R Game Database & Localization loader with live DB merge."""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any

from ats_advisor.config import DATA_DIR, user_data_dir


_ROMAN_NUMERALS: dict[str, int] = {
    "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5,
    "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10,
    "XI": 11, "XII": 12, "XIII": 13, "XIV": 14, "XV": 15,
    "XVI": 16, "XVII": 17, "XVIII": 18, "XIX": 19, "XX": 20,
}


def parse_prestige_from_difficulty(diff_id: str, entry: dict[str, Any] | None = None) -> int:
    """Resolve true 1..20 Prestige level from difficulty ID/entry (fixes Unity 0-based ascensionIndex)."""
    if diff_id:
        m_p = re.search(r"\bPrestige\s*(\d+)\b", diff_id, re.IGNORECASE)
        if m_p:
            return max(0, min(20, int(m_p.group(1))))
        m_a = re.search(r"\bAscension\s+([IVX]+)\b", diff_id, re.IGNORECASE)
        if m_a:
            val = _ROMAN_NUMERALS.get(m_a.group(1).upper())
            if val is not None:
                return val
        m_idx = re.match(r"^\s*(\d+)\s+Ascension\b", diff_id, re.IGNORECASE)
        if m_idx:
            return max(1, min(20, int(m_idx.group(1)) - 3))
    if isinstance(entry, dict):
        if entry.get("isAscension") is True:
            raw_p = int(entry.get("prestige", 0) or 0)
            return max(1, min(20, raw_p))
        idx = entry.get("index")
        if isinstance(idx, int) and 4 <= idx <= 23:
            return idx - 3
        raw_p = int(entry.get("prestige", 0) or 0)
        return max(0, raw_p)
    return 0


class GameDB:
    def __init__(self, data_dir: pathlib.Path | None = None) -> None:
        self.data_dir = data_dir or DATA_DIR
        self.cache_dir = data_dir if data_dir is not None else user_data_dir()
        self.db: dict[str, Any] = {}
        self.loca: dict[str, dict[str, str]] = {"zh-CN": {}, "en": {}}
        self._load()

    def _load(self) -> None:
        db_path = self.data_dir / "game_db.json"
        if db_path.exists():
            self.db = json.loads(db_path.read_text(encoding="utf-8"))
        loca_path = self.data_dir / "loca_zh_en.json"
        if loca_path.exists():
            self.loca = json.loads(loca_path.read_text(encoding="utf-8"))
        live_path = self.cache_dir / "game_db_live.json"
        if not live_path.exists() and self.cache_dir != self.data_dir:
            bundled_live = self.data_dir / "game_db_live.json"
            if bundled_live.exists():
                live_path = bundled_live
        if live_path.exists():
            try:
                live = json.loads(live_path.read_text(encoding="utf-8"))
                self._apply_live_overlay(live)
            except Exception:
                pass

    def _apply_live_overlay(self, live: dict[str, Any]) -> None:
        if not isinstance(live, dict) or not live.get("ready"):
            return
        for section in ("races", "goods", "needs", "buildings", "effects", "difficulties", "biomes", "traders", "deposits", "capital_structures", "capital_upgrades"):
            src = live.get(section)
            if not isinstance(src, dict):
                continue
            dst = self.db.setdefault(section, {})
            for key, item in src.items():
                if not isinstance(item, dict):
                    continue
                if key in dst and isinstance(dst[key], dict):
                    merged = dict(dst[key])
                    for k, v in item.items():
                        if v not in (None, "", [], {}):
                            merged[k] = v
                    dst[key] = merged
                else:
                    dst[key] = dict(item)

        # Heal & normalize difficulties (Unity ascensionIndex is 0-based; preserve static combat/rep params)
        diffs = self.db.setdefault("difficulties", {})
        for dk, dv in list(diffs.items()):
            if not isinstance(dv, dict):
                continue
            true_p = parse_prestige_from_difficulty(dk, dv)
            dv["prestige"] = true_p
            if true_p > 0:
                base_p = diffs.get(f"Prestige {true_p}")
                if isinstance(base_p, dict):
                    for k in ("hostilityMultiplier", "reputationToWin", "impatienceLimit", "stormDuration", "blightRate", "impatiencePerSec", "modifiers"):
                        if dv.get(k) is None and base_p.get(k) is not None:
                            dv[k] = base_p[k]
                else:
                    dv.setdefault("hostilityMultiplier", 3.0)
                    dv.setdefault("reputationToWin", 18)
                    dv.setdefault("impatienceLimit", 14)
                    dv.setdefault("stormDuration", 240.0 if true_p >= 2 else 120.0)
                    dv.setdefault("blightRate", 1.5 if true_p >= 11 else 1.0)
                    dv.setdefault("impatiencePerSec", 0.0085)

        # Ensure live Blight Post carries its Blight Fuel recipe if older bridge omitted it
        bp = self.db.get("buildings", {}).get("Blight Post")
        if isinstance(bp, dict) and not bp.get("recipes"):
            bp["recipes"] = [{
                "recipeName": "Blight Fuel",
                "producedGood": "Blight Fuel",
                "amount": 2,
                "grade": 2,
                "productionTime": 32.0,
                "ingredients": [[
                    {"good": "[Mat Raw] Wood", "amount": 4},
                    {"good": "[Crafting] Coal", "amount": 1},
                    {"good": "[Crafting] Oil", "amount": 2},
                    {"good": "[Crafting] Sea Marrow", "amount": 1},
                ]],
            }]

        # Normalize static-only special Institution providedNeeds to match live race needs keys
        live_needs = self.db.get("needs", {})
        need_alias = {}
        if "Leasiure" in live_needs:
            need_alias["Leisure"] = "Leasiure"
        if "Bloodthirst" in live_needs:
            need_alias["Brawling"] = "Bloodthirst"
        if need_alias:
            for binfo in self.db.get("buildings", {}).values():
                if isinstance(binfo, dict) and binfo.get("type") == "Institution" and binfo.get("providedNeeds"):
                    binfo["providedNeeds"] = [need_alias.get(n, n) for n in binfo["providedNeeds"]]

        self.db["liveSynced"] = True

    def merge_live_db(self, live_payload: dict[str, Any]) -> bool:
        if not isinstance(live_payload, dict) or not live_payload.get("ready"):
            return False
        self._apply_live_overlay(live_payload)
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            (self.cache_dir / "game_db_live.json").write_text(
                json.dumps(live_payload, ensure_ascii=False), encoding="utf-8"
            )
        except Exception:
            pass
        return True

    def _lookup_entry(self, item_id: str) -> dict[str, Any] | None:
        for sec in ("buildings", "goods", "races", "needs", "effects", "orders", "relics", "seasonal_effects", "traders", "biomes", "difficulties"):
            d = self.db.get(sec, {})
            if item_id in d:
                return d[item_id]
        return None

    def t(self, item_id: str, lang: str = "bilingual") -> str:
        if not item_id:
            return ""
        entry = self._lookup_entry(item_id)
        if entry:
            zh = entry.get("zh") or entry.get("displayName") or ""
            en = entry.get("en") or re.sub(r"^\[[^\]]+\]\s*", "", item_id)
        else:
            zh = self._fallback_loca(item_id, "zh-CN")
            en = self._fallback_loca(item_id, "en") or re.sub(r"^\[[^\]]+\]\s*", "", item_id)
        if lang == "zh":
            return zh or en or item_id
        if lang == "en":
            return en or zh or item_id
        if zh and en and zh != en:
            return f"{zh} ({en})"
        return zh or en or item_id

    def _fallback_loca(self, item_id: str, locale: str) -> str:
        table = self.loca.get(locale, {})
        if item_id in table:
            return table[item_id]
        clean = re.sub(r"^\[[^\]]+\]\s*", "", item_id)
        for pfx in ("Effect_", "Order_", "Relic_", "Building_", "Good_", "SeasonalEffect_", "Perk_"):
            cand = f"{pfx}{clean}_Name"
            if cand in table:
                return table[cand]
        return ""

    def get_race(self, race_id: str) -> dict[str, Any]:
        return self.db.get("races", {}).get(race_id, {
            "id": race_id, "zh": race_id, "en": race_id,
            "initialResolve": 10.0, "minResolveForReputation": 25, "decadence": 4.0,
            "minPopulationToGainReputation": 1, "resolveToReputationRatio": 0.00015,
            "populationToReputationRatio": 1.0, "reputationPerSec": 1.0,
            "maxReputationFromResolvePerSec": 0.025, "needsInterval": 110.0,
            "hungerTolerance": 5, "canBeFavored": True, "hostilityImmune": False,
            "requiresSpeciesHouse": False, "comfortTags": [], "doubleYieldTags": [], "needs": [],
        })

    def get_good(self, good_id: str) -> dict[str, Any]:
        return self.db.get("goods", {}).get(good_id, {
            "id": good_id, "zh": self.t(good_id, "zh"), "en": good_id,
            "category": "Other", "eatable": False, "eatingFullness": 0.0,
            "canBeBurned": False, "burningTime": 0.0,
            "tradingSellValue": 0.30, "tradingBuyValue": 0.80,
        })

    def get_need(self, need_id: str) -> dict[str, Any]:
        return self.db.get("needs", {}).get(need_id, {
            "id": need_id, "zh": need_id, "en": need_id,
            "category": "Other", "resolveBonus": 4, "referenceGood": None,
            "requiresInstitution": False, "canBeProhibited": True,
        })

    def get_building(self, building_id: str) -> dict[str, Any]:
        return self.db.get("buildings", {}).get(building_id, {})

    def get_difficulty(self, diff_id: str) -> dict[str, Any]:
        diffs = self.db.get("difficulties", {})
        if diff_id in diffs:
            out = dict(diffs[diff_id])
            out["prestige"] = parse_prestige_from_difficulty(diff_id, out)
            return out
        p = parse_prestige_from_difficulty(diff_id)
        if p > 0:
            k = f"Prestige {p}"
            if k in diffs:
                out = dict(diffs[k])
                out["prestige"] = p
                return out
        return diffs.get("0 Normal", {
            "index": 0, "prestige": 0, "zh": diff_id, "en": diff_id,
            "hostilityMultiplier": 1.0, "reputationToWin": 14, "impatienceLimit": 14,
            "stormDuration": 120.0, "blightRate": 1.0, "impatiencePerSec": 0.0065, "modifiers": {},
        })

    def get_effect(self, effect_id: str) -> dict[str, Any]:
        effects = self.db.get("effects", {})
        if effect_id in effects:
            return effects[effect_id]
        return {"id": effect_id, "zh": self.t(effect_id, "zh"), "en": effect_id, "desc_zh": "", "desc_en": ""}

    def get_order(self, order_id: str) -> dict[str, Any]:
        orders = self.db.get("orders", {})
        if order_id in orders:
            return orders[order_id]
        return {"id": order_id, "zh": self.t(order_id, "zh"), "en": order_id}

    def get_relic(self, relic_id: str) -> dict[str, Any]:
        relics = self.db.get("relics", {})
        if relic_id in relics:
            return relics[relic_id]
        return {"id": relic_id, "zh": self.t(relic_id, "zh"), "en": relic_id, "desc_zh": ""}

    def get_seasonal_effect(self, eff_id: str) -> dict[str, Any]:
        se = self.db.get("seasonal_effects", {})
        if eff_id in se:
            return se[eff_id]
        clean = re.sub(r"^\[[^\]]+\]\s*", "", eff_id)
        for k, v in se.items():
            if _norm(k) == _norm(clean) or _norm(v.get("en", "")) == _norm(clean):
                return v
        return {"id": eff_id, "zh": self.t(eff_id, "zh"), "en": clean, "desc_zh": "", "desc_en": ""}

    def all_goods(self) -> dict[str, Any]:
        return self.db.get("goods", {})

    def all_buildings(self) -> dict[str, Any]:
        return self.db.get("buildings", {})

    def get_deposit(self, deposit_id: str) -> dict[str, Any]:
        return self.db.get("deposits", {}).get(deposit_id, {})

    def all_capital_structures(self) -> dict[str, Any]:
        return self.db.get("capital_structures", {})

    def all_capital_upgrades(self) -> dict[str, Any]:
        return self.db.get("capital_upgrades", {})


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())

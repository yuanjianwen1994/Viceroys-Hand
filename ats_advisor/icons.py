"""Local disk icon cache, read-only live-bridge sprite fetcher, and bespoke dark-fantasy SVG fallbacks."""
from __future__ import annotations

import hashlib
import os
import pathlib
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from ats_advisor.config import user_data_dir

VALID_KINDS = frozenset({
    "race",
    "race_round",
    "race_wide",
    "good",
    "building",
    "biome",
    "effect",
    "order",
    "trader",
    "season",
    "ui",
})

_GAME_FETCHABLE_KINDS = VALID_KINDS - {"season", "ui"}
_PNG_SIG = b"\x89PNG\r\n\x1a\n"

_LOCK = threading.Lock()
_BRIDGE_DOWN_UNTIL: float = 0.0
_MISS_UNTIL: dict[tuple[str, str], float] = {}
_IN_FLIGHT: set[tuple[str, str]] = set()
_ICON_CACHE_GENERATION: int = 0
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="AtsIconPrefetch")


def icon_cache_dir() -> pathlib.Path:
    """Return local-only directory storing PNG sprites extracted from the player's own game."""
    return user_data_dir() / "icons"


def icon_cache_generation() -> int:
    """Monotonic counter incremented whenever a new live PNG icon finishes caching."""
    with _LOCK:
        return _ICON_CACHE_GENERATION


def _cache_path(kind: str, item_id: str) -> pathlib.Path:
    safe_kind = kind if kind in VALID_KINDS else "ui"
    safe_prefix = re.sub(r"[^a-zA-Z0-9._-]+", "_", item_id).strip("_")[:40] or "item"
    digest = hashlib.sha1(f"{safe_kind}:{item_id}".encode("utf-8")).hexdigest()[:12]
    return icon_cache_dir() / safe_kind / f"{safe_prefix}_{digest}.png"


def get_cached_png_path(kind: str, item_id: str) -> pathlib.Path | None:
    """Return cached PNG path if valid PNG exists on local disk, else None."""
    if kind not in _GAME_FETCHABLE_KINDS or not item_id:
        return None
    p = _cache_path(kind, item_id)
    try:
        if not p.is_file() or p.stat().st_size <= 64:
            return None
        with p.open("rb") as fh:
            if fh.read(8) != _PNG_SIG:
                return None
        return p
    except OSError:
        return None


def has_cached_game_icons() -> bool:
    """Return True if at least one genuine game PNG icon has been cached locally."""
    root = icon_cache_dir()
    if not root.exists():
        return False
    try:
        for _ in root.rglob("*.png"):
            return True
    except OSError:
        return False
    return False


def _fetch_and_cache_png(kind: str, item_id: str, live_bridge_url: str, timeout: float = 0.45) -> bytes | None:
    global _BRIDGE_DOWN_UNTIL, _ICON_CACHE_GENERATION
    if kind not in _GAME_FETCHABLE_KINDS or not item_id or len(item_id) > 200:
        return None

    now = time.monotonic()
    key = (kind, item_id)
    with _LOCK:
        if now < _BRIDGE_DOWN_UNTIL or now < _MISS_UNTIL.get(key, 0.0):
            return None

    url = f"{live_bridge_url.rstrip('/')}/api/icon?kind={urllib.parse.quote(kind, safe='')}&id={urllib.parse.quote(item_id, safe='')}"
    try:
        req = urllib.request.Request(url, headers={"Accept": "image/png"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                with _LOCK:
                    _MISS_UNTIL[key] = time.monotonic() + 60.0
                return None
            data = resp.read()
    except urllib.error.HTTPError as exc:
        with _LOCK:
            if exc.code in (400, 404):
                _MISS_UNTIL[key] = time.monotonic() + 60.0
            else:
                _BRIDGE_DOWN_UNTIL = time.monotonic() + 10.0
        return None
    except Exception:
        with _LOCK:
            _BRIDGE_DOWN_UNTIL = time.monotonic() + 10.0
        return None

    if len(data) <= 64 or not data.startswith(_PNG_SIG):
        with _LOCK:
            _MISS_UNTIL[key] = time.monotonic() + 60.0
        return None

    dst = _cache_path(kind, item_id)
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(f".tmp_{threading.get_ident()}")
        tmp.write_bytes(data)
        os.replace(tmp, dst)
        with _LOCK:
            _ICON_CACHE_GENERATION += 1
    except OSError:
        pass
    return data


def get_icon(
    kind: str,
    item_id: str,
    live_bridge_url: str = "http://127.0.0.1:27182",
    allow_live_fetch: bool = True,
) -> tuple[bytes, str, str]:
    """Return (icon_bytes, content_type, source) with local PNG cache -> live bridge -> SVG fallback."""
    norm_kind = kind if kind in VALID_KINDS else "ui"
    norm_id = (item_id or "").strip()

    if norm_kind in _GAME_FETCHABLE_KINDS and norm_id:
        cached = get_cached_png_path(norm_kind, norm_id)
        if cached is not None:
            try:
                return cached.read_bytes(), "image/png", "game_cache"
            except OSError:
                pass
        if allow_live_fetch:
            fetched = _fetch_and_cache_png(norm_kind, norm_id, live_bridge_url)
            if fetched is not None:
                return fetched, "image/png", "game_live"

    return render_fallback_svg(norm_kind, norm_id), "image/svg+xml; charset=utf-8", "svg_fallback"


def prefetch_icon_async(kind: str, item_id: str, live_bridge_url: str) -> None:
    """Queue a non-blocking background fetch for Qt desktop UI icons."""
    if kind not in _GAME_FETCHABLE_KINDS or not item_id or len(item_id) > 200:
        return
    if get_cached_png_path(kind, item_id) is not None:
        return
    key = (kind, item_id)
    now = time.monotonic()
    with _LOCK:
        if key in _IN_FLIGHT or now < _BRIDGE_DOWN_UNTIL or now < _MISS_UNTIL.get(key, 0.0):
            return
        _IN_FLIGHT.add(key)

    def _task() -> None:
        try:
            _fetch_and_cache_png(kind, item_id, live_bridge_url, timeout=0.6)
        finally:
            with _LOCK:
                _IN_FLIGHT.discard(key)

    try:
        _EXECUTOR.submit(_task)
    except RuntimeError:
        with _LOCK:
            _IN_FLIGHT.discard(key)


# ---------------------------------------------------------------------------
# Bespoke MIT-licensed Storm-Forge Dark Fantasy SVG Fallbacks (48x48)
# ---------------------------------------------------------------------------

def _svg_wrap(accent: str, inner: str, ring_tint: str = "#9a7340") -> bytes:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" width="48" height="48">'
        '<defs>'
        '<radialGradient id="bg" cx="50%" cy="35%" r="70%">'
        '<stop offset="0%" stop-color="#1b2432"/>'
        '<stop offset="100%" stop-color="#0b1017"/>'
        '</radialGradient>'
        f'<radialGradient id="glow" cx="50%" cy="50%" r="50%">'
        f'<stop offset="0%" stop-color="{accent}" stop-opacity="0.24"/>'
        f'<stop offset="100%" stop-color="{accent}" stop-opacity="0"/>'
        '</radialGradient>'
        '</defs>'
        '<rect x="2" y="2" width="44" height="44" rx="9" fill="url(#bg)" stroke="' + ring_tint + '" stroke-width="1.6"/>'
        '<rect x="4.5" y="4.5" width="39" height="39" rx="7" fill="url(#glow)" stroke="rgba(255,240,210,0.08)" stroke-width="0.9"/>'
        + inner
        + '</svg>'
    )
    return svg.encode("utf-8")


_RACE_STYLES: dict[str, tuple[str, str]] = {
    "human": ("#60a5fa", '<path d="M24 12a6 6 0 1 1 0 12 6 6 0 0 1 0-12zm-10 23c0-5.5 4.5-9 10-9s10 3.5 10 9v2H14v-2z" fill="#93c5fd"/><path d="M18 14l6-4 6 4" fill="none" stroke="#f5c26b" stroke-width="1.8" stroke-linecap="round"/>'),
    "beaver": ("#d97706", '<circle cx="24" cy="23" r="9" fill="#b45309"/><circle cx="17" cy="15" r="3" fill="#b45309"/><circle cx="31" cy="15" r="3" fill="#b45309"/><rect x="21" y="26" width="2.6" height="5" rx="0.8" fill="#fef3c7"/><rect x="24.4" y="26" width="2.6" height="5" rx="0.8" fill="#fef3c7"/><circle cx="20.5" cy="21" r="1.4" fill="#0b1017"/><circle cx="27.5" cy="21" r="1.4" fill="#0b1017"/>'),
    "lizard": ("#ef4444", '<path d="M15 32c2-9 5-17 11-19l5 3-3 5c3 1 5 4 4 9-3 3-8 4-17 2z" fill="#dc2626"/><path d="M19 14l2-4 3 3 3-3 2 4" fill="#f59e0b"/><circle cx="27" cy="21" r="1.5" fill="#fef08a"/>'),
    "harpy": ("#c084fc", '<path d="M11 26c4-9 11-13 13-13s9 4 13 13c-4-2-7-1-9 2l-4 7-4-7c-2-3-5-4-9-2z" fill="#a855f7"/><circle cx="24" cy="19" r="3.6" fill="#f3e8ff"/>'),
    "fox": ("#fb923c", '<path d="M13 13l7 6h8l7-6-2 13-9 9-9-9-2-13z" fill="#ea580c"/><path d="M18 24l6 8 6-8z" fill="#ffedd5"/><circle cx="20" cy="21" r="1.3" fill="#0b1017"/><circle cx="28" cy="21" r="1.3" fill="#0b1017"/>'),
    "frog": ("#34d399", '<ellipse cx="24" cy="26" rx="11" ry="8" fill="#10b981"/><circle cx="18" cy="17" r="4" fill="#34d399"/><circle cx="30" cy="17" r="4" fill="#34d399"/><circle cx="18" cy="17" r="1.6" fill="#0b1017"/><circle cx="30" cy="17" r="1.6" fill="#0b1017"/><path d="M18 28q6 3 12 0" fill="none" stroke="#a7f3d0" stroke-width="1.6" stroke-linecap="round"/>'),
    "bat": ("#a3a3a3", '<path d="M9 20c4-1 7 1 10 4l5-6 5 6c3-3 6-5 10-4-2 6-5 10-10 11l-5 4-5-4c-5-1-8-5-10-11z" fill="#78716c"/><path d="M21 15l3 4 3-4" fill="#e7e5e4"/>'),
}


def render_fallback_svg(kind: str, item_id: str) -> bytes:
    """Render an original dark-fantasy SVG badge matching entity kind and category."""
    low = (item_id or "").lower()

    if kind in ("race", "race_round", "race_wide"):
        for key, (accent, inner) in _RACE_STYLES.items():
            if key in low:
                return _svg_wrap(accent, inner)
        return _svg_wrap("#f5c26b", '<circle cx="24" cy="19" r="6" fill="#e2d5bc"/><path d="M14 35c0-5 4.5-9 10-9s10 4 10 9z" fill="#c2a77d"/>')

    if kind == "season":
        if low in ("0", "drizzle", "雨季"):
            return _svg_wrap("#34d399", '<path d="M24 11c5 7 9 12 9 17a9 9 0 0 1-18 0c0-5 4-10 9-17z" fill="#34d399"/><path d="M21 28a3 3 0 0 0 3 3" fill="none" stroke="#ecfdf5" stroke-width="1.8" stroke-linecap="round"/>', "#2d8a68")
        if low in ("1", "clearance", "晴季"):
            return _svg_wrap("#f59e0b", '<circle cx="24" cy="24" r="7" fill="#fbbf24"/><path d="M24 10v4M24 34v4M10 24h4M34 24h4M14 14l3 3M31 31l3 3M34 14l-3 3M17 31l-3 3" stroke="#fcd34d" stroke-width="2" stroke-linecap="round"/>', "#b8822d")
        return _svg_wrap("#ef4444", '<path d="M14 26a6 6 0 0 1 1-11.8A8 8 0 0 1 30 13a6 6 0 0 1 3 11H14z" fill="#94a3b8"/><path d="M25 23l-4 7h4l-2 7 7-9h-4l2-5z" fill="#f87171"/>', "#993d4b")

    if kind == "good":
        if "[food" in low:
            return _svg_wrap("#84cc16", '<path d="M14 26c0-6 4.5-11 10-11s10 5 10 11v4H14v-4z" fill="#d97706"/><path d="M17 20l4 2M24 18v4M31 20l-4 2" stroke="#fef3c7" stroke-width="1.7" stroke-linecap="round"/><rect x="13" y="30" width="22" height="3.5" rx="1.5" fill="#92400e"/>')
        if "[tools]" in low:
            return _svg_wrap("#38bdf8", '<path d="M15 33l12-12m-3-3l5-5 4 4-5 5m-8 4l6 6m-11-9l4 4" stroke="#93c5fd" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" fill="none"/>')
        if "[packs]" in low:
            return _svg_wrap("#f59e0b", '<rect x="13" y="16" width="22" height="19" rx="3" fill="#b45309" stroke="#fcd34d" stroke-width="1.4"/><path d="M13 23h22M20 16v-3h8v3" fill="none" stroke="#fde68a" stroke-width="1.8"/>')
        if "[valuable]" in low or "amber" in low:
            return _svg_wrap("#fbbf24", '<polygon points="24,10 35,20 30,36 18,36 13,20" fill="#f59e0b" stroke="#fde68a" stroke-width="1.4"/><polygon points="24,14 30,21 24,31 18,21" fill="#fef08a" fill-opacity="0.45"/>')
        if "[crafting]" in low or "coal" in low or "oil" in low or "wood" in low:
            return _svg_wrap("#f97316", '<path d="M24 11c3 6 9 9 9 16a9 9 0 1 1-18 0c0-4 2-7 5-10 0 3 2 4 4 4-1-4 0-7 0-10z" fill="#fb923c"/><path d="M24 23c2 3 4 4.5 4 7.5a4 4 0 1 1-8 0c0-2 1.5-4 4-7.5z" fill="#fde047"/>')
        if "[needs]" in low:
            return _svg_wrap("#a78bfa", '<path d="M16 14h16v6c0 5-3.5 9-8 10-4.5-1-8-5-8-10v-6z" fill="#8b5cf6" stroke="#ddd6fe" stroke-width="1.4"/><path d="M24 30v6M18 36h12" stroke="#ddd6fe" stroke-width="2" stroke-linecap="round"/>')
        return _svg_wrap("#cbd5e1", '<polygon points="24,11 35,17.5 35,30.5 24,37 13,30.5 13,17.5" fill="#475569" stroke="#cbd5e1" stroke-width="1.4"/><path d="M13 17.5L24 24l11-6.5M24 24v13" stroke="#e2e8f0" stroke-width="1.3" fill="none"/>')

    if kind == "building":
        return _svg_wrap("#f59e0b", '<path d="M11 23L24 12l13 11v13H11V23z" fill="#334155" stroke="#f5c26b" stroke-width="1.6"/><rect x="20" y="25" width="8" height="11" fill="#f59e0b" fill-opacity="0.75"/><path d="M17 18l7-6 7 6" fill="none" stroke="#fde68a" stroke-width="1.5"/>')

    if kind == "biome":
        return _svg_wrap("#34d399", '<path d="M10 33l8-13 6 7 5-9 9 15H10z" fill="#10b981" fill-opacity="0.75"/><circle cx="32" cy="16" r="3.5" fill="#fbbf24"/>')

    if kind == "effect":
        return _svg_wrap("#c084fc", '<polygon points="24,10 37,24 24,38 11,24" fill="#6d28d9" stroke="#e9d5ff" stroke-width="1.5"/><circle cx="24" cy="24" r="4.5" fill="#f5c26b"/>')

    if kind == "order":
        return _svg_wrap("#ef4444", '<circle cx="24" cy="24" r="10" fill="#991b1b" stroke="#fca5a5" stroke-width="1.5"/><path d="M20 24l3 3 6-6" fill="none" stroke="#fef2f2" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>')

    if kind == "trader":
        return _svg_wrap("#fbbf24", '<path d="M24 12v22M14 18h20M14 18l-3 7h6l-3-7zm20 0l-3 7h6l-3-7zM17 34h14" fill="none" stroke="#fcd34d" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>')

    # UI emblems
    if low == "reputation":
        return _svg_wrap("#38bdf8", '<path d="M24 11l3.6 7.4 8.2 1.2-5.9 5.8 1.4 8.1L24 29.7l-7.3 3.8 1.4-8.1-5.9-5.8 8.2-1.2z" fill="#38bdf8" stroke="#bae6fd" stroke-width="1.2"/>')
    if low == "impatience":
        return _svg_wrap("#ef4444", '<path d="M16 12h16M16 36h16M18 12c0 6 6 9 6 12s-6 6-6 12M30 12c0 6-6 9-6 12s6 6 6 12" fill="none" stroke="#f87171" stroke-width="2" stroke-linecap="round"/>')
    if low == "hostility":
        return _svg_wrap("#f59e0b", '<path d="M14 34c3-9 6-18 10-22 4 4 7 13 10 22M18 28c2-4 4-8 6-10 2 2 4 6 6 10" fill="none" stroke="#fbbf24" stroke-width="2.1" stroke-linecap="round"/>')
    if low == "blight":
        return _svg_wrap("#a855f7", '<circle cx="24" cy="25" r="9" fill="#6b21a8" stroke="#d8b4fe" stroke-width="1.5"/><circle cx="20" cy="22" r="2.2" fill="#f0abfc"/><circle cx="28" cy="24" r="1.8" fill="#f0abfc"/><circle cx="23" cy="29" r="2" fill="#f0abfc"/>')
    if low == "caravan":
        return _svg_wrap("#34d399", '<circle cx="20" cy="18" r="4" fill="#6ee7b7"/><circle cx="29" cy="19" r="3.2" fill="#34d399"/><path d="M12 34c0-4.5 3.5-8 8-8s8 3.5 8 8M26 34c0-3.5 2.5-6 6-6s4 2.5 4 6" fill="none" stroke="#a7f3d0" stroke-width="2" stroke-linecap="round"/>')
    if low == "shield":
        return _svg_wrap("#f5c26b", '<path d="M24 11l11 4v8c0 7-4.5 11.5-11 14-6.5-2.5-11-7-11-14v-8l11-4z" fill="#334155" stroke="#f5c26b" stroke-width="1.7"/><path d="M24 16v15" stroke="#f5c26b" stroke-width="1.5"/>')
    return _svg_wrap("#f5c26b", '<circle cx="24" cy="24" r="9" fill="none" stroke="#f5c26b" stroke-width="1.8"/><polygon points="24,13 27,21 35,24 27,27 24,35 21,27 13,24 21,21" fill="#f5c26b"/>')

"""Tests for local game-icon cache/SVG fallback pipeline, HTTP icon route, and Storm-Forge UI."""
from __future__ import annotations

import copy
import os
import pathlib
import struct
import threading
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer

from ats_advisor import icons
from ats_advisor.config import AdvisorConfig
from ats_advisor.server import AdvisorStateHub, create_server


def _make_valid_png(w: int = 8, h: int = 8) -> bytes:
    """Create a genuine CRC-valid RGBA PNG using stdlib zlib."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw_rows = b"".join(b"\x00" + (b"\xf5\xc2\x6b\xff" * w) for _ in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw_rows)) + chunk(b"IEND", b"")


_FAKE_PNG = _make_valid_png()


def _reset_icon_state(monkeypatch, tmp_dir: pathlib.Path) -> None:
    monkeypatch.setattr(icons, "icon_cache_dir", lambda: tmp_dir)
    monkeypatch.setattr(icons, "_BRIDGE_DOWN_UNTIL", 0.0)
    icons._MISS_UNTIL.clear()


def test_svg_fallback_covers_all_kinds_and_safe_cache_paths(tmp_path: pathlib.Path, monkeypatch) -> None:
    _reset_icon_state(monkeypatch, tmp_path)

    for kind, item_id in [
        ("race", "Human"),
        ("race", "Foxes"),
        ("race", "Bat"),
        ("good", "[Food Processed] Pie"),
        ("good", "[Tools] Simple Tools"),
        ("good", "[Valuable] Amber"),
        ("building", "Lumbermill"),
        ("biome", "Royal Woodlands"),
        ("effect", "Copper_Extractor"),
        ("order", "Order_01"),
        ("trader", "Zhorg"),
        ("season", "0"),
        ("season", "2"),
        ("ui", "reputation"),
        ("ui", "shield"),
    ]:
        data, ctype, src = icons.get_icon(kind, item_id, allow_live_fetch=False)
        assert ctype.startswith("image/svg+xml")
        assert src == "svg_fallback"
        assert b"<svg" in data and b"</svg>" in data

    # Ensure bracket/path-traversal characters stay safely inside cache dir
    cp = icons._cache_path("good", "../../[Weird]:Good/Name")
    assert cp.parent.parent == tmp_path
    assert cp.parent.name == "good"


def test_live_bridge_icon_fetch_caches_png_on_disk(tmp_path: pathlib.Path, monkeypatch) -> None:
    _reset_icon_state(monkeypatch, tmp_path)
    hits = {"count": 0}

    class MockIconBridge(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            return

        def do_GET(self) -> None:
            hits["count"] += 1
            if self.path.startswith("/api/icon?kind=race&id=Beaver"):
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(_FAKE_PNG)))
                self.end_headers()
                self.wfile.write(_FAKE_PNG)
            else:
                self.send_response(404)
                self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), MockIconBridge)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        gen0 = icons.icon_cache_generation()
        data1, ctype1, src1 = icons.get_icon("race", "Beaver", live_bridge_url=f"http://127.0.0.1:{port}")
        assert src1 == "game_live"
        assert ctype1 == "image/png"
        assert data1 == _FAKE_PNG
        assert icons.icon_cache_generation() == gen0 + 1
        assert icons.has_cached_game_icons() is True

        # Second lookup hits disk cache even when bridge is offline
        srv.shutdown()
        srv.server_close()
        data2, ctype2, src2 = icons.get_icon("race", "Beaver", live_bridge_url=f"http://127.0.0.1:{port}")
        assert src2 == "game_cache"
        assert ctype2 == "image/png"
        assert data2 == _FAKE_PNG
        assert hits["count"] == 1
    finally:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass


def test_http_server_serves_icon_route_and_storm_forge_web_ui(tmp_path: pathlib.Path, monkeypatch) -> None:
    _reset_icon_state(monkeypatch, tmp_path)
    monkeypatch.setattr("ats_advisor.server.save_user_settings", lambda *a, **kw: None)
    cfg = AdvisorConfig(server_host="127.0.0.1", server_port=0, live_bridge_url="http://127.0.0.1:29999")
    hub = AdvisorStateHub(cfg)
    hub.refresh_once()
    srv = create_server(hub)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as r:
            html_doc = r.read().decode("utf-8")
            assert "data-season" in html_doc
            assert "/api/icon/" in html_doc
            assert "resolve-meter" in html_doc
            assert "tabular-nums" in html_doc
            assert "settingsModal" in html_doc
            assert "compact-hud" in html_doc
            assert "fmtLabel" in html_doc

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/icon/race/Human", timeout=3) as r:
            assert r.status == 200
            assert "image/svg+xml" in r.headers.get("Content-Type", "")
            assert r.headers.get("X-Icon-Source") == "svg_fallback"
            assert b"<svg" in r.read()

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/icon/good/%5BFood%20Processed%5D%20Pie.png", timeout=3) as r:
            assert r.status == 200
            assert b"<svg" in r.read()

        import json

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/llm_settings",
            data=json.dumps({"llm_url": "http://127.0.0.1:9999/v1", "llm_model": "test-model"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as r:
            res = json.loads(r.read().decode("utf-8"))
            assert res["ok"] is True
            assert res["payload"]["settings"]["llm_url"] == "http://127.0.0.1:9999/v1"
            assert res["payload"]["settings"]["llm_model"] == "test-model"
    finally:
        srv.shutdown()
        srv.server_close()

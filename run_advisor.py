"""风暴之城-总督之手 (Viceroy's Hand) CLI & Desktop Launcher."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import webbrowser

for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from ats_advisor import __app_name__, __version__
from ats_advisor.config import AdvisorConfig, detect_lan_ips
from ats_advisor.server import AdvisorStateHub, start_http_server_with_port_fallback
from bridge.bridge_manager import get_bridge_status, install_bridge, uninstall_bridge


def _desktop_available() -> bool:
    try:
        import webview  # noqa: F401
        return True
    except Exception:
        return False


def print_cli_report(payload: dict) -> None:
    rep = payload.get("report") or {}
    br = payload.get("bridge") or {}
    s = rep.get("summary") or {}
    print("=" * 72)
    print(f"{__app_name__} v{__version__} | 数据源: {rep.get('source')} | 模式: {rep.get('mode')} | 实时插件已安装: {br.get('installed')}")
    if rep.get("mode") != "settlement":
        print("状态:", s.get("status"))
        for d in rep.get("decisions") or []:
            print(f"  [{d['category']}] {d['title']} -> {d['action_summary']}")
        return

    print(
        f"群落: {s.get('biome')} | 难度: {s.get('difficulty')} | 第 {s.get('year')} 年 {s.get('season_label')} "
        f"(余 {int(s.get('time_till_next_season', 0))}s)"
    )
    if s.get("is_sealed_biome") and s.get("seal"):
        seal_s = s["seal"]
        print(
            f"🔮 古老封印: {seal_s.get('completed_stages')}/{seal_s.get('total_stages')} 阶段"
            f" ({'已定位' if seal_s.get('seal_found') else '寻迹中'})"
        )
    print(
        f"声望: {s.get('reputation')}/{s.get('reputation_to_win')} | 焦躁: {s.get('impatience')}/{s.get('impatience_limit')} | "
        f"敌意: Lv.{s.get('hostility_level')} ({s.get('hostility_points')}点, 升级差{s.get('pts_to_next_hostility')}) | "
        f"人口: {s.get('population')} (闲{s.get('idle_workers')}) | 琥珀: {s.get('amber')}"
    )
    print("-" * 72)
    print("⚡ 预警与关键动作:")
    for a in rep.get("alerts") or []:
        print(f"  [{a['severity']}] {a['title']} -> {a['action']}")
    print("-" * 72)
    print("🎯 抉择推荐:")
    for d in rep.get("decisions") or []:
        print(f"  [{d['category']}] {d['title']}: {d['action_summary']}")
        arch_sum = (d.get("meta") or {}).get("archetype_summary")
        if arch_sum:
            print(f"     🧭 {arch_sum}")
        for idx, opt in enumerate((d.get("options") or [])[:3]):
            atags = f" [{' '.join(opt['archetype_tags'])}]" if opt.get("archetype_tags") else ""
            print(f"     #{idx+1} {opt['label']}{atags} (分={opt['score']}): {'; '.join(opt.get('reasons', []))}")
    print("-" * 72)
    lp = rep.get("workforce_plan") or {}
    print(f"⚙️ LP 最优派工 ({lp.get('assigned_total')}/{lp.get('available_workers')}人, 耗时{rep.get('diagnostics',{}).get('elapsed_ms')}ms):")
    for a in (lp.get("assignments") or [])[:8]:
        print(f"  - {a['building_label']} [{a['grade']}★ {a['output_label']}]: {a['recommended_slots']}人 ({a['rate_per_min']}/分)")
    bns = lp.get("bottlenecks") or []
    if bns:
        print("🔍 瓶颈影子价:", ", ".join(f"{b['label']}({b['shadow_price']})" for b in bns[:5]))
    rm = rep.get("win_roadmap") or {}
    arch = (rm.get("archetype") or {}).get("primary")
    if arch:
        print(f"🧭 推荐流派: {arch.get('name')} (目标人口 {rm['archetype'].get('target_pop_min')}–{rm['archetype'].get('target_pop_max')}人)")
    print("🏁 路线图:", rm.get("summary", ""))


def main() -> int:
    default_mode = "desktop" if (getattr(sys, "frozen", False) or _desktop_available()) else "web"
    parser = argparse.ArgumentParser(description=f"{__app_name__} - 《风暴之城》实时决策助手")
    parser.add_argument("--mode", choices=["desktop", "qt", "web", "hud", "cli"], default=default_mode)
    parser.add_argument("--host", default="0.0.0.0", help="Web服务绑定地址 (默认 0.0.0.0 允许局域网访问)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--once", action="store_true", help="CLI模式下仅运行一次并退出")
    parser.add_argument("--install-bridge", action="store_true", help="安装 UnityDoorstop 实时读取插件")
    parser.add_argument("--uninstall-bridge", action="store_true", help="卸载 UnityDoorstop 实时读取插件")
    parser.add_argument("--bridge-status", action="store_true", help="查看插件状态")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    cfg = AdvisorConfig.from_user_settings(server_host=args.host, server_port=args.port)

    if args.install_bridge:
        print(json.dumps(install_bridge(cfg.game_dir), ensure_ascii=False, indent=2))
        return 0
    if args.uninstall_bridge:
        print(json.dumps(uninstall_bridge(cfg.game_dir), ensure_ascii=False, indent=2))
        return 0
    if args.bridge_status:
        print(json.dumps(get_bridge_status(cfg.game_dir, cfg.live_bridge_url), ensure_ascii=False, indent=2))
        return 0

    hub = AdvisorStateHub(cfg)
    if args.mode == "cli":
        if args.once:
            print_cli_report(hub.refresh_once())
            return 0
        hub.start_background(2.0)
        try:
            while True:
                print_cli_report(hub.get_payload())
                time.sleep(3.0)
        except KeyboardInterrupt:
            hub.stop()
            return 0

    hub.start_background(0.7)
    srv, bound_port = start_http_server_with_port_fallback(hub)
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()
    local_host = "127.0.0.1" if cfg.server_host in ("0.0.0.0", "::", "") else cfg.server_host
    local_url = f"http://{local_host}:{bound_port}"
    lan_ips = detect_lan_ips() if cfg.server_host in ("0.0.0.0", "::", "") else []
    print(f"{__app_name__} 服务已启动 (监听 {cfg.server_host}:{bound_port})")
    print(f"  本机访问: {local_url}")
    if lan_ips:
        for ip in lan_ips:
            print(f"  局域网副屏访问: http://{ip}:{bound_port}")
        print("  提示: 若局域网其他电脑无法连接，请在 Windows 防火墙弹窗中允许专用网络(Private)访问。")

    def _shutdown() -> None:
        hub.stop()
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass

    if args.mode in ("desktop", "qt"):
        from ats_advisor.desktop_app import run_desktop_app
        try:
            return run_desktop_app(hub=hub, local_url=local_url, lan_urls=lan_ips, on_quit=_shutdown)
        finally:
            _shutdown()

    if args.mode == "hud":
        from ats_advisor.hud import FloatingHud
        try:
            FloatingHud(local_url).run()
        finally:
            _shutdown()
        return 0

    if not args.no_browser:
        webbrowser.open(local_url)
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        _shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())

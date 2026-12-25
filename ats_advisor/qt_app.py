"""Qt 6 (PySide6) Desktop UI for 风暴之城-总督之手 (Viceroy's Hand)."""
from __future__ import annotations

import html
import os
import pathlib
import sys
from typing import Any, Callable

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ats_advisor import __app_name__, __version__
from ats_advisor.config import resource_root, save_user_settings
from ats_advisor.icons import (
    get_cached_png_path,
    icon_cache_generation,
    prefetch_icon_async,
    render_fallback_svg,
)
from ats_advisor.server import AdvisorStateHub
from bridge.bridge_manager import install_bridge, uninstall_bridge

DARK_QSS = """
QMainWindow, QWidget {
    background-color: #090d12;
    color: #efe8d8;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}
QFrame#TopBar, QFrame#ActionBar, QFrame#KpiCard, QFrame#NoticeBar {
    background-color: #121822;
    border: 1px solid #5c462b;
    border-radius: 10px;
}
QFrame#TopBar[season="0"] {
    border-top: 3px solid #34d399;
}
QFrame#TopBar[season="1"] {
    border-top: 3px solid #f5c26b;
}
QFrame#TopBar[season="2"] {
    border-top: 3px solid #e04f5f;
}
QFrame#NoticeBar[level="warn"] {
    background-color: rgba(180, 105, 22, 0.18);
    border-color: #e59a38;
}
QFrame#NoticeBar[level="ok"] {
    background-color: rgba(16, 185, 129, 0.16);
    border-color: #34d399;
}
QFrame#NoticeBar[level="err"] {
    background-color: rgba(185, 28, 28, 0.22);
    border-color: #f87171;
}
QPushButton {
    background-color: #18212f;
    color: #efe8d8;
    border: 1px solid #5c462b;
    border-radius: 7px;
    padding: 5px 12px;
    font-weight: 600;
}
QPushButton:hover {
    border-color: #f5c26b;
    background-color: #212d3f;
}
QPushButton:pressed {
    background-color: #141c27;
}
QPushButton#PrimaryBtn {
    background-color: #9a5713;
    border-color: #f5c26b;
    color: #fff8eb;
}
QPushButton#PrimaryBtn:hover {
    background-color: #b96d1a;
}
QPushButton#DangerBtn {
    background-color: #781b1b;
    border-color: #f87171;
    color: #fee2e2;
}
QLineEdit {
    background-color: #18212f;
    color: #efe8d8;
    border: 1px solid #5c462b;
    border-radius: 7px;
    padding: 5px 9px;
}
QProgressBar {
    background-color: #0b1017;
    border: 1px solid #2b3648;
    border-radius: 3px;
    height: 6px;
    text-align: center;
}
QProgressBar::chunk {
    border-radius: 2px;
    background-color: #e59a38;
}
QProgressBar#RepBar::chunk {
    background-color: #38bdf8;
}
QProgressBar#ImpBar::chunk {
    background-color: #f87171;
}
QProgressBar#SeasonBar[season="0"]::chunk {
    background-color: #34d399;
}
QProgressBar#SeasonBar[season="1"]::chunk {
    background-color: #f59e0b;
}
QProgressBar#SeasonBar[season="2"]::chunk {
    background-color: #e04f5f;
}
QProgressBar#PopBar::chunk {
    background-color: #34d399;
}
QTabWidget::pane {
    border: 1px solid #5c462b;
    background-color: #121822;
    border-radius: 10px;
}
QTabBar::tab {
    background-color: #121822;
    color: #97a3b3;
    border: 1px solid #493823;
    border-bottom: none;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    padding: 7px 15px;
    margin-right: 4px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background-color: #8e4b0e;
    color: #fff8eb;
    border-color: #f5c26b;
}
QTextBrowser {
    background-color: #0e141d;
    border: none;
    padding: 8px;
    border-radius: 8px;
}
QTableWidget {
    background-color: #0e141d;
    alternate-background-color: #151e2b;
    gridline-color: #273244;
    border: 1px solid #493823;
    border-radius: 8px;
}
QHeaderView::section {
    background-color: #18212f;
    color: #d8c7a3;
    border: none;
    border-bottom: 1px solid #5c462b;
    padding: 6px;
    font-weight: 700;
}
QScrollBar:vertical {
    background: #0b1017;
    width: 9px;
    border-radius: 4px;
}
QScrollBar::handle:vertical {
    background: #493823;
    min-height: 24px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #9a7340;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QCheckBox {
    spacing: 6px;
}
"""


def format_status_badge(payload: dict[str, Any]) -> tuple[str, bool, bool]:
    """Return (status_text, is_live, is_warning) consistently across Desktop UI & Web."""
    rep = payload.get("report") or {}
    br = payload.get("bridge") or {}
    src = rep.get("source")
    mode = rep.get("mode")
    if src == "live_bridge":
        txt = "LIVE 500ms 实时直连" if mode == "settlement" else "LIVE 已连接 · 大地图/主菜单"
        return txt, True, False
    if src == "live_menu_preview":
        return "LIVE 已连接 · 主菜单（预览上次未完存档）", True, False
    if src == "save_fallback":
        txt = "SAVE 存档回退模式（插件待重启更新）" if br.get("bridgeOutdated") else "SAVE 存档回退模式（实时连接超时）"
        return txt, False, True
    if src == "save_file":
        return "SAVE 存档自动监听模式", False, False
    return "等待游戏数据...", False, False


def _fmt_time(sec: float | int | None) -> str:
    s = max(0, round(float(sec or 0)))
    return f"{s // 60}:{s % 60:02d}"


def _load_app_icon() -> QIcon:
    ico = resource_root() / "assets" / "app_icon.ico"
    if ico.exists():
        return QIcon(str(ico))
    png = resource_root() / "assets" / "app_icon.png"
    if png.exists():
        return QIcon(str(png))
    return QIcon()


def _decision_option_icon_spec(category: str, opt: dict[str, Any]) -> tuple[str, str]:
    oid = str(opt.get("id") or "")
    if category == "blueprint":
        return "building", oid
    if category == "cornerstone":
        return "effect", oid
    if category == "orders":
        return "order", oid
    if category == "newcomers":
        return "ui", "caravan"
    if category == "trade":
        if oid.startswith("buy_perk:"):
            return "effect", oid[len("buy_perk:") :]
        if oid.startswith("buy:"):
            return "good", oid[len("buy:") :]
        if oid.startswith("sell:"):
            return "good", oid[len("sell:") :]
        if oid.startswith("combo:"):
            return "good", oid[len("combo:") :]
        if oid.startswith("route:"):
            parts = oid.split(":", 2)
            return "good", parts[2] if len(parts) == 3 else oid
        return "ui", "shield"
    return "ui", "compass"


class MainWindow(QMainWindow):
    """Main desktop dashboard window for 风暴之城-总督之手."""

    def __init__(
        self,
        hub: AdvisorStateHub,
        local_url: str,
        lan_urls: list[str],
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.hub = hub
        self.local_url = local_url
        self.lan_urls = lan_urls
        self.on_quit = on_quit
        self._compact_mode = False
        self._tray: QSystemTrayIcon | None = None
        self._last_rendered_sig: tuple[Any, ...] | None = None
        self._current_payload: dict[str, Any] = {}
        self._qt_icon_cache: dict[tuple[str, str, bool], QIcon] = {}

        self.setWindowTitle(f"{__app_name__} v{__version__}")
        icon = _load_app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.resize(1160, 790)
        self.setMinimumSize(380, 260)

        self._build_ui()
        self._setup_tray(icon)
        self.setStyleSheet(DARK_QSS)

        self._timer = QTimer(self)
        self._timer.setInterval(700)
        self._timer.timeout.connect(self._poll_hub)
        self._timer.start()

        self.update_from_payload(self.hub.get_payload())

    def _icon_for_qt(self, kind: str, item_id: str, allow_prefetch: bool = False) -> QIcon:
        png_path = get_cached_png_path(kind, item_id)
        has_png = png_path is not None
        if not has_png and allow_prefetch and item_id:
            prefetch_icon_async(kind, item_id, self.hub.config.live_bridge_url)

        key = (kind, item_id, has_png)
        cached = self._qt_icon_cache.get(key)
        if cached is not None:
            return cached

        pix = QPixmap()
        if png_path is not None:
            pix.load(str(png_path))
        if pix.isNull():
            svg_bytes = render_fallback_svg(kind, item_id)
            pix.loadFromData(svg_bytes, "SVG")
        qicon = QIcon(pix) if not pix.isNull() else QIcon()
        if len(self._qt_icon_cache) > 400:
            self._qt_icon_cache.clear()
        self._qt_icon_cache[key] = qicon
        return qicon

    def _html_icon_img(self, kind: str, item_id: str, size: int = 24, allow_prefetch: bool = False) -> str:
        png_path = get_cached_png_path(kind, item_id)
        if png_path is None:
            if allow_prefetch and item_id:
                prefetch_icon_async(kind, item_id, self.hub.config.live_bridge_url)
            return ""
        uri = html.escape(png_path.as_uri())
        return f"<img src='{uri}' width='{size}' height='{size}' style='vertical-align:middle;margin-right:6px;'>"

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # 1. Top Status Bar
        self.top_bar = QFrame()
        self.top_bar.setObjectName("TopBar")
        self.top_bar.setProperty("season", "1")
        top_lay = QHBoxLayout(self.top_bar)
        top_lay.setContentsMargins(12, 8, 12, 8)
        top_lay.setSpacing(10)

        self.lbl_brand = QLabel(f"🔥 {__app_name__}")
        f = QFont("Microsoft YaHei UI", 11, QFont.Weight.Bold)
        self.lbl_brand.setFont(f)
        self.lbl_brand.setStyleSheet("color:#f5c26b;")
        top_lay.addWidget(self.lbl_brand)

        self.lbl_status = QLabel("● 连接中...")
        self.lbl_status.setStyleSheet(
            "background:#18212f; border:1px solid #5c462b; border-radius:11px; padding:3px 10px; font-weight:600;"
        )
        top_lay.addWidget(self.lbl_status)

        self.lbl_solve_ms = QLabel("")
        self.lbl_solve_ms.setStyleSheet("color:#97a3b3; font-size:12px;")
        top_lay.addWidget(self.lbl_solve_ms)
        top_lay.addStretch(1)

        self.chk_fair_play = QCheckBox("公平防剧透")
        self.chk_fair_play.setChecked(bool(self.hub.config.fair_play_mode))
        self.chk_fair_play.toggled.connect(self._on_fair_play_toggled)
        top_lay.addWidget(self.chk_fair_play)

        self.chk_topmost = QCheckBox("窗口置顶")
        self.chk_topmost.toggled.connect(self._on_topmost_toggled)
        top_lay.addWidget(self.chk_topmost)

        self.btn_compact = QPushButton("精简悬浮")
        self.btn_compact.setCheckable(True)
        self.btn_compact.toggled.connect(self._on_compact_toggled)
        top_lay.addWidget(self.btn_compact)

        self.btn_tray = QPushButton("最小化托盘")
        self.btn_tray.clicked.connect(self._hide_to_tray)
        top_lay.addWidget(self.btn_tray)

        root.addWidget(self.top_bar)

        # 2. Action Bar (hidden in compact mode)
        self.action_bar = QFrame()
        self.action_bar.setObjectName("ActionBar")
        act_lay = QHBoxLayout(self.action_bar)
        act_lay.setContentsMargins(12, 7, 12, 7)
        act_lay.setSpacing(8)

        self.btn_bridge = QPushButton("一键安装实时插件")
        self.btn_bridge.setObjectName("PrimaryBtn")
        self.btn_bridge.clicked.connect(self._on_bridge_clicked)
        act_lay.addWidget(self.btn_bridge)

        self.btn_game_dir = QPushButton("选择游戏目录")
        self.btn_game_dir.clicked.connect(self._on_choose_game_dir)
        act_lay.addWidget(self.btn_game_dir)

        self.btn_open_web = QPushButton("打开网页控制台")
        self.btn_open_web.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.local_url)))
        act_lay.addWidget(self.btn_open_web)

        self.btn_copy_lan = QPushButton("复制副屏地址")
        self.btn_copy_lan.clicked.connect(self._on_copy_lan)
        act_lay.addWidget(self.btn_copy_lan)

        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(lambda: self.update_from_payload(self.hub.refresh_once()))
        act_lay.addWidget(self.btn_refresh)

        act_lay.addStretch(1)
        lan_text = f"http://{self.lan_urls[0]}:{self.hub.config.server_port}" if self.lan_urls else self.local_url
        self.lbl_lan = QLabel(f"副屏: {lan_text}")
        self.lbl_lan.setStyleSheet("color:#97a3b3; font-size:12px;")
        act_lay.addWidget(self.lbl_lan)

        root.addWidget(self.action_bar)

        # Notice Banner
        self.notice_bar = QFrame()
        self.notice_bar.setObjectName("NoticeBar")
        nlay = QHBoxLayout(self.notice_bar)
        nlay.setContentsMargins(12, 6, 12, 6)
        self.lbl_notice = QLabel("")
        self.lbl_notice.setWordWrap(True)
        nlay.addWidget(self.lbl_notice)
        self.notice_bar.hide()
        root.addWidget(self.notice_bar)

        # 3. KPI Cards Grid with Progress Bars
        self.kpi_wrap = QWidget()
        kpi_grid = QGridLayout(self.kpi_wrap)
        kpi_grid.setContentsMargins(0, 0, 0, 0)
        kpi_grid.setSpacing(8)
        self._kpi_labels: list[tuple[QLabel, QLabel, QLabel]] = []
        self._kpi_bars: list[QProgressBar] = []
        bar_names = ["SeasonBar", "RepBar", "ImpBar", "PopBar"]
        for idx in range(4):
            card = QFrame()
            card.setObjectName("KpiCard")
            clay = QVBoxLayout(card)
            clay.setContentsMargins(11, 8, 11, 8)
            clay.setSpacing(3)
            l_title = QLabel("—")
            l_title.setStyleSheet("color:#97a3b3; font-size:11.5px;")
            l_val = QLabel("—")
            l_val.setStyleSheet("font-size:15.5px; font-weight:700; color:#efe8d8;")
            pbar = QProgressBar()
            pbar.setObjectName(bar_names[idx])
            pbar.setTextVisible(False)
            pbar.setRange(0, 100)
            pbar.setValue(0)
            if idx == 0:
                pbar.setProperty("season", "1")
            l_sub = QLabel("")
            l_sub.setStyleSheet("color:#97a3b3; font-size:11.5px;")
            clay.addWidget(l_title)
            clay.addWidget(l_val)
            clay.addWidget(pbar)
            clay.addWidget(l_sub)
            kpi_grid.addWidget(card, 0, idx)
            self._kpi_labels.append((l_title, l_val, l_sub))
            self._kpi_bars.append(pbar)
        root.addWidget(self.kpi_wrap)

        # Compact Summary View
        self.compact_browser = QTextBrowser()
        self.compact_browser.setOpenExternalLinks(False)
        self.compact_browser.hide()
        root.addWidget(self.compact_browser, 1)

        # 4. Main Tabs
        self.tabs = QTabWidget()

        # Tab 1: Alerts & Decisions
        self.tab_decisions = QWidget()
        t1_lay = QVBoxLayout(self.tab_decisions)
        t1_lay.setContentsMargins(6, 6, 6, 6)
        self.decisions_browser = QTextBrowser()
        self.decisions_browser.setOpenExternalLinks(False)
        t1_lay.addWidget(self.decisions_browser)
        self.tabs.addTab(self.tab_decisions, "⚡ 实时预警与抉择")

        # Tab 2: Species & LP Workforce
        self.tab_workforce = QWidget()
        t2_lay = QVBoxLayout(self.tab_workforce)
        t2_lay.setContentsMargins(10, 10, 10, 10)
        t2_lay.setSpacing(8)

        lbl_sp = QLabel("种族满意度与风暴预测")
        lbl_sp.setStyleSheet("font-weight:700; color:#f5c26b;")
        t2_lay.addWidget(lbl_sp)
        self.tbl_species = self._make_table(["种族", "人口(闲/无房)", "当前/目标", "阈值", "风暴预测", "声望/分", "状态"])
        self.tbl_species.setIconSize(QSize(24, 24))
        t2_lay.addWidget(self.tbl_species, 1)

        lbl_lp = QLabel("HiGHS 线性规划最优派工方案")
        lbl_lp.setStyleSheet("font-weight:700; color:#38bdf8;")
        t2_lay.addWidget(lbl_lp)
        self.tbl_workforce = self._make_table(["建筑", "配方产出", "建议人数", "预计速率(/分)"])
        self.tbl_workforce.setIconSize(QSize(24, 24))
        t2_lay.addWidget(self.tbl_workforce, 1)

        self.lbl_bottlenecks = QLabel("")
        self.lbl_bottlenecks.setWordWrap(True)
        self.lbl_bottlenecks.setStyleSheet("color:#d8c7a3; padding:4px;")
        t2_lay.addWidget(self.lbl_bottlenecks)
        self.tabs.addTab(self.tab_workforce, "⚙️ 种族与 LP 派工")

        # Tab 3: Settings & Diagnostics
        self.tab_settings = QWidget()
        t3_lay = QVBoxLayout(self.tab_settings)
        t3_lay.setContentsMargins(14, 14, 14, 14)
        form = QFormLayout()
        form.setSpacing(10)

        self.lbl_game_dir_val = QLabel(str(self.hub.config.game_dir))
        self.lbl_game_dir_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("游戏安装目录:", self.lbl_game_dir_val)

        save_row = QHBoxLayout()
        self.lbl_save_dir_val = QLabel(str(self.hub.config.save_dir))
        self.lbl_save_dir_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        btn_open_save = QPushButton("打开存档目录")
        btn_open_save.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.hub.config.save_dir))))
        save_row.addWidget(self.lbl_save_dir_val, 1)
        save_row.addWidget(btn_open_save)
        form.addRow("存档监听目录:", save_row)

        all_urls = [self.local_url] + [f"http://{ip}:{self.hub.config.server_port}" for ip in self.lan_urls]
        self.lbl_urls_val = QLabel("  |  ".join(all_urls))
        self.lbl_urls_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_urls_val.setWordWrap(True)
        form.addRow("Web 访问地址:", self.lbl_urls_val)

        self.lbl_bridge_diag = QLabel("—")
        self.lbl_bridge_diag.setWordWrap(True)
        form.addRow("实时插件状态:", self.lbl_bridge_diag)

        self.inp_llm_url = QLineEdit(self.hub.config.llm_url)
        self.inp_llm_model = QLineEdit(self.hub.config.llm_model)
        btn_save_llm = QPushButton("保存 AI 接口配置")
        btn_save_llm.clicked.connect(self._on_save_llm)
        llm_row = QHBoxLayout()
        llm_row.addWidget(self.inp_llm_url, 2)
        llm_row.addWidget(self.inp_llm_model, 1)
        llm_row.addWidget(btn_save_llm)
        form.addRow("本地 AI 顾问 (可选):", llm_row)

        t3_lay.addLayout(form)
        t3_lay.addStretch(1)
        self.tabs.addTab(self.tab_settings, "🔧 设置与状态")

        root.addWidget(self.tabs, 1)

    def _make_table(self, headers: list[str]) -> QTableWidget:
        tbl = QTableWidget(0, len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.setAlternatingRowColors(True)
        tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tbl.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        tbl.verticalHeader().setVisible(False)
        tbl.verticalHeader().setDefaultSectionSize(36)
        tbl.setWordWrap(True)
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        return tbl

    def _setup_tray(self, icon: QIcon) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.btn_tray.hide()
            return
        tray = QSystemTrayIcon(icon if not icon.isNull() else self.style().standardIcon(self.style().StandardPixmap.SP_ComputerIcon), self)
        tray.setToolTip(f"{__app_name__} v{__version__}")
        menu = QMenu()
        act_show = QAction("显示主窗口", self)
        act_show.triggered.connect(self._restore_from_tray)
        act_web = QAction("打开网页控制台", self)
        act_web.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(self.local_url)))
        act_quit = QAction("退出总督之手", self)
        act_quit.triggered.connect(self.close)
        menu.addAction(act_show)
        menu.addAction(act_web)
        menu.addSeparator()
        menu.addAction(act_quit)
        tray.setContextMenu(menu)
        tray.activated.connect(lambda reason: self._restore_from_tray() if reason == QSystemTrayIcon.ActivationReason.DoubleClick else None)
        tray.show()
        self._tray = tray

    def _hide_to_tray(self) -> None:
        if self._tray is not None:
            self.hide()
            self._tray.showMessage(__app_name__, "已最小化到系统托盘，网页服务仍在后台运行。", QSystemTrayIcon.MessageIcon.Information, 2000)

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _on_fair_play_toggled(self, checked: bool) -> None:
        self.hub.config.fair_play_mode = bool(checked)
        self.hub.telemetry._last_save_sig = None
        save_user_settings({"fair_play_mode": bool(checked)})
        self.update_from_payload(self.hub.refresh_once())

    def _on_topmost_toggled(self, checked: bool) -> None:
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        if was_visible:
            self.show()

    def _on_compact_toggled(self, compact: bool) -> None:
        self._compact_mode = compact
        self.action_bar.setVisible(not compact)
        self.tabs.setVisible(not compact)
        self.kpi_wrap.setVisible(not compact)
        self.compact_browser.setVisible(compact)
        if compact:
            self._normal_geo = self.geometry()
            self.chk_topmost.setChecked(True)
            self.resize(420, 340)
            self._render_compact(self._current_payload)
        else:
            if hasattr(self, "_normal_geo"):
                self.setGeometry(self._normal_geo)

    def _show_notice(self, level: str, text: str) -> None:
        if not text:
            self.notice_bar.hide()
            return
        self.notice_bar.setProperty("level", level)
        self.notice_bar.style().unpolish(self.notice_bar)
        self.notice_bar.style().polish(self.notice_bar)
        self.lbl_notice.setText(text)
        self.notice_bar.show()

    def _on_bridge_clicked(self) -> None:
        br = self._current_payload.get("bridge") or {}
        need_install = (not br.get("installed")) or bool(br.get("bridgeOutdated"))
        res = install_bridge(self.hub.config.game_dir) if need_install else uninstall_bridge(self.hub.config.game_dir)
        self.update_from_payload(self.hub.refresh_once())
        msg = res.get("message") or res.get("error") or ""
        if res.get("ok"):
            self._show_notice("ok", msg)
        else:
            self._show_notice("err", msg)
            QMessageBox.warning(self, __app_name__, msg)

    def _on_choose_game_dir(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "选择《风暴之城》游戏根目录", str(self.hub.config.game_dir))
        if not selected:
            return
        gd = pathlib.Path(selected)
        if not (gd / "Against the Storm.exe").exists():
            QMessageBox.warning(self, __app_name__, f"该目录下未找到 Against the Storm.exe：\n{gd}")
            return
        self.hub.config.game_dir = gd
        save_user_settings({"game_dir": str(gd)})
        self.lbl_game_dir_val.setText(str(gd))
        self._show_notice("ok", f"已切换游戏目录: {gd}")
        self.update_from_payload(self.hub.refresh_once())

    def _on_copy_lan(self) -> None:
        url = f"http://{self.lan_urls[0]}:{self.hub.config.server_port}" if self.lan_urls else self.local_url
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(url)
        self._show_notice("ok", f"已复制副屏访问地址: {url}")

    def _on_save_llm(self) -> None:
        url = self.inp_llm_url.text().strip() or "http://127.0.0.1:1234/v1"
        model = self.inp_llm_model.text().strip() or "google/gemma-4-e4b"
        self.hub.config.llm_url = url
        self.hub.config.llm_model = model
        save_user_settings({"llm_url": url, "llm_model": model})
        self._show_notice("ok", f"已保存本地 AI 配置 ({url} / {model})")

    def _poll_hub(self) -> None:
        self.update_from_payload(self.hub.get_payload())

    def update_from_payload(self, payload: dict[str, Any]) -> None:
        if not payload:
            return
        self._current_payload = payload
        rep = payload.get("report") or {}
        br = payload.get("bridge") or {}
        summary = rep.get("summary") or {}
        allow_prefetch = bool(br.get("liveReachable") and (br.get("liveHealth") or {}).get("supportsIcons"))

        # Seasonal TopBar accent
        season_val = str(summary.get("season", 1)) if rep.get("mode") == "settlement" else "1"
        if self.top_bar.property("season") != season_val:
            self.top_bar.setProperty("season", season_val)
            self.top_bar.style().unpolish(self.top_bar)
            self.top_bar.style().polish(self.top_bar)
            self._kpi_bars[0].setProperty("season", season_val)
            self._kpi_bars[0].style().unpolish(self._kpi_bars[0])
            self._kpi_bars[0].style().polish(self._kpi_bars[0])

        status_txt, is_live, is_warn = format_status_badge(payload)
        self.lbl_status.setText(f"● {status_txt}")
        if is_live:
            self.lbl_status.setStyleSheet(
                "background:rgba(16,185,129,0.18); color:#6ee7b7; border:1px solid #34d399; border-radius:11px; padding:3px 10px; font-weight:700;"
            )
        elif is_warn:
            self.lbl_status.setStyleSheet(
                "background:rgba(180,105,22,0.2); color:#f5c26b; border:1px solid #e59a38; border-radius:11px; padding:3px 10px; font-weight:700;"
            )
        else:
            self.lbl_status.setStyleSheet(
                "background:#18212f; color:#f5c26b; border:1px solid #5c462b; border-radius:11px; padding:3px 10px; font-weight:600;"
            )

        elapsed = (rep.get("diagnostics") or {}).get("elapsed_ms")
        self.lbl_solve_ms.setText(f"LP求解 {elapsed} ms" if elapsed is not None else "")

        # Bridge button & outdated banner
        if br.get("installed"):
            if br.get("bridgeOutdated"):
                exp_v = br.get("expectedVersion", __version__)
                live_v = (br.get("liveHealth") or {}).get("bridgeVersion", "旧版")
                self.btn_bridge.setText(f"升级实时插件至 v{exp_v}")
                self.btn_bridge.setObjectName("PrimaryBtn")
                self._show_notice("warn", f"检测到旧版实时插件 ({live_v})，请关闭游戏后点击「升级实时插件至 v{exp_v}」以启用原版图标导出。")
            else:
                self.btn_bridge.setText("实时插件运行中 (卸载)" if br.get("liveReachable") else "实时插件已安装 (卸载)")
                self.btn_bridge.setObjectName("DangerBtn")
                if self.notice_bar.property("level") == "warn":
                    self.notice_bar.hide()
        else:
            self.btn_bridge.setText("一键安装实时插件")
            self.btn_bridge.setObjectName("PrimaryBtn")
        self.btn_bridge.style().unpolish(self.btn_bridge)
        self.btn_bridge.style().polish(self.btn_bridge)

        self.lbl_bridge_diag.setText(
            f"已安装={br.get('installed')} | 期望版本=v{br.get('expectedVersion')} | "
            f"游戏运行中={br.get('gameRunning')} | LIVE可达={br.get('liveReachable')} | "
            f"最近错误={br.get('bridgeLastError') or '无'}"
        )

        # Include icon_cache_generation() so async PNG downloads automatically refresh widgets
        sig = (payload.get("version"), self._compact_mode, status_txt, icon_cache_generation())
        if sig == self._last_rendered_sig:
            return
        self._last_rendered_sig = sig

        self._render_kpis(rep)
        self._render_decisions_html(rep, allow_prefetch=allow_prefetch)
        self._render_tables(rep, allow_prefetch=allow_prefetch)
        if self._compact_mode:
            self._render_compact(payload)

    def _render_kpis(self, rep: dict[str, Any]) -> None:
        s = rep.get("summary") or {}
        if rep.get("mode") != "settlement":
            self._kpi_labels[0][0].setText("当前状态")
            self._kpi_labels[0][1].setText(str(s.get("status") or rep.get("mode") or "等待中"))
            self._kpi_labels[0][2].setText("进入定居点后自动生成 500ms 实时分析")
            self._kpi_bars[0].setValue(0)
            for idx in range(1, 4):
                self._kpi_labels[idx][0].setText("—")
                self._kpi_labels[idx][1].setText("—")
                self._kpi_labels[idx][2].setText("")
                self._kpi_bars[idx].setValue(0)
            return

        self._kpi_labels[0][0].setText(f"{s.get('biome', '')} · {s.get('difficulty', '')}")
        self._kpi_labels[0][1].setText(f"第 {s.get('year')} 年 · {s.get('season_label', '')}")
        self._kpi_labels[0][2].setText(f"距下一季节 {_fmt_time(s.get('time_till_next_season'))}")
        self._kpi_bars[0].setValue(int(min(100, max(0, float(s.get("season_progress") or 0.0) * 100))))

        rep_cur = float(s.get("reputation") or 0.0)
        rep_win = max(1.0, float(s.get("reputation_to_win") or 14.0))
        self._kpi_labels[1][0].setText("声望进度 (Reputation)")
        self._kpi_labels[1][1].setText(f"{s.get('reputation')} / {s.get('reputation_to_win')}  (差 {max(0.0, rep_win - rep_cur):.1f})")
        self._kpi_labels[1][2].setText(f"焦躁 {s.get('impatience')}/{s.get('impatience_limit')} · 约余 {s.get('impatience_years_left')} 年")
        self._kpi_bars[1].setValue(int(min(100, (rep_cur / rep_win) * 100)))

        imp_cur = float(s.get("impatience") or 0.0)
        imp_lim = max(1.0, float(s.get("impatience_limit") or 14.0))
        self._kpi_labels[2][0].setText("森林敌意 & 女王焦躁")
        self._kpi_labels[2][1].setText(f"敌意 Lv.{s.get('hostility_level')} ({s.get('hostility_points')}点)")
        blight = s.get("blight") or {}
        self._kpi_labels[2][2].setText(
            f"升档差 {s.get('pts_to_next_hostility')} · 囊肿 {blight.get('active_cysts', 0)}/{blight.get('projected_cysts', 0)}"
        )
        self._kpi_bars[2].setValue(int(min(100, (imp_cur / imp_lim) * 100)))

        pop = int(s.get("population") or 0)
        t_max = int(((rep.get("win_roadmap") or {}).get("archetype") or {}).get("target_pop_max") or 30)
        self._kpi_labels[3][0].setText("人口 / 琥珀 / 续航")
        self._kpi_labels[3][1].setText(f"{pop}人 (闲{s.get('idle_workers')}) · {s.get('amber')} 琥珀")
        self._kpi_labels[3][2].setText(
            f"🔥燃料 {_fmt_time(s.get('fuel_runway_sec'))} · 🍞食物 {_fmt_time(s.get('food_runway_sec'))}"
        )
        self._kpi_bars[3].setValue(int(min(100, (pop / max(20, t_max)) * 100)))

    def _render_decisions_html(self, rep: dict[str, Any], allow_prefetch: bool = False) -> None:
        parts: list[str] = [
            "<style>"
            "body{color:#efe8d8;font-family:'Microsoft YaHei UI',sans-serif;font-size:13px;}"
            ".box{background:#18212f;border:1px solid #3c3428;border-left:4px solid #38bdf8;border-radius:8px;padding:9px 11px;margin:6px 0;}"
            ".CRITICAL{border-left-color:#f87171;background:#2a171c;border-color:#7f2d2d;}"
            ".DECISION{border-left-color:#e59a38;background:#261f16;border-color:#785124;}"
            ".STRATEGY{border-left-color:#34d399;background:#14251f;border-color:#266b52;}"
            ".best{border:1px solid #f5c26b;border-left:4px solid #f5c26b;background:#241e15;}"
            ".badge{display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:700;margin-right:5px;}"
            ".b-buy{background:#144d39;color:#6ee7b7;}"
            ".b-combo{background:#6e4612;color:#f5c26b;}"
            ".b-sell{background:#5a3c12;color:#fcd34d;}"
            ".b-route{background:#143e59;color:#7dd3fc;}"
            ".b-hold{background:#2d3748;color:#cbd5e1;}"
            "</style>"
        ]

        alerts = rep.get("alerts") or []
        parts.append("<h3 style='color:#f5c26b;margin:4px 0 6px;'>⚡ 实时行动预警</h3>")
        if not alerts:
            parts.append("<p style='color:#6ee7b7;'>✅ 当前定居点运行稳健，无紧急危机。</p>")
        else:
            for a in alerts:
                sev = html.escape(str(a.get("severity", "OPTIMIZE")))
                title = html.escape(str(a.get("title", "")))
                det = html.escape(str(a.get("detail", "")))
                act = html.escape(str(a.get("action", "")))
                parts.append(
                    f"<div class='box {sev}'><b>[{sev}] {title}</b>"
                    f"<div style='color:#97a3b3;font-size:12px;margin-top:2px;'>{det}</div>"
                    f"<div style='color:#f5c26b;margin-top:4px;font-weight:600;'>👉 {act}</div></div>"
                )

        rm = rep.get("win_roadmap") or {}
        arch_wrap = rm.get("archetype") or {}
        arch = arch_wrap.get("primary") or {}
        if arch:
            pop_range = f"{arch_wrap.get('target_pop_min')}–{arch_wrap.get('target_pop_max')}人"
            chans = rm.get("reputation_channels") or {}
            parts.append(
                f"<div class='box STRATEGY'><b>🧭 推荐流派: {html.escape(str(arch.get('name', '')))}</b> "
                f"<span style='color:#f5c26b;'>(建议人口 {html.escape(pop_range)} · 指令潜力 ~{chans.get('orders_pending', 0)} · 工具/事件 ~{chans.get('events_and_caches', 0)} · 满意度 +{chans.get('resolve_rpm', 0)}/分)</span>"
                f"<div style='color:#c7d0dc;font-size:12px;margin-top:3px;'>{html.escape(str(arch_wrap.get('population_guidance', '')))}</div></div>"
            )
        roadmap = rm.get("summary")
        if roadmap:
            parts.append(f"<p style='color:#d8c7a3;'>🏁 <b>胜利路线:</b> {html.escape(str(roadmap))}</p>")

        decs = rep.get("decisions") or []
        parts.append("<h3 style='color:#38bdf8;margin:10px 0 6px;'>🎯 当前抉择推荐</h3>")
        if not decs:
            parts.append("<p style='color:#97a3b3;'>当前暂无待处理弹窗抉择。</p>")
        for d in decs:
            cat = str(d.get("category", ""))
            parts.append(
                f"<div style='margin-top:10px;font-weight:700;color:#f5c26b;'>"
                f"▪ {html.escape(str(d.get('title', '')))} — {html.escape(str(d.get('action_summary', '')))}</div>"
            )
            for idx, opt in enumerate((d.get("options") or [])[:5]):
                cls = "box best" if idx == 0 else "box"
                ikind, iid = _decision_option_icon_spec(cat, opt)
                img_html = self._html_icon_img(ikind, iid, size=24, allow_prefetch=allow_prefetch)
                kind_badge = ""
                if cat == "trade":
                    k = str(opt.get("kind", ""))
                    badge_map = {
                        "trader_buy": ("b-buy", "推荐买入"),
                        "trader_combo": ("b-combo", "买卖连招"),
                        "trader_sell": ("b-sell", "卖出盈余"),
                        "trade_route": ("b-route", "商路发车"),
                        "hold_assets": ("b-hold", "守仓惜售"),
                    }
                    if k in badge_map:
                        bcls, blbl = badge_map[k]
                        kind_badge = f"<span class='badge {bcls}'>{blbl}</span>"
                reasons = "；".join(html.escape(str(r)) for r in (opt.get("reasons") or []))
                crown = "🏆 " if idx == 0 else f"#{idx + 1} "
                parts.append(
                    f"<div class='{cls}'>{img_html}<b>{crown}{kind_badge}{html.escape(str(opt.get('label', '')))}</b> "
                    f"<span style='color:#f5c26b;'>(评分 {opt.get('score')})</span>"
                    f"<div style='color:#97a3b3;font-size:12px;margin-top:3px;'>{reasons}</div></div>"
                )
        self.decisions_browser.setHtml("\n".join(parts))

    def _render_tables(self, rep: dict[str, Any], allow_prefetch: bool = False) -> None:
        species = (rep.get("summary") or {}).get("species") or []
        self.tbl_species.setRowCount(len(species))
        for r, sp in enumerate(species):
            sp_id = str(sp.get("id", ""))
            storm_proj = sp.get("storm_projected", 0) or 0
            rpm = sp.get("rpm", 0) or 0
            note = "正在离开!" if sp.get("is_leaving") else ("可收声望" if rpm > 0 else ("稳" if storm_proj >= 0 else "风暴危!"))
            fav_mark = " ★偏袒" if sp.get("favored") else ""
            vals = [
                f"{sp.get('label', '')}{fav_mark}",
                f"{sp.get('population')} (闲{sp.get('idle')}/无房{sp.get('homeless')})",
                f"{sp.get('current_resolve')} / {sp.get('target_resolve')}",
                str(sp.get("threshold")),
                str(storm_proj),
                f"+{rpm}/分",
                note,
            ]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                if c == 0 and sp_id:
                    item.setIcon(self._icon_for_qt("race", sp_id, allow_prefetch=allow_prefetch))
                    if sp.get("favored"):
                        item.setForeground(QColor("#f5c26b"))
                elif c == 4:
                    item.setForeground(QColor("#f87171") if storm_proj <= 0 else QColor("#6ee7b7"))
                elif c == 5 and rpm > 0:
                    item.setForeground(QColor("#38bdf8"))
                elif c == 6:
                    if sp.get("is_leaving") or storm_proj < 0:
                        item.setForeground(QColor("#f87171"))
                    elif rpm > 0:
                        item.setForeground(QColor("#6ee7b7"))
                self.tbl_species.setItem(r, c, item)

        lp = rep.get("workforce_plan") or {}
        assigns = lp.get("assignments") or []
        self.tbl_workforce.setRowCount(len(assigns))
        for r, a in enumerate(assigns):
            bld_id = str(a.get("building", ""))
            good_id = str(a.get("output_good", ""))
            stars = "★" * max(1, int(a.get("grade", 1) or 1))
            cand_tag = " [待建]" if a.get("is_candidate") else ""
            vals = [
                f"{a.get('building_label', '')}{cand_tag}",
                f"{stars} {a.get('output_label', '')}",
                f"{a.get('recommended_slots', 0)} / {a.get('max_slots', 0)}",
                str(a.get("rate_per_min", 0)),
            ]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                if c == 0 and bld_id:
                    item.setIcon(self._icon_for_qt("building", bld_id, allow_prefetch=allow_prefetch))
                    if a.get("is_candidate"):
                        item.setForeground(QColor("#f5c26b"))
                elif c == 1 and good_id:
                    item.setIcon(self._icon_for_qt("good", good_id, allow_prefetch=allow_prefetch))
                self.tbl_workforce.setItem(r, c, item)

        bns = lp.get("bottlenecks") or []
        if bns:
            self.lbl_bottlenecks.setText(
                "🔍 瓶颈资源影子价: " + "  |  ".join(f"{b['label']} ({b['shadow_price']}, 库存{b.get('stock', 0)})" for b in bns[:6])
            )
        else:
            self.lbl_bottlenecks.setText("🔍 暂无显著资源瓶颈。")

    def _render_compact(self, payload: dict[str, Any]) -> None:
        rep = payload.get("report") or {}
        s = rep.get("summary") or {}
        lines = [
            "<style>body{color:#efe8d8;font-family:'Microsoft YaHei UI',sans-serif;font-size:12.5px;}"
            ".hdr{background:#18212f;border-left:3px solid #f5c26b;padding:6px 8px;border-radius:6px;margin-bottom:6px;}"
            ".aitem{background:#151c27;border-left:3px solid #38bdf8;padding:5px 7px;border-radius:5px;margin:4px 0;}</style>"
        ]
        if rep.get("mode") == "settlement":
            lines.append(
                f"<div class='hdr'><b style='color:#f5c26b;'>第{s.get('year')}年 {html.escape(str(s.get('season_label', '')))}</b> · "
                f"声望 {s.get('reputation')}/{s.get('reputation_to_win')} · 焦躁 {s.get('impatience')}/{s.get('impatience_limit')}<br>"
                f"敌意 Lv.{s.get('hostility_level')} ({s.get('hostility_points')}点) · 空闲 {s.get('idle_workers')}人 · 琥珀 {s.get('amber')}</div>"
            )
        else:
            lines.append(f"<div class='hdr'><b>{html.escape(str(s.get('status') or '等待进入定居点'))}</b></div>")
        for a in (rep.get("alerts") or [])[:4]:
            lines.append(
                f"<div class='aitem'><b style='color:#f5c26b;'>[{html.escape(str(a['severity']))}] {html.escape(str(a['title']))}</b><br>"
                f"<span style='color:#efe8d8;'>→ {html.escape(str(a['action']))}</span></div>"
            )
        if not (rep.get("alerts") or []):
            lines.append("<div style='color:#6ee7b7;'>✅ 运行稳健</div>")
        self.compact_browser.setHtml("".join(lines))

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._timer.stop()
        if self._tray is not None:
            self._tray.hide()
        if self.on_quit is not None:
            self.on_quit()
        event.accept()


def run_qt_app(
    hub: AdvisorStateHub,
    local_url: str,
    lan_urls: list[str],
    on_quit: Callable[[], None] | None = None,
) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(__app_name__)
    app.setApplicationVersion(__version__)
    win = MainWindow(hub=hub, local_url=local_url, lan_urls=lan_urls, on_quit=on_quit)
    if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        win.show()
    return app.exec()
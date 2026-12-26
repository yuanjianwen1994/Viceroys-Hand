"""Compact Always-On-Top floating Tkinter HUD overlay for single-monitor play."""
from __future__ import annotations

import json
import os
import sys
import tkinter as tk
import urllib.request
import webbrowser
from typing import Any


class FloatingHud:
    def __init__(self, api_url: str = "http://127.0.0.1:8765") -> None:
        self.api_url = api_url
        self.root = tk.Tk()
        self.root.title("风暴之城-总督之手 HUD")
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.90)
        self.root.overrideredirect(True)
        self.root.configure(bg="#111620")
        self.root.geometry("360x290+20+20")

        self._drag_x = 0
        self._drag_y = 0
        self._collapsed = False

        # Header bar (draggable)
        self.hdr = tk.Frame(self.root, bg="#1c2433", height=28)
        self.hdr.pack(fill=tk.X)
        self.hdr.bind("<Button-1>", self._start_drag)
        self.hdr.bind("<B1-Motion>", self._on_drag)

        self.lbl_mode = tk.Label(self.hdr, text="🔥 总督之手", bg="#1c2433", fg="#fbbf24", font=("Microsoft YaHei", 9, "bold"))
        self.lbl_mode.pack(side=tk.LEFT, padx=8, pady=4)
        self.lbl_mode.bind("<Button-1>", self._start_drag)
        self.lbl_mode.bind("<B1-Motion>", self._on_drag)

        tk.Button(self.hdr, text="✕", bg="#1c2433", fg="#ef4444", bd=0, command=self.root.destroy, cursor="hand2").pack(side=tk.RIGHT, padx=4)
        tk.Button(self.hdr, text="网页版", bg="#1c2433", fg="#38bdf8", bd=0, command=lambda: webbrowser.open(self.api_url), cursor="hand2").pack(side=tk.RIGHT, padx=4)
        tk.Button(self.hdr, text="—", bg="#1c2433", fg="#94a3b8", bd=0, command=self._toggle_collapse, cursor="hand2").pack(side=tk.RIGHT, padx=2)

        # Body
        self.body = tk.Frame(self.root, bg="#111620", padx=10, pady=6)
        self.body.pack(fill=tk.BOTH, expand=True)

        self.lbl_kpi = tk.Label(self.body, text="正在等待游戏数据...", bg="#111620", fg="#e2e8f0", justify=tk.LEFT, anchor="w", font=("Microsoft YaHei", 9))
        self.lbl_kpi.pack(fill=tk.X, pady=(0, 6))

        self.lbl_tips = tk.Label(self.body, text="", bg="#111620", fg="#fcd34d", justify=tk.LEFT, anchor="nw", wraplength=336, font=("Microsoft YaHei", 9))
        self.lbl_tips.pack(fill=tk.BOTH, expand=True)

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_drag(self, event: tk.Event) -> None:
        x = self.root.winfo_x() + event.x - self._drag_x
        y = self.root.winfo_y() + event.y - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _toggle_collapse(self) -> None:
        self._collapsed = not self._collapsed
        if self._collapsed:
            self.body.pack_forget()
            self.root.geometry("260x30")
        else:
            self.root.geometry("360x290")
            self.body.pack(fill=tk.BOTH, expand=True)

    def update_from_payload(self, payload: dict[str, Any]) -> None:
        rep = payload.get("report") or {}
        src = "LIVE" if rep.get("source") in ("live_bridge", "live_menu_preview") else "SAVE"
        self.lbl_mode.config(text=f"🔥 总督之手 [{src}]", fg="#22c55e" if src == "LIVE" else "#fbbf24")
        if rep.get("mode") != "settlement":
            self.lbl_kpi.config(text=rep.get("summary", {}).get("status", "等待进入定居点"))
            decs = rep.get("decisions") or []
            self.lbl_tips.config(text=decs[0].get("action_summary", "") if decs else "")
            return

        s = rep.get("summary") or {}
        self.lbl_kpi.config(
            text=(
                f"第{s.get('year')}年 {s.get('season_label','').split(' ')[0]} | "
                f"声望 {s.get('reputation')}/{s.get('reputation_to_win')} | "
                f"焦躁 {s.get('impatience')}/{s.get('impatience_limit')}\n"
                f"敌意 Lv.{s.get('hostility_level')} ({s.get('hostility_points')}点) | "
                f"琥珀 {s.get('amber')} | 空闲 {s.get('idle_workers')}人"
            )
        )
        lines: list[str] = []
        for a in (rep.get("alerts") or [])[:4]:
            lines.append(f"[{a['severity'][:4]}] {a['title']}\n  → {a['action']}")
        if not lines:
            lines.append("✅ 运行稳健")
        self.lbl_tips.config(text="\n".join(lines))

    def _poll_loop(self) -> None:
        try:
            with urllib.request.urlopen(f"{self.api_url}/api/report", timeout=0.5) as resp:
                if resp.status == 200:
                    self.update_from_payload(json.loads(resp.read().decode("utf-8")))
        except Exception as exc:
            if os.environ.get("ATS_DEBUG"):
                print(f"[HUD] poll error: {exc}", file=sys.stderr)
        self.root.after(1000, self._poll_loop)

    def run(self) -> None:
        self.root.after(100, self._poll_loop)
        self.root.mainloop()

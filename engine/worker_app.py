"""
NexusCompute — Worker Desktop App (Tkinter)
Premium dark-mode native desktop app for lab PC students.

Polls the Host Manager Engine at localhost:8080 every 2 seconds and displays:
  - Real-time CPU / RAM / Disk ring gauges
  - Current task status (idle / running / paused)
  - Guardian anti-lag status (user detected / idle)
  - Docker container state
  - Live scrollable container logs
  - Manual pause / resume / stop controls
  - Settings panel (master URL, idle timeout)
  - Master server connection indicator

Run:
    python worker_app.py
    python worker_app.py --engine http://localhost:8080

Dependencies: only stdlib tkinter (no pip install needed)
"""

import tkinter as tk
from tkinter import ttk, font, messagebox
import threading
import time
import os
import math
import argparse
import sys

try:
    import requests
    REQUESTS_OK = True
except ImportError:
    REQUESTS_OK = False

try:
    import psutil
    PSUTIL_OK = True
except ImportError:
    PSUTIL_OK = False

# ──────────────────────────────────────────────
# Colour Palette
# ──────────────────────────────────────────────
C = {
    "bg":          "#0a0e17",
    "bg2":         "#111827",
    "bg3":         "#1a2235",
    "card":        "#141c2e",
    "card2":       "#1e2a40",
    "border":      "#1f2d45",
    "text":        "#e8edf5",
    "muted":       "#64748b",
    "blue":        "#3b82f6",
    "cyan":        "#06b6d4",
    "green":       "#10b981",
    "yellow":      "#f59e0b",
    "red":         "#ef4444",
    "purple":      "#8b5cf6",
    "gauge_bg":    "#1e2a40",
    "gauge_track": "#1f2d45",
}

POLL_INTERVAL_MS  = 2000   # refresh every 2 s
_LERP_STEP        = 0.18   # smoothing factor for gauge/bar animations (~60 fps)


# ──────────────────────────────────────────────
# Ring Gauge Widget  (Canvas-based)
# ──────────────────────────────────────────────
class RingGauge(tk.Canvas):
    """Smooth arc ring gauge with animated fill and centre label."""

    def __init__(self, parent, size=130, color=C["cyan"],
                 label="", unit="%", **kwargs):
        super().__init__(parent, width=size, height=size,
                         bg=C["card"], highlightthickness=0, **kwargs)
        self.size  = size
        self.color = color
        self.label = label
        self.unit  = unit
        self._value = 0.0
        self._target = 0.0
        self._animating = False
        self._draw(0.0)

    # public
    def set_value(self, v: float):
        self._target = max(0.0, min(100.0, float(v)))
        if not self._animating:
            self._animate()

    # animation
    def _animate(self):
        diff = self._target - self._value
        if abs(diff) < 0.5:
            self._value = self._target
            self._animating = False
            self._draw(self._value)
            return
        self._value += diff * _LERP_STEP
        self._animating = True
        self._draw(self._value)
        self.after(16, self._animate)   # ~60 fps

    def _draw(self, v: float):
        self.delete("all")
        s = self.size
        pad = 12
        x0, y0, x1, y1 = pad, pad, s - pad, s - pad
        # track
        self.create_arc(x0, y0, x1, y1, start=-220, extent=260,
                        style="arc", outline=C["gauge_track"], width=10)
        # fill
        if v > 0:
            sweep = (v / 100.0) * 260
            fill_color = self._value_color(v)
            self.create_arc(x0, y0, x1, y1, start=-220, extent=-sweep,
                            style="arc", outline=fill_color, width=10)
        # centre text
        cx, cy = s // 2, s // 2 + 4
        self.create_text(cx, cy - 10, text=f"{int(v)}{self.unit}",
                         fill=C["text"], font=("Segoe UI", 15, "bold"))
        self.create_text(cx, cy + 12, text=self.label,
                         fill=C["muted"], font=("Segoe UI", 8))

    @staticmethod
    def _value_color(v):
        if v < 60:   return C["green"]
        if v < 82:   return C["yellow"]
        return C["red"]


# ──────────────────────────────────────────────
# Horizontal mini-bar (disk / per-core)
# ──────────────────────────────────────────────
class MiniBar(tk.Frame):
    """Animated horizontal bar with smooth lerp fill."""
    def __init__(self, parent, label="", color=C["blue"], **kwargs):
        super().__init__(parent, bg=C["card"], **kwargs)
        self._color   = color
        self._current = 0.0
        self._target  = 0.0
        self._anim_id = None
        tk.Label(self, text=label, bg=C["card"],
                 fg=C["muted"], font=("Segoe UI", 8), width=6,
                 anchor="w").pack(side="left")
        self._bar_frame = tk.Frame(self, bg=C["gauge_track"],
                                   height=6, width=140)
        self._bar_frame.pack(side="left", padx=(4, 6))
        self._bar_frame.pack_propagate(False)
        self._fill = tk.Frame(self._bar_frame, bg=color, height=6, width=0)
        self._fill.place(x=0, y=0, relheight=1.0, width=0)
        self._pct_lbl = tk.Label(self, text="0%", bg=C["card"],
                                  fg=C["muted"], font=("Segoe UI", 8), width=4)
        self._pct_lbl.pack(side="left")

    def set_value(self, v: float):
        self._target = max(0.0, min(100.0, float(v)))
        if self._anim_id is None:
            self._animate()

    def _animate(self):
        diff = self._target - self._current
        if abs(diff) < 0.5:
            self._current = self._target
            self._anim_id = None
            self._apply(self._current)
            return
        self._current += diff * _LERP_STEP
        self._apply(self._current)
        self._anim_id = self.after(16, self._animate)  # 60 fps

    def _apply(self, v):
        w     = int((v / 100.0) * 140)
        color = C["green"] if v < 60 else (C["yellow"] if v < 82 else C["red"])
        self._fill.place_configure(width=w)
        self._fill.configure(bg=color)
        self._pct_lbl.configure(text=f"{int(v)}%")


# ──────────────────────────────────────────────
# Status Indicator dot + label
# ──────────────────────────────────────────────
class StatusDot(tk.Frame):
    COLORS = {
        "idle":        C["green"],
        "computing":   C["red"],
        "busy":        C["red"],
        "user_active": "#fbbf24",
        "paused":      C["yellow"],
        "offline":     C["muted"],
        "active":      C["cyan"],
        "error":       C["red"],
    }

    def __init__(self, parent, **kwargs):
        super().__init__(parent, bg=C["card2"], **kwargs)
        self._canvas = tk.Canvas(self, width=12, height=12,
                                 bg=C["card2"], highlightthickness=0)
        self._canvas.pack(side="left", padx=(0, 6))
        self._lbl = tk.Label(self, bg=C["card2"],
                             fg=C["muted"], font=("Segoe UI", 9))
        self._lbl.pack(side="left")
        self._phase     = 0.0
        self._color     = C["muted"]
        self._anim_id   = None
        self.set("offline", "Offline")

    def set(self, state: str, text: str = ""):
        self._color = self.COLORS.get(state, C["muted"])
        self._lbl.configure(text=text or state.replace("_", " ").capitalize(),
                            fg=C["text"])
        self._phase = 0.0
        # cancel any running pulse before starting fresh
        if self._anim_id:
            try: self.after_cancel(self._anim_id)
            except Exception: pass
        self._pulse()

    def _pulse(self):
        if not self.winfo_exists():
            return
        self._phase += 0.08          # smooth sine wave
        r = int(4 + 1.8 * abs(math.sin(self._phase)))
        try:
            self._canvas.delete("all")
            self._canvas.create_oval(6 - r, 6 - r, 6 + r, 6 + r,
                                     fill=self._color, outline="")
            self._anim_id = self.after(40, self._pulse)  # 25 fps — silky
        except Exception:
            pass


# ──────────────────────────────────────────────
# Log Panel (scrollable text with auto-scroll)
# ──────────────────────────────────────────────
class LogPanel(tk.Frame):
    def __init__(self, parent, **kwargs):
        super().__init__(parent, bg=C["bg2"], **kwargs)
        header = tk.Frame(self, bg=C["bg2"])
        header.pack(fill="x", padx=10, pady=(8, 4))
        tk.Label(header, text="🐳  Container Logs", bg=C["bg2"],
                 fg=C["cyan"], font=("Segoe UI", 10, "bold")).pack(side="left")
        self._clear_btn = tk.Button(
            header, text="Clear", bg=C["bg3"], fg=C["muted"],
            relief="flat", font=("Segoe UI", 8), cursor="hand2",
            bd=0, padx=8, pady=2,
            command=self._clear
        )
        self._clear_btn.pack(side="right")

        self._text = tk.Text(
            self, bg="#090d17", fg="#7abfff",
            insertbackground=C["cyan"],
            font=("Consolas", 9),
            relief="flat", wrap="word",
            state="disabled", bd=0,
        )
        sb = ttk.Scrollbar(self, orient="vertical",
                           command=self._text.yview)
        self._text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._text.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        # colour tags
        self._text.tag_configure("ts",    foreground=C["muted"])
        self._text.tag_configure("info",  foreground="#7abfff")
        self._text.tag_configure("ok",    foreground=C["green"])
        self._text.tag_configure("warn",  foreground=C["yellow"])
        self._text.tag_configure("error", foreground=C["red"])

    def append(self, raw_logs: str):
        self._text.configure(state="normal")
        for line in raw_logs.strip().split("\n"):
            tag = "info"
            if "✅" in line or "completed" in line.lower():
                tag = "ok"
            elif "❌" in line or "error" in line.lower() or "fatal" in line.lower():
                tag = "error"
            elif "⚠️" in line or "warn" in line.lower():
                tag = "warn"
            self._text.insert("end", line + "\n", tag)
        # Keep last 500 lines
        lines = int(self._text.index("end-1c").split(".")[0])
        if lines > 500:
            self._text.delete("1.0", f"{lines - 500}.0")
        self._text.see("end")
        self._text.configure(state="disabled")

    def set_text(self, text: str):
        self._text.configure(state="normal")
        self._text.delete("1.0", "end")
        if text:
            self._text.insert("end", text, "info")
        self._text.see("end")
        self._text.configure(state="disabled")

    def _clear(self):
        self._text.configure(state="normal")
        self._text.delete("1.0", "end")
        self._text.configure(state="disabled")


# ──────────────────────────────────────────────
# Settings Dialog
# ──────────────────────────────────────────────
class SettingsDialog(tk.Toplevel):
    def __init__(self, parent, engine_url: str, master_url: str,
                 on_save, **kwargs):
        super().__init__(parent, **kwargs)
        self.title("Settings")
        self.configure(bg=C["bg2"])
        self.resizable(False, False)
        self.grab_set()

        pad = {"padx": 20, "pady": 6}

        tk.Label(self, text="⚙  NexusCompute Settings", bg=C["bg2"],
                 fg=C["cyan"], font=("Segoe UI", 13, "bold"),
                 anchor="w").pack(fill="x", padx=20, pady=(18, 6))

        # Engine URL
        tk.Label(self, text="Engine URL (this machine)", bg=C["bg2"],
                 fg=C["muted"], font=("Segoe UI", 9), anchor="w"
                 ).pack(fill="x", **pad)
        self._engine_var = tk.StringVar(value=engine_url)
        tk.Entry(self, textvariable=self._engine_var,
                 bg=C["bg3"], fg=C["text"], relief="flat",
                 insertbackground=C["cyan"], bd=6,
                 font=("Segoe UI", 10), width=36).pack(**pad)

        # Master URL — the important one for multi-laptop setups
        tk.Label(self, text="Master Server URL  ← change on remote PC",
                 bg=C["bg2"], fg=C["yellow"], font=("Segoe UI", 9), anchor="w"
                 ).pack(fill="x", **pad)
        self._master_var = tk.StringVar(value=master_url)
        master_entry = tk.Entry(self, textvariable=self._master_var,
                                bg=C["bg3"], fg=C["cyan"], relief="flat",
                                insertbackground=C["cyan"], bd=6,
                                font=("Segoe UI", 10), width=36)
        master_entry.pack(**pad)
        tk.Label(self,
                 text="  e.g.  http://192.168.1.42:5000",
                 bg=C["bg2"], fg=C["muted"], font=("Segoe UI", 8)
                 ).pack(fill="x", padx=20, pady=(0, 4))

        sep = tk.Frame(self, height=1, bg=C["border"])
        sep.pack(fill="x", padx=20, pady=10)

        # Buttons
        btn_frame = tk.Frame(self, bg=C["bg2"])
        btn_frame.pack(fill="x", padx=20, pady=(0, 16))
        tk.Button(btn_frame, text="Cancel", bg=C["bg3"], fg=C["muted"],
                  relief="flat", font=("Segoe UI", 9), cursor="hand2",
                  padx=16, pady=6, bd=0,
                  command=self.destroy).pack(side="right", padx=(6, 0))
        tk.Button(btn_frame, text="Save & Apply", bg=C["blue"], fg="white",
                  relief="flat", font=("Segoe UI", 9, "bold"), cursor="hand2",
                  padx=16, pady=6, bd=0,
                  command=lambda: self._save(on_save)).pack(side="right")

        self.update_idletasks()
        px, py = parent.winfo_x(), parent.winfo_y()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        w, h = self.winfo_width(), self.winfo_height()
        self.geometry(f"+{px + pw//2 - w//2}+{py + ph//2 - h//2}")

    def _save(self, callback):
        callback(
            self._engine_var.get().strip(),
            self._master_var.get().strip()
        )
        self.destroy()


# ──────────────────────────────────────────────
# Main Application Window
# ──────────────────────────────────────────────
class WorkerApp(tk.Tk):
    def __init__(self, engine_url: str = "http://localhost:8080",
                 master_url: str = "http://localhost:5000"):
        super().__init__()
        self.engine_url  = engine_url.rstrip("/")
        self.master_url  = master_url.rstrip("/")   # master server on the OTHER machine
        self._last_logs  = ""
        self._engine_ok  = False
        self._paused_by_user = False
        self._engine_proc    = None   # subprocess handle for restart

        self.title("NexusCompute — Worker Node")
        self.configure(bg=C["bg"])
        self.geometry("900x680")
        self.minsize(820, 620)
        try:
            self.iconbitmap(default="")   # blank icon; set .ico if available
        except Exception:
            pass

        self._setup_styles()
        self._build_ui()
        self._start_polling()

    # ── Styles ────────────────────────────────
    def _setup_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TScrollbar",
                        background=C["bg3"],
                        troughcolor=C["bg2"],
                        bordercolor=C["bg2"],
                        arrowcolor=C["muted"])
        style.configure("TNotebook",
                        background=C["bg"],
                        borderwidth=0)
        style.configure("TNotebook.Tab",
                        background=C["bg2"],
                        foreground=C["muted"],
                        padding=[14, 6],
                        font=("Segoe UI", 9))
        style.map("TNotebook.Tab",
                  background=[("selected", C["bg3"])],
                  foreground=[("selected", C["text"])])

    # ── UI Construction ───────────────────────
    def _build_ui(self):
        # ═══ HEADER ═══
        hdr = tk.Frame(self, bg=C["bg2"], height=56)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)

        logo_frame = tk.Frame(hdr, bg=C["blue"], width=40, height=40)
        logo_frame.pack(side="left", padx=(14, 10), pady=8)
        logo_frame.pack_propagate(False)
        tk.Label(logo_frame, text="⚡", bg=C["blue"],
                 fg="white", font=("Segoe UI", 18)).place(relx=.5, rely=.5, anchor="center")

        tk.Label(hdr, text="NexusCompute", bg=C["bg2"],
                 fg=C["text"], font=("Segoe UI", 14, "bold")).pack(side="left")
        tk.Label(hdr, text="  Worker Node v2", bg=C["bg2"],
                 fg=C["muted"], font=("Segoe UI", 10)).pack(side="left")

        # Right side of header
        self._header_right = tk.Frame(hdr, bg=C["bg2"])
        self._header_right.pack(side="right", padx=14)

        # Settings button
        tk.Button(self._header_right, text="⚙", bg=C["bg2"], fg=C["muted"],
                  relief="flat", font=("Segoe UI", 14), cursor="hand2",
                  bd=0, command=self._open_settings).pack(side="right", padx=6)

        # Engine connection dot
        self._eng_dot = StatusDot(self._header_right)
        self._eng_dot.pack(side="right", padx=6)

        # Worker ID label
        self._wid_lbl = tk.Label(self._header_right, text="ID: connecting…",
                                  bg=C["bg2"], fg=C["muted"],
                                  font=("Segoe UI", 9))
        self._wid_lbl.pack(side="right", padx=(0, 10))

        # ═══ BODY (tabs) ═══
        self._nb = ttk.Notebook(self)
        self._nb.pack(fill="both", expand=True, padx=0, pady=0)

        tab1 = tk.Frame(self._nb, bg=C["bg"])
        tab2 = tk.Frame(self._nb, bg=C["bg"])
        self._nb.add(tab1, text="  📊  Monitor  ")
        self._nb.add(tab2, text="  ⚙  Settings  ")

        self._build_monitor_tab(tab1)
        self._build_settings_tab(tab2)

        # ═══ STATUS BAR ═══
        sb = tk.Frame(self, bg=C["bg3"], height=24)
        sb.pack(fill="x", side="bottom")
        sb.pack_propagate(False)
        self._status_lbl = tk.Label(sb, text="Connecting to engine…",
                                     bg=C["bg3"], fg=C["muted"],
                                     font=("Segoe UI", 8), anchor="w")
        self._status_lbl.pack(side="left", padx=10)
        self._clock_lbl = tk.Label(sb, text="", bg=C["bg3"],
                                    fg=C["muted"], font=("Segoe UI", 8))
        self._clock_lbl.pack(side="right", padx=10)
        self._tick_clock()

    def _build_monitor_tab(self, parent):
        # ─── Top row: 3 gauge cards + task card ──────────────────────
        top = tk.Frame(parent, bg=C["bg"])
        top.pack(fill="x", padx=14, pady=(12, 0))

        # CPU card
        self._cpu_card  = self._gauge_card(top, "CPU",   C["cyan"])
        self._ram_card  = self._gauge_card(top, "RAM",   C["purple"])
        self._disk_card = self._gauge_card(top, "Disk",  C["yellow"])

        # Task Status card
        task_card = tk.Frame(top, bg=C["card"], bd=0, relief="flat")
        task_card.pack(side="left", fill="both", expand=True, padx=(8, 0))
        self._build_task_card(task_card)

        # ─── Middle row: core bars + guardian ───────────────────────
        mid = tk.Frame(parent, bg=C["bg"])
        mid.pack(fill="x", padx=14, pady=(10, 0))

        # Per-core bars
        cores_card = tk.Frame(mid, bg=C["card"], bd=0)
        cores_card.pack(side="left", fill="both", expand=True, padx=(0, 8))
        tk.Label(cores_card, text="CPU Cores", bg=C["card"],
                 fg=C["muted"], font=("Segoe UI", 8, "bold")).pack(
                 anchor="w", padx=10, pady=(8, 4))
        self._core_bars_frame = tk.Frame(cores_card, bg=C["card"])
        self._core_bars_frame.pack(fill="both", expand=True, padx=6, pady=(0, 8))
        self._core_bars = []  # built dynamically

        # Guardian card
        guard_card = tk.Frame(mid, bg=C["card"], bd=0, width=220)
        guard_card.pack(side="left", fill="y")
        guard_card.pack_propagate(False)
        self._build_guardian_card(guard_card)

        # ─── Control bar ─────────────────────────────────────────────
        ctrl = tk.Frame(parent, bg=C["bg"])
        ctrl.pack(fill="x", padx=14, pady=(10, 0))
        self._build_controls(ctrl)

        # ─── Log panel ───────────────────────────────────────────────
        self._log_panel = LogPanel(parent)
        self._log_panel.pack(fill="both", expand=True,
                             padx=14, pady=(10, 0))

    def _gauge_card(self, parent, label: str, color: str):
        card = tk.Frame(parent, bg=C["card"], bd=0)
        card.pack(side="left", padx=(0, 8))
        card.pack_propagate(False)
        gauge = RingGauge(card, size=130, color=color, label=label)
        gauge.pack(pady=(10, 10), padx=16)
        return gauge

    def _build_task_card(self, card):
        tk.Label(card, text="Current Task", bg=C["card"],
                 fg=C["muted"], font=("Segoe UI", 8, "bold")
                 ).pack(anchor="w", padx=12, pady=(10, 6))

        rows = tk.Frame(card, bg=C["card"])
        rows.pack(fill="x", padx=12)

        self._task_status_dot = StatusDot(rows)
        self._task_status_dot.pack(anchor="w", pady=2)

        fields = [
            ("Task ID",    "_task_id_lbl"),
            ("Shard",      "_shard_lbl"),
            ("Type",       "_type_lbl"),
            ("Started",    "_started_lbl"),
            ("Container",  "_container_lbl"),
            ("Master",     "_master_lbl"),
        ]
        for fname, attr in fields:
            row = tk.Frame(rows, bg=C["card"])
            row.pack(fill="x", pady=1)
            tk.Label(row, text=f"{fname}:", bg=C["card"],
                     fg=C["muted"], font=("Segoe UI", 8), width=9,
                     anchor="w").pack(side="left")
            lbl = tk.Label(row, text="—", bg=C["card"],
                           fg=C["text"], font=("Segoe UI", 8))
            lbl.pack(side="left")
            setattr(self, attr, lbl)

    def _build_guardian_card(self, card):
        tk.Label(card, text="🛡  Guardian", bg=C["card"],
                 fg=C["muted"], font=("Segoe UI", 8, "bold")
                 ).pack(anchor="w", padx=12, pady=(10, 6))

        self._guardian_dot = StatusDot(card)
        self._guardian_dot.pack(anchor="w", padx=12, pady=2)

        fields = [
            ("User Active",    "_guard_user_lbl"),
            ("Cooldown",       "_guard_idle_lbl"),
            ("Container",      "_guard_paused_lbl"),
        ]
        for fname, attr in fields:
            row = tk.Frame(card, bg=C["card"])
            row.pack(fill="x", padx=12, pady=1)
            tk.Label(row, text=f"{fname}:", bg=C["card"],
                     fg=C["muted"], font=("Segoe UI", 8), width=10,
                     anchor="w").pack(side="left")
            lbl = tk.Label(row, text="—", bg=C["card"],
                           fg=C["text"], font=("Segoe UI", 8))
            lbl.pack(side="left")
            setattr(self, attr, lbl)

        tk.Label(card, text="Idle timeout:", bg=C["card"],
                 fg=C["muted"], font=("Segoe UI", 8)
                 ).pack(anchor="w", padx=12, pady=(8, 0))
        self._guard_timeout_lbl = tk.Label(card, text="30 s", bg=C["card"],
                                           fg=C["text"], font=("Segoe UI", 9, "bold"))
        self._guard_timeout_lbl.pack(anchor="w", padx=12)

    def _build_controls(self, parent):
        btn_cfg = dict(
            relief="flat", font=("Segoe UI", 9, "bold"),
            cursor="hand2", bd=0, padx=18, pady=7
        )

        self._pause_btn = tk.Button(
            parent, text="⏸  Pause", bg=C["yellow"], fg=C["bg"],
            command=self._toggle_pause, **btn_cfg
        )
        self._pause_btn.pack(side="left", padx=(0, 8))

        tk.Button(
            parent, text="⏹  Stop", bg=C["red"], fg="white",
            command=self._stop_task, **btn_cfg
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            parent, text="⬇  Pull Image", bg=C["bg3"], fg=C["muted"],
            command=self._pull_image, **btn_cfg
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            parent, text="🔄  Refresh Logs", bg=C["bg3"], fg=C["muted"],
            command=self._force_refresh_logs, **btn_cfg
        ).pack(side="left")

        # Donate mode toggle (right side)
        self._donate_var = tk.BooleanVar(value=True)
        donate_cb = tk.Checkbutton(
            parent, text=" Donate CPU cycles",
            variable=self._donate_var,
            bg=C["bg"], fg=C["muted"],
            activebackground=C["bg"],
            activeforeground=C["text"],
            selectcolor=C["bg3"],
            font=("Segoe UI", 9),
            cursor="hand2",
            command=self._toggle_donate
        )
        donate_cb.pack(side="right")

    def _build_settings_tab(self, parent):
        wrap = tk.Frame(parent, bg=C["bg"])
        wrap.pack(fill="both", expand=True, padx=40, pady=30)

        def section(title):
            tk.Label(wrap, text=title, bg=C["bg"],
                     fg=C["cyan"], font=("Segoe UI", 11, "bold"),
                     anchor="w").pack(fill="x", pady=(14, 4))
            tk.Frame(wrap, height=1, bg=C["border"]).pack(fill="x", pady=(0, 8))

        def field(label, var, placeholder=""):
            row = tk.Frame(wrap, bg=C["bg"])
            row.pack(fill="x", pady=4)
            tk.Label(row, text=label, bg=C["bg"], fg=C["muted"],
                     font=("Segoe UI", 9), width=18, anchor="w").pack(side="left")
            e = tk.Entry(row, textvariable=var, bg=C["bg3"], fg=C["text"],
                         relief="flat", insertbackground=C["cyan"], bd=6,
                         font=("Segoe UI", 10), width=30)
            e.pack(side="left")
            return e

        section("🌐  Connection")
        self._eng_url_var    = tk.StringVar(value=self.engine_url)
        field("Engine URL", self._eng_url_var,
              placeholder="http://localhost:8080")

        self._master_url_var = tk.StringVar(value=self.master_url)
        master_entry = field("Master Server URL", self._master_url_var,
                             placeholder="http://192.168.1.x:5000")
        # Highlight the master URL field in cyan so it's obvious
        master_entry.configure(fg=C["cyan"])
        tk.Label(wrap, text="  ↑ Change this to your master laptop's IP when on another PC",
                 bg=C["bg"], fg=C["yellow"], font=("Segoe UI", 8)
                 ).pack(anchor="w", padx=(145, 0), pady=(0, 6))

        section("⏱  Anti-Lag Guardian")
        self._timeout_var = tk.StringVar(value="30")
        field("Idle timeout (s)", self._timeout_var)

        section("🐳  Docker")
        self._image_var = tk.StringVar(
            value="hunter201105/nexus-base-image:latest"
        )
        field("Image name", self._image_var)

        tk.Frame(wrap, height=1, bg=C["border"]).pack(fill="x", pady=(20, 0))
        tk.Button(wrap, text="Apply Settings", bg=C["blue"], fg="white",
                  relief="flat", font=("Segoe UI", 10, "bold"), cursor="hand2",
                  bd=0, padx=20, pady=8, command=self._apply_settings
                  ).pack(anchor="w", pady=14)

        # Status box
        self._settings_status = tk.Label(wrap, text="", bg=C["bg"],
                                          fg=C["green"], font=("Segoe UI", 9))
        self._settings_status.pack(anchor="w")

    # ── Polling ───────────────────────────────
    def _start_polling(self):
        self._poll()

    def _poll(self):
        threading.Thread(target=self._fetch_all, daemon=True).start()
        self.after(POLL_INTERVAL_MS, self._poll)

    def _fetch_all(self):
        if not REQUESTS_OK:
            self.after(0, lambda: self._status("requests not installed — pip install requests", "error"))
            return

        # Try Engine first (full feature set)
        try:
            status  = requests.get(f"{self.engine_url}/api/status",  timeout=2).json()
            metrics = requests.get(f"{self.engine_url}/api/metrics",  timeout=2).json()
            logs    = requests.get(f"{self.engine_url}/api/logs?tail=80", timeout=2).json()
            self.after(0, lambda: self._update_ui(status, metrics, logs))
            self.after(0, lambda: self._engine_online(True))
            return
        except Exception:
            pass

        # Fallback: local psutil metrics (gauges still work!)
        if PSUTIL_OK:
            cpu = psutil.cpu_percent(interval=0)
            mem = psutil.virtual_memory()
            disk = psutil.disk_usage("/" if os.name != "nt" else "C:\\")
            per_core = psutil.cpu_percent(percpu=True)
            local_metrics = {
                "cpu_percent":  cpu,
                "ram_percent":  mem.percent,
                "ram_used_gb":  round(mem.used / (1024**3), 2),
                "ram_total_gb": round(mem.total / (1024**3), 2),
                "disk_percent": disk.percent,
                "cpu_per_core": per_core,
            }
            local_status = {
                "current_task": {"active": False},
                "container":    {"status": "no_container"},
                "master_connected": False,
                "guardian":     {"user_active": False, "container_paused": False},
                "worker_id":   "",
            }
            self.after(0, lambda: self._update_ui(local_status, local_metrics, {"logs": ""}))
            self.after(0, lambda: self._engine_online(False))
            self.after(0, lambda: self._status(
                f"Engine offline — showing local metrics (psutil)", "info"
            ))
        else:
            self.after(0, lambda: self._engine_online(False))
            self.after(0, lambda: self._status(
                "Engine offline · psutil not installed — pip install psutil", "error"
            ))

    def _update_ui(self, status: dict, metrics: dict, logs: dict):
        # ── Gauges ────────────────────────────
        self._cpu_card.set_value(metrics.get("cpu_percent", 0))
        self._ram_card.set_value(metrics.get("ram_percent", 0))
        self._disk_card.set_value(metrics.get("disk_percent", 0))

        # ── Per-core bars ─────────────────────
        cores = metrics.get("cpu_per_core", [])
        self._update_core_bars(cores)

        # ── Task card ─────────────────────────
        task = status.get("current_task", {})
        active = task.get("active", False)
        container = status.get("container", {})
        c_status = container.get("status", "no_container")

        # Map container state → 4-state system for Current Task dot
        if active:
            task_state = "computing"
            task_label = "Computing"
        elif c_status == "paused":
            task_state = "user_active"
            task_label = "User Active"
        else:
            task_state = "idle"
            task_label = "Idle"
        self._task_status_dot.set(task_state, task_label)

        self._task_id_lbl.configure(
            text=task.get("task_id") or "—")
        self._shard_lbl.configure(
            text=str(task.get("shard_idx")) if task.get("shard_idx") is not None else "—")
        self._type_lbl.configure(
            text=task.get("task_type") or "—")
        self._started_lbl.configure(
            text=(task.get("started_at") or "—")[-8:] if task.get("started_at") else "—")
        self._container_lbl.configure(
            text=c_status,
            fg=self._container_color(c_status))
        self._master_lbl.configure(
            text="✅ Connected" if status.get("master_connected") else "❌ Offline",
            fg=C["green"] if status.get("master_connected") else C["red"])

        # Worker ID header
        wid = status.get("worker_id", "")
        if wid:
            self._wid_lbl.configure(text=f"ID: {wid}")

        # ── Guardian card ─────────────────────
        guard = status.get("guardian", {})
        user_active = guard.get("user_active", False)
        container_paused = guard.get("container_paused", False)
        idle_for = guard.get("idle_for_seconds")

        if user_active:
            self._guardian_dot.set("active", "User detected")
        else:
            self._guardian_dot.set("idle", "User idle")

        self._guard_user_lbl.configure(
            text="Yes" if user_active else "No",
            fg=C["yellow"] if user_active else C["green"])
        self._guard_idle_lbl.configure(
            text=f"{idle_for:.0f}s" if idle_for else "—")
        self._guard_paused_lbl.configure(
            text="Paused" if container_paused else "Running",
            fg=C["yellow"] if container_paused else C["green"])
        self._guard_timeout_lbl.configure(
            text=f"{guard.get('idle_timeout', 30)} s")

        # ── Pause button state ────────────────
        if c_status == "paused":
            self._pause_btn.configure(text="▶  Resume", bg=C["green"])
        else:
            self._pause_btn.configure(text="⏸  Pause", bg=C["yellow"])

        # ── Logs — incremental append, no flicker ─
        raw = logs.get("logs", "")
        if raw and raw != self._last_logs:
            if self._last_logs and raw.startswith(self._last_logs[:80]):
                # Only append the truly new tail
                new_part = raw[len(self._last_logs):].strip()
                if new_part:
                    self._log_panel.append(new_part)
            else:
                # Full replace (e.g. new task, logs cleared)
                self._log_panel.set_text(raw)
            self._last_logs = raw


        # ── Status bar ────────────────────────
        ram_used = metrics.get("ram_used_gb", 0)
        ram_total = metrics.get("ram_total_gb", 0)
        cpu = metrics.get("cpu_percent", 0)
        self._status(
            f"CPU {cpu:.0f}%  ·  RAM {ram_used:.1f}/{ram_total:.1f} GB  ·  "
            f"Engine: {self.engine_url}",
            "ok"
        )

    def _update_core_bars(self, cores):
        # Create bars on first call
        if len(self._core_bars) != len(cores):
            for w in self._core_bars_frame.winfo_children():
                w.destroy()
            self._core_bars = []
            cols = 2
            for i, _ in enumerate(cores):
                mb = MiniBar(self._core_bars_frame,
                             label=f"C{i}", color=C["cyan"])
                row, col = divmod(i, cols)
                mb.grid(row=row, column=col, padx=(0, 12), pady=2, sticky="w")
                self._core_bars.append(mb)
        for bar, pct in zip(self._core_bars, cores):
            bar.set_value(pct)

    @staticmethod
    def _container_color(status: str) -> str:
        return {
            "running":     C["green"],
            "paused":      C["yellow"],
            "user_active": C["yellow"],
            "exited":      C["muted"],
            "error":       C["red"],
            "starting":    C["cyan"],
        }.get(status, C["muted"])

    # ── Engine status ─────────────────────────
    def _engine_online(self, ok: bool):
        self._engine_ok = ok
        if ok:
            self._eng_dot.set("idle", "Engine OK")
        else:
            self._eng_dot.set("offline", "Engine offline")

    # ── Control actions ───────────────────────
    def _toggle_pause(self):
        if not self._engine_ok:
            self._status("Engine not connected", "error"); return
        try:
            container = requests.get(
                f"{self.engine_url}/api/container", timeout=3).json()
            if container.get("status") == "paused":
                requests.post(f"{self.engine_url}/api/resume", timeout=3)
                self._log_panel.append("▶ Container manually resumed\n")
            else:
                requests.post(f"{self.engine_url}/api/pause", timeout=3)
                self._log_panel.append("⏸ Container manually paused\n")
        except Exception as e:
            self._status(f"Action failed: {e}", "error")

    def _stop_task(self):
        if not self._engine_ok:
            self._status("Engine not connected", "error"); return
        if not messagebox.askyesno("Stop Task",
                                   "Stop the running container?\n"
                                   "This will terminate the current shard."):
            return
        try:
            requests.post(f"{self.engine_url}/api/stop", timeout=5)
            self._log_panel.append("⏹ Container stopped by user\n")
        except Exception as e:
            self._status(f"Stop failed: {e}", "error")

    def _pull_image(self):
        if not self._engine_ok:
            self._status("Engine not connected", "error"); return
        self._status("Pulling Docker image… (this may take a minute)", "info")
        def _do():
            try:
                r = requests.post(f"{self.engine_url}/api/pull",
                                  json={"image": self._image_var.get()},
                                  timeout=120).json()
                msg = (f"✅ Pulled in {r.get('pull_time_seconds')}s "
                       f"({r.get('size_mb')} MB)") if r.get("success") else \
                      f"❌ Pull failed: {r.get('error')}"
                self.after(0, lambda m=msg: self._log_panel.append(m + "\n"))
            except Exception as e:
                err = str(e)
                self.after(0, lambda e=err: self._status(f"Pull error: {e}", "error"))
        threading.Thread(target=_do, daemon=True).start()

    def _force_refresh_logs(self):
        if not self._engine_ok:
            return
        try:
            data = requests.get(
                f"{self.engine_url}/api/logs?tail=100", timeout=3).json()
            self._log_panel.set_text(data.get("logs", ""))
        except Exception:
            pass

    def _toggle_donate(self):
        # When donate is ON → engine runs normally
        # When OFF → user manually pauses
        if not self._engine_ok:
            return
        if not self._donate_var.get():
            try:
                requests.post(f"{self.engine_url}/api/pause", timeout=3)
                self._log_panel.append("❄ Donate mode OFF — container paused\n")
            except Exception:
                pass
        else:
            try:
                requests.post(f"{self.engine_url}/api/resume", timeout=3)
                self._log_panel.append("✅ Donate mode ON — container resumed\n")
            except Exception:
                pass

    def _apply_settings(self):
        new_eng = self._eng_url_var.get().strip()
        new_master = self._master_url_var.get().strip()

        if new_eng:
            self.engine_url = new_eng

        master_changed = new_master and new_master != self.master_url
        if master_changed:
            self.master_url = new_master

        # Push config (idle timeout, image) to running engine
        if self._engine_ok:
            try:
                requests.post(f"{self.engine_url}/api/config", json={
                    "idle_timeout": int(self._timeout_var.get()),
                    "image_name":   self._image_var.get().strip(),
                }, timeout=3)
            except Exception:
                pass

        # If master URL changed, restart the engine with new master
        if master_changed:
            self._settings_status.configure(
                text="🔄 Restarting engine with new Master URL…", fg=C["cyan"])
            self.after(200, self._restart_engine_with_new_master)
        elif self._engine_ok:
            self._settings_status.configure(
                text="✅ Settings applied", fg=C["green"])
        else:
            self._settings_status.configure(
                text="⚠ Engine offline — settings saved locally", fg=C["yellow"])

    def _restart_engine_with_new_master(self):
        """Kill the current engine and restart it with the new Master URL."""
        # Stop old engine
        if self._engine_proc and self._engine_proc.poll() is None:
            try:
                self._engine_proc.terminate()
                self._engine_proc.wait(timeout=4)
            except Exception:
                try: self._engine_proc.kill()
                except Exception: pass

        # Also try to kill via HTTP
        try:
            requests.post(f"{self.engine_url}/api/shutdown", timeout=1)
        except Exception:
            pass

        import threading as _th
        def _do_restart():
            import time as _t
            # Stop old engine process
            if self._engine_proc and self._engine_proc.poll() is None:
                try:
                    self._engine_proc.terminate()
                    self._engine_proc.wait(timeout=4)
                except Exception:
                    try: self._engine_proc.kill()
                    except Exception: pass
            # Also try HTTP shutdown
            try:
                requests.post(f"{self.engine_url}/api/shutdown", timeout=1)
            except Exception:
                pass
            _t.sleep(1.2)   # brief pause in background — UI stays responsive
            port = int(self.engine_url.split(":")[-1]) if ":" in self.engine_url else 8080
            new_proc = _start_engine_process(master_url=self.master_url, port=port)
            if new_proc:
                self._engine_proc = new_proc
                ok = _wait_for_engine(self.engine_url, timeout=15)
                msg = (f"✅ Connected → Master: {self.master_url}"
                       if ok else "⚠ Engine started — connecting...")
                color = C["green"] if ok else C["yellow"]
            else:
                msg   = "❌ Failed to restart engine"
                color = C["red"]
            # Update UI from main thread safely
            self.after(0, lambda: self._settings_status.configure(text=msg, fg=color))
        _th.Thread(target=_do_restart, daemon=True).start()

    def _open_settings(self):
        def _on_save(eng_url, master_url):
            self.engine_url = eng_url
            new_master = master_url
            if new_master and new_master != self.master_url:
                self.master_url = new_master
                # Update the Settings tab var too if it exists
                if hasattr(self, "_master_url_var"):
                    self._master_url_var.set(new_master)
                # Restart engine with new master in background
                self.after(100, self._restart_engine_with_new_master)
        SettingsDialog(self, self.engine_url, self.master_url, on_save=_on_save)

    # ── Utilities ─────────────────────────────
    def _status(self, msg: str, level: str = "info"):
        color = {"ok": C["muted"], "info": C["cyan"],
                 "error": C["red"]}.get(level, C["muted"])
        self._status_lbl.configure(text=msg, fg=color)

    def _tick_clock(self):
        self._clock_lbl.configure(text=time.strftime("%H:%M:%S"))
        self.after(1000, self._tick_clock)


# ──────────────────────────────────────────────
# Entry Point — auto-starts Engine in background
# ──────────────────────────────────────────────
def _start_engine_process(master_url, port=8080):
    """
    Launch engine.py as a hidden background subprocess.
    Returns the subprocess.Popen object (or None on failure).
    """
    import subprocess as sp

    engine_dir = os.path.dirname(os.path.abspath(__file__))
    engine_script = os.path.join(engine_dir, "engine.py")

    if not os.path.exists(engine_script):
        print(f"ERROR: engine.py not found at {engine_script}")
        return None

    cmd = [
        sys.executable, engine_script,
        "--master", master_url,
        "--port", str(port),
    ]

    # Start hidden (no console window on Windows)
    kwargs = {}
    if sys.platform == "win32":
        si = sp.STARTUPINFO()
        si.dwFlags |= sp.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = si

    # Log file for engine errors (visible to user)
    log_path = os.path.join(engine_dir, "engine_error.log")
    try:
        log_file = open(log_path, "w", encoding="utf-8")
    except Exception:
        log_file = sp.DEVNULL

    # Force UTF-8 encoding so emojis in print() don't crash on Windows
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    try:
        proc = sp.Popen(
            cmd,
            stdout=log_file if log_file != sp.DEVNULL else sp.DEVNULL,
            stderr=log_file if log_file != sp.DEVNULL else sp.DEVNULL,
            env=env,
            **kwargs,
        )
        print(f"✅ Engine started (PID {proc.pid}) on port {port}")
        print(f"   Master: {master_url}")
        print(f"   Log: {log_path}")
        return proc
    except Exception as e:
        print(f"ERROR: Could not start engine: {e}")
        return None


def _wait_for_engine(url, timeout=10):
    """Wait up to `timeout` seconds for the engine to be reachable."""
    import time as _time
    for i in range(timeout * 2):
        try:
            r = requests.get(f"{url}/api/status", timeout=1)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        _time.sleep(0.5)
    return False


def main():
    parser = argparse.ArgumentParser(
        description="NexusCompute Worker Desktop App"
    )
    parser.add_argument(
        "--engine", "-e",
        default="http://localhost:8080",
        help="Host Manager Engine URL (default: http://localhost:8080)",
    )
    parser.add_argument(
        "--master", "-m",
        default="http://localhost:5000",
        help="Master server URL — passed to auto-started engine "
             "(default: http://localhost:5000)",
    )
    parser.add_argument(
        "--port", "-p",
        type=int,
        default=8080,
        help="Port for the auto-started engine (default: 8080)",
    )
    parser.add_argument(
        "--no-engine",
        action="store_true",
        help="Don't auto-start the engine (assume it's already running)",
    )
    args = parser.parse_args()

    if not REQUESTS_OK:
        print("WARNING: 'requests' not installed.")
        print("Run:  pip install requests")
        print("The UI will open but cannot connect to the engine.\n")

    engine_proc = None
    engine_url = args.engine

    # ── Auto-start engine if not already running ──
    if not args.no_engine:
        # Check if engine is already running
        already_running = False
        try:
            r = requests.get(f"{engine_url}/api/status", timeout=2)
            if r.status_code == 200:
                already_running = True
                print("✅ Engine already running")
        except Exception:
            pass

        if not already_running:
            print(f"🚀 Auto-starting engine on port {args.port}...")
            engine_proc = _start_engine_process(
                master_url=args.master,
                port=args.port,
            )
            if engine_proc:
                engine_url = f"http://localhost:{args.port}"
                print("   Waiting for engine to be ready...")
                if _wait_for_engine(engine_url):
                    print("✅ Engine is ready!")
                else:
                    print("⚠  Engine may still be starting — GUI will retry")

    # ── Launch GUI ──
    gui = WorkerApp(engine_url=engine_url, master_url=args.master)
    gui._engine_proc = engine_proc   # so Settings tab can restart it

    def _on_close():
        """Kill engine subprocess when GUI is closed."""
        if engine_proc and engine_proc.poll() is None:
            print("🛑 Stopping engine...")
            engine_proc.terminate()
            try:
                engine_proc.wait(timeout=5)
            except Exception:
                engine_proc.kill()
        gui.destroy()

    gui.protocol("WM_DELETE_WINDOW", _on_close)
    gui.mainloop()


if __name__ == "__main__":
    main()


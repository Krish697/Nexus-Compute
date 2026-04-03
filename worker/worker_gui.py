"""
NexusCompute — Worker Desktop Application (Tkinter)
Premium dark-themed GUI that wraps the WorkerAgent backend.

Features:
  - Real-time CPU/RAM gauges
  - Live connection status with Master
  - Task execution panel with progress
  - Guardian anti-lag status
  - Scrollable activity log
  - Animated status indicators

Usage:
    python worker_gui.py
    python worker_gui.py --master http://192.168.1.100:5000
"""

import os
import sys
import time
import uuid
import socket
import signal
import argparse
import platform
import subprocess
import threading
import logging
import math
import tkinter as tk
from tkinter import ttk, messagebox, font as tkfont

# ── Third-party ──
try:
    import psutil
except ImportError:
    print("ERROR: psutil is required. Install with: pip install psutil")
    sys.exit(1)

try:
    import requests
except ImportError:
    print("ERROR: requests is required. Install with: pip install requests")
    sys.exit(1)

# ── Local modules ──
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from guardian import Guardian
from cache import OfflineCache

# ──────────────────────────────────────────────
# Color Palette & Design Tokens
# ──────────────────────────────────────────────

COLORS = {
    # Backgrounds
    "bg_primary":       "#0a0e17",
    "bg_secondary":     "#111827",
    "bg_card":          "#1a2332",
    "bg_card_hover":    "#1f2b3d",
    "bg_input":         "#0f1923",
    "bg_header":        "#0d1420",

    # Accents
    "accent_blue":      "#3b82f6",
    "accent_cyan":      "#06b6d4",
    "accent_green":     "#10b981",
    "accent_red":       "#ef4444",
    "accent_yellow":    "#f59e0b",
    "accent_purple":    "#8b5cf6",
    "accent_orange":    "#f97316",

    # Text
    "text_primary":     "#e2e8f0",
    "text_secondary":   "#94a3b8",
    "text_muted":       "#64748b",
    "text_bright":      "#f8fafc",

    # Borders
    "border":           "#1e293b",
    "border_light":     "#334155",
    "border_focus":     "#3b82f6",

    # Status
    "status_idle":      "#10b981",
    "status_busy":      "#f59e0b",
    "status_paused":    "#8b5cf6",
    "status_offline":   "#ef4444",
    "status_connected": "#10b981",
}

# ──────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────

DEFAULT_MASTER = "http://localhost:5000"
HEARTBEAT_INTERVAL = 5
RECONNECT_BASE_DELAY = 2
RECONNECT_MAX_DELAY = 60
IDLE_TIMEOUT = 30
GUI_REFRESH_MS = 1000       # GUI update interval
GAUGE_ANIM_MS = 50          # Gauge animation frame time


# ──────────────────────────────────────────────
# Custom Widgets
# ──────────────────────────────────────────────

class CircularGauge(tk.Canvas):
    """Animated circular gauge for CPU/RAM percentage display."""

    def __init__(self, parent, size=140, thickness=12, color="#3b82f6",
                 label="CPU", **kwargs):
        super().__init__(parent, width=size, height=size,
                         bg=COLORS["bg_card"], highlightthickness=0, **kwargs)
        self.size = size
        self.thickness = thickness
        self.color = color
        self.label = label
        self._current_value = 0
        self._target_value = 0
        self._pad = 14
        self._draw(0)

    def set_value(self, value):
        """Set target value (0-100). Animates smoothly."""
        self._target_value = max(0, min(100, value))
        self._animate()

    def _animate(self):
        diff = self._target_value - self._current_value
        if abs(diff) < 0.5:
            self._current_value = self._target_value
            self._draw(self._current_value)
            return
        self._current_value += diff * 0.15
        self._draw(self._current_value)
        self.after(GAUGE_ANIM_MS, self._animate)

    def _draw(self, value):
        self.delete("all")
        cx = self.size / 2
        cy = self.size / 2
        r = (self.size - self._pad * 2) / 2

        # Background track
        self.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            outline=COLORS["border"], width=self.thickness,
            style="arc", start=225, extent=-270
        )

        # Value arc
        extent = -(value / 100) * 270
        # Dynamic color: green → yellow → red
        if value < 50:
            arc_color = self.color
        elif value < 80:
            arc_color = COLORS["accent_yellow"]
        else:
            arc_color = COLORS["accent_red"]

        if value > 0:
            self.create_arc(
                cx - r, cy - r, cx + r, cy + r,
                outline=arc_color, width=self.thickness,
                style="arc", start=225, extent=extent
            )

        # Center text
        self.create_text(
            cx, cy - 8,
            text=f"{int(value)}%",
            fill=COLORS["text_bright"],
            font=("Segoe UI", 20, "bold")
        )
        self.create_text(
            cx, cy + 16,
            text=self.label,
            fill=COLORS["text_muted"],
            font=("Segoe UI", 9)
        )


class StatusIndicator(tk.Canvas):
    """Animated pulsing dot for connection / status display."""

    def __init__(self, parent, color="#10b981", size=12, **kwargs):
        super().__init__(parent, width=size + 6, height=size + 6,
                         bg=COLORS["bg_card"], highlightthickness=0, **kwargs)
        self.dot_color = color
        self.dot_size = size
        self._pulse_phase = 0
        self._draw()

    def set_color(self, color):
        self.dot_color = color
        self._draw()

    def _draw(self):
        self.delete("all")
        cx = (self.dot_size + 6) / 2
        cy = cx
        r = self.dot_size / 2

        # Glow
        glow_r = r + 2
        self.create_oval(
            cx - glow_r, cy - glow_r, cx + glow_r, cy + glow_r,
            fill="", outline=self.dot_color, width=1
        )
        # Solid dot
        self.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            fill=self.dot_color, outline=""
        )


class GlassCard(tk.Frame):
    """A card-style container with dark theme styling."""

    def __init__(self, parent, **kwargs):
        super().__init__(parent, bg=COLORS["bg_card"],
                         highlightbackground=COLORS["border"],
                         highlightthickness=1, **kwargs)
        self.configure(padx=16, pady=12)


class AnimatedProgressBar(tk.Canvas):
    """Custom progress bar with gradient fill and animation."""

    def __init__(self, parent, width=300, height=8, color="#3b82f6", **kwargs):
        super().__init__(parent, width=width, height=height,
                         bg=COLORS["bg_input"], highlightthickness=0, **kwargs)
        self.bar_width = width
        self.bar_height = height
        self.color = color
        self._value = 0
        self._target = 0
        self._draw()

    def set_value(self, value):
        self._target = max(0, min(100, value))
        self._animate()

    def _animate(self):
        diff = self._target - self._value
        if abs(diff) < 0.5:
            self._value = self._target
            self._draw()
            return
        self._value += diff * 0.12
        self._draw()
        self.after(30, self._animate)

    def _draw(self):
        self.delete("all")
        # Track
        self.create_rectangle(
            0, 0, self.bar_width, self.bar_height,
            fill=COLORS["bg_input"], outline=""
        )
        # Fill
        fill_w = (self._value / 100) * self.bar_width
        if fill_w > 0:
            self.create_rectangle(
                0, 0, fill_w, self.bar_height,
                fill=self.color, outline=""
            )


# ──────────────────────────────────────────────
# Main Application Window
# ──────────────────────────────────────────────

class NexusWorkerApp:
    """
    Main desktop application that integrates the WorkerAgent
    with a professional Tkinter GUI.
    """

    def __init__(self, master_url=DEFAULT_MASTER, idle_timeout=IDLE_TIMEOUT):
        self.master_url = master_url.rstrip("/")
        self.worker_id = f"w-{uuid.uuid4().hex[:6]}"
        self.hostname = socket.gethostname()
        self.status = "idle"
        self.running = True
        self.connected = False
        self.reconnect_delay = RECONNECT_BASE_DELAY
        self.current_process = None
        self.current_task = None
        self.task_start_time = None

        # Subsystems
        self.guardian = Guardian(idle_timeout=idle_timeout)
        self.cache = OfflineCache(cache_path=os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "local_cache.json"
        ))

        # Socket.IO
        self.sio = None
        try:
            import socketio
            self.sio = socketio.Client(reconnection=True, reconnection_delay=2)
            self._setup_socketio()
        except ImportError:
            pass

        # Metrics history for mini-charts
        self.cpu_history = [0] * 60
        self.ram_history = [0] * 60

        # Build UI
        self._build_window()
        self._log("NexusCompute Worker Agent initialized")
        self._log(f"Worker ID: {self.worker_id}")
        self._log(f"Hostname: {self.hostname}")
        self._log(f"Master: {self.master_url}")
        self._log(f"Cores: {psutil.cpu_count()} | RAM: {round(psutil.virtual_memory().total / (1024**3), 1)} GB")

    # ──────────────────────────────────────────
    # Socket.IO Setup
    # ──────────────────────────────────────────

    def _setup_socketio(self):
        @self.sio.on("connect")
        def on_connect():
            self.connected = True
            self.reconnect_delay = RECONNECT_BASE_DELAY
            self._log("Socket.IO connected to Master")
            success, fail = self.cache.sync_all(self.master_url)
            if success > 0:
                self._log(f"Synced {success} cached results")

        @self.sio.on("disconnect")
        def on_disconnect():
            self.connected = False
            self._log("Socket.IO disconnected from Master")

        @self.sio.on("task_assigned")
        def on_task_assigned(data):
            self._log(f"Task assigned: {data.get('task_id')}")
            for assignment in data.get("assignments", []):
                if assignment.get("worker_id") == self.worker_id:
                    threading.Thread(
                        target=self._execute_task,
                        args=(data["task_id"], assignment["shard_idx"]),
                        daemon=True
                    ).start()
                    break

    # ──────────────────────────────────────────
    # Window Construction
    # ──────────────────────────────────────────

    def _build_window(self):
        self.root = tk.Tk()
        self.root.title("NexusCompute — Worker Agent")
        self.root.geometry("960x720")
        self.root.minsize(800, 600)
        self.root.configure(bg=COLORS["bg_primary"])
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # Try to set icon
        try:
            self.root.iconbitmap(default="")
        except Exception:
            pass

        # Fonts
        self.font_title = tkfont.Font(family="Segoe UI", size=18, weight="bold")
        self.font_heading = tkfont.Font(family="Segoe UI", size=12, weight="bold")
        self.font_body = tkfont.Font(family="Segoe UI", size=10)
        self.font_small = tkfont.Font(family="Segoe UI", size=9)
        self.font_mono = tkfont.Font(family="Consolas", size=9)
        self.font_big_stat = tkfont.Font(family="Segoe UI", size=24, weight="bold")

        # ── Header Bar ──
        self._build_header()

        # ── Main Content Area ──
        main_frame = tk.Frame(self.root, bg=COLORS["bg_primary"])
        main_frame.pack(fill="both", expand=True, padx=16, pady=(0, 16))

        # Left column (gauges + info)
        left_col = tk.Frame(main_frame, bg=COLORS["bg_primary"])
        left_col.pack(side="left", fill="both", padx=(0, 8))

        self._build_system_panel(left_col)
        self._build_connection_panel(left_col)
        self._build_guardian_panel(left_col)

        # Right column (task + log)
        right_col = tk.Frame(main_frame, bg=COLORS["bg_primary"])
        right_col.pack(side="left", fill="both", expand=True, padx=(8, 0))

        self._build_task_panel(right_col)
        self._build_sparkline_panel(right_col)
        self._build_log_panel(right_col)

    def _build_header(self):
        header = tk.Frame(self.root, bg=COLORS["bg_header"], height=64)
        header.pack(fill="x")
        header.pack_propagate(False)

        # Left: branding
        brand_frame = tk.Frame(header, bg=COLORS["bg_header"])
        brand_frame.pack(side="left", padx=20, pady=10)

        bolt = tk.Label(brand_frame, text="⚡", font=("Segoe UI", 20),
                        bg=COLORS["bg_header"], fg=COLORS["accent_cyan"])
        bolt.pack(side="left", padx=(0, 8))

        title_frame = tk.Frame(brand_frame, bg=COLORS["bg_header"])
        title_frame.pack(side="left")

        tk.Label(title_frame, text="NexusCompute",
                 font=self.font_title, bg=COLORS["bg_header"],
                 fg=COLORS["text_bright"]).pack(anchor="w")
        tk.Label(title_frame, text="Worker Agent — Campus Cloud",
                 font=self.font_small, bg=COLORS["bg_header"],
                 fg=COLORS["text_muted"]).pack(anchor="w")

        # Right: status badge + connect button
        right_frame = tk.Frame(header, bg=COLORS["bg_header"])
        right_frame.pack(side="right", padx=20, pady=10)

        self.status_badge = tk.Label(
            right_frame, text="● IDLE", font=self.font_small,
            bg=COLORS["bg_card"], fg=COLORS["status_idle"],
            padx=12, pady=4
        )
        self.status_badge.pack(side="right", padx=(8, 0))

        self.connect_btn = tk.Button(
            right_frame, text="Connect to Master",
            font=self.font_small, bg=COLORS["accent_blue"],
            fg="white", activebackground=COLORS["accent_cyan"],
            activeforeground="white", relief="flat", padx=16, pady=4,
            cursor="hand2", command=self._start_worker
        )
        self.connect_btn.pack(side="right")

    # ─── System Panel (CPU + RAM gauges) ───

    def _build_system_panel(self, parent):
        card = GlassCard(parent)
        card.pack(fill="x", pady=(0, 8))

        tk.Label(card, text="⚙ System Resources", font=self.font_heading,
                 bg=COLORS["bg_card"], fg=COLORS["text_primary"]).pack(anchor="w")

        sep = tk.Frame(card, bg=COLORS["border"], height=1)
        sep.pack(fill="x", pady=(6, 10))

        gauge_frame = tk.Frame(card, bg=COLORS["bg_card"])
        gauge_frame.pack()

        self.cpu_gauge = CircularGauge(
            gauge_frame, size=130, thickness=10,
            color=COLORS["accent_cyan"], label="CPU"
        )
        self.cpu_gauge.pack(side="left", padx=10)

        self.ram_gauge = CircularGauge(
            gauge_frame, size=130, thickness=10,
            color=COLORS["accent_purple"], label="RAM"
        )
        self.ram_gauge.pack(side="left", padx=10)

        # System info labels
        info_frame = tk.Frame(card, bg=COLORS["bg_card"])
        info_frame.pack(fill="x", pady=(10, 0))

        cores = psutil.cpu_count()
        ram_gb = round(psutil.virtual_memory().total / (1024**3), 1)
        os_name = f"{platform.system()} {platform.release()}"
        gpu = self._detect_gpu()

        info_items = [
            ("Cores", str(cores)),
            ("RAM", f"{ram_gb} GB"),
            ("OS", os_name),
            ("GPU", gpu if gpu != "N/A" else "None"),
        ]

        for label, value in info_items:
            row = tk.Frame(info_frame, bg=COLORS["bg_card"])
            row.pack(fill="x", pady=1)
            tk.Label(row, text=label, font=self.font_small,
                     bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                     width=6, anchor="w").pack(side="left")
            tk.Label(row, text=value, font=self.font_small,
                     bg=COLORS["bg_card"], fg=COLORS["text_secondary"],
                     anchor="w").pack(side="left")

    # ─── Connection Panel ───

    def _build_connection_panel(self, parent):
        card = GlassCard(parent)
        card.pack(fill="x", pady=(0, 8))

        tk.Label(card, text="🔗 Connection", font=self.font_heading,
                 bg=COLORS["bg_card"], fg=COLORS["text_primary"]).pack(anchor="w")

        sep = tk.Frame(card, bg=COLORS["border"], height=1)
        sep.pack(fill="x", pady=(6, 10))

        # Master URL
        url_row = tk.Frame(card, bg=COLORS["bg_card"])
        url_row.pack(fill="x", pady=2)
        tk.Label(url_row, text="Master", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                 width=8, anchor="w").pack(side="left")

        self.master_entry = tk.Entry(
            url_row, font=self.font_mono,
            bg=COLORS["bg_input"], fg=COLORS["text_primary"],
            insertbackground=COLORS["text_primary"],
            relief="flat", highlightbackground=COLORS["border"],
            highlightthickness=1
        )
        self.master_entry.insert(0, self.master_url)
        self.master_entry.pack(side="left", fill="x", expand=True, ipady=3)

        # Status row
        status_row = tk.Frame(card, bg=COLORS["bg_card"])
        status_row.pack(fill="x", pady=(6, 2))

        tk.Label(status_row, text="Status", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                 width=8, anchor="w").pack(side="left")

        self.conn_indicator = StatusIndicator(
            status_row, color=COLORS["status_offline"], size=10
        )
        self.conn_indicator.pack(side="left", padx=(0, 6))

        self.conn_label = tk.Label(
            status_row, text="Disconnected", font=self.font_small,
            bg=COLORS["bg_card"], fg=COLORS["status_offline"]
        )
        self.conn_label.pack(side="left")

        # Worker ID row
        id_row = tk.Frame(card, bg=COLORS["bg_card"])
        id_row.pack(fill="x", pady=2)
        tk.Label(id_row, text="Worker ID", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                 width=8, anchor="w").pack(side="left")
        self.id_label = tk.Label(
            id_row, text=self.worker_id, font=self.font_mono,
            bg=COLORS["bg_card"], fg=COLORS["accent_cyan"]
        )
        self.id_label.pack(side="left")

        # Cache row
        cache_row = tk.Frame(card, bg=COLORS["bg_card"])
        cache_row.pack(fill="x", pady=2)
        tk.Label(cache_row, text="Cache", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                 width=8, anchor="w").pack(side="left")
        self.cache_label = tk.Label(
            cache_row, text="0 pending", font=self.font_small,
            bg=COLORS["bg_card"], fg=COLORS["text_secondary"]
        )
        self.cache_label.pack(side="left")

    # ─── Guardian Panel ───

    def _build_guardian_panel(self, parent):
        card = GlassCard(parent)
        card.pack(fill="x", pady=(0, 8))

        tk.Label(card, text="🛡 Guardian Anti-Lag", font=self.font_heading,
                 bg=COLORS["bg_card"], fg=COLORS["text_primary"]).pack(anchor="w")

        sep = tk.Frame(card, bg=COLORS["border"], height=1)
        sep.pack(fill="x", pady=(6, 10))

        # Guardian status
        g_row1 = tk.Frame(card, bg=COLORS["bg_card"])
        g_row1.pack(fill="x", pady=2)
        tk.Label(g_row1, text="Status", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                 width=10, anchor="w").pack(side="left")
        self.guardian_status_label = tk.Label(
            g_row1, text="Inactive", font=self.font_small,
            bg=COLORS["bg_card"], fg=COLORS["text_secondary"]
        )
        self.guardian_status_label.pack(side="left")

        # User activity
        g_row2 = tk.Frame(card, bg=COLORS["bg_card"])
        g_row2.pack(fill="x", pady=2)
        tk.Label(g_row2, text="User", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                 width=10, anchor="w").pack(side="left")

        self.user_indicator = StatusIndicator(
            g_row2, color=COLORS["text_muted"], size=8
        )
        self.user_indicator.pack(side="left", padx=(0, 6))

        self.user_label = tk.Label(
            g_row2, text="Unknown", font=self.font_small,
            bg=COLORS["bg_card"], fg=COLORS["text_secondary"]
        )
        self.user_label.pack(side="left")

        # Idle timeout
        g_row3 = tk.Frame(card, bg=COLORS["bg_card"])
        g_row3.pack(fill="x", pady=2)
        tk.Label(g_row3, text="Idle Timeout", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                 width=10, anchor="w").pack(side="left")
        tk.Label(g_row3, text=f"{IDLE_TIMEOUT}s", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_secondary"]).pack(side="left")

    # ─── Task Panel ───

    def _build_task_panel(self, parent):
        card = GlassCard(parent)
        card.pack(fill="x", pady=(0, 8))

        header_row = tk.Frame(card, bg=COLORS["bg_card"])
        header_row.pack(fill="x")

        tk.Label(header_row, text="📋 Current Task", font=self.font_heading,
                 bg=COLORS["bg_card"], fg=COLORS["text_primary"]).pack(side="left")

        self.task_status_badge = tk.Label(
            header_row, text="No Task", font=self.font_small,
            bg=COLORS["bg_primary"], fg=COLORS["text_muted"],
            padx=10, pady=2
        )
        self.task_status_badge.pack(side="right")

        sep = tk.Frame(card, bg=COLORS["border"], height=1)
        sep.pack(fill="x", pady=(6, 10))

        # Task info grid
        info_frame = tk.Frame(card, bg=COLORS["bg_card"])
        info_frame.pack(fill="x")

        # Row 1: Task ID
        r1 = tk.Frame(info_frame, bg=COLORS["bg_card"])
        r1.pack(fill="x", pady=2)
        tk.Label(r1, text="Task ID", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                 width=12, anchor="w").pack(side="left")
        self.task_id_label = tk.Label(
            r1, text="—", font=self.font_mono,
            bg=COLORS["bg_card"], fg=COLORS["text_secondary"]
        )
        self.task_id_label.pack(side="left")

        # Row 2: Shard
        r2 = tk.Frame(info_frame, bg=COLORS["bg_card"])
        r2.pack(fill="x", pady=2)
        tk.Label(r2, text="Shard Index", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                 width=12, anchor="w").pack(side="left")
        self.task_shard_label = tk.Label(
            r2, text="—", font=self.font_mono,
            bg=COLORS["bg_card"], fg=COLORS["text_secondary"]
        )
        self.task_shard_label.pack(side="left")

        # Row 3: Elapsed
        r3 = tk.Frame(info_frame, bg=COLORS["bg_card"])
        r3.pack(fill="x", pady=2)
        tk.Label(r3, text="Elapsed", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["text_muted"],
                 width=12, anchor="w").pack(side="left")
        self.task_elapsed_label = tk.Label(
            r3, text="—", font=self.font_mono,
            bg=COLORS["bg_card"], fg=COLORS["text_secondary"]
        )
        self.task_elapsed_label.pack(side="left")

        # Progress bar
        progress_frame = tk.Frame(card, bg=COLORS["bg_card"])
        progress_frame.pack(fill="x", pady=(10, 0))

        self.task_progress = AnimatedProgressBar(
            progress_frame, width=400, height=6,
            color=COLORS["accent_blue"]
        )
        self.task_progress.pack(fill="x")

    # ─── Sparkline Panel (mini CPU/RAM charts) ───

    def _build_sparkline_panel(self, parent):
        card = GlassCard(parent)
        card.pack(fill="x", pady=(0, 8))

        tk.Label(card, text="📈 Performance History (60s)",
                 font=self.font_heading,
                 bg=COLORS["bg_card"], fg=COLORS["text_primary"]).pack(anchor="w")

        sep = tk.Frame(card, bg=COLORS["border"], height=1)
        sep.pack(fill="x", pady=(6, 10))

        chart_frame = tk.Frame(card, bg=COLORS["bg_card"])
        chart_frame.pack(fill="x")

        # CPU sparkline
        cpu_frame = tk.Frame(chart_frame, bg=COLORS["bg_card"])
        cpu_frame.pack(side="left", fill="x", expand=True, padx=(0, 8))
        tk.Label(cpu_frame, text="CPU", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["accent_cyan"]).pack(anchor="w")
        self.cpu_sparkline = tk.Canvas(
            cpu_frame, height=40, bg=COLORS["bg_input"],
            highlightthickness=0
        )
        self.cpu_sparkline.pack(fill="x")

        # RAM sparkline
        ram_frame = tk.Frame(chart_frame, bg=COLORS["bg_card"])
        ram_frame.pack(side="left", fill="x", expand=True, padx=(8, 0))
        tk.Label(ram_frame, text="RAM", font=self.font_small,
                 bg=COLORS["bg_card"], fg=COLORS["accent_purple"]).pack(anchor="w")
        self.ram_sparkline = tk.Canvas(
            ram_frame, height=40, bg=COLORS["bg_input"],
            highlightthickness=0
        )
        self.ram_sparkline.pack(fill="x")

    def _draw_sparkline(self, canvas, data, color):
        """Draw a sparkline chart on a canvas."""
        canvas.delete("all")
        w = canvas.winfo_width()
        h = canvas.winfo_height()
        if w < 10 or h < 10 or len(data) < 2:
            return

        n = len(data)
        step = w / (n - 1)
        max_val = max(max(data), 1)

        points = []
        for i, v in enumerate(data):
            x = i * step
            y = h - (v / max_val) * (h - 4) - 2
            points.append((x, y))

        # Fill area
        fill_points = [(0, h)] + points + [(w, h)]
        flat = [coord for pt in fill_points for coord in pt]
        canvas.create_polygon(flat, fill=color + "15", outline="")

        # Line
        if len(points) >= 2:
            flat_line = [coord for pt in points for coord in pt]
            canvas.create_line(flat_line, fill=color, width=1.5, smooth=True)

    # ─── Activity Log Panel ───

    def _build_log_panel(self, parent):
        card = GlassCard(parent)
        card.pack(fill="both", expand=True, pady=(0, 0))

        header_row = tk.Frame(card, bg=COLORS["bg_card"])
        header_row.pack(fill="x")

        tk.Label(header_row, text="📜 Activity Log", font=self.font_heading,
                 bg=COLORS["bg_card"], fg=COLORS["text_primary"]).pack(side="left")

        clear_btn = tk.Button(
            header_row, text="Clear", font=self.font_small,
            bg=COLORS["bg_input"], fg=COLORS["text_muted"],
            activebackground=COLORS["bg_card_hover"],
            activeforeground=COLORS["text_secondary"],
            relief="flat", padx=8, cursor="hand2",
            command=self._clear_log
        )
        clear_btn.pack(side="right")

        sep = tk.Frame(card, bg=COLORS["border"], height=1)
        sep.pack(fill="x", pady=(6, 8))

        # Text widget with scrollbar
        log_frame = tk.Frame(card, bg=COLORS["bg_card"])
        log_frame.pack(fill="both", expand=True)

        self.log_text = tk.Text(
            log_frame, font=self.font_mono,
            bg=COLORS["bg_input"], fg=COLORS["text_secondary"],
            insertbackground=COLORS["text_primary"],
            relief="flat", wrap="word", state="disabled",
            highlightbackground=COLORS["border"],
            highlightthickness=1, padx=8, pady=6
        )

        scrollbar = tk.Scrollbar(
            log_frame, orient="vertical",
            command=self.log_text.yview
        )
        self.log_text.configure(yscrollcommand=scrollbar.set)

        scrollbar.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

        # Tag colors
        self.log_text.tag_configure("timestamp", foreground=COLORS["text_muted"])
        self.log_text.tag_configure("info", foreground=COLORS["text_secondary"])
        self.log_text.tag_configure("success", foreground=COLORS["accent_green"])
        self.log_text.tag_configure("warning", foreground=COLORS["accent_yellow"])
        self.log_text.tag_configure("error", foreground=COLORS["accent_red"])
        self.log_text.tag_configure("accent", foreground=COLORS["accent_cyan"])

    # ──────────────────────────────────────────
    # Logging
    # ──────────────────────────────────────────

    def _log(self, message, level="info"):
        """Append a message to the activity log (thread-safe)."""
        def _append():
            self.log_text.configure(state="normal")
            timestamp = time.strftime("%H:%M:%S")
            self.log_text.insert("end", f"[{timestamp}] ", "timestamp")
            self.log_text.insert("end", f"{message}\n", level)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        if threading.current_thread() is threading.main_thread():
            _append()
        else:
            self.root.after(0, _append)

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    # ──────────────────────────────────────────
    # Worker Engine (runs in background threads)
    # ──────────────────────────────────────────

    def _start_worker(self):
        """Start the worker agent (connect to master, begin heartbeats)."""
        # Update master URL from entry
        new_url = self.master_entry.get().strip()
        if new_url:
            self.master_url = new_url.rstrip("/")

        self.connect_btn.configure(state="disabled", text="Connecting...")
        self._log(f"Connecting to Master at {self.master_url}...", "accent")

        # Start everything in background threads
        threading.Thread(target=self._register_worker, daemon=True).start()

    def _register_worker(self):
        """Register with the Master server (background thread)."""
        data = {
            "id": self.worker_id,
            "hostname": self.hostname,
            "ip": self._get_local_ip(),
            "cores": psutil.cpu_count(),
            "ram": round(psutil.virtual_memory().total / (1024**3), 1),
            "os": f"{platform.system()} {platform.release()}",
            "gpu": self._detect_gpu(),
        }

        for attempt in range(5):
            if not self.running:
                return
            try:
                resp = requests.post(
                    f"{self.master_url}/api/register",
                    json=data, timeout=10,
                )
                if resp.status_code == 200:
                    result = resp.json()
                    self.worker_id = result.get("worker_id", self.worker_id)
                    self.connected = True
                    self._log(f"Registered with Master (ID: {self.worker_id})", "success")

                    # Update UI on main thread
                    self.root.after(0, self._on_connected)

                    # Start subsystems
                    self.guardian.start()
                    self._log("Guardian anti-lag system activated", "success")

                    if self.sio:
                        threading.Thread(target=self._connect_socketio, daemon=True).start()

                    threading.Thread(target=self._heartbeat_loop, daemon=True).start()
                    threading.Thread(target=self._main_loop, daemon=True).start()
                    return
                else:
                    self._log(f"Registration failed: HTTP {resp.status_code}", "warning")
            except requests.ConnectionError:
                self._log(f"Master unreachable (attempt {attempt + 1}/5)", "warning")
                time.sleep(self.reconnect_delay)
                self.reconnect_delay = min(self.reconnect_delay * 2, RECONNECT_MAX_DELAY)

        self._log("Could not register — check Master URL and retry", "error")
        self.root.after(0, lambda: self.connect_btn.configure(
            state="normal", text="Retry Connection"
        ))

    def _on_connected(self):
        """Update UI after successful connection (main thread)."""
        self.connect_btn.configure(text="Connected", state="disabled",
                                   bg=COLORS["accent_green"])
        self.conn_label.configure(text="Connected", fg=COLORS["status_connected"])
        self.conn_indicator.set_color(COLORS["status_connected"])
        self.id_label.configure(text=self.worker_id)
        self.guardian_status_label.configure(text="Active",
                                             fg=COLORS["accent_green"])

    def _connect_socketio(self):
        """Connect via Socket.IO with retry (background thread)."""
        while self.running:
            try:
                if not self.sio.connected:
                    self.sio.connect(self.master_url)
                    self.sio.wait()
            except Exception as e:
                self._log(f"Socket.IO error: {e}", "warning")
                time.sleep(self.reconnect_delay)
                self.reconnect_delay = min(self.reconnect_delay * 2, RECONNECT_MAX_DELAY)

    def _heartbeat_loop(self):
        """Send periodic heartbeats (background thread)."""
        while self.running:
            time.sleep(HEARTBEAT_INTERVAL)
            if not self.running:
                break

            metrics = {
                "id": self.worker_id,
                "cpu": psutil.cpu_percent(interval=1),
                "ram": psutil.virtual_memory().percent,
                "status": self.status,
            }

            if self.sio and self.sio.connected:
                try:
                    self.sio.emit("worker_heartbeat", metrics)
                except Exception:
                    pass

            try:
                requests.post(
                    f"{self.master_url}/api/heartbeat",
                    json=metrics, timeout=5,
                )
                if not self.connected:
                    self.connected = True
                    self.reconnect_delay = RECONNECT_BASE_DELAY
                    self._log("Reconnected to Master", "success")
                    self.cache.sync_all(self.master_url)
            except requests.ConnectionError:
                if self.connected:
                    self.connected = False
                    self._log("Lost connection to Master", "warning")

    def _main_loop(self):
        """Main worker loop — Guardian checks (background thread)."""
        while self.running:
            time.sleep(1)
            if not self.running:
                break

            if self.current_process and self.current_process.poll() is None:
                if self.guardian.is_user_active():
                    if self.status != "paused":
                        self.status = "paused"
                        self.guardian.suspend_process(self.current_process.pid)
                        self._log("Task paused — user is active", "warning")
                        self._report_status("paused")
                else:
                    if self.status == "paused":
                        self.status = "busy"
                        self.guardian.resume_process(self.current_process.pid)
                        self._log("Task resumed — user is idle", "success")
                        self._report_status("busy")

    def _execute_task(self, task_id, shard_idx):
        """Download shard + script, execute in subprocess (background thread)."""
        self.status = "busy"
        self.current_task = {"task_id": task_id, "shard_idx": shard_idx}
        self.task_start_time = time.time()
        self._report_status("busy")
        self._log(f"Executing task {task_id}, shard {shard_idx}", "accent")

        work_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "work", task_id)
        os.makedirs(work_dir, exist_ok=True)

        try:
            # Download shard
            self._log("Downloading shard data...", "info")
            shard_resp = requests.get(
                f"{self.master_url}/api/task/{task_id}/shard/{shard_idx}",
                timeout=60,
            )
            shard_path = os.path.join(work_dir, f"shard_{shard_idx}.csv")
            with open(shard_path, "wb") as f:
                f.write(shard_resp.content)

            # Download script
            self._log("Downloading task script...", "info")
            script_resp = requests.get(
                f"{self.master_url}/api/task/{task_id}/script",
                timeout=30,
            )
            script_path = os.path.join(work_dir, "task_script.py")
            with open(script_path, "wb") as f:
                f.write(script_resp.content)

            # Execute
            result_path = os.path.join(work_dir, f"result_{shard_idx}.csv")
            env = os.environ.copy()
            env["INPUT_FILE"] = shard_path
            env["OUTPUT_FILE"] = result_path
            env["SHARD_INDEX"] = str(shard_idx)

            self._log(f"Running script: {script_path}", "accent")
            self.current_process = subprocess.Popen(
                [sys.executable, script_path],
                cwd=work_dir, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )

            stdout, stderr = self.current_process.communicate()
            exit_code = self.current_process.returncode

            if exit_code == 0:
                self._log(f"Task {task_id} shard {shard_idx} completed!", "success")
                self._upload_result(task_id, shard_idx, result_path)
            else:
                self._log(f"Task failed (exit code {exit_code})", "error")
                if stderr:
                    self._log(f"  stderr: {stderr.decode()[:300]}", "error")

        except requests.ConnectionError:
            self._log("Cannot reach Master — caching result", "warning")
            result_path = os.path.join(work_dir, f"result_{shard_idx}.csv")
            if os.path.exists(result_path):
                self.cache.save_result(task_id, self.worker_id, shard_idx,
                                       result_path)
        except Exception as e:
            self._log(f"Task execution error: {e}", "error")
        finally:
            self.current_process = None
            self.current_task = None
            self.task_start_time = None
            self.status = "idle"
            self._report_status("idle")

    def _upload_result(self, task_id, shard_idx, result_path):
        """Upload processed result to Master."""
        if not os.path.exists(result_path):
            self._log(f"Result file not found: {result_path}", "warning")
            return

        try:
            with open(result_path, "rb") as f:
                resp = requests.post(
                    f"{self.master_url}/api/result",
                    files={"result": (os.path.basename(result_path), f,
                                      "text/csv")},
                    data={
                        "task_id": task_id,
                        "worker_id": self.worker_id,
                        "shard_idx": str(shard_idx),
                    },
                    timeout=60,
                )
            if resp.status_code == 200:
                self._log(f"Result uploaded: task={task_id}, shard={shard_idx}",
                          "success")
            else:
                self._log(f"Upload rejected: {resp.status_code}", "warning")
                self.cache.save_result(task_id, self.worker_id, shard_idx,
                                       result_path)
        except requests.ConnectionError:
            self._log("Master unreachable — caching result locally", "warning")
            self.cache.save_result(task_id, self.worker_id, shard_idx,
                                   result_path)

    def _report_status(self, status):
        """Report status change to Master via Socket.IO."""
        if self.sio and self.sio.connected:
            try:
                self.sio.emit("worker_status_change", {
                    "id": self.worker_id,
                    "status": status,
                })
            except Exception:
                pass

    # ──────────────────────────────────────────
    # GUI Update Loop
    # ──────────────────────────────────────────

    def _gui_update(self):
        """Periodic GUI refresh (runs on main thread via .after())."""
        if not self.running:
            return

        try:
            # CPU & RAM gauges
            cpu = psutil.cpu_percent(interval=0)
            ram = psutil.virtual_memory().percent
            self.cpu_gauge.set_value(cpu)
            self.ram_gauge.set_value(ram)

            # History
            self.cpu_history.append(cpu)
            self.cpu_history.pop(0)
            self.ram_history.append(ram)
            self.ram_history.pop(0)

            # Sparklines
            self._draw_sparkline(self.cpu_sparkline, self.cpu_history,
                                 COLORS["accent_cyan"])
            self._draw_sparkline(self.ram_sparkline, self.ram_history,
                                 COLORS["accent_purple"])

            # Status badge
            status_colors = {
                "idle": COLORS["status_idle"],
                "busy": COLORS["status_busy"],
                "paused": COLORS["status_paused"],
            }
            badge_color = status_colors.get(self.status, COLORS["text_muted"])
            self.status_badge.configure(
                text=f"● {self.status.upper()}",
                fg=badge_color
            )

            # Connection
            if self.connected:
                self.conn_label.configure(text="Connected",
                                          fg=COLORS["status_connected"])
                self.conn_indicator.set_color(COLORS["status_connected"])
            else:
                self.conn_label.configure(text="Disconnected",
                                          fg=COLORS["status_offline"])
                self.conn_indicator.set_color(COLORS["status_offline"])

            # Guardian
            g_status = self.guardian.get_status()
            if g_status["active"]:
                self.guardian_status_label.configure(
                    text="Active", fg=COLORS["accent_green"]
                )
                if g_status["user_active"]:
                    self.user_label.configure(text="Active (at PC)",
                                              fg=COLORS["accent_yellow"])
                    self.user_indicator.set_color(COLORS["accent_yellow"])
                else:
                    self.user_label.configure(text="Idle (away)",
                                              fg=COLORS["accent_green"])
                    self.user_indicator.set_color(COLORS["accent_green"])
            else:
                self.guardian_status_label.configure(
                    text="Inactive", fg=COLORS["text_muted"]
                )
                self.user_label.configure(text="Unknown",
                                          fg=COLORS["text_muted"])
                self.user_indicator.set_color(COLORS["text_muted"])

            # Task panel
            if self.current_task:
                self.task_id_label.configure(
                    text=self.current_task["task_id"],
                    fg=COLORS["accent_cyan"]
                )
                self.task_shard_label.configure(
                    text=str(self.current_task["shard_idx"]),
                    fg=COLORS["text_primary"]
                )
                self.task_status_badge.configure(
                    text=self.status.upper(),
                    fg=badge_color
                )

                if self.task_start_time:
                    elapsed = int(time.time() - self.task_start_time)
                    mins, secs = divmod(elapsed, 60)
                    self.task_elapsed_label.configure(
                        text=f"{mins:02d}:{secs:02d}",
                        fg=COLORS["text_primary"]
                    )

                # Pulse progress bar when busy
                if self.status == "busy":
                    # Indeterminate pulse: oscillate between 20-80
                    pulse = 50 + 30 * math.sin(time.time() * 2)
                    self.task_progress.set_value(pulse)
                    self.task_progress.color = COLORS["accent_blue"]
                elif self.status == "paused":
                    self.task_progress.color = COLORS["accent_yellow"]
            else:
                self.task_id_label.configure(text="—",
                                             fg=COLORS["text_muted"])
                self.task_shard_label.configure(text="—",
                                                fg=COLORS["text_muted"])
                self.task_elapsed_label.configure(text="—",
                                                  fg=COLORS["text_muted"])
                self.task_status_badge.configure(text="No Task",
                                                 fg=COLORS["text_muted"])
                self.task_progress.set_value(0)

            # Cache stats
            cache_stats = self.cache.get_stats()
            pending = cache_stats.get("pending_sync", 0)
            if pending > 0:
                self.cache_label.configure(
                    text=f"{pending} pending",
                    fg=COLORS["accent_yellow"]
                )
            else:
                self.cache_label.configure(
                    text="0 pending",
                    fg=COLORS["text_secondary"]
                )

        except Exception:
            pass  # Don't crash the update loop

        self.root.after(GUI_REFRESH_MS, self._gui_update)

    # ──────────────────────────────────────────
    # Utilities
    # ──────────────────────────────────────────

    def _get_local_ip(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"

    def _detect_gpu(self):
        try:
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0:
                return result.stdout.strip()
        except Exception:
            pass
        return "N/A"

    def _on_close(self):
        """Handle window close."""
        self.running = False
        self.guardian.stop()
        if self.sio and self.sio.connected:
            try:
                self.sio.disconnect()
            except Exception:
                pass
        if self.current_process:
            self.guardian.resume_process(self.current_process.pid)
            self.current_process.terminate()
        self.root.destroy()

    # ──────────────────────────────────────────
    # Run
    # ──────────────────────────────────────────

    def run(self):
        """Start the application main loop."""
        # Kick off periodic GUI updates
        self.root.after(500, self._gui_update)
        self.root.mainloop()


# ──────────────────────────────────────────────
# Entry Point
# ──────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="NexusCompute Worker Desktop App"
    )
    parser.add_argument(
        "--master", "-m",
        default=DEFAULT_MASTER,
        help=f"Master server URL (default: {DEFAULT_MASTER})",
    )
    parser.add_argument(
        "--idle-timeout", "-t",
        type=int,
        default=IDLE_TIMEOUT,
        help=f"Seconds of inactivity before user is considered idle "
             f"(default: {IDLE_TIMEOUT})",
    )
    args = parser.parse_args()

    app = NexusWorkerApp(
        master_url=args.master,
        idle_timeout=args.idle_timeout,
    )
    app.run()


if __name__ == "__main__":
    main()

"""
NexusCompute — Master Client
Handles all communication between the Host Manager Engine and the Master Server.

Responsibilities:
  - Dynamic Registry: register with Master on startup
  - Heartbeats: send periodic CPU/RAM metrics
  - Task polling: check for assigned tasks
  - Socket.IO: real-time task assignment events
  - Offline cache: store results when Master is unreachable
"""

import os
import json
import time
import socket
import platform
import threading
import logging

import psutil
import requests

logging.basicConfig(level=logging.INFO, format="[MasterClient] %(message)s")
log = logging.getLogger("master_client")

# ──────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────

HEARTBEAT_INTERVAL = 5          # seconds
RECONNECT_BASE_DELAY = 2        # seconds
RECONNECT_MAX_DELAY = 60        # seconds
CACHE_FILE = "engine_cache.json"


class MasterClient:
    """
    Manages communication with the NexusCompute Master Server.
    """

    def __init__(self, master_url, worker_id, on_task_assigned=None):
        """
        Args:
            master_url: Master server URL (e.g., http://192.168.1.100:5000)
            worker_id: Unique worker identifier
            on_task_assigned: Callback function(task_data) when a task is assigned
        """
        self.master_url = master_url.rstrip("/")
        self.worker_id = worker_id
        self.on_task_assigned = on_task_assigned

        self.connected = False
        self.running = False
        self._reconnect_delay = RECONNECT_BASE_DELAY
        self._status = "idle"

        # Socket.IO client (optional)
        self._sio = None
        try:
            import socketio
            self._sio = socketio.Client(
                reconnection=True,
                reconnection_delay=2,
                logger=False,
            )
            self._setup_socketio()
        except ImportError:
            log.warning("python-socketio not installed — using HTTP polling only")

        # Offline cache
        self._cache_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            CACHE_FILE,
        )
        self._ensure_cache()

    def _setup_socketio(self):
        """Configure Socket.IO event handlers."""

        @self._sio.on("connect")
        def on_connect():
            self.connected = True
            self._reconnect_delay = RECONNECT_BASE_DELAY
            log.info("🔗 Socket.IO connected to Master")
            # Critical: announce our worker_id so Master maps this SID -> worker_id
            # for targeted task dispatch (instead of broadcasting to everyone)
            self._sio.emit("worker_identify", {"worker_id": self.worker_id})
            log.info(f"📣 Sent worker_identify: {self.worker_id}")
            self._sync_cached_results()

        @self._sio.on("identify_ack")
        def on_identify_ack(data):
            log.info(f"✅ Master acknowledged SID mapping for worker {data.get('worker_id')}")

        @self._sio.on("disconnect")
        def on_disconnect():
            self.connected = False
            log.warning("🔌 Socket.IO disconnected from Master")

        @self._sio.on("task_assigned")
        def on_task_assigned(data):
            log.info(f"📥 Task assigned via Socket.IO: {data.get('task_id')}")
            for assignment in data.get("assignments", []):
                if assignment.get("worker_id") == self.worker_id:
                    if self.on_task_assigned:
                        self.on_task_assigned({
                            "task_id": data["task_id"],
                            "shard_idx": assignment["shard_idx"],
                            "task_type": data.get("task_type", "csv_merge"),
                            "script_name": data.get("script_name", ""),
                        })
                    break

        @self._sio.on("task_aborted")
        def on_task_aborted(data):
            log.info(f"🛑 Task aborted by Master: {data.get('task_id')}")
            # The engine needs to stop the container if it's running this task.
            if hasattr(self, "on_task_aborted_callback") and self.on_task_aborted_callback:
                self.on_task_aborted_callback(data.get("task_id"))

    def start(self):
        """Start background threads for heartbeats and Socket.IO."""
        self.running = True

        # Register with Master
        self.register()

        # Socket.IO connection thread
        if self._sio:
            threading.Thread(
                target=self._socketio_loop, daemon=True
            ).start()

        # Heartbeat thread
        threading.Thread(
            target=self._heartbeat_loop, daemon=True
        ).start()

    def stop(self):
        """Stop all background threads."""
        self.running = False
        if self._sio and self._sio.connected:
            try:
                self._sio.disconnect()
            except Exception:
                pass
        log.info("Master client stopped")

    def register(self):
        """
        Register this worker with the Master server (Dynamic Registry).
        Sends hostname, IP, hardware specs, and OS info.
        """
        import subprocess as sp

        data = {
            "id": self.worker_id,
            "hostname": socket.gethostname(),
            "ip": self._get_local_ip(),
            "cores": psutil.cpu_count(),
            "ram": round(psutil.virtual_memory().total / (1024 ** 3), 1),
            "os": f"{platform.system()} {platform.release()}",
            "gpu": self._detect_gpu(),
        }

        for attempt in range(5):
            try:
                resp = requests.post(
                    f"{self.master_url}/api/register",
                    json=data,
                    timeout=10,
                )
                if resp.status_code == 200:
                    result = resp.json()
                    self.worker_id = result.get("worker_id", self.worker_id)
                    self.connected = True
                    self._reconnect_delay = RECONNECT_BASE_DELAY
                    log.info(f"✅ Registered with Master (ID: {self.worker_id})")
                    return True
                else:
                    log.warning(f"Registration failed: {resp.status_code}")
            except requests.ConnectionError:
                log.warning(
                    f"Master unreachable (attempt {attempt + 1}/5)"
                )
                time.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2, RECONNECT_MAX_DELAY
                )

        log.error("Could not register — will retry via heartbeats")
        return False

    def set_status(self, status):
        """Update the current status (idle, busy, paused)."""
        self._status = status
        if self._sio and self._sio.connected:
            try:
                self._sio.emit("worker_status_change", {
                    "id": self.worker_id,
                    "status": status,
                })
            except Exception:
                pass

    def get_metrics(self):
        """Get current system metrics."""
        return {
            "cpu": psutil.cpu_percent(interval=0.5),
            "ram": psutil.virtual_memory().percent,
            "disk": psutil.disk_usage("/").percent if os.name != "nt"
                    else psutil.disk_usage("C:\\").percent,
        }

    # ──────────────────────────────────────────────
    # Background Loops
    # ──────────────────────────────────────────────

    def _heartbeat_loop(self):
        """Send periodic heartbeats to the Master."""
        while self.running:
            time.sleep(HEARTBEAT_INTERVAL)

            metrics = {
                "id": self.worker_id,
                "cpu": psutil.cpu_percent(interval=1),
                "ram": psutil.virtual_memory().percent,
                "status": self._status,
            }

            # Send via Socket.IO
            if self._sio and self._sio.connected:
                try:
                    self._sio.emit("worker_heartbeat", metrics)
                except Exception:
                    pass

            # HTTP fallback
            try:
                resp = requests.post(
                    f"{self.master_url}/api/heartbeat",
                    json=metrics,
                    timeout=5,
                )
                if not self.connected:
                    self.connected = True
                    self._reconnect_delay = RECONNECT_BASE_DELAY
                    log.info("🔗 Reconnected to Master")
                    self._sync_cached_results()
                
                # Check for assigned tasks (polling fallback for unstable Socket.IO)
                if resp.status_code == 200:
                    data = resp.json()
                    assigned = data.get("assigned_task")
                    if assigned and self.on_task_assigned:
                        self.on_task_assigned(assigned)

            except requests.ConnectionError:
                if self.connected:
                    self.connected = False
                    log.warning("📡 Lost connection to Master")

    def _socketio_loop(self):
        """Maintain Socket.IO connection."""
        while self.running:
            try:
                if not self._sio.connected:
                    self._sio.connect(self.master_url)
                    self._sio.wait()
            except Exception as e:
                log.warning(f"Socket.IO error: {e}")
                time.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2, RECONNECT_MAX_DELAY
                )

    # ──────────────────────────────────────────────
    # Offline Cache
    # ──────────────────────────────────────────────

    def _ensure_cache(self):
        """Create cache file if it doesn't exist."""
        if not os.path.exists(self._cache_path):
            with open(self._cache_path, "w") as f:
                json.dump({"pending": []}, f)

    def cache_result(self, task_id, shard_idx, result_path):
        """Save a result entry for later sync."""
        try:
            with open(self._cache_path, "r") as f:
                cache = json.load(f)
        except (json.JSONDecodeError, FileNotFoundError):
            cache = {"pending": []}

        cache["pending"].append({
            "task_id": task_id,
            "worker_id": self.worker_id,
            "shard_idx": shard_idx,
            "result_path": result_path,
            "cached_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        })

        with open(self._cache_path, "w") as f:
            json.dump(cache, f, indent=2)

        log.info(f"💾 Cached result: task={task_id}, shard={shard_idx}")

    def _sync_cached_results(self):
        """Upload any cached results when Master becomes reachable."""
        try:
            with open(self._cache_path, "r") as f:
                cache = json.load(f)
        except (json.JSONDecodeError, FileNotFoundError):
            return

        pending = cache.get("pending", [])
        if not pending:
            return

        synced = 0
        remaining = []

        for entry in pending:
            path = entry.get("result_path", "")
            if not os.path.exists(path):
                continue

            try:
                with open(path, "rb") as f:
                    resp = requests.post(
                        f"{self.master_url}/api/result",
                        files={"result": (os.path.basename(path), f, "text/csv")},
                        data={
                            "task_id": entry["task_id"],
                            "worker_id": entry["worker_id"],
                            "shard_idx": str(entry["shard_idx"]),
                        },
                        timeout=30,
                    )
                if resp.status_code == 200:
                    synced += 1
                else:
                    remaining.append(entry)
            except Exception:
                remaining.append(entry)

        cache["pending"] = remaining
        with open(self._cache_path, "w") as f:
            json.dump(cache, f, indent=2)

        if synced:
            log.info(f"📤 Synced {synced} cached results")

    # ──────────────────────────────────────────────
    # Utilities
    # ──────────────────────────────────────────────

    def _get_local_ip(self):
        """Get the local network IP address."""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"

    def _detect_gpu(self):
        """Attempt to detect GPU."""
        import subprocess as sp
        try:
            result = sp.run(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0:
                return result.stdout.strip()
        except Exception:
            pass
        return "N/A"

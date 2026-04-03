"""
NexusCompute — Worker Agent
Standalone Python process that connects to the Master, executes ML tasks,
monitors hardware, and uses the Guardian for anti-lag protection.

Usage:
    python worker.py --master http://192.168.1.100:5000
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

import psutil
import requests

# Add parent dir so guardian & cache can be imported when running from worker/
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from guardian import Guardian
from cache import OfflineCache

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [Worker] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("worker")

# ──────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────

DEFAULT_MASTER = "http://localhost:5000"
HEARTBEAT_INTERVAL = 5       # seconds
RECONNECT_BASE_DELAY = 2     # seconds
RECONNECT_MAX_DELAY = 60     # seconds
IDLE_TIMEOUT = 30            # seconds before user is considered idle

# ──────────────────────────────────────────────
# Worker Agent
# ──────────────────────────────────────────────

class WorkerAgent:
    """
    Main worker agent that:
    1. Registers with the Master server
    2. Sends periodic heartbeats with CPU/RAM stats
    3. Pulls and executes assigned tasks in a subprocess
    4. Uses Guardian to suspend tasks when user is active
    5. Caches results offline if Master is unreachable
    """

    def __init__(self, master_url, idle_timeout=IDLE_TIMEOUT):
        self.master_url = master_url.rstrip("/")
        self.worker_id = f"w-{uuid.uuid4().hex[:6]}"
        self.hostname = socket.gethostname()
        self.status = "idle"
        self.running = True
        self.current_process = None
        self.current_task = None

        # Subsystems
        self.guardian = Guardian(idle_timeout=idle_timeout)
        self.cache = OfflineCache(cache_path=os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "local_cache.json"
        ))

        # Connection state
        self.connected = False
        self.reconnect_delay = RECONNECT_BASE_DELAY

        # Socket.IO client (optional — falls back to HTTP polling)
        self.sio = None
        try:
            import socketio
            self.sio = socketio.Client(reconnection=True, reconnection_delay=2)
            self._setup_socketio()
        except ImportError:
            log.warning("python-socketio not installed — using HTTP polling only")

    def _setup_socketio(self):
        """Configure Socket.IO event handlers."""
        @self.sio.on("connect")
        def on_connect():
            self.connected = True
            self.reconnect_delay = RECONNECT_BASE_DELAY
            log.info("🔗 Socket.IO connected to Master")
            # Sync any cached results
            success, fail = self.cache.sync_all(self.master_url)
            if success > 0:
                log.info(f"📤 Synced {success} cached results")

        @self.sio.on("disconnect")
        def on_disconnect():
            self.connected = False
            log.warning("🔌 Socket.IO disconnected from Master")

        @self.sio.on("task_assigned")
        def on_task_assigned(data):
            """Master pushes a task assignment."""
            log.info(f"📥 Task assigned: {data.get('task_id')}")
            # Find our assignment
            for assignment in data.get("assignments", []):
                if assignment.get("worker_id") == self.worker_id:
                    self._execute_task(
                        task_id=data["task_id"],
                        shard_idx=assignment["shard_idx"],
                    )
                    break

    def start(self):
        """Start the worker agent."""
        log.info(f"⚡ NexusCompute Worker Agent")
        log.info(f"   ID: {self.worker_id}")
        log.info(f"   Host: {self.hostname}")
        log.info(f"   Master: {self.master_url}")
        log.info(f"   Cores: {psutil.cpu_count()}")
        log.info(f"   RAM: {round(psutil.virtual_memory().total / (1024**3), 1)} GB")
        log.info("─" * 45)

        # Start Guardian
        self.guardian.start()

        # Register with Master
        self._register()

        # Connect Socket.IO
        if self.sio:
            threading.Thread(target=self._connect_socketio, daemon=True).start()

        # Start heartbeat loop
        threading.Thread(target=self._heartbeat_loop, daemon=True).start()

        # Main loop — handles Guardian checks
        try:
            self._main_loop()
        except KeyboardInterrupt:
            log.info("Shutting down...")
        finally:
            self.stop()

    def stop(self):
        """Clean shutdown."""
        self.running = False
        self.guardian.stop()
        if self.sio and self.sio.connected:
            self.sio.disconnect()
        if self.current_process:
            self.guardian.resume_process(self.current_process.pid)
            self.current_process.terminate()
        log.info("Worker agent stopped")

    def _register(self):
        """Register this worker with the Master server."""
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
                    log.info(f"✅ Registered with Master (ID: {self.worker_id})")
                    return True
                else:
                    log.warning(f"Registration failed: {resp.status_code}")
            except requests.ConnectionError:
                log.warning(f"Master unreachable (attempt {attempt + 1}/5)")
                time.sleep(self.reconnect_delay)
                self.reconnect_delay = min(self.reconnect_delay * 2, RECONNECT_MAX_DELAY)

        log.error("Could not register with Master — will retry in background")
        return False

    def _connect_socketio(self):
        """Connect to Master via Socket.IO with retry."""
        while self.running:
            try:
                if not self.sio.connected:
                    self.sio.connect(self.master_url)
                    self.sio.wait()
            except Exception as e:
                log.warning(f"Socket.IO connection error: {e}")
                time.sleep(self.reconnect_delay)
                self.reconnect_delay = min(self.reconnect_delay * 2, RECONNECT_MAX_DELAY)

    def _heartbeat_loop(self):
        """Send periodic heartbeats to the Master."""
        while self.running:
            time.sleep(HEARTBEAT_INTERVAL)
            metrics = {
                "id": self.worker_id,
                "cpu": psutil.cpu_percent(interval=1),
                "ram": psutil.virtual_memory().percent,
                "status": self.status,
            }

            # Send via Socket.IO if connected
            if self.sio and self.sio.connected:
                try:
                    self.sio.emit("worker_heartbeat", metrics)
                except Exception:
                    pass

            # Also send via HTTP as fallback
            try:
                requests.post(
                    f"{self.master_url}/api/heartbeat",
                    json=metrics,
                    timeout=5,
                )
                if not self.connected:
                    self.connected = True
                    self.reconnect_delay = RECONNECT_BASE_DELAY
                    log.info("🔗 Reconnected to Master")
                    # Sync cached results
                    self.cache.sync_all(self.master_url)
            except requests.ConnectionError:
                if self.connected:
                    self.connected = False
                    log.warning("📡 Lost connection to Master")

    def _main_loop(self):
        """Main loop — monitors Guardian and manages process suspension."""
        while self.running:
            time.sleep(1)

            if self.current_process and self.current_process.poll() is None:
                # Task is running — check Guardian
                if self.guardian.is_user_active():
                    if self.status != "paused":
                        self.status = "paused"
                        self.guardian.suspend_process(self.current_process.pid)
                        log.info("⏸️  Task paused — user is active")
                        self._report_status("paused")
                else:
                    if self.status == "paused":
                        self.status = "busy"
                        self.guardian.resume_process(self.current_process.pid)
                        log.info("▶️  Task resumed — user is idle")
                        self._report_status("busy")

    def _execute_task(self, task_id, shard_idx):
        """Download shard + script, execute in subprocess."""
        self.status = "busy"
        self.current_task = {"task_id": task_id, "shard_idx": shard_idx}
        self._report_status("busy")
        log.info(f"🔧 Executing task {task_id}, shard {shard_idx}")

        work_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "work", task_id)
        os.makedirs(work_dir, exist_ok=True)

        try:
            # Download shard
            shard_resp = requests.get(
                f"{self.master_url}/api/task/{task_id}/shard/{shard_idx}",
                timeout=60,
            )
            shard_path = os.path.join(work_dir, f"shard_{shard_idx}.csv")
            with open(shard_path, "wb") as f:
                f.write(shard_resp.content)

            # Download script
            script_resp = requests.get(
                f"{self.master_url}/api/task/{task_id}/script",
                timeout=30,
            )
            script_path = os.path.join(work_dir, "task_script.py")
            with open(script_path, "wb") as f:
                f.write(script_resp.content)

            # Execute script as subprocess
            result_path = os.path.join(work_dir, f"result_{shard_idx}.csv")
            env = os.environ.copy()
            env["INPUT_FILE"] = shard_path
            env["OUTPUT_FILE"] = result_path
            env["SHARD_INDEX"] = str(shard_idx)

            log.info(f"▶️  Running script: {script_path}")
            self.current_process = subprocess.Popen(
                [sys.executable, script_path],
                cwd=work_dir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            # Wait for completion (Guardian loop handles pause/resume)
            stdout, stderr = self.current_process.communicate()
            exit_code = self.current_process.returncode

            if exit_code == 0:
                log.info(f"✅ Task {task_id} shard {shard_idx} completed")
                self._upload_result(task_id, shard_idx, result_path)
            else:
                log.error(f"❌ Task failed (exit code {exit_code})")
                if stderr:
                    log.error(f"   stderr: {stderr.decode()[:500]}")

        except requests.ConnectionError:
            log.warning("Cannot reach Master — will cache result")
            result_path = os.path.join(work_dir, f"result_{shard_idx}.csv")
            if os.path.exists(result_path):
                self.cache.save_result(task_id, self.worker_id, shard_idx, result_path)
        except Exception as e:
            log.error(f"Task execution error: {e}")
        finally:
            self.current_process = None
            self.current_task = None
            self.status = "idle"
            self._report_status("idle")

    def _upload_result(self, task_id, shard_idx, result_path):
        """Upload processed result to Master."""
        if not os.path.exists(result_path):
            log.warning(f"Result file not found: {result_path}")
            return

        try:
            with open(result_path, "rb") as f:
                resp = requests.post(
                    f"{self.master_url}/api/result",
                    files={"result": (os.path.basename(result_path), f, "text/csv")},
                    data={
                        "task_id": task_id,
                        "worker_id": self.worker_id,
                        "shard_idx": str(shard_idx),
                    },
                    timeout=60,
                )
            if resp.status_code == 200:
                log.info(f"📤 Result uploaded: task={task_id}, shard={shard_idx}")
            else:
                log.warning(f"Upload rejected: {resp.status_code}")
                self.cache.save_result(task_id, self.worker_id, shard_idx, result_path)
        except requests.ConnectionError:
            log.warning("Master unreachable — caching result locally")
            self.cache.save_result(task_id, self.worker_id, shard_idx, result_path)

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
        """Attempt to detect GPU (basic check)."""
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


# ──────────────────────────────────────────────
# Entry Point
# ──────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="NexusCompute Worker Agent")
    parser.add_argument(
        "--master", "-m",
        default=DEFAULT_MASTER,
        help=f"Master server URL (default: {DEFAULT_MASTER})",
    )
    parser.add_argument(
        "--idle-timeout", "-t",
        type=int,
        default=IDLE_TIMEOUT,
        help=f"Seconds of inactivity before user is considered idle (default: {IDLE_TIMEOUT})",
    )
    args = parser.parse_args()

    agent = WorkerAgent(args.master, idle_timeout=args.idle_timeout)

    # Graceful shutdown on Ctrl+C
    def shutdown(sig, frame):
        agent.running = False
        agent.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    agent.start()


if __name__ == "__main__":
    main()

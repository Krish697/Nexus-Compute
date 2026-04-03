"""
NexusCompute — Engine Guardian (Docker-Aware Anti-Lag)
Monitors mouse/keyboard activity on the lab PC and pauses/resumes
Docker containers instead of local subprocesses.

Key difference from worker/guardian.py:
  - Old: psutil.Process(pid).suspend() / .resume()
  - New: docker_manager.pause_container() / .resume_container()

Implements a 30-second cooldown after last mouse/keyboard activity
before resuming the container to ensure the student is truly gone.
"""

import time
import threading
import logging

try:
    from pynput import mouse, keyboard
    PYNPUT_AVAILABLE = True
except ImportError:
    PYNPUT_AVAILABLE = False

logging.basicConfig(level=logging.INFO, format="[Guardian] %(message)s")
log = logging.getLogger("engine_guardian")


class EngineGuardian:
    """
    Docker-aware anti-lag system.

    Monitors mouse/keyboard activity and communicates with DockerManager
    to pause/resume the ML container.

    Flow:
    1. User moves mouse → Guardian detects activity → pauses container
    2. User stops for 30s → Guardian detects idle → resumes container
    """

    def __init__(self, docker_manager, idle_timeout=30):
        """
        Args:
            docker_manager: DockerManager instance to control containers
            idle_timeout: Seconds of inactivity before user is considered 'gone'
        """
        self.docker_manager = docker_manager
        self.idle_timeout = idle_timeout

        self._user_active = False
        self._last_activity = 0.0
        self._running = False
        self._container_paused = False
        self._lock = threading.Lock()

        self._mouse_listener = None
        self._keyboard_listener = None
        self._monitor_thread = None

    def start(self):
        """Start monitoring for user activity."""
        self._running = True

        if not PYNPUT_AVAILABLE:
            log.warning(
                "pynput not available — Guardian in pass-through mode "
                "(containers will never pause)"
            )
            return

        self._last_activity = 0.0
        self._user_active = False

        # Mouse listener
        self._mouse_listener = mouse.Listener(
            on_move=self._on_activity,
            on_click=self._on_activity,
            on_scroll=self._on_activity,
        )
        self._mouse_listener.daemon = True
        self._mouse_listener.start()

        # Keyboard listener
        self._keyboard_listener = keyboard.Listener(
            on_press=self._on_activity,
            on_release=self._on_activity,
        )
        self._keyboard_listener.daemon = True
        self._keyboard_listener.start()

        # Monitor thread — checks idle timeout and controls Docker
        self._monitor_thread = threading.Thread(
            target=self._activity_monitor, daemon=True
        )
        self._monitor_thread.start()

        log.info(
            f"🛡️  Guardian active — idle timeout: {self.idle_timeout}s, "
            f"container control: Docker"
        )

    def stop(self):
        """Stop all listeners. Does NOT resume — caller manages cleanup."""
        self._running = False

        if self._mouse_listener:
            try:
                self._mouse_listener.stop()
            except Exception:
                pass

        if self._keyboard_listener:
            try:
                self._keyboard_listener.stop()
            except Exception:
                pass

        log.info("Guardian stopped")

    def _on_activity(self, *args):
        """Called on any mouse/keyboard event."""
        with self._lock:
            was_active = self._user_active
            self._user_active = True
            self._last_activity = time.time()

        if not was_active:
            log.info("👤 User activity detected — switching to ACTIVE")
            self._pause_container()

    def _activity_monitor(self):
        """
        Background thread:
        - If user is active and has been idle for idle_timeout → mark idle + resume
        - Checks every 2 seconds
        """
        while self._running:
            time.sleep(2)

            with self._lock:
                if self._user_active and self._last_activity > 0:
                    elapsed = time.time() - self._last_activity
                    if elapsed >= self.idle_timeout:
                        self._user_active = False
                        log.info(
                            f"💤 User idle for {self.idle_timeout}s — "
                            f"switching to IDLE"
                        )
                        # Release lock before Docker call
                        should_resume = True
                    else:
                        should_resume = False
                else:
                    should_resume = False

            if should_resume:
                self._resume_container()

    def _pause_container(self):
        """Pause the Docker container — user is active."""
        if self._container_paused:
            return  # Already paused

        result = self.docker_manager.pause_container()
        if result.get("success"):
            self._container_paused = True
            log.info("⏸️  Container paused — user is active")

    def _resume_container(self):
        """Resume the Docker container — user has been idle for 30s."""
        if not self._container_paused:
            return  # Not paused

        result = self.docker_manager.resume_container()
        if result.get("success"):
            self._container_paused = False
            log.info("▶️  Container resumed — user is idle")

    @property
    def is_user_active(self):
        """Check if the user is currently active."""
        if not PYNPUT_AVAILABLE:
            return False
        with self._lock:
            return self._user_active

    @property
    def is_container_paused(self):
        """Check if the container is currently paused by Guardian."""
        return self._container_paused

    def get_status(self):
        """Return current guardian status dict."""
        with self._lock:
            idle_for = (
                round(time.time() - self._last_activity, 1)
                if self._last_activity > 0
                else None
            )

        return {
            "active": self._running,
            "user_active": self.is_user_active,
            "container_paused": self._container_paused,
            "idle_timeout": self.idle_timeout,
            "idle_for_seconds": idle_for,
            "pynput_available": PYNPUT_AVAILABLE,
        }

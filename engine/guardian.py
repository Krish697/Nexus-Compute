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
    1. User moves mouse → Guardian instantly flags user_active
       → a dedicated Docker thread pauses the container (non-blocking to listener)
    2. User stops for 30s → Guardian flags idle
       → Docker thread resumes the container

    The pynput listener thread NEVER calls Docker directly — that
    was the original bug causing the listener to miss events and hang.
    """

    def __init__(self, docker_manager, idle_timeout=30, master_client=None):
        """
        Args:
            docker_manager: DockerManager instance to control containers
            idle_timeout:   Seconds of inactivity before resuming container
            master_client:  Optional MasterClient to update worker status
        """
        self.docker_manager  = docker_manager
        self.idle_timeout    = idle_timeout
        self._master_client  = master_client

        self._user_active     = False
        self._last_activity   = 0.0
        self._running         = False
        self._container_paused = False
        self._lock            = threading.Lock()

        # Event that wakes the docker-action thread
        self._action_event  = threading.Event()
        self._desired_state = None   # "pause" | "resume" | None

        self._mouse_listener    = None
        self._keyboard_listener = None
        self._monitor_thread    = None
        self._docker_thread     = None

    def start(self):
        """Start monitoring for user activity."""
        self._running = True

        # Always start the docker-action thread (works even without pynput)
        self._docker_thread = threading.Thread(
            target=self._docker_action_loop, daemon=True, name="guardian-docker"
        )
        self._docker_thread.start()

        if not PYNPUT_AVAILABLE:
            log.warning(
                "pynput not available — Guardian in pass-through mode "
                "(containers will never auto-pause)"
            )
            return

        self._last_activity = 0.0
        self._user_active   = False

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

        # Monitor thread — checks idle timeout and schedules docker action
        self._monitor_thread = threading.Thread(
            target=self._activity_monitor, daemon=True, name="guardian-monitor"
        )
        self._monitor_thread.start()

        log.info(
            f"🛡️  Guardian active — idle timeout: {self.idle_timeout}s, "
            f"container control: Docker (non-blocking)"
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
        """
        Called on any mouse/keyboard event.
        MUST be fast — never block here. Just set flags and signal the docker thread.
        """
        now = time.time()
        with self._lock:
            was_active     = self._user_active
            self._user_active     = True
            self._last_activity   = now

        if not was_active:
            log.info("👤 User activity detected — scheduling container pause")
            self._schedule_action("pause")

    def _activity_monitor(self):
        """
        Background thread: checks if user has been idle long enough to resume.
        Never calls Docker directly — signals the docker-action thread instead.
        """
        while self._running:
            time.sleep(1)   # check every 1 s for snappier idle detection

            with self._lock:
                if self._user_active and self._last_activity > 0:
                    elapsed = time.time() - self._last_activity
                    if elapsed >= self.idle_timeout:
                        self._user_active = False
                        log.info(
                            f"💤 User idle for {self.idle_timeout}s — scheduling container resume"
                        )
                        should_resume = True
                    else:
                        should_resume = False
                else:
                    should_resume = False

            if should_resume:
                self._schedule_action("resume")

    def _schedule_action(self, action: str):
        """
        Signal the docker-action thread to pause or resume.
        Non-blocking — safe to call from pynput listener thread.
        """
        with self._lock:
            self._desired_state = action
        self._action_event.set()

    def _docker_action_loop(self):
        """
        Dedicated thread for all Docker calls.
        Woken by _action_event so it never busy-waits.
        Docker pause/resume can take 100-500 ms — this keeps the
        pynput listener thread completely free.
        """
        while self._running:
            triggered = self._action_event.wait(timeout=5)
            self._action_event.clear()

            if not triggered or not self._running:
                continue

            with self._lock:
                action = self._desired_state
                self._desired_state = None

            if action == "pause":
                self._pause_container()
            elif action == "resume":
                self._resume_container()


    def _pause_container(self):
        """Pause the Docker container. Called from docker-action thread only."""
        if self._container_paused:
            return
        result = self.docker_manager.pause_container()
        if result.get("success") or result.get("status") == "already_paused":
            self._container_paused = True
            log.info("⏸️  Container paused — user is active")
            if self._master_client:
                self._master_client.set_status("user_active")
        else:
            log.warning(f"Pause failed: {result}")

    def _resume_container(self):
        """Resume the Docker container. Called from docker-action thread only."""
        if not self._container_paused:
            return
        result = self.docker_manager.resume_container()
        if result.get("success") or result.get("status") == "already_running":
            self._container_paused = False
            log.info("▶️  Container resumed — user is idle")
            if self._master_client:
                self._master_client.set_status("computing")
        else:
            log.warning(f"Resume failed: {result}")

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

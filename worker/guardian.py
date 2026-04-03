"""
NexusCompute — Guardian Module (Anti-Lag System)
Monitors mouse/keyboard activity to suspend/resume background ML processes.
Uses pynput for input detection and psutil for process control.
"""

import time
import threading
import logging

try:
    import psutil
except ImportError:
    psutil = None
    print("[Guardian] WARNING: psutil not installed — process control disabled")

try:
    from pynput import mouse, keyboard
    PYNPUT_AVAILABLE = True
except ImportError:
    PYNPUT_AVAILABLE = False
    print("[Guardian] WARNING: pynput not available — defaulting to 'always idle' mode")

logging.basicConfig(level=logging.INFO, format="[Guardian] %(message)s")
log = logging.getLogger("guardian")


class Guardian:
    """
    Anti-Lag Guardian: detects user activity and suspends/resumes background tasks.

    Usage:
        guardian = Guardian(idle_timeout=30)
        guardian.start()

        # In your worker loop:
        if guardian.is_user_active():
            guardian.suspend_process(pid)
        else:
            guardian.resume_process(pid)
    """

    def __init__(self, idle_timeout=30):
        """
        Args:
            idle_timeout: Seconds of inactivity before user is considered 'gone'.
        """
        self.idle_timeout = idle_timeout
        self._user_active = False
        self._last_activity = 0
        self._running = False
        self._suspended_pids = set()
        self._lock = threading.Lock()
        self._mouse_listener = None
        self._keyboard_listener = None
        self._monitor_thread = None

    def start(self):
        """Start monitoring for user activity."""
        if not PYNPUT_AVAILABLE:
            log.warning("pynput not available — Guardian running in pass-through mode")
            self._running = True
            return

        self._running = True
        self._last_activity = 0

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

        # Idle timeout monitor
        self._monitor_thread = threading.Thread(target=self._idle_monitor, daemon=True)
        self._monitor_thread.start()

        log.info(f"Guardian active — idle timeout: {self.idle_timeout}s")

    def stop(self):
        """Stop all listeners and resume any suspended processes."""
        self._running = False

        if self._mouse_listener:
            self._mouse_listener.stop()
        if self._keyboard_listener:
            self._keyboard_listener.stop()

        # Resume all suspended processes
        for pid in list(self._suspended_pids):
            self.resume_process(pid)

        log.info("Guardian stopped")

    def _on_activity(self, *args):
        """Called on any mouse/keyboard event."""
        with self._lock:
            was_active = self._user_active
            self._user_active = True
            self._last_activity = time.time()

        if not was_active:
            log.info("👤 User activity detected — switching to ACTIVE")

    def _idle_monitor(self):
        """Background thread: checks if user has been idle long enough."""
        while self._running:
            time.sleep(2)
            with self._lock:
                if self._user_active and self._last_activity > 0:
                    elapsed = time.time() - self._last_activity
                    if elapsed >= self.idle_timeout:
                        self._user_active = False
                        log.info(f"💤 User idle for {self.idle_timeout}s — switching to IDLE")

    def is_user_active(self):
        """Check if user is currently active at this machine."""
        if not PYNPUT_AVAILABLE:
            return False  # Default: assume user is away if we can't detect
        with self._lock:
            return self._user_active

    def suspend_process(self, pid):
        """Suspend (freeze) a process by PID using psutil."""
        if not psutil:
            log.warning("psutil not available — cannot suspend process")
            return False

        try:
            proc = psutil.Process(pid)
            if proc.status() != psutil.STATUS_STOPPED:
                proc.suspend()
                self._suspended_pids.add(pid)
                log.info(f"⏸️  Suspended process PID={pid}")
                return True
        except psutil.NoSuchProcess:
            log.warning(f"Process PID={pid} not found")
        except psutil.AccessDenied:
            log.warning(f"Access denied for PID={pid} — run as administrator")
        except Exception as e:
            log.error(f"Error suspending PID={pid}: {e}")
        return False

    def resume_process(self, pid):
        """Resume a previously suspended process."""
        if not psutil:
            return False

        try:
            proc = psutil.Process(pid)
            proc.resume()
            self._suspended_pids.discard(pid)
            log.info(f"▶️  Resumed process PID={pid}")
            return True
        except psutil.NoSuchProcess:
            self._suspended_pids.discard(pid)
            log.warning(f"Process PID={pid} no longer exists")
        except psutil.AccessDenied:
            log.warning(f"Access denied for PID={pid}")
        except Exception as e:
            log.error(f"Error resuming PID={pid}: {e}")
        return False

    def get_status(self):
        """Return current guardian status dict."""
        return {
            "active": self._running,
            "user_active": self.is_user_active(),
            "suspended_pids": list(self._suspended_pids),
            "idle_timeout": self.idle_timeout,
            "pynput_available": PYNPUT_AVAILABLE,
            "last_activity": self._last_activity,
        }

"""
NexusCompute — Docker Manager
Manages Docker container lifecycle using the Docker SDK for Python.

Handles pulling the base image, running containers with injected env vars,
pausing/resuming for anti-lag, and cleanup.
"""

import time
import logging
import threading

try:
    import docker
    from docker.errors import (
        DockerException,
        ImageNotFound,
        ContainerError,
        APIError,
        NotFound,
    )
    DOCKER_AVAILABLE = True
except ImportError:
    DOCKER_AVAILABLE = False

logging.basicConfig(level=logging.INFO, format="[DockerMgr] %(message)s")
log = logging.getLogger("docker_manager")

# Default image name
DEFAULT_IMAGE = "hunter201105/nexus-base-image:latest"


class DockerManager:
    """
    Manages the Docker container for ML task execution on a lab PC.

    Only one container runs at a time. The Host Manager Engine uses this
    class to pull, run, pause, resume, and stop containers.
    """

    def __init__(self, image_name=DEFAULT_IMAGE):
        self.image_name = image_name
        self._container = None
        self._client = None
        self._lock = threading.Lock()
        self._pull_progress = {}

        if not DOCKER_AVAILABLE:
            log.error("Docker SDK not installed — pip install docker")
            return

        try:
            self._client = docker.from_env()
            self._client.ping()
            log.info("✅ Connected to Docker daemon")
        except DockerException as e:
            log.error(f"❌ Cannot connect to Docker daemon: {e}")
            log.error("   Make sure Docker Desktop is running")
            self._client = None

    @property
    def is_available(self):
        """Check if Docker is available and connected."""
        return DOCKER_AVAILABLE and self._client is not None

    def pull_image(self, image_name=None):
        """
        Pull the base image from the registry.

        Args:
            image_name: Image to pull (defaults to self.image_name)

        Returns:
            dict with pull status
        """
        if not self.is_available:
            return {"success": False, "error": "Docker not available"}

        image = image_name or self.image_name

        log.info(f"⬇️  Pulling image: {image}")
        start_time = time.time()

        try:
            # Pull with progress tracking
            pulled = self._client.images.pull(image)
            elapsed = round(time.time() - start_time, 1)

            log.info(f"✅ Image pulled in {elapsed}s: {pulled.tags}")

            # Get image size
            size_mb = round(pulled.attrs.get("Size", 0) / (1024 * 1024), 1)

            return {
                "success": True,
                "image": image,
                "tags": pulled.tags,
                "size_mb": size_mb,
                "pull_time_seconds": elapsed,
            }

        except ImageNotFound:
            return {"success": False, "error": f"Image not found: {image}"}
        except APIError as e:
            return {"success": False, "error": f"Docker API error: {e}"}
        except Exception as e:
            return {"success": False, "error": f"Pull failed: {e}"}

    def run_container(self, task_id, shard_idx, master_url, worker_id,
                      task_type="csv_merge", extra_env=None):
        """
        Start a new container for a task shard.

        Args:
            task_id: Task identifier
            shard_idx: Shard index
            master_url: Master server URL
            worker_id: This worker's ID
            task_type: "csv_merge" or "gradient_avg"
            extra_env: Additional environment variables dict

        Returns:
            dict with container info
        """
        if not self.is_available:
            return {"success": False, "error": "Docker not available"}

        with self._lock:
            # Stop existing container if any
            if self._container is not None:
                self._stop_container_internal()

            # Containers must use host.docker.internal to reach the host OS
            # instead of localhost, which binds to their own internal loopback interface.
            container_master_url = master_url.replace("localhost", "host.docker.internal").replace("127.0.0.1", "host.docker.internal")
            
            env_vars = {
                "MASTER_URL": container_master_url,
                "TASK_ID":    task_id,
                "SHARD_INDEX": str(shard_idx),
                "WORKER_ID":  worker_id,
                "TASK_TYPE":  task_type,
                "ROUND_NUM":  str(extra_env.get("ROUND_NUM", 1) if extra_env else 1),
            }

            if extra_env:
                env_vars.update(extra_env)

            container_name = f"nexus-worker-{task_id}-shard{shard_idx}"

            log.info(f"🚀 Starting container: {container_name}")
            log.info(f"   Image: {self.image_name}")
            log.info(f"   Task: {task_id}, Shard: {shard_idx}, Type: {task_type}")

            try:
                # Remove any existing container with same name
                try:
                    old = self._client.containers.get(container_name)
                    old.remove(force=True)
                except NotFound:
                    pass

                self._container = self._client.containers.run(
                    self.image_name,
                    name=container_name,
                    environment=env_vars,
                    detach=True,
                    # Resource limits — allow up to 90% of one core (heavy tasks need room)
                    mem_limit="4g",
                    cpu_period=100000,
                    cpu_quota=90000,  # 90% of one CPU core (was 50% — too slow for heavy NNs)
                    # Network for reaching the Master
                    network_mode="bridge",
                    # Extra hosts for reaching host machine
                    extra_hosts={"host.docker.internal": "host-gateway"},
                    # Auto-remove on exit
                    auto_remove=False,
                    # Labels for identification
                    labels={
                        "nexus.task_id": task_id,
                        "nexus.shard_idx": str(shard_idx),
                        "nexus.worker_id": worker_id,
                    },
                )

                log.info(f"✅ Container started: {self._container.short_id}")

                return {
                    "success": True,
                    "container_id": self._container.short_id,
                    "container_name": container_name,
                    "status": "running",
                    "task_id": task_id,
                    "shard_idx": shard_idx,
                }

            except ImageNotFound:
                log.error(f"Image not found: {self.image_name}. Pulling...")
                self.pull_image()
                return {"success": False, "error": "Image not found — pulling now, retry shortly"}
            except ContainerError as e:
                return {"success": False, "error": f"Container error: {e}"}
            except APIError as e:
                return {"success": False, "error": f"Docker API error: {e}"}
            except Exception as e:
                return {"success": False, "error": f"Run failed: {e}"}

    def pause_container(self):
        """Pause the running container (anti-lag: user is active)."""
        with self._lock:
            if self._container is None:
                return {"success": False, "error": "No container running"}

            try:
                self._container.reload()
                if self._container.status == "running":
                    self._container.pause()
                    log.info(f"⏸️  Container paused: {self._container.short_id}")
                    return {"success": True, "status": "paused"}
                elif self._container.status == "paused":
                    return {"success": True, "status": "already_paused"}
                else:
                    return {"success": False, "status": self._container.status}
            except NotFound:
                self._container = None
                return {"success": False, "error": "Container no longer exists"}
            except APIError as e:
                return {"success": False, "error": f"Pause failed: {e}"}

    def resume_container(self):
        """Resume a paused container (anti-lag: user went idle)."""
        with self._lock:
            if self._container is None:
                return {"success": False, "error": "No container running"}

            try:
                self._container.reload()
                if self._container.status == "paused":
                    self._container.unpause()
                    log.info(f"▶️  Container resumed: {self._container.short_id}")
                    return {"success": True, "status": "running"}
                elif self._container.status == "running":
                    return {"success": True, "status": "already_running"}
                else:
                    return {"success": False, "status": self._container.status}
            except NotFound:
                self._container = None
                return {"success": False, "error": "Container no longer exists"}
            except APIError as e:
                return {"success": False, "error": f"Resume failed: {e}"}

    def stop_container(self):
        """Stop and remove the current container."""
        with self._lock:
            return self._stop_container_internal()

    def _stop_container_internal(self):
        """Internal stop — must be called while holding self._lock."""
        if self._container is None:
            return {"success": True, "status": "no_container"}

        try:
            self._container.reload()
            container_id = self._container.short_id

            # Unpause first if paused
            if self._container.status == "paused":
                self._container.unpause()

            self._container.stop(timeout=10)
            log.info(f"🛑 Container stopped: {container_id}")

            try:
                self._container.remove(force=True)
                log.info(f"🗑️  Container removed: {container_id}")
            except Exception:
                pass

            self._container = None
            return {"success": True, "status": "stopped"}

        except NotFound:
            self._container = None
            return {"success": True, "status": "already_removed"}
        except Exception as e:
            self._container = None
            return {"success": False, "error": f"Stop failed: {e}"}

    def get_container_status(self):
        """Get the current container's status and details."""
        with self._lock:
            if self._container is None:
                return {
                    "running": False,
                    "status": "no_container",
                    "container_id": None,
                }

            try:
                self._container.reload()
                labels = self._container.labels or {}

                return {
                    "running": self._container.status in ("running", "paused"),
                    "status": self._container.status,
                    "container_id": self._container.short_id,
                    "container_name": self._container.name,
                    "image": str(self._container.image.tags),
                    "task_id": labels.get("nexus.task_id", ""),
                    "shard_idx": labels.get("nexus.shard_idx", ""),
                    "worker_id": labels.get("nexus.worker_id", ""),
                    "created": self._container.attrs.get("Created", ""),
                }
            except NotFound:
                self._container = None
                return {
                    "running": False,
                    "status": "removed",
                    "container_id": None,
                }
            except Exception as e:
                return {
                    "running": False,
                    "status": f"error: {e}",
                    "container_id": None,
                }

    def get_container_logs(self, tail=50):
        """Get recent container logs."""
        with self._lock:
            if self._container is None:
                return {"logs": "", "error": "No container running"}

            try:
                self._container.reload()
                logs = self._container.logs(tail=tail, timestamps=True).decode(
                    "utf-8", errors="replace"
                )
                return {"logs": logs}
            except NotFound:
                self._container = None
                return {"logs": "", "error": "Container no longer exists"}
            except Exception as e:
                return {"logs": "", "error": f"Log fetch failed: {e}"}

    def wait_for_container(self, timeout=None):
        """
        Wait for the container to finish execution.

        Returns:
            dict with exit status
        """
        if self._container is None:
            return {"success": False, "error": "No container running"}

        try:
            result = self._container.wait(timeout=timeout)
            exit_code = result.get("StatusCode", -1)

            log.info(f"Container exited with code {exit_code}")

            return {
                "success": exit_code == 0,
                "exit_code": exit_code,
                "error": result.get("Error", {}).get("Message", ""),
            }
        except Exception as e:
            return {"success": False, "error": f"Wait failed: {e}"}

    def cleanup_old_containers(self):
        """Remove any leftover nexus containers from previous runs."""
        if not self.is_available:
            return

        try:
            containers = self._client.containers.list(
                all=True,
                filters={"name": "nexus-worker-"}
            )
            for c in containers:
                try:
                    c.remove(force=True)
                    log.info(f"🗑️  Cleaned up old container: {c.name}")
                except Exception:
                    pass
        except Exception as e:
            log.warning(f"Cleanup error: {e}")

    def get_docker_info(self):
        """Get Docker system info for diagnostics."""
        if not self.is_available:
            return {"available": False, "error": "Docker not connected"}

        try:
            info = self._client.info()
            return {
                "available": True,
                "server_version": info.get("ServerVersion", ""),
                "os": info.get("OperatingSystem", ""),
                "total_memory_gb": round(
                    info.get("MemTotal", 0) / (1024 ** 3), 1
                ),
                "cpus": info.get("NCPU", 0),
                "containers_running": info.get("ContainersRunning", 0),
                "images": info.get("Images", 0),
            }
        except Exception as e:
            return {"available": False, "error": str(e)}

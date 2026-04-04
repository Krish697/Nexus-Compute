"""
NexusCompute — Host Manager Engine
The Python process that runs natively on each lab PC.

This is the "Engine" half of the Worker App:
  - Engine (this file): Python .exe running invisibly in background
    - Docker SDK for container lifecycle
    - pynput for activity detection
    - psutil for system metrics
    - Flask REST API on localhost:8080 for the Flutter UI

  - Interface (Flutter .exe): The beautiful app the user sees
    - Makes HTTP GET/POST to this Engine on localhost:8080
    - Displays CPU usage, task status, container logs

Usage:
    python engine.py --master http://192.168.1.100:5000
    python engine.py --master http://192.168.1.100:5000 --port 8080
"""

import os
import sys
import uuid
import signal
import socket
import argparse
import threading
import logging

import psutil
from flask import Flask, jsonify, request
from flask_cors import CORS

# Add engine directory to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from docker_manager import DockerManager
from guardian import EngineGuardian
from master_client import MasterClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [Engine] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("engine")

# ──────────────────────────────────────────────
# Flask App — localhost:8080 REST API for Flutter UI
# ──────────────────────────────────────────────

app = Flask(__name__)
CORS(app)  # Allow Flutter UI to make requests

# These get initialized in main()
docker_mgr: DockerManager = None
guardian: EngineGuardian = None
master_client: MasterClient = None
engine_config = {
    "master_url": "http://localhost:5000",
    "worker_id": "",
    "idle_timeout": 30,
    "image_name": "hunter201105/nexus-base-image:latest",
}

# Current task state
current_task = {
    "active": False,
    "task_id": None,
    "shard_idx": None,
    "task_type": None,
    "started_at": None,
}


# ──────────────────────────────────────────────
# API Routes — consumed by Flutter UI
# ──────────────────────────────────────────────

@app.route("/api/status", methods=["GET"])
def get_status():
    """
    Get the full engine status.
    Flutter UI polls this to display the main dashboard.
    """
    container_status = docker_mgr.get_container_status() if docker_mgr else {}
    guardian_status = guardian.get_status() if guardian else {}

    return jsonify({
        "engine": "running",
        "worker_id": engine_config["worker_id"],
        "master_url": engine_config["master_url"],
        "master_connected": master_client.connected if master_client else False,
        "current_task": current_task,
        "container": container_status,
        "guardian": guardian_status,
        "docker_available": docker_mgr.is_available if docker_mgr else False,
    })


@app.route("/api/metrics", methods=["GET"])
def get_metrics():
    """
    Get current system metrics (CPU, RAM, disk, GPU).
    Flutter UI polls this for the performance gauges.
    """
    try:
        cpu_per_core = psutil.cpu_percent(interval=0.5, percpu=True)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("C:\\" if os.name == "nt" else "/")

        return jsonify({
            "cpu_percent": psutil.cpu_percent(interval=0),
            "cpu_per_core": cpu_per_core,
            "cpu_count": psutil.cpu_count(),
            "ram_percent": mem.percent,
            "ram_total_gb": round(mem.total / (1024 ** 3), 1),
            "ram_used_gb": round(mem.used / (1024 ** 3), 1),
            "ram_available_gb": round(mem.available / (1024 ** 3), 1),
            "disk_percent": disk.percent,
            "disk_total_gb": round(disk.total / (1024 ** 3), 1),
            "disk_used_gb": round(disk.used / (1024 ** 3), 1),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/container", methods=["GET"])
def get_container():
    """Get Docker container status and details."""
    if not docker_mgr:
        return jsonify({"error": "Docker manager not initialized"}), 500
    return jsonify(docker_mgr.get_container_status())


@app.route("/api/start", methods=["POST"])
def start_task():
    """
    Start a new ML task in a Docker container.

    JSON body:
        task_id: str
        shard_idx: int
        task_type: "csv_merge" or "gradient_avg" (default: csv_merge)
    """
    global current_task

    data = request.json or {}
    task_id = data.get("task_id")
    shard_idx = data.get("shard_idx", 0)
    task_type = data.get("task_type", "csv_merge")

    if not task_id:
        return jsonify({"error": "task_id is required"}), 400

    if not docker_mgr or not docker_mgr.is_available:
        return jsonify({"error": "Docker is not available"}), 500

    # Pull image if not present (should already be pulled)
    log.info(f"🚀 Starting task {task_id}, shard {shard_idx}")

    result = docker_mgr.run_container(
        task_id=task_id,
        shard_idx=shard_idx,
        master_url=engine_config["master_url"],
        worker_id=engine_config["worker_id"],
        task_type=task_type,
    )

    if result.get("success"):
        current_task = {
            "active": True,
            "task_id": task_id,
            "shard_idx": shard_idx,
            "task_type": task_type,
            "started_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
        }
        if master_client:
            master_client.set_status("computing")

        # Start a thread to wait for container completion
        threading.Thread(
            target=_wait_for_completion,
            args=(task_id, shard_idx),
            daemon=True,
        ).start()

    return jsonify(result)


@app.route("/api/stop", methods=["POST"])
def stop_task():
    """Stop and remove the current container."""
    global current_task

    if not docker_mgr:
        return jsonify({"error": "Docker manager not initialized"}), 500

    result = docker_mgr.stop_container()

    current_task = {
        "active": False,
        "task_id": None,
        "shard_idx": None,
        "task_type": None,
        "started_at": None,
    }

    if master_client:
        master_client.set_status("idle")

    return jsonify(result)


@app.route("/api/pause", methods=["POST"])
def pause_task():
    """Manually pause the container."""
    if not docker_mgr:
        return jsonify({"error": "Docker manager not initialized"}), 500

    result = docker_mgr.pause_container()
    if result.get("success") and master_client:
        master_client.set_status("user_active")
    return jsonify(result)


@app.route("/api/resume", methods=["POST"])
def resume_task():
    """Manually resume the container."""
    if not docker_mgr:
        return jsonify({"error": "Docker manager not initialized"}), 500

    result = docker_mgr.resume_container()
    if result.get("success") and master_client:
        master_client.set_status("computing")
    return jsonify(result)


@app.route("/api/logs", methods=["GET"])
def get_logs():
    """Get container logs."""
    if not docker_mgr:
        return jsonify({"error": "Docker manager not initialized"}), 500

    tail = request.args.get("tail", 50, type=int)
    return jsonify(docker_mgr.get_container_logs(tail=tail))


@app.route("/api/config", methods=["GET"])
def get_config():
    """Get current engine configuration."""
    return jsonify(engine_config)


@app.route("/api/config", methods=["POST"])
def update_config():
    """Update engine configuration."""
    data = request.json or {}
    updated = []

    if "master_url" in data:
        engine_config["master_url"] = data["master_url"]
        updated.append("master_url")

    if "idle_timeout" in data:
        engine_config["idle_timeout"] = int(data["idle_timeout"])
        if guardian:
            guardian.idle_timeout = engine_config["idle_timeout"]
        updated.append("idle_timeout")

    if "image_name" in data:
        engine_config["image_name"] = data["image_name"]
        if docker_mgr:
            docker_mgr.image_name = data["image_name"]
        updated.append("image_name")

    return jsonify({"updated": updated, "config": engine_config})


@app.route("/api/pull", methods=["POST"])
def pull_image():
    """Pull the Docker base image."""
    if not docker_mgr:
        return jsonify({"error": "Docker manager not initialized"}), 500

    image = request.json.get("image", engine_config["image_name"]) if request.json else engine_config["image_name"]
    result = docker_mgr.pull_image(image)
    return jsonify(result)


@app.route("/api/docker/info", methods=["GET"])
def docker_info():
    """Get Docker system info."""
    if not docker_mgr:
        return jsonify({"error": "Docker manager not initialized"}), 500
    return jsonify(docker_mgr.get_docker_info())


# ──────────────────────────────────────────────
# Background: container completion watcher
# ──────────────────────────────────────────────

def _wait_for_completion(task_id, shard_idx):
    """Wait for the container to finish and update state."""
    global current_task

    if not docker_mgr:
        return

    result = docker_mgr.wait_for_container(timeout=3600)

    log.info(
        f"Container finished: task={task_id}, shard={shard_idx}, "
        f"exit_code={result.get('exit_code')}"
    )

    if result.get("exit_code", -1) != 0:
        log.warning("Container failed! Notifying Master...")
        try:
            import requests
            requests.post(f"{engine_config['master_url']}/api/task/{task_id}/fail", json={"error": result.get("error", "Unknown error")}, timeout=5)
        except Exception as e:
            log.warning(f"Failed to notify Master of task failure: {e}")

    # Clean up container FIRST, then clear current_task
    # so get_container_status() and current_task stay in sync
    docker_mgr.stop_container()

    current_task = {
        "active": False,
        "task_id": None,
        "shard_idx": None,
        "task_type": None,
        "started_at": None,
    }

    if master_client:
        master_client.set_status("idle")


# ──────────────────────────────────────────────
# Task assignment callback (from Master via Socket.IO)
# ──────────────────────────────────────────────

def on_task_assigned(task_data):
    """Called when the Master assigns a task to this worker."""
    global current_task

    task_id    = task_data.get("task_id")
    shard_idx  = task_data.get("shard_idx", 0)
    task_type  = task_data.get("task_type", "csv_merge")
    round_num  = task_data.get("round_num", 1)   # multi-round gradient averaging

    if current_task["active"] and current_task["task_id"] == task_id and \
       current_task.get("round_num") == round_num:
        return   # already running this exact round

    log.info(f"📥 Task assigned: {task_id}, shard {shard_idx}, type {task_type}, round {round_num}")

    current_task = {
        "active":           True,
        "task_id":          task_id,
        "shard_idx":        shard_idx,
        "task_type":        task_type,
        "round_num":        round_num,
        "started_at":       __import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
        "container_status": "starting",
    }

    if docker_mgr and docker_mgr.is_available:
        result = docker_mgr.run_container(
            task_id=task_id,
            shard_idx=shard_idx,
            master_url=engine_config["master_url"],
            worker_id=engine_config["worker_id"],
            task_type=task_type,
            extra_env={"ROUND_NUM": str(round_num)},
        )

        if result.get("success"):
            current_task["container_status"] = "running"
            if master_client:
                master_client.set_status("computing")

            threading.Thread(
                target=_wait_for_completion,
                args=(task_id, shard_idx),
                daemon=True,
            ).start()
        else:
            log.error(f"Failed to start container: {result.get('error')}")
            current_task = {
                "active": False, "task_id": None,
                "shard_idx": None, "task_type": None, "started_at": None,
            }
    else:
        log.error("Docker not available — cannot execute task")
        current_task = {
            "active": False, "task_id": None,
            "shard_idx": None, "task_type": None, "started_at": None,
        }

def on_task_aborted(aborted_task_id):
    """Called when the Master cancels/aborts a task."""
    global current_task
    if current_task["active"] and current_task["task_id"] == aborted_task_id:
        log.info(f"🛑 Aborting active task {aborted_task_id}...")
        if docker_mgr and docker_mgr.is_available:
            docker_mgr.stop_container()
        current_task = {
            "active": False,
            "task_id": None,
            "shard_idx": None,
            "task_type": None,
            "started_at": None,
        }
        if master_client:
            master_client.set_status("idle")


# ──────────────────────────────────────────────
# Entry Point
# ──────────────────────────────────────────────

def main():
    global docker_mgr, guardian, master_client

    parser = argparse.ArgumentParser(
        description="NexusCompute Host Manager Engine"
    )
    parser.add_argument(
        "--master", "-m",
        default="http://localhost:5000",
        help="Master server URL",
    )
    parser.add_argument(
        "--port", "-p",
        type=int,
        default=8080,
        help="Local API port for Flutter UI (default: 8080)",
    )
    parser.add_argument(
        "--idle-timeout", "-t",
        type=int,
        default=30,
        help="Seconds of inactivity before container resumes (default: 30)",
    )
    parser.add_argument(
        "--image",
        default="hunter201105/nexus-base-image:latest",
        help="Docker image name",
    )
    parser.add_argument(
        "--worker-id",
        default=None,
        help="Worker ID (auto-generated if not provided)",
    )
    args = parser.parse_args()

    # Generate worker ID
    worker_id = args.worker_id or f"w-{uuid.uuid4().hex[:6]}"

    # Update config
    engine_config.update({
        "master_url": args.master,
        "worker_id": worker_id,
        "idle_timeout": args.idle_timeout,
        "image_name": args.image,
    })

    print()
    print("=" * 55)
    print("  ⚡ NexusCompute Host Manager Engine")
    print(f"  🆔  Worker ID:  {worker_id}")
    print(f"  🌐  Master:     {args.master}")
    print(f"  🔌  Local API:  http://localhost:{args.port}")
    print(f"  🐳  Image:      {args.image}")
    print(f"  ⏱️   Idle timeout: {args.idle_timeout}s")
    print("=" * 55)
    print()

    # Initialize Docker Manager
    docker_mgr = DockerManager(image_name=args.image)
    if docker_mgr.is_available:
        docker_mgr.cleanup_old_containers()
    else:
        log.warning("Docker not available — container features disabled")

    # Initialize Guardian (anti-lag) — created first, master_client wired after
    guardian = EngineGuardian(
        docker_manager=docker_mgr,
        idle_timeout=args.idle_timeout,
    )

    # Initialize Master Client (dynamic registry + heartbeats)
    master_client = MasterClient(
        master_url=args.master,
        worker_id=worker_id,
        on_task_assigned=on_task_assigned,
    )
    master_client.on_task_aborted_callback = on_task_aborted
    master_client.start()

    # Wire guardian → master_client so pausing/resuming updates the dashboard
    guardian._master_client = master_client
    guardian.start()

    # Graceful shutdown
    def shutdown(sig, frame):
        log.info("Shutting down...")
        guardian.stop()
        master_client.stop()
        if docker_mgr:
            docker_mgr.stop_container()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    # Start Flask API server (for Flutter UI)
    app.run(
        host="127.0.0.1",
        port=args.port,
        debug=False,
        use_reloader=False,
    )


if __name__ == "__main__":
    main()

"""
NexusCompute — Master Server (v2: Docker + Security + Parameter Server)
Flask + Socket.IO server for orchestrating distributed ML tasks.

New in v2:
  - Security Scanner: scans uploaded scripts for dangerous code
  - Parameter Server: federated gradient averaging (W_avg = ΣW_i / N)
  - Docker-aware task distribution: includes image name + env vars
  - Task types: "csv_merge" (classic) and "gradient_avg" (federated ML)
"""

import eventlet
eventlet.monkey_patch()

import os
import uuid
import time
import json
import threading
from datetime import datetime

from flask import Flask, render_template, request, jsonify, send_file
from flask_socketio import SocketIO, emit
from sharding import analyze_dataset, create_shards, merge_results, calculate_complexity_score
from security_scanner import scan_script, scan_code
from parameter_server import gradient_store

# ──────────────────────────────────────────────
# App Configuration
# ──────────────────────────────────────────────

app = Flask(__name__)
app.config["SECRET_KEY"] = "nexuscompute-secret-key"
app.config["UPLOAD_FOLDER"] = "temp"
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024  # 500 MB

socketio = SocketIO(app, cors_allowed_origins="*", async_mode="eventlet")

# Docker image configuration
DOCKER_IMAGE = "hunter201105/nexus-base-image:latest"

# ──────────────────────────────────────────────
# In-Memory State
# ──────────────────────────────────────────────

workers = {}      # {worker_id: {id, hostname, ip, status, cpu, ram, cores, last_seen, ...}}
worker_sids = {}  # {worker_id: socket_sid}  — for targeted SocketIO emits
tasks = {}        # {task_id: {id, filename, script, shards, results, status, scan_report, ...}}
lock = threading.Lock()

# ──────────────────────────────────────────────
# Utility
# ──────────────────────────────────────────────

os.makedirs("temp", exist_ok=True)
os.makedirs("temp/shards", exist_ok=True)
os.makedirs("temp/results", exist_ok=True)
os.makedirs("temp/scripts", exist_ok=True)


def get_idle_workers():
    """Return list of workers with status 'idle'."""
    return [w for w in workers.values() if w.get("status") == "idle"]


def broadcast_state():
    """Push current workers + tasks state to all dashboard clients."""
    def _count(status):
        # Accept both old and new state names
        aliases = {
            "computing": ["computing", "busy"],
            "user_active": ["user_active", "paused"],
            "idle":   ["idle"],
            "offline": ["offline"],
        }
        targets = aliases.get(status, [status])
        return len([w for w in workers.values() if w.get("status") in targets])

    socketio.emit("state_update", {
        "workers": list(workers.values()),
        "tasks": list(tasks.values()),
        "stats": {
            "total_nodes":       len(workers),
            "idle_nodes":        _count("idle"),
            "computing_nodes":   _count("computing"),
            "user_active_nodes": _count("user_active"),
            "offline_nodes":     _count("offline"),
            "active_tasks":      len([t for t in tasks.values() if t["status"] == "running"]),
            "completed_tasks":   len([t for t in tasks.values() if t["status"] == "completed"]),
        }
    })


# ──────────────────────────────────────────────
# Health Monitor — mark stale workers offline
# ──────────────────────────────────────────────

def health_monitor():
    """Background thread: mark stale workers offline, remove after 60s."""
    while True:
        now = time.time()
        to_delete = []
        with lock:
            for wid, w in list(workers.items()):
                age = now - w.get("last_seen", 0)
                if age > 60:
                    to_delete.append(wid)
                elif age > 30 and w["status"] != "offline":
                    w["status"] = "offline"
            for wid in to_delete:
                del workers[wid]
        if to_delete:
            print(f"[HealthMonitor] Removed {len(to_delete)} stale node(s): {to_delete}")
        broadcast_state()
        time.sleep(10)


# ──────────────────────────────────────────────
# HTTP Routes
# ──────────────────────────────────────────────

@app.route("/")
def dashboard():
    """Serve the admin dashboard."""
    return render_template("index.html")


@app.route("/api/register", methods=["POST"])
def register_worker():
    """Register a new worker or update an existing one."""
    data = request.json
    worker_id = data.get("id") or str(uuid.uuid4())[:8]

    with lock:
        workers[worker_id] = {
            "id": worker_id,
            "hostname": data.get("hostname", "Unknown"),
            "ip": request.remote_addr,
            "status": "idle",
            "cpu": data.get("cpu", 0),
            "ram": data.get("ram", 0),
            "cores": data.get("cores", 1),
            "gpu": data.get("gpu", "N/A"),
            "os": data.get("os", "Unknown"),
            "last_seen": time.time(),
            "registered_at": datetime.now().isoformat(),
        }

    broadcast_state()
    return jsonify({"status": "registered", "worker_id": worker_id})


@app.route("/api/heartbeat", methods=["POST"])
def heartbeat():
    """Update a worker's metrics. Triggers queued task dispatch when a node goes idle."""
    data = request.json
    worker_id = data.get("id")

    if worker_id not in workers:
        return jsonify({"error": "Worker not registered"}), 404

    with lock:
        # Normalise old status names → new 4-state system
        _STATUS_MAP = {"busy": "computing", "paused": "user_active"}
        raw_status = data.get("status", workers[worker_id]["status"])
        normalised = _STATUS_MAP.get(raw_status, raw_status)

        # Detect worker transitioning TO idle — may unblock queued tasks
        prev_status = workers[worker_id].get("status", "")
        just_became_idle = (normalised == "idle" and prev_status != "idle")

        workers[worker_id].update({
            "cpu":       data.get("cpu", 0),
            "ram":       data.get("ram", 0),
            "status":    normalised,
            "last_seen": time.time(),
        })

        # Collect queued tasks to dispatch (outside lock body, below)
        queued_task_ids = [
            t["id"] for t in tasks.values()
            if t.get("status") == "queued"
        ] if just_became_idle else []

        # Check if this worker is assigned to any running task (polling fallback)
        assigned_task = None
        for task in tasks.values():
            if task.get("status") == "running":
                for assignment in task.get("assigned_workers", []):
                    if assignment.get("worker_id") == worker_id:
                        assigned_task = {
                            "task_id": task["id"],
                            "shard_idx": assignment["shard_idx"],
                            "task_type": task.get("task_type", "csv_merge"),
                            "script_name": task.get("script_name", ""),
                        }
                        break
            if assigned_task:
                break

    # Dispatch queued tasks now that a node is free — done outside the lock
    if queued_task_ids:
        def _dispatch_queued():
            import time as _time
            _time.sleep(0.3)  # tiny delay so the worker fully registers as idle first
            for tid in queued_task_ids:
                t = tasks.get(tid)
                if t and t.get("status") == "queued":
                    print(f"[Queue] Node {worker_id} became idle — dispatching queued task {tid}")
                    distribute_task(tid)
            broadcast_state()
        import threading as _threading
        _threading.Thread(target=_dispatch_queued, daemon=True).start()

    broadcast_state()
    return jsonify({"status": "ok", "assigned_task": assigned_task})


# ──────────────────────────────────────────────
# Security Scanner Endpoint
# ──────────────────────────────────────────────

@app.route("/api/scan", methods=["POST"])
def scan_uploaded_script():
    """
    Scan a Python script for dangerous code patterns.

    Accepts either:
      - File upload (multipart): field "script"
      - JSON body: field "code" (raw Python code string)

    Returns security report:
      { safe: bool, score: 0-100, critical: [...], warnings: [...] }
    """
    if "script" in request.files:
        script = request.files["script"]
        temp_path = os.path.join("temp", f"scan_{uuid.uuid4().hex[:8]}_{script.filename}")
        script.save(temp_path)
        report = scan_script(temp_path)
        os.remove(temp_path)
        return jsonify(report)

    elif request.json and "code" in request.json:
        report = scan_code(request.json["code"])
        return jsonify(report)

    return jsonify({"error": "No script file or code provided"}), 400


# ──────────────────────────────────────────────
# Task Upload (with Security Scan Gate)
# ──────────────────────────────────────────────

@app.route("/api/upload", methods=["POST"])
def upload_task():
    """
    Upload a CSV dataset and Python script to create a new task.
    The script is scanned for security violations before task creation.
    """
    if "dataset" not in request.files:
        return jsonify({"error": "No dataset file"}), 400
    if "script" not in request.files:
        return jsonify({"error": "No script file"}), 400

    dataset = request.files["dataset"]
    script = request.files["script"]
    task_id = str(uuid.uuid4())[:8]
    task_type = request.form.get("task_type", "csv_merge")
    max_rounds = int(request.form.get("max_rounds", 10))

    # Save files
    dataset_path = os.path.join("temp", f"{task_id}_{dataset.filename}")
    script_path = os.path.join("temp/scripts", f"{task_id}_{script.filename}")
    dataset.save(dataset_path)
    script.save(script_path)

    # ── Security Scan Gate ──
    scan_report = scan_script(script_path)

    if not scan_report.get("safe", False):
        # Script is dangerous — reject the task
        os.remove(dataset_path)
        os.remove(script_path)
        return jsonify({
            "status": "rejected",
            "reason": "Script failed security scan",
            "scan_report": scan_report,
        }), 403

    # ── Robust Task Ingestion & Dispatch ──
    try:
        # Analyze and score
        analysis = analyze_dataset(dataset_path)
        complexity = calculate_complexity_score(dataset_path, script_path)

        # Find idle workers
        idle = get_idle_workers()
        n_workers = len(idle) if idle else 1

        # Create shards
        shard_info = create_shards(dataset_path, n_workers, f"temp/shards/{task_id}")

        # Register the task
        with lock:
            tasks[task_id] = {
                "id": task_id,
                "filename": dataset.filename,
                "script_name": script.filename,
                "script_path": script_path,
                "status": "queued",
                "task_type": task_type,
                "created_at": datetime.now().isoformat(),
                "analysis": analysis,
                "complexity": complexity,
                "shards": shard_info,
                "assigned_workers": [],
                "results": [],
                "progress": 0,
                "failure_reason": None,
                "dataset_path":     dataset_path,
                "original_filename": dataset.filename,
                "scan_report": {
                    "safe": scan_report["safe"],
                    "score": scan_report["score"],
                    "critical_count": len(scan_report.get("critical", [])),
                    "warning_count": len(scan_report.get("warnings", [])),
                },
            }

        # Initialize gradient store if gradient_avg task
        if task_type == "gradient_avg":
            # Use max_rounds as-is for any number of workers.
            # After each round completes, the Master re-emits task_assigned
            # to trigger a new container run for round N+1.
            gradient_store.init_task(
                task_id=task_id,
                expected_workers=n_workers,
                max_rounds=max_rounds,
            )

        # If we have idle workers, distribute immediately
        if idle:
            distribute_task(task_id)
            
    except Exception as e:
        import traceback
        traceback.print_exc()
        # Ensure task is registered as failed
        with lock:
            tasks[task_id] = {
                "id": task_id,
                "filename": dataset.filename,
                "script_name": script.filename,
                "script_path": script_path,
                "status": "failed",
                "task_type": task_type,
                "created_at": datetime.now().isoformat(),
                "analysis": {},
                "complexity": {},
                "shards": {"num_shards": 0, "locations": []},
                "assigned_workers": [],
                "results": [],
                "progress": 0,
                "failure_reason": f"Master Node Exception: {str(e)}",
                "scan_report": {"safe": True, "score": 100, "critical_count": 0, "warning_count": 0},
            }
            
    broadcast_state()
    return jsonify({
        "status": "uploaded",
        "task_id": task_id,
        "task_type": task_type,
        "analysis": analysis,
        "complexity": complexity,
        "shards": shard_info["num_shards"],
        "scan_report": scan_report,
    })


@app.route("/api/task/<task_id>/cancel", methods=["POST"])
def cancel_task(task_id):
    """Cancel a task and remove it from the queue."""
    with lock:
        if task_id not in tasks:
            return jsonify({"error": "Task not found"}), 404
        
        task = tasks[task_id]
        
        # Free up any assigned workers
        for hw in task.get("assigned_workers", []):
            wid = hw.get("worker_id")
            if wid in workers:
                workers[wid]["status"] = "idle"
                
        # Emit a websocket event so workers can stop their containers if they are running it
        socketio.emit("task_aborted", {"task_id": task_id})
        
        del tasks[task_id]

    broadcast_state()
    return jsonify({"status": "cancelled", "task_id": task_id})


@app.route("/api/task/<task_id>/fail", methods=["POST"])
def fail_task(task_id):
    """Mark a task as failed and free its workers."""
    with lock:
        if task_id not in tasks:
            return jsonify({"error": "Task not found"}), 404
            
        task = tasks[task_id]
        task["status"] = "failed"
        data = request.json or {}
        task["failure_reason"] = f"Worker Exception: {data.get('error', 'Unknown Error')}"
        
        # Free up any assigned workers
        for hw in task.get("assigned_workers", []):
            wid = hw.get("worker_id")
            if wid in workers:
                workers[wid]["status"] = "idle"
                
        # Emit a websocket event so any other workers can stop it
        socketio.emit("task_aborted", {"task_id": task_id})

    broadcast_state()
    return jsonify({"status": "failed", "task_id": task_id})


# ──────────────────────────────────────────────
# Task Remove (from queue display only)
# ──────────────────────────────────────────────

@app.route("/api/task/<task_id>/remove", methods=["DELETE"])
def remove_task(task_id):
    """Remove a task entry from the queue (only for completed/failed/cancelled tasks)."""
    with lock:
        if task_id not in tasks:
            return jsonify({"error": "Task not found"}), 404

        task = tasks[task_id]
        # Only allow removing tasks that are not actively running
        if task.get("status") == "running":
            return jsonify({"error": "Cannot remove a running task — Stop it first"}), 400

        del tasks[task_id]

    broadcast_state()
    return jsonify({"status": "removed", "task_id": task_id})


# ──────────────────────────────────────────────
# Shard & Script Download
# ──────────────────────────────────────────────

@app.route("/api/task/<task_id>/shard/<int:shard_idx>", methods=["GET"])
def get_shard(task_id, shard_idx):
    """Worker/container downloads its assigned shard."""
    if task_id not in tasks:
        return jsonify({"error": "Task not found"}), 404

    shard_dir = f"temp/shards/{task_id}"
    shards = sorted(os.listdir(shard_dir)) if os.path.exists(shard_dir) else []

    if shard_idx >= len(shards):
        return jsonify({"error": "Shard index out of range"}), 404

    # Send the shard file with original filename in a custom header
    # so the container wrapper can also save it under the user's expected name
    original_filename = tasks[task_id].get("original_filename", "data.csv")
    response = send_file(os.path.join(shard_dir, shards[shard_idx]), as_attachment=True)
    response.headers["X-Original-Filename"] = original_filename
    return response


@app.route("/api/task/<task_id>/script", methods=["GET"])
def get_script(task_id):
    """Worker/container downloads the task script."""
    if task_id not in tasks:
        return jsonify({"error": "Task not found"}), 404

    return send_file(tasks[task_id]["script_path"], as_attachment=True)


# ──────────────────────────────────────────────
# CSV Result Submission
# ──────────────────────────────────────────────

@app.route("/api/result", methods=["POST"])
def submit_result():
    """Worker/container submits processed CSV result for a shard."""
    task_id = request.form.get("task_id")
    worker_id = request.form.get("worker_id")
    shard_idx = request.form.get("shard_idx")

    if task_id not in tasks:
        return jsonify({"error": "Task not found"}), 404

    if "result" not in request.files:
        return jsonify({"error": "No result file"}), 400

    result_file = request.files["result"]
    result_path = os.path.join("temp/results", f"{task_id}_result_{shard_idx}.csv")
    result_file.save(result_path)

    with lock:
        tasks[task_id]["results"].append({
            "shard_idx": int(shard_idx),
            "worker_id": worker_id,
            "path": result_path,
            "submitted_at": datetime.now().isoformat(),
        })

        # Update progress
        total = tasks[task_id]["shards"]["num_shards"]
        done = len(tasks[task_id]["results"])
        tasks[task_id]["progress"] = round((done / total) * 100)

        # Mark worker idle
        if worker_id in workers:
            workers[worker_id]["status"] = "idle"

        # Check completion
        if done >= total:
            tasks[task_id]["status"] = "merging"
            # Merge results
            result_files = [r["path"] for r in tasks[task_id]["results"]]
            merged_path = f"temp/results/{task_id}_final.csv"
            merge_info = merge_results(result_files, merged_path)
            tasks[task_id]["merged"] = merge_info
            tasks[task_id]["status"] = "completed"
            tasks[task_id]["completed_at"] = datetime.now().isoformat()

    broadcast_state()
    return jsonify({"status": "received", "progress": tasks[task_id]["progress"]})


# ──────────────────────────────────────────────
# Gradient Submission (Parameter Server)
# ──────────────────────────────────────────────

@app.route("/api/gradients", methods=["POST"])
def submit_gradients():
    """
    Worker/container submits model weights/gradients for federated averaging.

    JSON body:
        task_id: str
        worker_id: str
        shard_idx: int
        weights: { "layer_name": [values], ... }
        round: int (optional, defaults to current round)
    """
    data = request.json
    if not data:
        return jsonify({"error": "No JSON body"}), 400

    task_id = data.get("task_id")
    worker_id = data.get("worker_id", "unknown")
    weights = data.get("weights", {})
    round_num = data.get("round")

    if not task_id:
        return jsonify({"error": "task_id is required"}), 400
    if not weights:
        return jsonify({"error": "weights dict is required"}), 400
    if task_id not in tasks:
        return jsonify({"error": "Task not found"}), 404

    # Store gradient
    result = gradient_store.receive_gradient(
        task_id=task_id,
        worker_id=worker_id,
        weights_dict=weights,
        round_num=round_num,
    )

    # Update task progress
    with lock:
        if worker_id in workers:
            workers[worker_id]["status"] = "idle"

        grad_status = gradient_store.get_task_status(task_id)
        # Always write gradient_status so dashboard can show round progress
        tasks[task_id]["gradient_status"] = grad_status

        if grad_status.get("status") == "completed":
            tasks[task_id]["status"] = "completed"
            tasks[task_id]["completed_at"] = datetime.now().isoformat()
            tasks[task_id]["progress"] = 100
            # Free all assigned workers
            for hw in tasks[task_id].get("assigned_workers", []):
                wid = hw.get("worker_id")
                if wid and wid in workers:
                    workers[wid]["status"] = "idle"
            print(f"[GradientAvg] Task {task_id} COMPLETED — all rounds averaged ✅")
        else:
            current_round = grad_status.get("current_round", 0)
            max_rounds    = grad_status.get("max_rounds", 1)
            tasks[task_id]["progress"] = round((current_round / max(max_rounds, 1)) * 100)

    broadcast_state()

    # ── Re-dispatch workers for the next round if round just completed ──
    if result.get("round_complete") and not result.get("all_done"):
        next_round = result.get("round", 1) + 1
        task_obj   = tasks.get(task_id)
        if task_obj:
            assigned = task_obj.get("assigned_workers", [])
            for assignment in assigned:
                wid      = assignment["worker_id"]
                shard    = assignment["shard_idx"]
                sid      = worker_sids.get(wid)
                total_sh = task_obj["shards"]["num_shards"]
                payload  = {
                    "task_id":      task_id,
                    "script_name": task_obj["script_name"],
                    "task_type":    "gradient_avg",
                    "total_shards": total_sh,
                    "docker_image": DOCKER_IMAGE,
                    "round_num":    next_round,
                    "assignments":  [{"worker_id": wid, "shard_idx": shard}],
                }
                with lock:
                    # Mark worker computing again for next round
                    if wid in workers:
                        workers[wid]["status"] = "computing"
                if sid:
                    print(f"[Round] Emitting round {next_round} to worker={wid} shard={shard}")
                    socketio.emit("task_assigned", payload, room=sid)
                else:
                    socketio.emit("task_assigned", payload)
            broadcast_state()

    return jsonify(result)


@app.route("/api/global_weights/<task_id>", methods=["GET"])
def get_global_weights(task_id):
    """
    Get the averaged global weights for a task.
    Workers/containers poll this to get the latest model.

    Query params:
        round: int (optional, defaults to latest)
    """
    if task_id not in tasks:
        return jsonify({"error": "Task not found"}), 404

    round_num = request.args.get("round", type=int)
    result = gradient_store.get_global_weights(task_id, round_num)
    return jsonify(result)


@app.route("/api/gradient_status/<task_id>", methods=["GET"])
def get_gradient_status(task_id):
    """Get the gradient training status for a task."""
    if task_id not in tasks:
        return jsonify({"error": "Task not found"}), 404

    result = gradient_store.get_task_status(task_id)
    return jsonify(result)


# ──────────────────────────────────────────────
# Download Results
# ──────────────────────────────────────────────

@app.route("/api/download/<task_id>", methods=["GET"])
def download_result(task_id):
    """Download the merged final result."""
    if task_id not in tasks:
        return jsonify({"error": "Task not found"}), 404

    if tasks[task_id]["status"] != "completed":
        return jsonify({"error": "Task not yet completed"}), 400

    # For gradient tasks, return the final weights as JSON
    if tasks[task_id].get("task_type") == "gradient_avg":
        weights = gradient_store.get_global_weights(task_id)
        return jsonify(weights)

    return send_file(
        tasks[task_id]["merged"]["output_path"],
        as_attachment=True,
        download_name=f"nexus_result_{task_id}.csv"
    )


# ──────────────────────────────────────────────
# State API
# ──────────────────────────────────────────────

@app.route("/api/state", methods=["GET"])
@app.route("/api/status", methods=["GET"])
def get_state():
    """Get current system state (for polling fallback)."""
    return jsonify({
        "workers": list(workers.values()),
        "tasks": list(tasks.values()),
    })


@app.route("/api/metrics", methods=["GET"])
def get_metrics():
    """System metrics — used by the worker desktop app."""
    cpu = psutil.cpu_percent(interval=0)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    per_core = psutil.cpu_percent(percpu=True)
    return jsonify({
        "cpu_percent":   cpu,
        "ram_percent":   mem.percent,
        "ram_used_gb":   round(mem.used / (1024**3), 2),
        "ram_total_gb":  round(mem.total / (1024**3), 2),
        "disk_percent":  disk.percent,
        "cpu_per_core":  per_core,
    })


@app.route("/api/logs", methods=["GET"])
def get_logs():
    """Container logs stub — returns empty when no engine is running."""
    return jsonify({"logs": ""})


# ──────────────────────────────────────────────
# Task Distribution (Docker-Aware)
# ──────────────────────────────────────────────

def distribute_task(task_id):
    """Assign shards to idle workers only and notify them. Never assigns to user_active/computing nodes."""
    task = tasks.get(task_id)
    if not task:
        return

    # Only pick strictly idle workers — user_active and computing are excluded
    idle = get_idle_workers()
    if not idle:
        print(f"[Dispatch] No idle workers for task {task_id} — stays queued")
        return

    shard_dir = f"temp/shards/{task_id}"

    # Re-shard dynamically if shard count doesn't match current idle worker count
    # (e.g. task was queued when 0 workers available, now 1+ workers are idle)
    existing_shards = sorted(os.listdir(shard_dir)) if os.path.exists(shard_dir) else []
    if len(existing_shards) == 0 or len(existing_shards) != len(idle):
        try:
            dataset_path = os.path.join("temp", task.get("original_filename", ""))
            # Prefer stored path if available
            dataset_path = task.get("dataset_path") or dataset_path
            if os.path.exists(dataset_path):
                from sharding import create_shards as _cs
                new_shard_info = _cs(dataset_path, len(idle), shard_dir)
                existing_shards = sorted(os.listdir(shard_dir))
                with lock:
                    task["shards"] = new_shard_info
                print(f"[Dispatch] Re-sharded task {task_id} into {len(existing_shards)} shard(s) for {len(idle)} worker(s)")
        except Exception as e:
            print(f"[Dispatch] Re-shard failed for {task_id}: {e}")

    shards = sorted(os.listdir(shard_dir)) if os.path.exists(shard_dir) else []
    if not shards:
        print(f"[Dispatch] No shards found for task {task_id}")
        return

    assignments_made = []
    with lock:
        task["status"] = "running"
        task["assigned_workers"] = []   # clear any stale assignments from queued state
        for i, shard in enumerate(shards):
            if i < len(idle):
                worker = idle[i]
                # Double-check worker is still idle inside the lock
                if workers.get(worker["id"], {}).get("status") != "idle":
                    continue
                worker["status"] = "computing"   # was incorrectly 'busy'
                assignment = {
                    "worker_id": worker["id"],
                    "shard_idx": i,
                }
                task["assigned_workers"].append(assignment)
                assignments_made.append((worker["id"], i))

    if not assignments_made:
        # All candidates became non-idle between check and lock — re-queue
        with lock:
            task["status"] = "queued"
        print(f"[Dispatch] All workers became unavailable — re-queued task {task_id}")
        return

    # Emit to each assigned worker's specific socket room (targeted, not broadcast)
    dispatched = 0
    for worker_id, shard_idx in assignments_made:
        sid = worker_sids.get(worker_id)
        payload = {
            "task_id": task_id,
            "script_name": task["script_name"],
            "task_type": task.get("task_type", "csv_merge"),
            "total_shards": len(shards),
            "docker_image": DOCKER_IMAGE,
            "assignments": [{"worker_id": worker_id, "shard_idx": shard_idx}],
        }
        if sid:
            print(f"[Dispatch] Targeted emit -> worker={worker_id} sid={sid} shard={shard_idx}")
            socketio.emit("task_assigned", payload, room=sid)
            dispatched += 1
        else:
            # Fallback: broadcast — worker filters by worker_id on its end
            print(f"[Dispatch] No SID for worker={worker_id}, falling back to broadcast for shard={shard_idx}")
            socketio.emit("task_assigned", payload)
            dispatched += 1

    print(f"[Dispatch] Task {task_id}: dispatched {dispatched} shard(s) across {len(assignments_made)} worker(s)")


# ──────────────────────────────────────────────
# Socket.IO Events
# ──────────────────────────────────────────────

@socketio.on("connect")
def handle_connect():
    """Client connected (dashboard or worker)."""
    broadcast_state()


@socketio.on("disconnect")
def handle_disconnect():
    """Worker or dashboard disconnected — clear its SID mapping."""
    sid = request.sid
    with lock:
        # Find and remove the SID if it belongs to a worker
        to_clear = [wid for wid, s in worker_sids.items() if s == sid]
        for wid in to_clear:
            del worker_sids[wid]
            print(f"[SID] Worker {wid} disconnected, SID {sid} removed")


@socketio.on("worker_identify")
def handle_worker_identify(data):
    """
    Worker announces its ID after SocketIO connect.
    This is the critical event that maps worker_id -> socket SID,
    enabling targeted task dispatch instead of blind broadcasting.
    """
    worker_id = data.get("worker_id")
    sid = request.sid
    if worker_id:
        with lock:
            worker_sids[worker_id] = sid
            # Also ensure the worker exists in the registry
            if worker_id in workers:
                workers[worker_id]["last_seen"] = time.time()
        print(f"[SID] Worker {worker_id} identified with SID {sid}")
        # Acknowledge so the worker knows it's registered correctly
        emit("identify_ack", {"worker_id": worker_id, "sid": sid})
        broadcast_state()


@socketio.on("worker_heartbeat")
def handle_worker_heartbeat(data):
    """Real-time heartbeat from worker agent (also stores SID if missing)."""
    worker_id = data.get("id")
    sid = request.sid
    if worker_id in workers:
        with lock:
            workers[worker_id].update({
                "cpu": data.get("cpu", 0),
                "ram": data.get("ram", 0),
                "status": data.get("status", workers[worker_id]["status"]),
                "last_seen": time.time(),
            })
            # Store/update SID on every heartbeat as a fallback
            worker_sids[worker_id] = sid
        broadcast_state()


@socketio.on("worker_status_change")
def handle_status_change(data):
    """Worker reports status change (e.g., paused by Guardian)."""
    worker_id = data.get("id")
    new_status = data.get("status")
    if worker_id in workers and new_status in ("idle", "busy", "paused"):
        with lock:
            workers[worker_id]["status"] = new_status
            workers[worker_id]["last_seen"] = time.time()
            # Also refresh SID on status change
            worker_sids[worker_id] = request.sid
        broadcast_state()


# ──────────────────────────────────────────────
# Entry Point
# ──────────────────────────────────────────────

if __name__ == "__main__":
    # Start health monitor
    monitor = threading.Thread(target=health_monitor, daemon=True)
    monitor.start()

    print("\n" + "=" * 55)
    print("  ⚡ NexusCompute Master Server (v2: Docker + Security)")
    print("  🌐 Dashboard: http://localhost:5000")
    print("  📡 Workers connect to: http://<YOUR_IP>:5000")
    print("  🛡️  Security Scanner: ACTIVE")
    print("  📊 Parameter Server: ACTIVE")
    print("  🐳 Docker Image: " + DOCKER_IMAGE)
    print("=" * 55 + "\n")

    import logging
    log = logging.getLogger('werkzeug')
    log.setLevel(logging.ERROR)
    
    socketio.run(app, host="0.0.0.0", port=5000, debug=False, use_reloader=False)

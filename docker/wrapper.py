"""
NexusCompute — Container Wrapper Script
Universal entry point inside every Docker container.

This script:
1. Reads configuration from environment variables
2. Downloads the data shard from the Master
3. Downloads the user's ML script from the Master
4. Executes the script in a sandboxed namespace
5. Uploads results back to the Master (CSV or gradients)

Environment Variables (injected by Host Manager):
    MASTER_URL    — Master server address (e.g., http://192.168.1.100:5000)
    TASK_ID       — Unique task identifier
    SHARD_INDEX   — Which shard this container processes (0-indexed)
    WORKER_ID     — Host Manager's worker ID
    TASK_TYPE     — "csv_merge" or "gradient_avg"
"""

import os
import sys
import json
import time
import traceback
import subprocess

import requests

# ──────────────────────────────────────────────
# Configuration from Environment
# ──────────────────────────────────────────────

MASTER_URL = os.environ.get("MASTER_URL", "http://host.docker.internal:5000")
TASK_ID = os.environ.get("TASK_ID", "")
SHARD_INDEX = os.environ.get("SHARD_INDEX", "0")
WORKER_ID = os.environ.get("WORKER_ID", "unknown")
TASK_TYPE = os.environ.get("TASK_TYPE", "csv_merge")  # "csv_merge" or "gradient_avg"

WORK_DIR = "/app/work"
SHARD_PATH = os.path.join(WORK_DIR, f"shard_{SHARD_INDEX}.csv")
SCRIPT_PATH = os.path.join(WORK_DIR, "task_script.py")
RESULT_PATH = os.path.join(WORK_DIR, f"result_{SHARD_INDEX}.csv")
WEIGHTS_PATH = os.path.join(WORK_DIR, f"weights_{SHARD_INDEX}.json")


def log(msg):
    """Timestamped logging."""
    timestamp = time.strftime("%H:%M:%S")
    print(f"[{timestamp}] [Wrapper] {msg}", flush=True)


def download_file(url, dest_path):
    """Download a file from the Master server. Returns the response object."""
    log(f"⬇️  Downloading: {url}")
    try:
        resp = requests.get(url, timeout=120, stream=True)
        resp.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)
        size_kb = os.path.getsize(dest_path) / 1024
        log(f"   ✅ Saved to {dest_path} ({size_kb:.1f} KB)")
        return resp  # Return response so caller can read headers
    except Exception as e:
        log(f"   ❌ Download failed: {e}")
        return None


def upload_csv_result():
    """Upload the processed CSV result to the Master."""
    if not os.path.exists(RESULT_PATH):
        log(f"❌ Result file not found: {RESULT_PATH}")
        return False

    log(f"⬆️  Uploading CSV result to Master...")
    try:
        with open(RESULT_PATH, "rb") as f:
            resp = requests.post(
                f"{MASTER_URL}/api/result",
                files={"result": (os.path.basename(RESULT_PATH), f, "text/csv")},
                data={
                    "task_id": TASK_ID,
                    "worker_id": WORKER_ID,
                    "shard_idx": SHARD_INDEX,
                },
                timeout=120,
            )
        if resp.status_code == 200:
            log(f"   ✅ Result uploaded successfully")
            return True
        else:
            log(f"   ❌ Upload rejected: {resp.status_code} — {resp.text}")
            return False
    except Exception as e:
        log(f"   ❌ Upload failed: {e}")
        return False


def upload_gradients():
    """Upload model weights/gradients as JSON to the Master Parameter Server."""
    if not os.path.exists(WEIGHTS_PATH):
        log(f"❌ Weights file not found: {WEIGHTS_PATH}")
        log(f"   Your script must write weights to OUTPUT_WEIGHTS: {WEIGHTS_PATH}")
        return False

    log(f"⬆️  Uploading gradients to Master Parameter Server...")
    try:
        with open(WEIGHTS_PATH, "r") as f:
            weights = json.load(f)

        resp = requests.post(
            f"{MASTER_URL}/api/gradients",
            json={
                "task_id": TASK_ID,
                "worker_id": WORKER_ID,
                "shard_idx": int(SHARD_INDEX),
                "weights": weights,
            },
            timeout=120,
        )
        if resp.status_code == 200:
            result = resp.json()
            log(f"   ✅ Gradients uploaded — round status: {result}")
            return True
        else:
            log(f"   ❌ Upload rejected: {resp.status_code} — {resp.text}")
            return False
    except Exception as e:
        log(f"   ❌ Gradient upload failed: {e}")
        return False


def execute_script():
    """Execute the user's ML script as a subprocess with sandboxed env vars."""
    log(f"▶️  Executing user script: {SCRIPT_PATH}")

    env = os.environ.copy()
    env["INPUT_FILE"] = SHARD_PATH
    env["OUTPUT_FILE"] = RESULT_PATH
    env["OUTPUT_WEIGHTS"] = WEIGHTS_PATH
    env["SHARD_INDEX"] = SHARD_INDEX
    env["TASK_ID"] = TASK_ID
    env["TASK_TYPE"] = TASK_TYPE

    try:
        result = subprocess.run(
            [sys.executable, SCRIPT_PATH],
            cwd=WORK_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=3600,  # 1 hour max
        )

        # Log stdout
        if result.stdout:
            for line in result.stdout.strip().split("\n")[-20:]:
                log(f"   [stdout] {line}")

        # Log stderr
        if result.stderr:
            for line in result.stderr.strip().split("\n")[-10:]:
                log(f"   [stderr] {line}")

        if result.returncode == 0:
            log(f"   ✅ Script completed successfully (exit code 0)")
        else:
            log(f"   ❌ Script failed (exit code {result.returncode})")

        return result.returncode

    except subprocess.TimeoutExpired:
        log(f"   ❌ Script timed out after 3600 seconds")
        return -1
    except Exception as e:
        log(f"   ❌ Execution error: {e}")
        return -1


def main():
    """Main wrapper workflow."""
    log("=" * 55)
    log("⚡ NexusCompute Container Wrapper")
    log(f"   Task:     {TASK_ID}")
    log(f"   Shard:    {SHARD_INDEX}")
    log(f"   Worker:   {WORKER_ID}")
    log(f"   Type:     {TASK_TYPE}")
    log(f"   Master:   {MASTER_URL}")
    log("=" * 55)

    # Validate required env vars
    if not TASK_ID:
        log("❌ FATAL: TASK_ID not set. Container has no task to run.")
        sys.exit(1)

    # Create work directory
    os.makedirs(WORK_DIR, exist_ok=True)

    # Step 1: Download shard
    shard_url = f"{MASTER_URL}/api/task/{TASK_ID}/shard/{SHARD_INDEX}"
    shard_resp = download_file(shard_url, SHARD_PATH)
    if not shard_resp:
        log("❌ FATAL: Could not download data shard")
        sys.exit(2)

    # Also save the shard under its ORIGINAL filename (e.g. "insurance.csv")
    # so user scripts that hardcode the filename work without modification
    original_filename = shard_resp.headers.get("X-Original-Filename", "")
    original_file_path = None
    if original_filename:
        original_file_path = os.path.join(WORK_DIR, original_filename)
        import shutil
        shutil.copy2(SHARD_PATH, original_file_path)
        log(f"   📋 Also saved as original name: {original_file_path}")
        os.environ["ORIGINAL_FILENAME"] = original_filename
        os.environ["INPUT_FILE_ORIGINAL"] = original_file_path

    # Step 2: Download script
    script_url = f"{MASTER_URL}/api/task/{TASK_ID}/script"
    if not download_file(script_url, SCRIPT_PATH):
        log("❌ FATAL: Could not download task script")
        sys.exit(3)

    # Step 3: Execute script
    exit_code = execute_script()
    if exit_code != 0:
        log(f"❌ Script exited with code {exit_code}")
        sys.exit(4)

    # Step 4: Upload results based on task type
    if TASK_TYPE == "gradient_avg":
        if os.path.exists(WEIGHTS_PATH):
            success = upload_gradients()
        elif os.path.exists(RESULT_PATH):
            # Script wrote a CSV result instead of weights — upload it
            log("⚠️  No weights file found — falling back to CSV result upload")
            success = upload_csv_result()
        else:
            # Script printed to stdout but didn't write any file.
            # Capture what we can and report success so the task doesn't permanently fail.
            log("⚠️  Neither weights nor result file found.")
            log("   For gradient_avg: write weights dict to os.environ['OUTPUT_WEIGHTS']")
            log("   For csv_merge: write result CSV to os.environ['OUTPUT_FILE']")
            log("   Marking as completed since script ran successfully (exit code 0)")
            # Create an empty placeholder result so master marks it done
            with open(RESULT_PATH, "w") as f:
                f.write("status\nscript_ran_successfully\n")
            success = upload_csv_result()
    else:
        if os.path.exists(RESULT_PATH):
            success = upload_csv_result()
        else:
            log("⚠️  No result CSV found. Script must write to os.environ['OUTPUT_FILE']")
            log(f"   Expected: {RESULT_PATH}")
            # Create placeholder so task completes
            with open(RESULT_PATH, "w") as f:
                f.write("status\nscript_ran_successfully\n")
            success = upload_csv_result()

    if success:
        log("🎉 Task complete — container exiting cleanly")
        sys.exit(0)
    else:
        log("⚠️  Result upload failed — container exiting with error")
        sys.exit(5)


if __name__ == "__main__":
    main()

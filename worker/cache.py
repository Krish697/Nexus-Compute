"""
NexusCompute — Offline Cache Module
Stores processed results locally when the Master server is unreachable.
Automatically syncs cached results when connectivity is restored.
"""

import os
import json
import time
import logging
import requests

logging.basicConfig(level=logging.INFO, format="[Cache] %(message)s")
log = logging.getLogger("cache")

CACHE_FILE = "local_cache.json"


class OfflineCache:
    """
    Manages local storage of unsynced task results.

    Structure of local_cache.json:
    {
        "pending": [
            {
                "task_id": "abc123",
                "worker_id": "w1",
                "shard_idx": 0,
                "result_path": "path/to/result.csv",
                "cached_at": "2026-03-22T00:00:00",
                "synced": false
            }
        ]
    }
    """

    def __init__(self, cache_path=None):
        self.cache_path = cache_path or CACHE_FILE
        self._ensure_cache_file()

    def _ensure_cache_file(self):
        """Create cache file if it doesn't exist."""
        if not os.path.exists(self.cache_path):
            self._write_cache({"pending": []})

    def _read_cache(self):
        """Read the cache file."""
        try:
            with open(self.cache_path, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, FileNotFoundError):
            return {"pending": []}

    def _write_cache(self, data):
        """Write to the cache file."""
        with open(self.cache_path, "w") as f:
            json.dump(data, f, indent=2)

    def save_result(self, task_id, worker_id, shard_idx, result_path):
        """
        Save a result entry to the local cache.
        Called when the Master server is unreachable.
        """
        cache = self._read_cache()
        entry = {
            "task_id": task_id,
            "worker_id": worker_id,
            "shard_idx": shard_idx,
            "result_path": result_path,
            "cached_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "synced": False,
        }
        cache["pending"].append(entry)
        self._write_cache(cache)
        log.info(f"💾 Cached result: task={task_id}, shard={shard_idx}")
        return entry

    def get_pending(self):
        """Return all un-synced results."""
        cache = self._read_cache()
        return [e for e in cache["pending"] if not e.get("synced", False)]

    def mark_synced(self, task_id, shard_idx):
        """Mark a specific cached result as synced."""
        cache = self._read_cache()
        for entry in cache["pending"]:
            if entry["task_id"] == task_id and entry["shard_idx"] == shard_idx:
                entry["synced"] = True
        # Clean up synced entries
        cache["pending"] = [e for e in cache["pending"] if not e.get("synced", False)]
        self._write_cache(cache)
        log.info(f"✅ Marked synced: task={task_id}, shard={shard_idx}")

    def sync_all(self, master_url):
        """
        Attempt to upload all pending cached results to the Master.
        Called when network connectivity is restored.

        Returns: (success_count, fail_count)
        """
        pending = self.get_pending()
        if not pending:
            log.info("No pending results to sync")
            return 0, 0

        log.info(f"🔄 Syncing {len(pending)} cached results to {master_url}")
        success = 0
        fail = 0

        for entry in pending:
            result_path = entry["result_path"]
            if not os.path.exists(result_path):
                log.warning(f"Result file missing: {result_path}")
                self.mark_synced(entry["task_id"], entry["shard_idx"])
                fail += 1
                continue

            try:
                with open(result_path, "rb") as f:
                    files = {"result": (os.path.basename(result_path), f, "text/csv")}
                    data = {
                        "task_id": entry["task_id"],
                        "worker_id": entry["worker_id"],
                        "shard_idx": str(entry["shard_idx"]),
                    }
                    resp = requests.post(
                        f"{master_url}/api/result",
                        files=files,
                        data=data,
                        timeout=30,
                    )

                if resp.status_code == 200:
                    self.mark_synced(entry["task_id"], entry["shard_idx"])
                    success += 1
                    log.info(f"✅ Synced: task={entry['task_id']}, shard={entry['shard_idx']}")
                else:
                    fail += 1
                    log.warning(f"Server rejected: {resp.status_code} — {resp.text}")

            except requests.ConnectionError:
                log.warning("Still offline — aborting sync")
                return success, fail + len(pending) - success
            except Exception as e:
                fail += 1
                log.error(f"Sync error: {e}")

        return success, fail

    def get_stats(self):
        """Return cache statistics."""
        cache = self._read_cache()
        pending = [e for e in cache["pending"] if not e.get("synced", False)]
        return {
            "total_cached": len(cache["pending"]),
            "pending_sync": len(pending),
            "cache_file": self.cache_path,
        }

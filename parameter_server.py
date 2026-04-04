"""
NexusCompute — Parameter Server
Federated gradient/weight averaging for distributed ML training.

Instead of merging CSV files, this module collects model weights (gradients)
from each worker container and computes the global average:

    W_avg = Σ W_i / N

Supports multiple training rounds (epochs).
"""

import threading
import logging
import time
from collections import defaultdict

logging.basicConfig(level=logging.INFO, format="[ParamServer] %(message)s")
log = logging.getLogger("parameter_server")


class GradientStore:
    """
    Thread-safe storage for incoming ML model gradients/weights per task.

    Each task can run multiple rounds. Workers submit their local weights
    after training on their shard. Once all expected workers have reported,
    the server averages the weights and makes them available for the next round.

    Structure:
    {
        task_id: {
            "expected_workers": int,
            "max_rounds": int,
            "current_round": int,
            "rounds": {
                round_num: {
                    worker_id: { "layer_name": [weights], ... },
                    ...
                }
            },
            "global_weights": {
                round_num: { "layer_name": [averaged_weights], ... },
                ...
            },
            "status": "waiting" | "averaging" | "completed",
            "created_at": float,
        }
    }
    """

    def __init__(self):
        self._store = {}
        self._lock = threading.Lock()

    def init_task(self, task_id, expected_workers, max_rounds=10):
        """
        Initialize gradient storage for a new task.

        Args:
            task_id: Unique task identifier
            expected_workers: Number of workers that will submit gradients
            max_rounds: Maximum number of training rounds (epochs)
        """
        with self._lock:
            self._store[task_id] = {
                "expected_workers": expected_workers,
                "max_rounds": max_rounds,
                "current_round": 0,
                "rounds": defaultdict(dict),
                "global_weights": {},
                "status": "waiting",
                "created_at": time.time(),
            }
        log.info(
            f"📊 Initialized task {task_id}: "
            f"{expected_workers} workers, {max_rounds} rounds"
        )

    def receive_gradient(self, task_id, worker_id, weights_dict, round_num=None):
        """
        Store a worker's weight submission for a specific round.

        Args:
            task_id: Task identifier
            worker_id: Worker that submitted
            weights_dict: Dict of { "layer_name": [weight_values], ... }
            round_num: Training round (defaults to current_round)

        Returns:
            dict with status info:
            {
                "stored": bool,
                "round": int,
                "received": int (how many workers have reported this round),
                "expected": int,
                "complete": bool (all workers reported?),
            }
        """
        with self._lock:
            if task_id not in self._store:
                log.warning(f"Task {task_id} not initialized")
                return {"stored": False, "error": "Task not initialized"}

            task = self._store[task_id]
            if round_num is None:
                round_num = task["current_round"]

            # Store this worker's weights
            task["rounds"][round_num][worker_id] = weights_dict
            received = len(task["rounds"][round_num])
            expected = task["expected_workers"]

            log.info(
                f"📥 Task {task_id} round {round_num}: "
                f"received from {worker_id} "
                f"({received}/{expected})"
            )

            result = {
                "stored":        True,
                "round":         round_num,
                "received":      received,
                "expected":      expected,
                "complete":      received >= expected,
                "round_complete": received >= expected,   # round just finished
                "all_done":      False,   # filled in after averaging below
            }

            # If all workers reported, trigger averaging
            if received >= expected:
                self._average_round(task_id, round_num)
                task = self._store[task_id]   # re-read after averaging
                result["all_done"] = (task["status"] == "completed")

            return result

    def _average_round(self, task_id, round_num):
        """
        Compute W_avg = Σ W_i / N for a completed round.
        Must be called while holding self._lock.
        """
        task = self._store[task_id]
        task["status"] = "averaging"

        worker_weights = task["rounds"][round_num]
        n_workers = len(worker_weights)

        if n_workers == 0:
            log.warning(f"No weights to average for task {task_id} round {round_num}")
            return

        # Collect all layer names from the first worker
        first_worker_weights = next(iter(worker_weights.values()))
        layer_names = list(first_worker_weights.keys())

        averaged = {}
        for layer in layer_names:
            # Gather this layer's weights from all workers
            all_layer_weights = []
            for wid, weights in worker_weights.items():
                if layer in weights:
                    all_layer_weights.append(weights[layer])

            if not all_layer_weights:
                continue

            # Average: W_avg = Σ W_i / N
            # Weights are lists of numbers — element-wise average
            averaged[layer] = self._elementwise_average(all_layer_weights)

        task["global_weights"][round_num] = averaged
        task["current_round"] = round_num + 1

        # Check if training is complete
        if task["current_round"] >= task["max_rounds"]:
            task["status"] = "completed"
            log.info(
                f"✅ Task {task_id} COMPLETED — "
                f"all {task['max_rounds']} rounds averaged"
            )
        else:
            task["status"] = "waiting"
            log.info(
                f"📊 Task {task_id} round {round_num} averaged — "
                f"advancing to round {task['current_round']}"
            )

    def _elementwise_average(self, weight_lists):
        """
        Average a list of weight arrays element-wise.
        Each weight array can be a flat list or nested list (for 2D weights).

        Args:
            weight_lists: List of weight arrays from different workers

        Returns:
            Averaged weight array (same shape as input)
        """
        n = len(weight_lists)
        if n == 0:
            return []
        if n == 1:
            return weight_lists[0]

        # Handle flat lists
        if isinstance(weight_lists[0], (int, float)):
            return sum(weight_lists) / n

        if not isinstance(weight_lists[0], list):
            return weight_lists[0]

        # Check if nested (2D weights like a matrix)
        if weight_lists[0] and isinstance(weight_lists[0][0], list):
            # 2D: average each sub-list
            result = []
            for row_idx in range(len(weight_lists[0])):
                row_values = [w[row_idx] for w in weight_lists if row_idx < len(w)]
                result.append(self._elementwise_average(row_values))
            return result
        else:
            # 1D: simple element-wise average
            length = len(weight_lists[0])
            result = [0.0] * length
            for w in weight_lists:
                for i in range(min(length, len(w))):
                    result[i] += w[i]
            return [x / n for x in result]

    def get_global_weights(self, task_id, round_num=None):
        """
        Get the averaged global weights for a task.

        Args:
            task_id: Task identifier
            round_num: Specific round (defaults to latest completed round)

        Returns:
            dict with global weights and status info
        """
        with self._lock:
            if task_id not in self._store:
                return {"error": "Task not found"}

            task = self._store[task_id]

            if round_num is None:
                # Get the latest completed round
                round_num = task["current_round"] - 1

            if round_num < 0 or round_num not in task["global_weights"]:
                return {
                    "error": "No averaged weights available yet",
                    "current_round": task["current_round"],
                    "status": task["status"],
                }

            return {
                "task_id": task_id,
                "round": round_num,
                "current_round": task["current_round"],
                "max_rounds": task["max_rounds"],
                "status": task["status"],
                "weights": task["global_weights"][round_num],
            }

    def get_task_status(self, task_id):
        """Get the gradient training status for a task."""
        with self._lock:
            if task_id not in self._store:
                return {"error": "Task not found"}

            task = self._store[task_id]
            return {
                "task_id": task_id,
                "status": task["status"],
                "current_round": task["current_round"],
                "max_rounds": task["max_rounds"],
                "expected_workers": task["expected_workers"],
                "rounds_completed": len(task["global_weights"]),
                "current_round_received": len(
                    task["rounds"].get(task["current_round"], {})
                ),
            }

    def get_all_statuses(self):
        """Get status summary for all gradient tasks."""
        with self._lock:
            return {
                tid: {
                    "status": t["status"],
                    "current_round": t["current_round"],
                    "max_rounds": t["max_rounds"],
                    "expected_workers": t["expected_workers"],
                    "rounds_completed": len(t["global_weights"]),
                }
                for tid, t in self._store.items()
            }

    def cleanup_task(self, task_id):
        """Remove a task's gradient data from memory."""
        with self._lock:
            if task_id in self._store:
                del self._store[task_id]
                log.info(f"🗑️  Cleaned up gradient data for task {task_id}")


# ──────────────────────────────────────────────
# Module-level singleton
# ──────────────────────────────────────────────

gradient_store = GradientStore()

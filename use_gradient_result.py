"""
NexusCompute — How to Use Your Gradient Averaging Result
=========================================================

After a gradient_avg task completes, you download a JSON file like:
    nexus_result_TASKID.json

This file contains the averaged model weights from all workers.
Use this script to load those weights and make predictions on NEW data.

Usage:
    1. Download the weights JSON from the NexusCompute dashboard
    2. Edit the path in WEIGHTS_FILE below
    3. Run: python use_gradient_result.py
"""

import json
import numpy as np

# ── 1. Point to your downloaded weights file ──
WEIGHTS_FILE = "nexus_result_23a3e95b.json"   # ← change this to your file name

# ── 2. Load the averaged model weights ──
with open(WEIGHTS_FILE, "r") as f:
    result = json.load(f)

# The JSON structure from gradient averaging:
# {
#   "task_id": "...",
#   "round": 0,
#   "status": "completed",
#   "weights": {               ← this is the averaged model from all workers
#       "coefficients": { "age": ..., "income": ..., ... },
#       "intercept": ...,
#       "r2_score": ...,
#       "feature_names": [...],
#       "scaler_mean": [...],
#       "scaler_std": [...]
#   }
# }

weights = result.get("weights", result)  # handle both wrapped and unwrapped format

# Extract model parameters
coefficients  = weights["coefficients"]   # dict: feature_name → weight
intercept     = weights["intercept"]
feature_names = weights["feature_names"]
scaler_mean   = weights.get("scaler_mean")
scaler_std    = weights.get("scaler_std")

print("=" * 55)
print("  📐 NexusCompute Federated Model — Loaded")
print("=" * 55)
print(f"  R² Score  : {weights.get('local_r2', weights.get('r2_score', 'N/A'))}")
print(f"  Intercept : {intercept:.4f}")
print(f"  Features  : {feature_names}")
print()
print("  Feature Coefficients (averaged across all workers):")
for fname in feature_names:
    print(f"    {fname:25s}: {coefficients[fname]:+.4f}")
print()


def predict(input_data: dict) -> float:
    """
    Make a prediction using the averaged NexusCompute model.

    Args:
        input_data: dict with keys matching feature_names
                    e.g. {"age": 35, "income": 65000, "education_years": 14, "work_hours_per_week": 40}

    Returns:
        Predicted purchase_amount (float)
    """
    # Build the feature vector in the correct order
    x = np.array([input_data[f] for f in feature_names], dtype=float)

    # Apply the same StandardScaler normalization used during training
    if scaler_mean and scaler_std:
        x = (x - np.array(scaler_mean)) / np.array(scaler_std)

    # Linear prediction: y = W·x + b
    coef_vec = np.array([coefficients[f] for f in feature_names])
    prediction = float(np.dot(coef_vec, x) + intercept)
    return prediction


# ── 3. Example predictions ──
test_cases = [
    {"age": 25, "income": 35000, "education_years": 12, "work_hours_per_week": 40},
    {"age": 45, "income": 85000, "education_years": 16, "work_hours_per_week": 45},
    {"age": 60, "income": 120000, "education_years": 20, "work_hours_per_week": 35},
    {"age": 30, "income": 52000, "education_years": 14, "work_hours_per_week": 38},
]

print("  📊 Example Predictions:")
print(f"  {'Age':>5} {'Income':>9} {'Edu':>5} {'Hours':>7} │ {'Predicted Purchase':>20}")
print("  " + "─" * 55)
for tc in test_cases:
    pred = predict(tc)
    print(f"  {tc['age']:>5} {tc['income']:>9,} {tc['education_years']:>5} {tc['work_hours_per_week']:>7} │ ${pred:>18,.2f}")

print()
print("─" * 55)
print("  To predict for your own data, call:")
print("  predict({'age': 28, 'income': 55000, 'education_years': 14, 'work_hours_per_week': 40})")
print("─" * 55)

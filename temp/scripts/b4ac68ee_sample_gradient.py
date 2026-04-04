"""
NexusCompute — Gradient Averaging Sample Script
================================================
Task Type: gradient_avg (Federated Learning)

HOW IT WORKS:
- This same script runs on EACH worker node, on a different shard of the data.
- Each worker trains a Linear Regression model on its local shard.
- Each worker saves its model WEIGHTS (coefficients) to OUTPUT_WEIGHTS.
- The Master Server collects all workers' weights and AVERAGES them together.
- The final result is a globally trained model — without any worker seeing the full dataset.

This is Federated Learning: privacy-preserving distributed ML!

ENV VARS injected by NexusCompute wrapper:
    INPUT_FILE      - path to this worker's CSV shard  (e.g. /app/work/shard_0.csv)
    OUTPUT_WEIGHTS  - path to save model weights JSON  (e.g. /app/work/weights_0.json)
    SHARD_INDEX     - which shard number this worker has
    TASK_ID         - unique task identifier
"""

import os
import json
import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import train_test_split
from sklearn.metrics import mean_squared_error, r2_score

# ── Read paths from NexusCompute environment ──
input_file    = os.environ.get("INPUT_FILE",     "sample_gradient.csv")
output_weights = os.environ.get("OUTPUT_WEIGHTS", "weights.json")
shard_index   = int(os.environ.get("SHARD_INDEX", "0"))

print(f"[Worker Shard {shard_index}] Loading data from: {input_file}")

# ── Load and prepare data ──
df = pd.read_csv(input_file)
print(f"[Worker Shard {shard_index}] Loaded {len(df)} rows, columns: {list(df.columns)}")

feature_cols = ["age", "income", "education_years", "work_hours_per_week"]
target_col   = "purchase_amount"

X = df[feature_cols].values
y = df[target_col].values

# ── Normalize features (important for gradient averaging!) ──
scaler = StandardScaler()
X_scaled = scaler.fit_transform(X)

# ── Train/test split ──
X_train, X_test, y_train, y_test = train_test_split(
    X_scaled, y, test_size=0.2, random_state=42 + shard_index
)

# ── Train local model ──
model = LinearRegression()
model.fit(X_train, y_train)

# ── Evaluate ──
y_pred = model.predict(X_test)
rmse   = float(np.sqrt(mean_squared_error(y_test, y_pred)))
r2     = float(r2_score(y_test, y_pred))

print(f"[Worker Shard {shard_index}] Local Model Performance:")
print(f"  R² Score : {r2:.4f}")
print(f"  RMSE     : {rmse:.2f}")
print(f"  Intercept: {model.intercept_:.4f}")
for name, coef in zip(feature_cols, model.coef_):
    print(f"  {name:25s}: {coef:.4f}")

# ── Save weights in the NexusCompute gradient format ──
# The Master Server will AVERAGE these across all workers (Federated Averaging)
weights = {
    # Model parameters (these get averaged by the Master)
    "coefficients": dict(zip(feature_cols, model.coef_.tolist())),
    "intercept": float(model.intercept_),

    # Metadata (helps Master weight the average by sample count)
    "n_samples": len(X_train),
    "feature_names": feature_cols,
    "target_name": target_col,

    # Local performance metrics
    "local_r2":   round(r2,   6),
    "local_rmse": round(rmse, 2),
    "shard_index": shard_index,

    # Scaler parameters (so the global model can preprocess new data)
    "scaler_mean": scaler.mean_.tolist(),
    "scaler_std":  scaler.scale_.tolist(),
}

with open(output_weights, "w") as f:
    json.dump(weights, f, indent=2)

print(f"\n[Worker Shard {shard_index}] ✅ Weights saved to: {output_weights}")
print(f"[Worker Shard {shard_index}] Master will now average these with other workers.")

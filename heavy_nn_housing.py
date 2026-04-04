"""
NexusCompute — Heavy Neural Network (Gradient Averaging)
=========================================================
Task Type : gradient_avg
Dataset   : heavy_housing.csv  (120,000 rows, 21 columns)
Target    : house_price (regression)

What this script does per worker:
  1. Loads its CSV shard (~60k rows per laptop in a 2-node setup)
  2. Trains a 4-layer neural network FROM SCRATCH using only numpy
     (no PyTorch/TensorFlow needed — runs in the base container)
  3. Runs 800 training epochs with mini-batch gradient descent
  4. Reports training loss every 50 epochs
  5. Saves weights to OUTPUT_WEIGHTS for the Master to average

Estimated runtime : 3–5 minutes per worker on a modern laptop
Compatible with   : NexusCompute Docker base image (numpy + pandas only)

ENV VARS injected by NexusCompute wrapper:
    INPUT_FILE      - path to this worker's CSV shard
    OUTPUT_WEIGHTS  - path to save model weights JSON
    SHARD_INDEX     - which shard number this worker has
    TASK_ID         - unique task identifier
"""

import os
import json
import time
import math
import numpy as np
import pandas as pd

# ── NexusCompute environment ─────────────────────────────────────────
input_file     = os.environ.get("INPUT_FILE",     "heavy_housing.csv")
output_weights = os.environ.get("OUTPUT_WEIGHTS", "weights.json")
shard_index    = int(os.environ.get("SHARD_INDEX", "0"))
task_id        = os.environ.get("TASK_ID",        "local_test")

print(f"╔══════════════════════════════════════════════════════╗")
print(f"║  NexusCompute Heavy Neural Network Trainer           ║")
print(f"║  Shard: {shard_index:<3}  Task: {task_id[:20]:<20}          ║")
print(f"╚══════════════════════════════════════════════════════╝")
print()

start_total = time.time()

# ── Load data ────────────────────────────────────────────────────────
print(f"[{shard_index}] ⬇  Loading data from: {input_file}")
for enc in ("utf-8", "utf-8-sig", "latin-1", "cp1252"):
    try:
        df = pd.read_csv(input_file, encoding=enc)
        break
    except UnicodeDecodeError:
        continue

print(f"[{shard_index}] ✅ Loaded {len(df):,} rows × {len(df.columns)} columns")

# ── Feature engineering ──────────────────────────────────────────────
print(f"[{shard_index}] 🔧 Engineering features...")

# One-hot encode neighborhood
df = pd.get_dummies(df, columns=["neighborhood"], prefix="neigh", drop_first=False)

feature_cols = [
    "sqft", "bedrooms", "bathrooms", "age_years", "garage_spaces",
    "floors", "has_pool", "school_rating", "crime_index",
    "distance_to_work_km", "distance_to_shops_km",
    "renovated", "has_basement", "lot_size_sqft", "tax_rate_pct",
    "mortgage_rate", "hoa_monthly", "year_built", "condition_score",
] + [c for c in df.columns if c.startswith("neigh_")]

# Add interaction features (increases compute load meaningfully)
df["sqft_per_room"]   = df["sqft"] / (df["bedrooms"] + df["bathrooms"] + 1)
df["age_condition"]   = df["age_years"] * df["condition_score"]
df["value_density"]   = df["sqft"] / (df["lot_size_sqft"] + 1)
df["crime_school"]    = df["crime_index"] * df["school_rating"]
feature_cols += ["sqft_per_room", "age_condition", "value_density", "crime_school"]

feature_cols = [c for c in feature_cols if c in df.columns]

X_raw = df[feature_cols].fillna(0).values.astype(np.float64)
y_raw = df["house_price"].values.astype(np.float64)

print(f"[{shard_index}] 📐 Feature matrix: {X_raw.shape[0]:,} × {X_raw.shape[1]}")

# ── Normalize ────────────────────────────────────────────────────────
feat_mean = X_raw.mean(axis=0)
feat_std  = X_raw.std(axis=0) + 1e-8
X = (X_raw - feat_mean) / feat_std

y_mean = y_raw.mean()
y_std  = y_raw.std() + 1e-8
y = (y_raw - y_mean) / y_std          # normalise target too

# ── Train / validation split (80/20) ────────────────────────────────
np.random.seed(42 + shard_index)
idx = np.random.permutation(len(X))
split = int(0.8 * len(X))
X_train, X_val = X[idx[:split]], X[idx[split:]]
y_train, y_val = y[idx[:split]], y[idx[split:]]

n_samples, n_features = X_train.shape
print(f"[{shard_index}] 🏋  Train: {n_samples:,}  Val: {len(X_val):,}")

# ── Neural Network definition ─────────────────────────────────────────
# Architecture: n_features → 256 → 128 → 64 → 32 → 1
# Activation: LeakyReLU (avoids dying-ReLU problem)
ALPHA   = 0.01   # LeakyReLU slope
LAYERS  = [n_features, 256, 128, 64, 32, 1]
EPOCHS  = 800
LR      = 5e-4
BATCH   = 512
L2      = 1e-4   # L2 regularisation

def he_init(fan_in, fan_out):
    """He initialisation — correct for ReLU-family activations."""
    return np.random.randn(fan_in, fan_out) * math.sqrt(2.0 / fan_in)

def leaky_relu(z):    return np.where(z > 0, z, ALPHA * z)
def leaky_relu_d(z):  return np.where(z > 0, 1.0, ALPHA)

# Initialise weights and biases
print(f"[{shard_index}] 🧠 Building network: {' → '.join(str(l) for l in LAYERS)}")
np.random.seed(7 + shard_index)
W = [he_init(LAYERS[i], LAYERS[i+1]) for i in range(len(LAYERS)-1)]
b = [np.zeros((1, LAYERS[i+1]))      for i in range(len(LAYERS)-1)]

# Adam optimiser state
mW = [np.zeros_like(w) for w in W]
vW = [np.zeros_like(w) for w in W]
mb = [np.zeros_like(bi) for bi in b]
vb = [np.zeros_like(bi) for bi in b]
beta1, beta2, eps_adam = 0.9, 0.999, 1e-8

def forward(X_batch):
    """Forward pass — returns list of (Z, A) per layer."""
    cache = []
    A = X_batch
    for i, (wi, bi_) in enumerate(zip(W, b)):
        Z = A @ wi + bi_
        A = leaky_relu(Z) if i < len(W)-1 else Z   # linear output layer
        cache.append((A if i < len(W)-1 else None, Z, A))
    return cache, cache[-1][2]   # all activations, final prediction

def backward(X_batch, y_batch, cache, t):
    """Backprop + Adam update. Returns MSE loss."""
    n  = X_batch.shape[0]
    y_ = y_batch.reshape(-1, 1)

    # Output layer delta (MSE loss)
    dA = (cache[-1][2] - y_) / n

    # Backprop through layers
    grads_W, grads_b = [], []
    A_prev = X_batch
    for i in reversed(range(len(W))):
        Z  = cache[i][1]
        dZ = dA * (1.0 if i == len(W)-1 else leaky_relu_d(Z))
        A_in = cache[i-1][2] if i > 0 else A_prev  # previous activation
        dW = A_in.T @ dZ + L2 * W[i]
        db_ = dZ.sum(axis=0, keepdims=True)
        dA = dZ @ W[i].T
        grads_W.insert(0, dW)
        grads_b.insert(0, db_)

    # Adam updates
    for i in range(len(W)):
        mW[i] = beta1*mW[i] + (1-beta1)*grads_W[i]
        vW[i] = beta2*vW[i] + (1-beta2)*(grads_W[i]**2)
        mb[i] = beta1*mb[i] + (1-beta1)*grads_b[i]
        vb[i] = beta2*vb[i] + (1-beta2)*(grads_b[i]**2)
        mW_hat = mW[i]/(1-beta1**t)
        vW_hat = vW[i]/(1-beta2**t)
        mb_hat = mb[i]/(1-beta1**t)
        vb_hat = vb[i]/(1-beta2**t)
        W[i] -= LR * mW_hat / (np.sqrt(vW_hat)+eps_adam)
        b[i] -= LR * mb_hat / (np.sqrt(vb_hat)+eps_adam)

    mse = float(np.mean((cache[-1][2] - y_)**2))
    return mse

def compute_val_loss():
    _, pred = forward(X_val)
    return float(np.mean((pred.flatten() - y_val)**2))

def rmse_usd(mse_norm):
    """Convert normalised MSE → USD RMSE."""
    return math.sqrt(mse_norm) * y_std

# ── Training loop ─────────────────────────────────────────────────────
print(f"\n[{shard_index}] 🚀 Training for {EPOCHS} epochs "
      f"(batch={BATCH}, lr={LR}, L2={L2})")
print(f"[{shard_index}] {'Epoch':<7} {'Train MSE':<14} {'Val RMSE $':<14} {'Time'}")
print(f"[{shard_index}] " + "─"*50)

t_global   = 0   # Adam step counter
best_val   = float("inf")
train_hist = []

for epoch in range(1, EPOCHS + 1):
    # Shuffle mini-batches
    perm = np.random.permutation(n_samples)
    X_shuf, y_shuf = X_train[perm], y_train[perm]

    epoch_loss = 0.0
    n_batches  = 0
    for start in range(0, n_samples, BATCH):
        Xb = X_shuf[start:start+BATCH]
        yb = y_shuf[start:start+BATCH]
        t_global += 1
        cache, _ = forward(Xb)
        loss      = backward(Xb, yb, cache, t_global)
        epoch_loss += loss
        n_batches  += 1

    train_mse  = epoch_loss / n_batches
    train_hist.append(train_mse)

    if epoch % 50 == 0 or epoch == 1 or epoch == EPOCHS:
        val_mse = compute_val_loss()
        elapsed = time.time() - start_total
        rmse_usd_val = rmse_usd(val_mse)
        best_val = min(best_val, val_mse)
        print(f"[{shard_index}] {epoch:<7} {train_mse:<14.6f} "
              f"${rmse_usd_val:<13,.0f} {elapsed:5.0f}s")

# ── Final evaluation ──────────────────────────────────────────────────
print(f"\n[{shard_index}] 📊 Final evaluation on validation set...")
_, val_pred_norm = forward(X_val)
val_pred_usd  = val_pred_norm.flatten() * y_std + y_mean
val_true_usd  = y_val * y_std + y_mean

val_rmse_usd  = float(np.sqrt(np.mean((val_pred_usd - val_true_usd)**2)))
val_mae_usd   = float(np.mean(np.abs(val_pred_usd - val_true_usd)))
ss_res        = np.sum((val_true_usd - val_pred_usd)**2)
ss_tot        = np.sum((val_true_usd - val_true_usd.mean())**2)
r2            = float(1 - ss_res/ss_tot)

total_time    = time.time() - start_total

print(f"[{shard_index}] ✅ Training complete in {total_time:.1f}s")
print(f"[{shard_index}]    Val R²   : {r2:.4f}")
print(f"[{shard_index}]    Val RMSE : ${val_rmse_usd:,.0f}")
print(f"[{shard_index}]    Val MAE  : ${val_mae_usd:,.0f}")

# ── Save weights for federated averaging ─────────────────────────────
print(f"\n[{shard_index}] 💾 Saving weights to: {output_weights}")

weights_payload = {
    # Network layers (Master will average these across all workers)
    "layers": LAYERS,
    "W": [w.tolist() for w in W],
    "b": [bi.tolist() for bi in b],

    # Sample count for weighted averaging
    "n_samples":   n_samples,
    "n_features":  n_features,
    "feature_names": feature_cols,
    "target_name": "house_price",

    # Normalisation params (needed to reconstruct predictions)
    "feat_mean": feat_mean.tolist(),
    "feat_std":  feat_std.tolist(),
    "y_mean":    float(y_mean),
    "y_std":     float(y_std),

    # Performance on this shard
    "local_r2":        round(r2, 6),
    "local_rmse_usd":  round(val_rmse_usd, 2),
    "local_mae_usd":   round(val_mae_usd, 2),
    "train_epochs":    EPOCHS,
    "train_time_s":    round(total_time, 1),
    "shard_index":     shard_index,
    "task_id":         task_id,
    "final_train_mse": round(train_hist[-1], 8),
}

with open(output_weights, "w") as f:
    json.dump(weights_payload, f, indent=2)

print(f"[{shard_index}] ✅ Weights saved ({os.path.getsize(output_weights)/1024:.0f} KB)")
print(f"[{shard_index}] Master will now average with other workers' weights (Federated Averaging).")

import os
import json
import pandas as pd
import seaborn as sns
import sklearn
from sklearn.model_selection import train_test_split
from sklearn.linear_model import LinearRegression

# ── NexusCompute: read input from wrapper env vars ──
input_file = os.environ.get("INPUT_FILE", "insurance.csv")
output_file = os.environ.get("OUTPUT_FILE", "result.csv")
output_weights = os.environ.get("OUTPUT_WEIGHTS", "weights.json")

insurance_data = pd.read_csv(input_file)

X = insurance_data.drop(columns=["charges", "region"])
y = insurance_data["charges"]

X["sex"] = X["sex"].map({"female": 1, "male": 0})
X["smoker"] = X["smoker"].map({"yes": 1, "no": 0})

X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.33, random_state=42)

model = LinearRegression()
model.fit(X_train, y_train)
pred_values = model.predict(X_test)
print(pred_values)

# ── NexusCompute: save predictions as CSV result ──
results_df = pd.DataFrame({
    "prediction": pred_values,
    "actual": y_test.values
})
results_df.to_csv(output_file, index=False)
print(f"[NexusCompute] Predictions saved to {output_file}")

# ── NexusCompute: save model weights (for gradient_avg task type) ──
weights = {
    "coefficients": model.coef_.tolist(),
    "intercept": float(model.intercept_),
    "feature_names": list(X.columns),
    "r2_score": float(model.score(X_test, y_test)),
    "n_samples_trained": len(X_train),
}
with open(output_weights, "w") as f:
    json.dump(weights, f, indent=2)
print(f"[NexusCompute] Model weights saved to {output_weights}")
print(f"[NexusCompute] R2 Score: {weights['r2_score']:.4f}")
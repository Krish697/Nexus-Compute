import os
import json
import pandas as pd
from sklearn.model_selection import train_test_split
from sklearn.linear_model import LinearRegression

# NexusCompute: read input/output paths from wrapper env vars
input_file = os.environ.get("INPUT_FILE", "insurance.csv")
output_file = os.environ.get("OUTPUT_FILE", "result.csv")
output_weights = os.environ.get("OUTPUT_WEIGHTS", "weights.json")

# Load dataset
insurance_data = pd.read_csv(input_file)

# Feature engineering
X = insurance_data.drop(columns=["charges", "region"])
y = insurance_data["charges"]
X["sex"] = X["sex"].map({"female": 1, "male": 0})
X["smoker"] = X["smoker"].map({"yes": 1, "no": 0})

# Train/test split
X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.33, random_state=42)

# Train model
model = LinearRegression()
model.fit(X_train, y_train)
pred_values = model.predict(X_test)

# Save predictions CSV - this is what gets downloaded from the dashboard
results_df = pd.DataFrame({
    "actual_charges": y_test.values,
    "predicted_charges": pred_values,
    "error": y_test.values - pred_values,
})
results_df.to_csv(output_file, index=False)
print(f"Predictions saved to {output_file} ({len(results_df)} rows)")

# Save model coefficients as weights JSON
weights = {
    "model": "LinearRegression",
    "r2_score": round(float(model.score(X_test, y_test)), 6),
    "intercept": float(model.intercept_),
    "coefficients": dict(zip(X.columns.tolist(), model.coef_.tolist())),
    "n_train": len(X_train),
    "n_test": len(X_test),
}
with open(output_weights, "w") as f:
    json.dump(weights, f, indent=2)
print(f"Model weights saved to {output_weights}")
print(f"R2 Score: {weights['r2_score']}")

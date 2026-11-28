"""
Train the AirBreda NO2 model on training_data.csv.

Outputs:
  model.pkl                  linear regression (trained on the train split), loaded by predict.py
  docs/no2_vs_traffic.png    scatter plot for ADR-006

Evaluation: 80/20 random train/test split with a fixed seed, so the split is the same
on every run. With ~28 rows the test set is only ~6 rows, so the test numbers are a
rough indication, not a reliable measurement. The baseline is always predicting the
average NO2 of the training rows; the model is only useful if it beats that on the test set.
"""

import os

import joblib
import matplotlib.pyplot as plt
import pandas as pd
import sklearn
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, r2_score
from sklearn.model_selection import train_test_split

FEATURES = ["total_intensity_veh_per_hr", "hour_of_day"]
TARGET = "no2_ug_m3"

df = pd.read_csv("training_data.csv")
X, y = df[FEATURES], df[TARGET]

X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42)

# ---------- Train and save ----------
model = LinearRegression().fit(X_train, y_train)
joblib.dump(model, "model.pkl")

# ---------- Evaluate ----------
train_pred = model.predict(X_train)
test_pred = model.predict(X_test)
baseline_mae = (y_test - y_train.mean()).abs().mean()

print(f"Rows (train / test)           : {len(X_train)} / {len(X_test)}")
print(f"R² train                      : {r2_score(y_train, train_pred):.3f}")
print(f"R² test                       : {r2_score(y_test, test_pred):.3f}")
print(f"MAE train                     : {mean_absolute_error(y_train, train_pred):.2f} µg/m³")
print(f"MAE test                      : {mean_absolute_error(y_test, test_pred):.2f} µg/m³")
print(f"MAE baseline (always average) : {baseline_mae:.2f} µg/m³ on the test set")
print(f"Coefficient traffic           : {model.coef_[0]:.5f} µg/m³ per vehicle/hour")
print(f"Coefficient hour_of_day       : {model.coef_[1]:.4f} µg/m³ per hour")
print(f"Intercept                     : {model.intercept_:.2f} µg/m³")
print(f"NO2 range in data             : {y.min():.1f} – {y.max():.1f} µg/m³ (mean {y.mean():.1f})")
print(f"scikit-learn version          : {sklearn.__version__}  (pin this in requirements.txt)")

# ---------- Plot ----------
os.makedirs("docs", exist_ok=True)
fig, ax = plt.subplots(figsize=(7, 4.5))
ax.scatter(X_train["total_intensity_veh_per_hr"], y_train, label="train")
ax.scatter(X_test["total_intensity_veh_per_hr"], y_test, marker="x", s=60, label="test")
ax.set_xlabel("Total traffic at the A27/Breda interchange (vehicles/hour)")
ax.set_ylabel("NO₂ at NL10240 (µg/m³)")
ax.set_title(f"NO₂ vs traffic — {len(df)} hourly readings")
ax.legend()
fig.tight_layout()
fig.savefig("docs/no2_vs_traffic.png", dpi=150)
print("Plot saved                    : docs/no2_vs_traffic.png")
plt.show()
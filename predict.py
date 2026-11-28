"""
Prediction for AirBreda: traffic + hour -> predicted NO2 -> exceedance risk (0-1).

Imported directly by dashboard.py. model.pkl is baked into the dashboard image,
so serving always uses exactly the model that was trained and evaluated.

Inputs must match training (see build_training_data.py):
  total_intensity_veh_per_hr : sum of all four NDW sites (hrl, hrr, vwd, vwa)
  hour_of_day                : UTC hour, 0-23
"""

import os

import joblib
import numpy as np
import pandas as pd

MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "model.pkl")
FEATURES = ["total_intensity_veh_per_hr", "hour_of_day"]

# Exceedance threshold: WHO 2021 24-hour guideline for NO2 (25 µg/m³).
# The EU hourly limit (200 µg/m³) is far above anything measured at NL10240
# (max 50.7 in the training data), so risk would always be ~0.
# Caveat: a 24-hour guideline applied to hourly predictions.
THRESHOLD_UG_M3 = 25.0
STEEPNESS = 0.2

_model = None


def load_model():
    """Load model.pkl once and reuse it for every request."""
    global _model
    if _model is None:
        _model = joblib.load(MODEL_PATH)
    return _model


def exceedance_risk(predicted_no2, threshold=THRESHOLD_UG_M3, steepness=STEEPNESS):
    """Sigmoid centred on the threshold: 0.5 at the threshold, towards 1 above it."""
    return float(1 / (1 + np.exp(-steepness * (predicted_no2 - threshold))))


def predict(total_intensity_veh_per_hr, hour_of_day):
    """Return predicted NO2 (µg/m³) and exceedance risk (0-1)."""
    model = load_model()
    X = pd.DataFrame([[total_intensity_veh_per_hr, hour_of_day]], columns=FEATURES)
    no2 = max(float(model.predict(X)[0]), 0.0)  # a concentration can't be negative
    return {
        "no2_ug_m3_predicted": round(no2, 2),
        "no2_exceedance_risk": round(exceedance_risk(no2), 3),
    }
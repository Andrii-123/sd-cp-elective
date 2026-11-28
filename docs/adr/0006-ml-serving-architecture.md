# ADR-006: ML Serving Architecture

**Date:** 2026-11-28

## Context

Day 5's `/site/{site_id}` contract needs a `no2_exceedance_risk` between 0 and 1 that comes from a model trained on AirBreda's own data. The training data is what the pipeline has collected so far:

- **NO₂:** 31 hourly readings for NL10240 in `sensor_readings` (25–28 Nov), none flagged, with gaps from before ingestion moved to the VM.
- **Traffic:** 116 NDW files in S3 = 29 hours with all four sites (from 25 Nov 22:00 UTC).
- **Joined:** **28 hourly rows** (`build_training_data.py` → `training_data.csv`).

Day 4's suggested backfill (running both ingestion containers every 5–10 minutes) adds no rows in this design: Luchtmeetnet publishes one value per hour, and the S3 key `ndw/YYYY-MM-DD/HH-{site}.csv` is per hour, so extra runs repeat the same NO₂ value and overwrite the same files.

Each NDW file has one `TrafficFlow` row per lane (checked on `05-hrl.csv`), so a site's intensity is the sum of its `TrafficFlow` rows. The model's input is the **total** of all four sites.

## Decision

- **Model:** scikit-learn `LinearRegression`, `no2_ug_m3 ~ total_intensity_veh_per_hr + hour_of_day` (UTC hour), trained by `train_model.py` on an 80/20 random split (seed 42: 22 train rows, 6 test rows). The model trained on the 22 training rows is the one saved and served.
- **Exceedance risk:** a sigmoid on the predicted NO₂, centred on a threshold of **25 µg/m³** with steepness 0.2: `risk = 1 / (1 + e^(−0.2 × (predicted − 25)))`.
- **Serving:** `model.pkl` is baked into the dashboard image (`Dockerfile.dashboard`). `predict.py` loads it once and `dashboard.py` imports it directly. There is no separate model server.
- **Serving input = training input:** every `/site/{site_id}` calls `predict()` with the total intensity of all four sites from the newest complete NDW hour, and that hour (UTC), exactly as `build_training_data.py` builds the training rows. All four sites therefore return the same prediction.
- **If `predict()` fails:** the response still returns the real `no2_ug_m3` and `intensity_veh_per_hr`, with `no2_ug_m3_predicted` and `no2_exceedance_risk` set to `null`, and logs `prediction_failed`. If RDS or S3 fails, the route returns 503.
- **Extra response field:** `no2_ug_m3_predicted`. The Day 5 dashboard must show the predicted NO₂, and the page only reads `/site/{site_id}`, so the API has to return it. All five contract fields are unchanged.

**Results** (`train_model.py`):

| Metric | Train (22 rows) | Test (6 rows) |
|--------|-----------------|---------------|
| R² | 0.51 | −0.06 |
| MAE | 4.94 µg/m³ | 4.85 µg/m³ |
| MAE of always predicting the training average | | 6.94 µg/m³ |

Model: `predicted NO₂ = 22.34 + 0.00007 × traffic + 0.89 × hour_of_day`.

![NO₂ vs total traffic, 28 hourly readings](../no2_vs_traffic.png)

## Consequences

**Easier:** a model with three numbers that I can check by hand (27.8 µg/m³ at 1,740 vehicles/hour at 06:00 UTC, risk 0.64); no model-serving infrastructure; the served model is exactly the one that was evaluated.

**Harder:** the model is weak. Traffic barely affects the prediction (+0.35 µg/m³ for 5,000 extra vehicles/hour), so in practice it predicts "NO₂ rises through the day". The test set is too small to trust its numbers. Retraining means rebuilding and redeploying the dashboard image.

## Checkpoint Questions

### 1. Why linear regression, and how much data would change that?

With 28 rows, a more complex model (random forest, neural network) would fit the noise of these few hours instead of a real pattern, and would be much harder to debug. A linear regression has three numbers, so every prediction can be checked by hand and a wrong coefficient is visible immediately.

What the numbers do and don't tell:
- **The model is slightly better than guessing:** test MAE 4.85 vs 6.94 for always predicting the training average.
- **It doesn't generalise reliably:** R² drops from 0.51 (train) to −0.06 (test). With only 6 test rows, one unusual hour changes both numbers a lot, so neither is reliable.
- **The plot is too noisy to call linear:** around 4,000 vehicles/hour, NO₂ ranges from 19 to 51 µg/m³, and the highest values sit around 2,000 and 4,000 vehicles/hour.
- **Traffic has the expected positive sign but is close to zero.** Traffic and hour move together (rush hour), and with 28 rows the model gives the credit to hour. NO₂ also depends on wind and weather, which are not in the data, and each NDW value is a one-minute snapshot compared with an hourly NO₂ average.
- **Hour as a plain number is crude:** it assumes 23:00 is the most polluted hour and midnight the cleanest, a jump of about 20 µg/m³ in one hour.

**What would change the answer:** at least a few months of hourly data (thousands of rows), covering weekdays, weekends and different weather, and a linear model that clearly underfits it, e.g. a pattern like morning and evening rush peaks that a straight line cannot follow. Only then would a more complex model have enough data to learn something real, and enough test data to prove it.

### 2. How `no2_exceedance_risk` is derived

The regression's predicted NO₂ goes through a sigmoid centred on **25 µg/m³**: risk is 0.5 at 25, approaches 1 above it and 0 below it (15 → 0.12, 35 → 0.88).

**Why 25 µg/m³** (the WHO 2021 24-hour guideline):
- The **EU hourly limit (200 µg/m³)** is far above anything NL10240 measured (max 50.7), so the risk would always be ≈ 0 and look like a constant.
- The **WHO annual guideline (10 µg/m³)** is exceeded almost every hour, so the risk would always be ≈ 1.
- **25 µg/m³** is a real health-based guideline inside the measured range (19.5–50.7), so the risk actually varies (≈ 0.4 at night, ≈ 0.95 in the evening).
- **Caveat:** it is a 24-hour guideline applied to hourly predictions.

**The risk is a score, not a probability.** A risk of 0.64 does not mean a 64% chance that NO₂ exceeds 25 µg/m³ this hour; it only says how far the prediction is above or below the threshold. A real probability would need a classifier trained on actual exceedances and checked against them: the logistic-regression stretch goal, which I skipped because 28 rows contain too few clear exceedances to learn from.

### 3. Training-serving skew

Training-serving skew is when the model gets different inputs in production than it was trained on. In this design it would look like:
- **Per-site intensity instead of the total.** The model was trained on the sum of all four sites. Feeding it one site's intensity (e.g. 840 for hrl instead of 1,740) would produce systematically too-low predictions. That's why all four `/site/{site_id}` responses use the total, and return the same prediction.
- **Local time instead of UTC** for `hour_of_day`. Training uses the UTC hour, so `dashboard.py` takes the hour from the NDW file's UTC key.
- **A different flow definition**, e.g. adding up per-vehicle-class rows. Both scripts sum the `TrafficFlow` rows the same way.

**Remaining risk:** this logic is written twice, once in `build_training_data.py` and once in `dashboard.py`. A shared feature function used by both would remove that risk.

**Why baking the model into the image avoids one cause of skew:** the model in production is exactly the file that was trained and evaluated, with exactly the library versions that trained it (`requirements.txt` is exported from `uv.lock`, scikit-learn 1.9.1). Retraining live inside the running service would serve a model that was never evaluated, could differ between restarts, and would train on whatever data happened to be there at that moment. With the model in the image, a new model only reaches production through an explicit rebuild and redeploy.

### 4. Why one station (NL10240) is enough, and when a second is needed

All four NDW sites (hrl, hrr, vwd, vwa) are at the **same** A27/Breda interchange, and NL10240 (Breda-Tilburgseweg) is the station next to it. One real NO₂ measurement describes the air at that interchange, so all four sites share it, and the model predicts NO₂ at that one station from the interchange's total traffic. No station has to "stand in" for a location it doesn't measure.

**A second interchange forces a second station:** NO₂ drops quickly with distance from a road, so NL10240's reading says nothing reliable about air at another interchange. AirBreda would need the nearest Luchtmeetnet station for each interchange, and a model per location, or one model with the location as an input. `sensor_readings` already has a `station_id` column, so the storage side supports this; the ingestion and the model don't yet.

### 5. What `/site/{site_id}` returns if `predict()` fails, and why

It **degrades instead of failing**: the response still contains the real `no2_ug_m3` and `intensity_veh_per_hr`, with `no2_ug_m3_predicted` and `no2_exceedance_risk` set to `null`, and the error is logged as `prediction_failed`. The dashboard shows "n/a" for the prediction.

**Why:** the measurements are still correct and useful without the model, so failing the whole request would hide real data because of a problem in a different component. The `null`s tell a client that the prediction is missing, instead of returning a made-up value such as 0. The alternative, a 500 error, would be simpler for a strict client to detect, but for a public dashboard showing real readings matters more.

When RDS or S3 fails, there is no real data left to show, so the route returns 503 and logs `data_fetch_failed`.
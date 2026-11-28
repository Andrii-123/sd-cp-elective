"""
AirBreda dashboard: serves /site/{site_id}, /health and the dashboard page /.

Runs as the third container on the VM, next to air-ingest and traffic-ingest.
All three are on the same Docker network ("airbreda"), so this app reaches the
ingestion containers' internal /health endpoints by container name.

Where each /site/{site_id} field comes from:
  site_id               The URL path: hrl, hrr, vwd or vwa.
  no2_ug_m3             RDS, table sensor_readings: newest non-null NO2 value for station NL10240.
                        The same real reading is returned for all four sites (one station, one interchange).
  intensity_veh_per_hr  S3 bucket airbreda-ndw-data: the newest hour that has all four NDW files;
                        sum of the TrafficFlow rows in this site's CSV (one flow row per lane).
  no2_ug_m3_predicted   predict.py -> model.pkl, called with the TOTAL intensity of all four sites
  no2_exceedance_risk   and the UTC hour of those NDW files, exactly as in build_training_data.py.
                        Because the model's input is the interchange total, all four sites get the
                        same prediction. Feeding one site's intensity into a model trained on the
                        total would be training-serving skew.
  timestamp             The NDW measurement time from this site's CSV (what the prediction is based on).

If predict() raises an exception, the request does NOT fail. The response still contains the real
no2_ug_m3 and intensity_veh_per_hr, with no2_ug_m3_predicted and no2_exceedance_risk set to null,
and the error is logged as prediction_failed. The real measurements are still correct and useful
without the model, and the nulls show a client that the prediction is missing instead of giving it a
made-up number. If the database or the bucket fails, there is no real data to show, so the route
returns 503.
"""

import io
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

import boto3
import pandas as pd
import psycopg2
import requests
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

from predict import predict

load_dotenv()

# Structured logging: every line on stdout is a single JSON object (same as the ingestion services).
logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")

STATION = "NL10240"
BUCKET_NAME = "airbreda-ndw-data"
SITES = ["hrl", "hrr", "vwd", "vwa"]

# Internal /health endpoints of the ingestion containers, reached over the Docker network.
AIR_HEALTH_URL = os.getenv("AIR_HEALTH_URL", "http://air-ingest:8000/health")
TRAFFIC_HEALTH_URL = os.getenv("TRAFFIC_HEALTH_URL", "http://traffic-ingest:8001/health")

s3 = boto3.client("s3")
app = FastAPI(title="AirBreda")


def log_event(level, **fields):
    logging.log(level, json.dumps(fields, default=str))


# ---------- Data sources ----------

def latest_no2():
    """Newest non-null NO2 reading for NL10240 from RDS: (value, timestamp)."""
    conn = psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", 5432)),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        sslmode="require",
        connect_timeout=5,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT timestamp, value FROM sensor_readings
                WHERE station_id = %s AND component = 'NO2' AND value IS NOT NULL
                ORDER BY timestamp DESC LIMIT 1
                """,
                (STATION,),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if row is None:
        raise ValueError("no NO2 readings in sensor_readings")
    return float(row[1]), row[0].isoformat()


def read_site_file(key):
    """Total vehicles/hour and measurement time from one NDW CSV in S3."""
    body = s3.get_object(Bucket=BUCKET_NAME, Key=key)["Body"].read()
    rows = pd.read_csv(io.BytesIO(body))
    flow = rows.loc[rows["type"] == "TrafficFlow", "value"].astype(float).sum()
    timestamp = rows["timestamp"].iloc[0] if len(rows) else None
    return {"intensity": int(round(flow)), "timestamp": timestamp}


def latest_traffic():
    """Intensity per site for the newest hour that has all four NDW files (today or yesterday, UTC).

    Returns ({site: {"intensity", "timestamp"}}, hour_of_day_utc).
    """
    today = datetime.now(timezone.utc).date()
    for day in (today, today - timedelta(days=1)):
        prefix = f"ndw/{day.isoformat()}/"
        response = s3.list_objects_v2(Bucket=BUCKET_NAME, Prefix=prefix)
        keys = {obj["Key"] for obj in response.get("Contents", [])}
        hours = sorted({key.split("/")[-1].split("-")[0] for key in keys}, reverse=True)
        for hour in hours:
            site_keys = {site: f"{prefix}{hour}-{site}.csv" for site in SITES}
            if all(key in keys for key in site_keys.values()):
                return {site: read_site_file(key) for site, key in site_keys.items()}, int(hour)
    raise ValueError("no hour with all four NDW files in the last two days")


# ---------- API ----------

@app.get("/site/{site_id}")
def site(site_id: str):
    if site_id not in SITES:
        raise HTTPException(status_code=404, detail=f"unknown site_id '{site_id}', use one of {SITES}")

    try:
        no2, no2_timestamp = latest_no2()
        traffic, hour_of_day = latest_traffic()
    except Exception as e:
        log_event(logging.ERROR, event="data_fetch_failed", site=site_id, error=str(e))
        return JSONResponse(status_code=503, content={"site_id": site_id, "error": "data source unavailable"})

    total_intensity = sum(t["intensity"] for t in traffic.values())
    try:
        prediction = predict(total_intensity, hour_of_day)
    except Exception as e:
        log_event(logging.ERROR, event="prediction_failed", site=site_id, error=str(e))
        prediction = {"no2_ug_m3_predicted": None, "no2_exceedance_risk": None}

    response = {
        "site_id": site_id,
        "no2_ug_m3": no2,
        "intensity_veh_per_hr": traffic[site_id]["intensity"],
        "no2_exceedance_risk": prediction["no2_exceedance_risk"],
        "no2_ug_m3_predicted": prediction["no2_ug_m3_predicted"],
        "timestamp": traffic[site_id]["timestamp"],
    }
    log_event(logging.INFO, event="site_served", no2_timestamp=no2_timestamp,
              total_intensity=total_intensity, hour_of_day=hour_of_day, **response)
    return response


def fetch_health(url):
    """One ingestion container's /health. Returns (summary, healthy)."""
    try:
        r = requests.get(url, timeout=3)
        r.raise_for_status()
        data = r.json()
        summary = {
            "last_successful_fetch": data.get("last_successful_fetch"),
            "bad_data_count": data.get("bad_data_count"),
        }
        return summary, summary["last_successful_fetch"] is not None
    except Exception as e:
        log_event(logging.ERROR, event="health_check_failed", url=url, error=str(e))
        return {"last_successful_fetch": None, "bad_data_count": None, "error": "unreachable"}, False


@app.get("/health")
def health():
    luchtmeetnet, air_ok = fetch_health(AIR_HEALTH_URL)
    ndw, ndw_ok = fetch_health(TRAFFIC_HEALTH_URL)
    return {
        "status": "ok" if air_ok and ndw_ok else "degraded",
        "luchtmeetnet": luchtmeetnet,
        "ndw": ndw,
    }


# ---------- Dashboard page ----------
# The page is just another client of /site/{site_id}: it calls the four endpoints and renders them.

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AirBreda</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 860px; margin: 2rem auto; padding: 0 1rem; color: #222; }
  .cards { display: flex; gap: 1rem; flex-wrap: wrap; }
  .card { flex: 1; min-width: 200px; border: 1px solid #ddd; border-radius: 8px; padding: 1rem; }
  .value { font-size: 2rem; font-weight: 600; margin: .25rem 0; }
  table { border-collapse: collapse; width: 100%; margin-top: 1.5rem; }
  th, td { border-bottom: 1px solid #eee; padding: .5rem; text-align: left; }
  .muted { color: #777; font-size: .9rem; }
</style>
</head>
<body>
<h1>AirBreda: A27 / Breda interchange</h1>
<p class="muted">NO₂ at Luchtmeetnet station NL10240 (Breda-Tilburgseweg) and NDW traffic at the four A27 sites. Refreshes every 5 minutes.</p>

<div class="cards">
  <div class="card"><div>Actual NO₂</div><div class="value" id="actual">–</div><div class="muted">µg/m³, measured</div></div>
  <div class="card"><div>Predicted NO₂</div><div class="value" id="predicted">–</div><div class="muted" id="risk">exceedance risk –</div></div>
  <div class="card"><div>Total traffic</div><div class="value" id="total">–</div><div class="muted">vehicles/hour, all four sites</div></div>
</div>

<table>
  <thead><tr><th>Site</th><th>Location</th><th>Vehicles/hour</th><th>Predicted NO₂</th><th>Exceedance risk</th><th>Measured at</th></tr></thead>
  <tbody id="rows"></tbody>
</table>
<p class="muted" id="status">Loading…</p>

<script>
const SITES = {
  hrl: "A27 mainline, direction 1",
  hrr: "A27 mainline, direction 2",
  vwd: "Entry slip road (leaving Breda)",
  vwa: "Exit slip road (entering Breda)",
};
const fmt = (v, digits = 1) => (v === null || v === undefined) ? "n/a" : Number(v).toFixed(digits);

async function load() {
  const results = await Promise.all(Object.keys(SITES).map(id =>
    fetch(`/site/${id}`).then(r => r.json()).catch(() => ({ site_id: id, error: "request failed" }))
  ));
  const ok = results.filter(r => !r.error);

  document.getElementById("rows").innerHTML = results.map(r => r.error
    ? `<tr><td>${r.site_id}</td><td>${SITES[r.site_id]}</td><td colspan="4">unavailable</td></tr>`
    : `<tr><td>${r.site_id}</td><td>${SITES[r.site_id]}</td><td>${r.intensity_veh_per_hr}</td>
       <td>${fmt(r.no2_ug_m3_predicted)}</td><td>${fmt(r.no2_exceedance_risk, 2)}</td><td>${r.timestamp}</td></tr>`
  ).join("");

  if (ok.length) {
    document.getElementById("actual").textContent = fmt(ok[0].no2_ug_m3);
    document.getElementById("predicted").textContent = fmt(ok[0].no2_ug_m3_predicted);
    document.getElementById("risk").textContent = "exceedance risk " + fmt(ok[0].no2_exceedance_risk, 2);
    document.getElementById("total").textContent = ok.length === 4
      ? ok.reduce((sum, r) => sum + r.intensity_veh_per_hr, 0)
      : "incomplete";
  }
  document.getElementById("status").textContent =
    `Last refreshed ${new Date().toLocaleTimeString()}: ${ok.length}/4 sites loaded`;
}

load();
setInterval(load, 5 * 60 * 1000);
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def dashboard_page():
    return PAGE
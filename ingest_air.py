"""
Fetch NO2 readings for station NL10240 (Breda-Tilburgseweg) from the
Luchtmeetnet API, check data quality, and store them in RDS.

Runs as a long-lived service: an ingestion loop in a background thread,
plus a /health endpoint (Flask) in the main thread.

CAP trade-off: The sensor network is an AP system (Availability + Partition
tolerance). Stations keep measuring even when disconnected from the central
API, so readings can arrive late, be missing, or contain null values.
Consistency is sacrificed — you're not guaranteed the freshest data.

Data quality: stale (unchanged for 3+ consecutive hours) or null readings are
still written to sensor_readings, but with is_flagged = TRUE. A gap in the
time series is worse than a flagged value for this use case.
"""

import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone

import pandas as pd
import psycopg2
import requests
from dotenv import load_dotenv
from flask import Flask, jsonify

load_dotenv()

# Structured logging: every line on stdout is a single JSON object.
logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")
logging.getLogger("werkzeug").setLevel(logging.WARNING)  # hide Flask's plain-text request logs

STATION = "NL10240"
FORMULA = "NO2"
SOURCE = "Luchtmeetnet"

# Polling interval: Luchtmeetnet publishes one value per hour, so polling hourly
# picks up each new reading once. Polling every minute instead would return the
# same reading ~60 times per hour: wasted requests against the fair-use limit
# (100 requests / 5 min), and a flagged reading would be counted ~60 times,
# inflating bad_data_count and falsely triggering BAD_DATA_THRESHOLD_EXCEEDED.
POLL_INTERVAL_SECONDS = 3600

STALE_WINDOW = 3                 # unchanged for this many consecutive readings = stale
BAD_DATA_THRESHOLD = 10          # more than this many bad readings ...
THRESHOLD_WINDOW_SECONDS = 3600  # ... within this window triggers an ERROR log
HEALTH_PORT = int(os.getenv("HEALTH_PORT", 8000))

# In-memory state (lives as long as the service runs)
luchtmeetnet_bad_data_count = 0
last_successful_fetch = None
_bad_event_times = []
_threshold_alerted = False


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------- Database ----------

def get_db_config():
    return {
        "host": os.environ["DB_HOST"],
        "port": int(os.environ.get("DB_PORT", 5432)),
        "dbname": os.environ["DB_NAME"],
        "user": os.environ["DB_USER"],
        "password": os.environ["DB_PASSWORD"],
        "sslmode": "require",
    }


def insert_reading(reading, flagged=False):
    conn = psycopg2.connect(**get_db_config())
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO sensor_readings (station_id, timestamp, component, value, is_flagged)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT DO NOTHING
        """,
        (STATION, reading["timestamp_measured"], reading["formula"], reading["value"], flagged),
    )
    conn.commit()
    cur.close()
    conn.close()


def filter_no2_readings(df):
    return df[df["component"] == "NO2"]


# ---------- Fetching ----------

def fetch_recent_no2(n=STALE_WINDOW):
    """Return the n most recent readings, newest first. Raises on network/HTTP errors."""
    url = f"https://api.luchtmeetnet.nl/open_api/stations/{STATION}/measurements"
    params = {
        "formula": FORMULA,
        "order_by": "timestamp_measured",
        "order_direction": "desc",
        "page": 1,
    }
    response = requests.get(url, params=params, timeout=10)
    response.raise_for_status()
    measurements = response.json().get("data", [])
    if not measurements:
        raise ValueError(f"No {FORMULA} measurements found for station {STATION}")
    return measurements[:n]


# ---------- Data quality ----------

def is_bad_reading(readings):
    """True if the newest value is null, or the last STALE_WINDOW values are identical."""
    latest_value = readings[0].get("value")
    if latest_value is None:
        return True
    values = [r.get("value") for r in readings[:STALE_WINDOW]]
    return len(values) == STALE_WINDOW and len(set(values)) == 1


def record_bad_event():
    """Increment the counter and log one ERROR if >10 bad readings occur within an hour."""
    global luchtmeetnet_bad_data_count, _threshold_alerted
    luchtmeetnet_bad_data_count += 1

    now = time.time()
    _bad_event_times.append(now)
    while _bad_event_times and now - _bad_event_times[0] > THRESHOLD_WINDOW_SECONDS:
        _bad_event_times.pop(0)

    if len(_bad_event_times) > BAD_DATA_THRESHOLD:
        if not _threshold_alerted:
            logging.error(json.dumps({
                "event": "BAD_DATA_THRESHOLD_EXCEEDED", "source": SOURCE,
                "count": len(_bad_event_times),
            }))
            _threshold_alerted = True
    else:
        _threshold_alerted = False


def process_readings(readings):
    """Log, quality-check and store the newest reading."""
    global last_successful_fetch
    latest = readings[0]

    logging.info(json.dumps({
        "event": "fetch_success", "source": SOURCE,
        "station_id": STATION, "value": latest.get("value"),
        "timestamp": latest["timestamp_measured"],
    }))
    last_successful_fetch = utc_now()

    flagged = is_bad_reading(readings)
    if flagged:
        logging.warning(json.dumps({
            "event": "DATA_QUALITY_ERROR", "source": SOURCE,
            "station_id": STATION, "field": FORMULA,
            "reason": "stale_or_null", "value": latest.get("value"),
            "timestamp": latest["timestamp_measured"],
        }))
        record_bad_event()

    insert_reading(latest, flagged=flagged)


def run_ingestion_loop():
    while True:
        try:
            process_readings(fetch_recent_no2())
        except Exception as e:
            logging.error(json.dumps({"event": "fetch_failed", "source": SOURCE, "error": str(e)}))
        time.sleep(POLL_INTERVAL_SECONDS)


# ---------- Health endpoint ----------

app = Flask(__name__)


@app.route("/health")
def health():
    return jsonify({
        "last_successful_fetch": last_successful_fetch,
        "bad_data_count": luchtmeetnet_bad_data_count,
        "source": SOURCE,
    })


if __name__ == "__main__":
    threading.Thread(target=run_ingestion_loop, daemon=True).start()
    app.run(host="0.0.0.0", port=HEALTH_PORT)
"""
Fetch live traffic data for the A27/Breda sites from NDW, check data quality,
and upload the raw readings to S3.

Runs as a long-lived service: an ingestion loop in a background thread,
plus a /health endpoint (Flask) in the main thread.

Why both a database and a bucket?
- Database (RDS): structured, queryable data. Good for quick lookups,
  filtering, joining with other tables, and serving an API or dashboard.
  But it stores processed rows — the raw shape of the data is lost.
- Bucket (S3): raw file storage. Keeps the original CSVs exactly as they
  were at ingestion time. No query engine, but nothing is lost or reshaped.
  When you need to retrain an ML model six months from now, you can
  reprocess the raw files with a new pipeline — fix parsing bugs, add
  columns, change aggregation — without re-downloading data that may no
  longer be available from NDW.

Data quality: NDW uses speed = -1 as a sentinel for "no valid measurement".
Those rows are logged and dropped, so they never reach storage.
"""

import csv
import io
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone

import boto3
from dotenv import load_dotenv
from flask import Flask, jsonify

from getTrafficReadings import (
    MEASURED_URL,
    TARGET_SITE_IDS,
    download_and_decompress,
    extract_measurements,
)

load_dotenv()

# Structured logging: every line on stdout is a single JSON object.
logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")
logging.getLogger("werkzeug").setLevel(logging.WARNING)  # hide Flask's plain-text request logs

BUCKET_NAME = "airbreda-ndw-data"
SOURCE = "NDW"

SITE_SHORT_NAMES = {
    "RWS01_MONIBAS_0271hrl0063ra": "hrl",
    "RWS01_MONIBAS_0271hrr0063ra": "hrr",
    "RWS01_MONIBAS_0270vwd0063ra": "vwd",
    "RWS01_MONIBAS_0270vwa0063ra": "vwa",
}

# Polling interval: hourly, to match the hourly Luchtmeetnet readings we will
# join this data with. Polling every minute instead would download the full NDW
# file ~60 times per hour, and since S3 files are named per hour, each upload
# would overwrite the previous one — 60x the bandwidth and S3 requests, with
# only the last snapshot of each hour kept.
POLL_INTERVAL_SECONDS = 3600

BAD_DATA_THRESHOLD = 10          # more than this many bad rows ...
THRESHOLD_WINDOW_SECONDS = 3600  # ... within this window triggers an ERROR log
HEALTH_PORT = int(os.getenv("HEALTH_PORT", 8001))

# In-memory state (lives as long as the service runs)
ndw_bad_data_count = 0
last_successful_fetch = None
_bad_event_times = []
_threshold_alerted = False


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------- Data quality ----------

def record_bad_event():
    """Increment the counter and log one ERROR if >10 bad rows occur within an hour."""
    global ndw_bad_data_count, _threshold_alerted
    ndw_bad_data_count += 1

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


def filter_bad_ndw_rows(readings, site_id):
    """Drop speed = -1 rows, logging a WARNING and counting each one."""
    clean = []
    for r in readings:
        if r["type"] == "TrafficSpeed" and float(r["value"]) == -1:
            logging.warning(json.dumps({
                "event": "DATA_QUALITY_ERROR", "source": SOURCE,
                "location": site_id, "field": "speed", "value": -1,
            }))
            record_bad_event()
            continue
        clean.append(r)
    return clean


# ---------- Storage ----------

def upload_csv_to_s3(readings, bucket, key):
    """Write readings to CSV in memory and upload directly to S3. Raises on failure."""
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=["index", "type", "value", "timestamp"])
    writer.writeheader()
    writer.writerows(readings)

    s3 = boto3.client("s3")
    s3.put_object(Body=output.getvalue().encode("utf-8"), Bucket=bucket, Key=key)


def get_file_path(timestamp_str, short_name):
    """Build the S3 key from the measurement timestamp (one file per site per hour)."""
    dt = datetime.fromisoformat(timestamp_str)
    return f"ndw/{dt.strftime('%Y-%m-%d')}/{dt.strftime('%H')}-{short_name}.csv"


# ---------- Ingestion ----------

def process_site(measured_bytes, site_id):
    global last_successful_fetch
    short_name = SITE_SHORT_NAMES[site_id]

    readings = extract_measurements(io.BytesIO(measured_bytes), site_id)
    if not readings:
        logging.warning(json.dumps({"event": "no_readings", "source": SOURCE, "location": site_id}))
        return

    timestamp = readings[0].get("timestamp")
    if not timestamp:
        logging.warning(json.dumps({"event": "no_timestamp", "source": SOURCE, "location": site_id}))
        return

    clean = filter_bad_ndw_rows(readings, site_id)
    key = get_file_path(timestamp, short_name)
    upload_csv_to_s3(clean, BUCKET_NAME, key)

    logging.info(json.dumps({
        "event": "fetch_success", "source": SOURCE,
        "site": short_name, "location": site_id,
        "rows": len(clean), "timestamp": timestamp,
        "s3_key": f"s3://{BUCKET_NAME}/{key}",
    }))
    last_successful_fetch = utc_now()


def run_ingestion_loop():
    while True:
        try:
            measured_bytes = download_and_decompress(MEASURED_URL).read()
            for site_id in TARGET_SITE_IDS:
                try:
                    process_site(measured_bytes, site_id)
                except Exception as e:  # one failing site must not block the others
                    logging.error(json.dumps({
                        "event": "site_failed", "source": SOURCE,
                        "location": site_id, "error": str(e),
                    }))
        except Exception as e:
            logging.error(json.dumps({"event": "fetch_failed", "source": SOURCE, "error": str(e)}))
        time.sleep(POLL_INTERVAL_SECONDS)


# ---------- Health endpoint ----------

app = Flask(__name__)


@app.route("/health")
def health():
    return jsonify({
        "last_successful_fetch": last_successful_fetch,
        "bad_data_count": ndw_bad_data_count,
        "source": SOURCE,
    })


if __name__ == "__main__":
    threading.Thread(target=run_ingestion_loop, daemon=True).start()
    app.run(host="0.0.0.0", port=HEALTH_PORT)
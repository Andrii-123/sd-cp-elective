"""
Fetch live traffic data for A27/Breda sites from NDW and upload to S3.

Why both a database and a bucket?
- Database (RDS): structured, queryable data. Good for quick lookups,
  filtering, joining with other tables, and serving an API or dashboard.
  But it stores processed rows — the raw shape of the data is lost.
- Bucket (S3): raw file storage. Keeps the original CSVs exactly as they
  were at ingestion time. No query engine, but nothing is lost or reshaped.
  When you need to retrain an ML model six months from now, you can
  reprocess the raw files with a new pipeline — fix parsing bugs, add
  columns, change aggregation — without re-downloading data that may no
  longer be available from NDW. The database can't give you that because
  it only stored the fields you chose to extract at the time.
"""

import csv
import io
import sys
from datetime import datetime

import boto3

from getTrafficReadings import (
    CONFIG_URL,
    MEASURED_URL,
    TARGET_SITE_IDS,
    download_and_decompress,
    build_index_map,
    extract_measurements,
)

BUCKET_NAME = "airbreda-ndw-data"

SITE_SHORT_NAMES = {
    "RWS01_MONIBAS_0271hrl0063ra": "hrl",
    "RWS01_MONIBAS_0271hrr0063ra": "hrr",
    "RWS01_MONIBAS_0270vwd0063ra": "vwd",
    "RWS01_MONIBAS_0270vwa0063ra": "vwa",
}


def upload_csv_to_s3(readings, bucket, key):
    """Write readings to CSV in memory and upload directly to S3."""
    output = io.StringIO()
    fieldnames = ["index", "type", "value", "timestamp"]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(readings)

    s3 = boto3.client("s3")
    try:
        s3.put_object(Body=output.getvalue().encode("utf-8"), Bucket=bucket, Key=key)
        print(f"  Uploaded to s3://{bucket}/{key}")
    except Exception as e:
        print(f"  Failed to upload: {e}")
        sys.exit(1)


def get_file_path(timestamp_str, short_name):
    """Build the file path from the measurement timestamp."""
    dt = datetime.fromisoformat(timestamp_str)
    date_str = dt.strftime("%Y-%m-%d")
    hour_str = dt.strftime("%H")
    return f"ndw/{date_str}/{hour_str}-{short_name}.csv"


if __name__ == "__main__":
    print("Downloading config file...")
    config_bytes = download_and_decompress(CONFIG_URL).read()

    print("Downloading measured-data file...")
    measured_bytes = download_and_decompress(MEASURED_URL).read()

    for site_id in TARGET_SITE_IDS:
        short_name = SITE_SHORT_NAMES[site_id]
        print(f"\nProcessing site: {short_name} ({site_id})")

        index_map = build_index_map(io.BytesIO(config_bytes), site_id)
        readings = extract_measurements(io.BytesIO(measured_bytes), site_id)

        if not readings:
            print(f"  No readings found for {short_name}, skipping.")
            continue

        timestamp = readings[0].get("timestamp")
        if not timestamp:
            print(f"  No timestamp in readings for {short_name}, skipping.")
            continue

        filepath = get_file_path(timestamp, short_name)

        upload_csv_to_s3(readings, BUCKET_NAME, filepath)

    print("\nDone.")
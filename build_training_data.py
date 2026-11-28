"""
Build training_data.csv for the AirBreda NO2 model.

Joins NO2 readings from RDS (sensor_readings, station NL10240) with the hourly
NDW CSVs in S3 (ndw/YYYY-MM-DD/HH-{site}.csv), one row per hour.

- Flagged or null NO2 readings are excluded from training.
- Site intensity = sum of all TrafficFlow rows in that site's file. The files
  contain one flow row per lane (checked on 05-hrl.csv), so nothing is counted twice.
- Only hours with all four sites are kept, so total intensity is never undercounted.
- All times are UTC; hour_of_day is the UTC hour. predict() must get the UTC hour too.
"""

import io
import os

import boto3
import pandas as pd
import psycopg2
from dotenv import load_dotenv

load_dotenv()

STATION = "NL10240"
BUCKET_NAME = "airbreda-ndw-data"
PREFIX = "ndw/"
SITES = ["hrl", "hrr", "vwd", "vwa"]
OUTPUT = "training_data.csv"


def load_no2():
    """Unflagged NO2 readings, one row per hour."""
    conn = psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", 5432)),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        sslmode="require",
    )
    query = """
        SELECT timestamp, value
        FROM sensor_readings
        WHERE station_id = %s AND component = 'NO2'
          AND is_flagged = FALSE AND value IS NOT NULL
        ORDER BY timestamp
    """
    with conn.cursor() as cur:
        cur.execute(query, (STATION,))
        rows = cur.fetchall()
    conn.close()

    df = pd.DataFrame(rows, columns=["timestamp", "no2_ug_m3"])
    df["no2_ug_m3"] = df["no2_ug_m3"].astype(float)
    df["hour"] = pd.to_datetime(df["timestamp"], utc=True).dt.floor("h")
    return df[["hour", "no2_ug_m3"]]


def load_traffic():
    """Total vehicles/hour per site, one row per hour, one column per site."""
    s3 = boto3.client("s3")
    records = []
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=BUCKET_NAME, Prefix=PREFIX):
        for obj in page.get("Contents", []):
            key = obj["Key"]                              # ndw/2026-11-28/05-hrl.csv
            _, date, filename = key.split("/")
            hour_str, site = filename.removesuffix(".csv").split("-")

            body = s3.get_object(Bucket=BUCKET_NAME, Key=key)["Body"].read()
            rows = pd.read_csv(io.BytesIO(body))
            flow = rows.loc[rows["type"] == "TrafficFlow", "value"].astype(float).sum()

            records.append({
                "hour": pd.Timestamp(f"{date} {hour_str}:00", tz="UTC"),
                "site": site,
                "intensity": flow,
            })

    traffic = pd.DataFrame(records).pivot_table(index="hour", columns="site", values="intensity")
    return traffic[SITES].dropna().reset_index()   # drop hours missing any site


def main():
    no2 = load_no2()
    traffic = load_traffic()

    df = no2.merge(traffic, on="hour", how="inner")
    df["total_intensity_veh_per_hr"] = df[SITES].sum(axis=1)
    df["hour_of_day"] = df["hour"].dt.hour
    df = df.rename(columns={"hour": "timestamp"})
    df.to_csv(OUTPUT, index=False)

    print(f"Unflagged NO2 hours      : {len(no2)}")
    print(f"Hours with all 4 sites   : {len(traffic)}")
    print(f"Joined training rows     : {len(df)}  ->  {OUTPUT}")


if __name__ == "__main__":
    main()
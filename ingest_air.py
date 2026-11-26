"""
Fetch the latest NO2 reading for station NL10240 (Breda-Tilburgseweg)
from the Luchtmeetnet API.

CAP trade-off: The sensor network is an AP system (Availability + Partition
tolerance). Stations keep measuring even when disconnected from the central
API, so readings can arrive late, be missing, or contain null values.
Consistency is sacrificed — you're not guaranteed the freshest data.

Production handling of missing/null values: Check if 'value' is None before
processing. Log the gap, skip the record or carry forward the last known
good value. Never let a null silently enter downstream calculations.
"""

import sys
import requests
import pandas as pd
import psycopg2
import os
from dotenv import load_dotenv


load_dotenv()


def get_db_config():
    return {
        "host": os.environ["DB_HOST"],
        "port": int(os.environ.get("DB_PORT", 5432)),
        "dbname": os.environ["DB_NAME"],
        "user": os.environ["DB_USER"],
        "password": os.environ["DB_PASSWORD"],
        "sslmode": "require",
    }


def insert_reading(reading):
    conn = psycopg2.connect(**get_db_config())
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO sensor_readings (station_id, timestamp, component, value)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT DO NOTHING
        """,
        (STATION, reading["timestamp_measured"], reading["formula"], reading["value"]),
    )
    conn.commit()
    cur.close()
    conn.close()


def filter_no2_readings(df):
    return df[df["component"] == "NO2"]


STATION = "NL10240"
FORMULA = "NO2"


def get_latest_no2():
    url = f"https://api.luchtmeetnet.nl/open_api/stations/{STATION}/measurements"
    params = {
        "formula": FORMULA,
        "order_by": "timestamp_measured",
        "order_direction": "desc",
        "page": 1,
    }

    try:
        response = requests.get(url, params=params, timeout=10)
        response.raise_for_status()
    except requests.exceptions.Timeout:
        print("Error: API did not respond within 10 seconds.")
        sys.exit(1)
    except requests.exceptions.ConnectionError:
        print("Error: Could not reach api.luchtmeetnet.nl. Check your internet connection.")
        sys.exit(1)
    except requests.exceptions.HTTPError as e:
        print(f"Error: API returned status {e.response.status_code}.")
        sys.exit(1)

    data = response.json()
    measurements = data.get("data", [])

    if not measurements:
        print(f"No NO2 measurements found for station {STATION}.")
        sys.exit(1)

    return measurements[0]


if __name__ == "__main__":
    latest = get_latest_no2()

    if latest.get("value") is None:
        print("Warning: latest reading has a null value (sensor gap).")
        sys.exit(1)

    print(f"Station:   {STATION}")
    print(f"Formula:   {latest['formula']}")
    print(f"Value:     {latest['value']} µg/m³")
    print(f"Timestamp: {latest['timestamp_measured']}")

    insert_reading(latest)
    print("Inserted into database.")
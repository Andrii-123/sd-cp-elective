from unittest.mock import patch

import ingest_air
import ingest_traffic


# ---------- Luchtmeetnet: bad readings are flagged, not dropped ----------

def test_null_luchtmeetnet_reading_is_written_with_flag():
    readings = [
        {"formula": "NO2", "value": None, "timestamp_measured": "2024-01-15T10:00:00+00:00"},
        {"formula": "NO2", "value": 18.4, "timestamp_measured": "2024-01-15T09:00:00+00:00"},
        {"formula": "NO2", "value": 17.9, "timestamp_measured": "2024-01-15T08:00:00+00:00"},
    ]
    with patch("ingest_air.insert_reading") as mock_insert:
        ingest_air.process_readings(readings)

    mock_insert.assert_called_once_with(readings[0], flagged=True)


def test_stale_luchtmeetnet_reading_is_written_with_flag():
    readings = [
        {"formula": "NO2", "value": 18.4, "timestamp_measured": "2024-01-15T10:00:00+00:00"},
        {"formula": "NO2", "value": 18.4, "timestamp_measured": "2024-01-15T09:00:00+00:00"},
        {"formula": "NO2", "value": 18.4, "timestamp_measured": "2024-01-15T08:00:00+00:00"},
    ]
    with patch("ingest_air.insert_reading") as mock_insert:
        ingest_air.process_readings(readings)

    mock_insert.assert_called_once_with(readings[0], flagged=True)


# ---------- NDW: speed = -1 rows are dropped and counted ----------

def test_ndw_negative_speed_is_not_stored_and_is_counted():
    site_id = "RWS01_MONIBAS_0271hrl0063ra"
    readings = [
        {"index": "1", "type": "TrafficFlow", "value": "1200", "timestamp": "2024-01-15T08:00:00Z"},
        {"index": "2", "type": "TrafficSpeed", "value": "-1", "timestamp": "2024-01-15T08:00:00Z"},
        {"index": "3", "type": "TrafficSpeed", "value": "98", "timestamp": "2024-01-15T08:00:00Z"},
    ]
    count_before = ingest_traffic.ndw_bad_data_count

    with patch("ingest_traffic.extract_measurements", return_value=readings), \
         patch("ingest_traffic.upload_csv_to_s3") as mock_upload:
        ingest_traffic.process_site(b"", site_id)

    stored_rows = mock_upload.call_args[0][0]
    assert all(float(r["value"]) != -1 for r in stored_rows if r["type"] == "TrafficSpeed")
    assert len(stored_rows) == 2
    assert ingest_traffic.ndw_bad_data_count == count_before + 1
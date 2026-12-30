"""Smoke test for the serving database builder on synthetic archives."""

import gzip
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
from build_serving_db import build


def _make_archives(tmp_path):
    garmin = sqlite3.connect(tmp_path / "garmin.sqlite")
    garmin.execute(
        """CREATE TABLE daily (date TEXT, steps INTEGER, steps_distance_m REAL,
        floors REAL, calories_total REAL, calories_active REAL, hr_min INTEGER,
        hr_max INTEGER, hr_resting INTEGER, intensity_moderate INTEGER,
        intensity_vigorous INTEGER, stress_avg INTEGER,
        body_battery_charged INTEGER, body_battery_drained INTEGER,
        body_battery_max INTEGER, hydration_ml INTEGER, respiration_avg REAL,
        sleep_seconds INTEGER, sleep_deep_seconds INTEGER,
        sleep_rem_seconds INTEGER, sleep_score INTEGER, weight_g INTEGER,
        vo2max REAL)"""
    )
    garmin.execute(
        "INSERT INTO daily VALUES ('2026-12-29',9000,6800,5,2000,100,40,100,"
        "54,0,0,25,50,60,80,1500,15,26640,6660,1080,62,62000,45)"
    )
    garmin.execute(
        "CREATE TABLE health_day (endpoint TEXT, date TEXT, raw_json TEXT)")
    garmin.execute(
        "INSERT INTO health_day VALUES ('resume-jour','2026-12-29',?)",
        (json.dumps({"userProfileId": 123, "restStressDuration": 36000,
                     "lowStressDuration": 17000}),),
    )
    garmin.execute(
        "CREATE TABLE health_range (endpoint TEXT, start TEXT, end TEXT,"
        " raw_json TEXT)")
    night = {
        "calendarDate": "2026-12-29", "sleepStartTimestampGMT": 1798500240000,
        "sleepEndTimestampGMT": 1798530960000, "sleepTimeSeconds": 26640,
        "deepSleepSeconds": 6660, "lightSleepSeconds": 18900,
        "remSleepSeconds": 1080, "awakeSleepSeconds": 4080,
        "avgSleepStress": 19.0, "awakeCount": 3,
        "averageRespirationValue": 15.0,
        "sleepScores": {"overall": {"value": 62}},
    }
    garmin.execute(
        "INSERT INTO health_range VALUES ('sommeil','2026-12-29',"
        "'2026-12-29',?)", (json.dumps([night]),))
    garmin.execute(
        "CREATE TABLE intraday_hr (ts_utc INTEGER, bpm INTEGER, source INTEGER)")
    garmin.execute("INSERT INTO intraday_hr VALUES (1798500000, 60, 1)")
    garmin.execute(
        "CREATE TABLE intraday_stress (ts_utc INTEGER, stress_level INTEGER,"
        " source INTEGER)")
    garmin.execute("INSERT INTO intraday_stress VALUES (1798500000, 20, 1)")
    garmin.execute(
        "CREATE TABLE activities (activity_id INTEGER, start_local TEXT,"
        " type_key TEXT, distance_m REAL, duration_s REAL)")
    garmin.execute(
        "INSERT INTO activities VALUES (1,'2026-12-29T10:00:00','running',"
        "5000,1800)")
    garmin.commit()
    garmin.close()

    activity = sqlite3.connect(tmp_path / "activity.sqlite")
    activity.execute(
        """CREATE TABLE daily (date TEXT, steps INTEGER, steps_source TEXT,
        distance_m REAL, distance_source TEXT, sleep_seconds INTEGER,
        sleep_source TEXT, weight_kg REAL, weight_source TEXT)"""
    )
    activity.execute(
        "INSERT INTO daily VALUES ('2026-12-29',9000,'garmin',6800,'garmin',"
        "26640,'garmin',62.0,'garmin')")
    activity.execute(
        "CREATE TABLE source_daily (date TEXT, source TEXT, steps INTEGER,"
        " distance_m REAL, sleep_seconds INTEGER, weight_kg REAL)")
    activity.execute(
        "INSERT INTO source_daily VALUES ('2026-12-29','garmin',9000,6800,"
        "26640,62.0)")
    activity.commit()
    activity.close()
    return tmp_path / "garmin.sqlite", tmp_path / "activity.sqlite"


def test_build_serving_db(tmp_path):
    garmin, activity = _make_archives(tmp_path)
    out = tmp_path / "qs-serving.sqlite.gz"
    counts = build(garmin, activity, out)
    assert counts["daily_garmin"] == 1
    assert counts["sleep_night"] == 1

    raw = tmp_path / "serving.sqlite"
    raw.write_bytes(gzip.decompress(out.read_bytes()))
    con = sqlite3.connect(raw)
    assert con.execute(
        "SELECT stress_rest_seconds, weight_kg FROM daily_garmin"
    ).fetchone() == (36000, 62.0)
    assert con.execute("SELECT score FROM sleep_night").fetchone()[0] == 62
    assert con.execute(
        "SELECT data_through FROM sources WHERE source='garmin_daily'"
    ).fetchone()[0] == "2026-12-29"
    # No profile identifiers leak into the serving database.
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")]
    for table in tables:
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
        assert not any("profile" in c.lower() or "uuid" in c.lower()
                       for c in cols)

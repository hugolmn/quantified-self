"""Build the Quantified Self serving SQLite database.

Reads the Garmin archive database (source of truth, built by the daily
archive pipeline) and the multi-source consolidated activity database,
and writes one small read-only SQLite file that the Streamlit app
downloads from Google Drive at cold start. No raw JSON, no profile
identifiers, no FIT data: only the aggregates the pages chart.

Usage:
    python scripts/build_serving_db.py \
        --garmin ~/workspace/garmin-archive/data/processed/garmin.sqlite \
        --activity ~/workspace/activity-data/processed/activity.sqlite \
        --out data/qs-serving.sqlite.gz
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = "1"
# Connected-scale readings below this are Hugo's wife, not Hugo
# (Hugo, 30/12/2026): dropped from every serving table.
MIN_WEIGHT_KG = 55.0

# Extra daily fields parsed from the resume-jour raw JSON, mapped to
# serving column names. Identifiers (userProfileId, uuid, ...) are
# deliberately not copied.
RESUME_FIELDS = {
    "bmrKilocalories": "calories_bmr",
    "activeSeconds": "active_seconds",
    "highlyActiveSeconds": "highly_active_seconds",
    "sedentarySeconds": "sedentary_seconds",
    "sleepingSeconds": "sleeping_seconds",
    "maxStressLevel": "stress_max",
    "restStressDuration": "stress_rest_seconds",
    "lowStressDuration": "stress_low_seconds",
    "mediumStressDuration": "stress_medium_seconds",
    "highStressDuration": "stress_high_seconds",
    "activityStressDuration": "stress_activity_seconds",
    "uncategorizedStressDuration": "stress_uncategorized_seconds",
    "bodyBatteryLowestValue": "body_battery_min",
    "averageSpo2": "spo2_avg",
    "lowestSpo2": "spo2_lowest",
}


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def build(garmin_path: Path, activity_path: Path, out_path: Path,
          extra: dict | None = None) -> dict:
    """Build the serving database and return per-table row counts."""
    garmin = _ro(garmin_path)
    garmin.row_factory = sqlite3.Row
    activity = _ro(activity_path)

    tmp = Path(tempfile.mkstemp(suffix=".sqlite")[1])
    try:
        con = sqlite3.connect(tmp)
        counts = {}
        counts["daily_garmin"] = _daily_garmin(garmin, con)
        counts["daily_consolidated"] = _copy(
            activity,
            con,
            "daily_consolidated",
            "SELECT date, steps, steps_source, distance_m, distance_source,"
            " sleep_seconds, sleep_source, weight_kg, weight_source"
            " FROM daily ORDER BY date",
        )
        counts["sleep_night"] = _sleep_night(garmin, con)
        counts["hr_hourly"] = _hourly(
            garmin, con, "hr_hourly", "intraday_hr", "bpm", "bpm > 0"
        )
        counts["stress_hourly"] = _hourly(
            garmin, con, "stress_hourly", "intraday_stress", "stress_level",
            "stress_level >= 0",
        )
        counts["activities"] = _copy(
            garmin,
            con,
            "activities",
            "SELECT activity_id, start_local, type_key, distance_m, duration_s"
            " FROM activities ORDER BY start_local",
        )
        counts["source_daily"] = _copy(
            activity, con, "source_daily",
            "SELECT date, source, steps, distance_m, sleep_seconds, weight_kg"
            " FROM source_daily ORDER BY date, source",
        )
        for table, source_col in (("daily_consolidated", "weight_source"),
                                  ("source_daily", None),
                                  ("daily_garmin", None)):
            con.execute(
                f"UPDATE {table} SET weight_kg = NULL"
                + (f", {source_col} = NULL" if source_col else "")
                + " WHERE weight_kg < ?",
                (MIN_WEIGHT_KG,),
            )
        for name, extractor in EXTRA_EXTRACTORS.items():
            if extra and extra.get(name):
                counts.update(extractor(extra[name], con))
        _meta(con, counts)
        con.commit()
        con.execute("VACUUM")
        con.close()
        _publish(tmp, out_path)
        return counts
    finally:
        garmin.close()
        activity.close()
        tmp.unlink(missing_ok=True)


def _publish(tmp: Path, out_path: Path) -> None:
    """Atomically move the built database to out_path (gzip if .gz)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    staging = out_path.with_suffix(out_path.suffix + ".tmp")
    if out_path.suffix == ".gz":
        with open(tmp, "rb") as src, gzip.open(staging, "wb", compresslevel=9) as dst:
            shutil.copyfileobj(src, dst)
    else:
        shutil.copyfile(tmp, staging)
    os.replace(staging, out_path)


def _copy(src: sqlite3.Connection, con: sqlite3.Connection, table: str, sql: str) -> int:
    rows = src.execute(sql).fetchall()
    cols = [d[0] for d in src.execute(sql).description]
    con.execute(f"CREATE TABLE {table} ({', '.join(cols)})")
    con.executemany(
        f"INSERT INTO {table} VALUES ({', '.join('?' * len(cols))})", rows
    )
    return len(rows)


def _daily_garmin(garmin: sqlite3.Connection, con: sqlite3.Connection) -> int:
    extra = {}
    for date, raw in garmin.execute(
        "SELECT date, raw_json FROM health_day WHERE endpoint = 'resume-jour'"
    ):
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            continue
        extra[date] = {
            col: payload.get(field) for field, col in RESUME_FIELDS.items()
        }

    base_cols = [
        "date", "steps", "steps_distance_m AS distance_m", "floors",
        "calories_total", "calories_active", "hr_min", "hr_max", "hr_resting",
        "intensity_moderate", "intensity_vigorous", "stress_avg",
        "body_battery_charged", "body_battery_drained", "body_battery_max",
        "hydration_ml", "respiration_avg", "sleep_seconds",
        "sleep_deep_seconds", "sleep_rem_seconds", "sleep_score",
        "weight_g / 1000.0 AS weight_kg", "vo2max",
    ]
    rows = garmin.execute(
        f"SELECT {', '.join(base_cols)} FROM daily ORDER BY date"
    ).fetchall()
    names = [d[0] for d in garmin.execute(
        f"SELECT {', '.join(base_cols)} FROM daily LIMIT 0"
    ).description]
    extra_cols = sorted(RESUME_FIELDS.values())
    all_cols = names + extra_cols
    con.execute(
        f"CREATE TABLE daily_garmin ({', '.join(all_cols)}, PRIMARY KEY (date))"
    )
    merged = []
    for row in rows:
        record = dict(zip(names, row))
        record.update(extra.get(record["date"], {}))
        merged.append([record.get(col) for col in all_cols])
    con.executemany(
        f"INSERT INTO daily_garmin VALUES ({', '.join('?' * len(all_cols))})",
        merged,
    )
    return len(merged)


def _sleep_night(garmin: sqlite3.Connection, con: sqlite3.Connection) -> int:
    nights = {}
    for (raw,) in garmin.execute(
        "SELECT raw_json FROM health_range WHERE endpoint = 'sommeil'"
    ):
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            continue
        for night in payload if isinstance(payload, list) else []:
            if isinstance(night, dict) and night.get("calendarDate"):
                nights[night["calendarDate"]] = night

    con.execute(
        """CREATE TABLE sleep_night (
            date TEXT PRIMARY KEY, start_utc INTEGER, end_utc INTEGER,
            sleep_seconds INTEGER, deep_seconds INTEGER, light_seconds INTEGER,
            rem_seconds INTEGER, awake_seconds INTEGER, score INTEGER,
            avg_stress REAL, awake_count INTEGER, respiration_avg REAL)"""
    )
    rows = []
    for date in sorted(nights):
        n = nights[date]
        score = ((n.get("sleepScores") or {}).get("overall") or {}).get("value")
        rows.append((
            date,
            _epoch_s(n.get("sleepStartTimestampGMT")),
            _epoch_s(n.get("sleepEndTimestampGMT")),
            n.get("sleepTimeSeconds"), n.get("deepSleepSeconds"),
            n.get("lightSleepSeconds"), n.get("remSleepSeconds"),
            n.get("awakeSleepSeconds"), score, n.get("avgSleepStress"),
            n.get("awakeCount"), n.get("averageRespirationValue"),
        ))
    con.executemany("INSERT INTO sleep_night VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def _epoch_s(value) -> int | None:
    return int(value // 1000) if isinstance(value, (int, float)) else None


def _hourly(garmin, con, table, source, column, where) -> int:
    con.execute(
        f"""CREATE TABLE {table} (
            hour_utc INTEGER PRIMARY KEY, avg_value REAL,
            min_value REAL, max_value REAL, n INTEGER)"""
    )
    # Aggregate in the source database, insert here: keeps one code path
    # without ATTACH (source is opened read-only).
    rows = garmin.execute(
        f"""SELECT (ts_utc / 3600) * 3600, AVG({column}), MIN({column}),
                   MAX({column}), COUNT(*)
            FROM {source} WHERE {where} GROUP BY 1 ORDER BY 1"""
    ).fetchall()
    con.executemany(f"INSERT INTO {table} VALUES (?,?,?,?,?)", rows)
    return len(rows)


def _meta(con: sqlite3.Connection, counts: dict) -> None:
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    con.executemany(
        "INSERT INTO meta VALUES (?, ?)",
        [
            ("schema_version", SCHEMA_VERSION),
            ("built_at", datetime.now(timezone.utc).isoformat(timespec="seconds")),
        ],
    )
    con.execute(
        "CREATE TABLE sources (source TEXT PRIMARY KEY, data_through TEXT,"
        " rows INTEGER, note TEXT)"
    )
    through = {
        "garmin_daily": ("daily_garmin", "date", "Garmin daily summaries"),
        "consolidated_daily": (
            "daily_consolidated", "date",
            "Multi-source consolidated daily (Withings/Xiaomi/Garmin/Fit)",
        ),
        "sleep": ("sleep_night", "date", "Garmin sleep nights"),
        "heart_rate_hourly": ("hr_hourly", "hour_utc", "Garmin intraday HR, hourly"),
        "stress_hourly": ("stress_hourly", "hour_utc", "Garmin intraday stress, hourly"),
        "activities": ("activities", "start_local", "Garmin activities summary"),
        "anki": ("anki_daily", "date", "Anki reviews per deck (Autosync backup)"),
        "podcast": ("podcast_episodes", "playback_date",
                    "Podcast Addict listened episodes (Autosync backup)"),
        "msp": ("msp_dividends", "date", "My Stock Portfolio dividends"),
        "train": ("train_trips", "Date", "Train trips (Google Sheet)"),
        "plane": ("plane_trips", "Date", "Plane trips (Google Sheet)"),
        "car": ("car_fuel", "date", "Fuelio car fuel log"),
    }
    existing = {row[0] for row in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    for source, (table, col, note) in through.items():
        if table not in existing:
            continue
        value = con.execute(f'SELECT MAX("{col}") FROM {table}').fetchone()[0]
        if isinstance(value, int):
            value = datetime.fromtimestamp(value, timezone.utc).date().isoformat()
        con.execute(
            "INSERT INTO sources VALUES (?, ?, ?, ?)",
            (source, str(value)[:10] if value else None, counts[table], note),
        )



# --- Optional extra sources -------------------------------------------------
# Each extractor takes a raw source file (downloaded from Drive/Sheets by
# the daily job into data/raw/) and writes aggregate tables only.

def _unzstd(payload: bytes) -> bytes:
    """Decompress zstd bytes (stdlib if present, else the zstd CLI)."""
    try:
        from compression import zstd
        return zstd.decompress(payload)
    except ImportError:
        pass
    import subprocess
    result = subprocess.run(
        ["zstd", "-d", "-c", "-q"], input=payload, capture_output=True)
    if result.returncode != 0:
        raise ValueError("zstd decompression of Anki database failed")
    return result.stdout


def _anki(path, con: sqlite3.Connection) -> dict:
    path = Path(path)
    # AnkiDroid automatic backups / collection exports are zip archives
    # (.colpkg/.apkg) containing collection.anki2; accept them directly
    # so a folder sync of the backups directory needs no unpacking.
    import zipfile
    tmp = None
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            # New exports: collection.anki21b is the real database,
            # zstd-compressed; collection.anki2 beside it is a legacy
            # dummy. Older exports only carry collection.anki2.
            if "collection.anki21b" in names:
                payload = _unzstd(archive.read("collection.anki21b"))
            elif "collection.anki2" in names:
                payload = archive.read("collection.anki2")
            else:
                raise ValueError(f"no Anki database inside {path}")
            tmp = Path(tempfile.mkstemp(suffix=".anki2")[1])
            tmp.write_bytes(payload)
        path = tmp
    src = _ro(path)
    decks = {row[0]: row[1].replace("\x1f", "::")
             for row in src.execute("SELECT id, name FROM decks")}
    # Daily reviews per deck, Paris date with the 3am day boundary Anki uses.
    con.execute("CREATE TABLE anki_daily (date TEXT, deck TEXT, reviews INTEGER,"
                " time_ms INTEGER)")
    daily = {}
    card_deck = dict(src.execute("SELECT id, did FROM cards"))
    for rev_id, cid, time_ms in src.execute("SELECT id, cid, time FROM revlog"):
        deck = decks.get(card_deck.get(cid), "Unknown")
        moment = datetime.fromtimestamp(rev_id / 1000, timezone.utc)
        from datetime import timedelta
        from zoneinfo import ZoneInfo
        day = (moment.astimezone(ZoneInfo("Europe/Paris"))
               - timedelta(hours=3)).date().isoformat()
        key = (day, deck)
        count, total = daily.get(key, (0, 0))
        daily[key] = (count + 1, total + (time_ms or 0))
    con.executemany("INSERT INTO anki_daily VALUES (?,?,?,?)",
                    [(d, deck, n, t) for (d, deck), (n, t) in sorted(daily.items())])

    # HSK progression: cards per level, mature share, cumulative cards seen.
    import re
    note_hsk = {}
    for nid, tags in src.execute("SELECT id, tags FROM notes"):
        match = re.search(r"HSK(\d)", tags or "")
        if match:
            note_hsk[nid] = f"HSK{match.group(1)}"
    con.execute("CREATE TABLE anki_hsk_progress (hsk TEXT PRIMARY KEY,"
                " cards INTEGER, mature_cards INTEGER)")
    progress = {}
    card_hsk = {}
    for cid, nid, ivl in src.execute("SELECT id, nid, ivl FROM cards"):
        hsk = note_hsk.get(nid)
        if hsk:
            card_hsk[cid] = hsk
            cards, mature = progress.get(hsk, (0, 0))
            progress[hsk] = (cards + 1, mature + (1 if ivl == 200 else 0))
    con.executemany("INSERT INTO anki_hsk_progress VALUES (?,?,?)",
                    [(h, c, m) for h, (c, m) in sorted(progress.items())])

    con.execute("CREATE TABLE anki_hsk_cumulative (date TEXT, hsk TEXT,"
                " cards_seen INTEGER)")
    first_seen = {}
    for rev_id, cid in src.execute("SELECT id, cid FROM revlog ORDER BY id"):
        if cid in card_hsk and cid not in first_seen:
            day = datetime.fromtimestamp(
                rev_id / 1000, timezone.utc).date().isoformat()
            first_seen[cid] = (day, card_hsk[cid])
    cumulative = {}
    seen = {}
    for day, hsk in sorted(first_seen.values()):
        seen[hsk] = seen.get(hsk, 0) + 1
        cumulative[(day, hsk)] = seen[hsk]
    con.executemany("INSERT INTO anki_hsk_cumulative VALUES (?,?,?)",
                    [(d, h, n) for (d, h), n in sorted(cumulative.items())])
    src.close()
    if tmp is not None:
        tmp.unlink(missing_ok=True)
    return {"anki_daily": len(daily), "anki_hsk_progress": len(progress),
            "anki_hsk_cumulative": len(cumulative)}


def _podcast(path, con: sqlite3.Connection) -> dict:
    path = Path(path)
    import zipfile
    with zipfile.ZipFile(path) as archive:
        payload = archive.read("podcastAddict.db")
    tmp = Path(tempfile.mkstemp(suffix=".db")[1])
    try:
        tmp.write_bytes(payload)
        src = _ro(tmp)
        con.execute("CREATE TABLE podcast_episodes (podcast TEXT, episode TEXT,"
                    " duration_h REAL, playback_date TEXT, thumbnail_url TEXT)")
        rows = []
        for podcast, episode, duration, played, url in src.execute(
            """SELECT p.name, e.name, e.duration, e.playbackDate, b.url
               FROM episodes e
               JOIN podcasts p ON p._id = e.podcast_id
               LEFT JOIN bitmaps b ON b._id = p.thumbnail_id
               WHERE e.seen_status = 1 AND e.duration != -1
                 AND e.playbackDate != -1
               ORDER BY e.playbackDate"""
        ):
            hours = _duration_hours(duration)
            if hours is None:
                continue
            day = datetime.fromtimestamp(
                played / 1000, timezone.utc).date().isoformat()
            rows.append((podcast, episode, hours, day, url))
        con.executemany("INSERT INTO podcast_episodes VALUES (?,?,?,?,?)", rows)
        src.close()
        return {"podcast_episodes": len(rows)}
    finally:
        tmp.unlink(missing_ok=True)


def _duration_hours(duration) -> float | None:
    text = str(duration).strip()
    if len(text) == 5:
        text = "00:" + text
    parts = text.split(":")
    try:
        values = [float(part) for part in parts]
    except ValueError:
        return None
    if len(values) == 3:
        return values[0] + values[1] / 60 + values[2] / 3600
    if len(values) == 2:
        return values[0] / 60 + values[1] / 3600
    return None


def _msp(path, con: sqlite3.Connection) -> dict:
    path = Path(path)
    import csv
    con.execute("CREATE TABLE msp_dividends (date TEXT, symbol TEXT, name TEXT,"
                " amount REAL, currency TEXT, portfolio TEXT)")
    rows = []
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row.get("Type") != "Dividend" or not row.get("Transaction Date"):
                continue
            if row.get("Portfolio") == "Kelly":
                continue  # someone else's portfolio, not Hugo's
            try:
                amount = float(row["Shares Owned"])
            except (TypeError, ValueError):
                continue
            rows.append((row["Transaction Date"].split()[0], row["Symbol"],
                         row["Name"], amount, row["Currency"],
                         row["Portfolio"]))
    rows.sort()
    con.executemany("INSERT INTO msp_dividends VALUES (?,?,?,?,?,?)", rows)
    return {"msp_dividends": len(rows)}


def _sheet_trips(path, con: sqlite3.Connection, table: str,
                 columns: list[str]) -> dict:
    values = json.loads(Path(path).read_text(encoding="utf-8"))["values"]
    header, body = values[0], values[1:]
    index = {name: header.index(name) for name in columns}
    con.execute(f"CREATE TABLE {table} ({', '.join(columns)})")
    rows = []
    for row in body:
        if len(row) < len(header) or not row[index["Date"]]:
            continue
        rows.append(tuple(
            float(row[index[col]]) if col in ("Distance", "Carbon_Footprint")
            else row[index[col]]
            for col in columns
        ))
    rows.sort(key=lambda r: r[columns.index("Date")])
    con.executemany(
        f"INSERT INTO {table} VALUES ({', '.join('?' * len(columns))})", rows)
    return {table: len(rows)}


def _car(paths, con: sqlite3.Connection) -> dict:
    import csv
    con.execute("CREATE TABLE car_fuel (vehicle TEXT, date TEXT, odo_km REAL,"
                " fuel_l REAL, full TEXT, price REAL, distance_km REAL,"
                " consumption_l100 REAL, carbon_kg REAL)")
    total = 0
    for path in paths if isinstance(paths, (list, tuple)) else [paths]:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        vehicle = Path(path).stem
        for i, line in enumerate(lines):
            if '"## Vehicle"' in line and i + 2 < len(lines):
                fields = next(csv.reader([lines[i + 2]]))
                if fields and fields[0]:
                    vehicle = fields[0]
                break
        start = next(i for i, line in enumerate(lines) if '"## Log"' in line)
        reader = csv.DictReader(lines[start + 1:])
        entries = []
        for row in reader:
            if not row.get("Data") or row["Data"].startswith("##"):
                break
            try:
                entries.append({
                    "date": row["Data"][:10],
                    "odo_km": float(row["Odo (km)"]),
                    "fuel_l": float(row["Fuel (litres)"]),
                    "full": row["Full"],
                    "price": float(row["Price (optional)"] or 0) or None,
                })
            except (TypeError, ValueError):
                continue
        entries.sort(key=lambda e: e["odo_km"])
        previous = None
        for entry in entries:
            distance = entry["odo_km"] - previous["odo_km"] if previous else None
            consumption = (entry["fuel_l"] / distance * 100
                           if distance and distance > 0 else None)
            # 2.28 kg CO2 per litre of gasoline, halved for load factor,
            # as in the original Carbon Footprint page.
            carbon = entry["fuel_l"] * 2.28 / 2
            con.execute("INSERT INTO car_fuel VALUES (?,?,?,?,?,?,?,?,?)",
                        (vehicle, entry["date"], entry["odo_km"],
                         entry["fuel_l"], entry["full"], entry["price"],
                         distance, consumption, carbon))
            total += 1
            previous = entry
    return {"car_fuel": total}

EXTRA_EXTRACTORS = {
    "anki": _anki,
    "podcast": _podcast,
    "msp": _msp,
    "train": lambda path, con: _sheet_trips(
        path, con, "train_trips",
        ["Origin", "Destination", "Date", "Train", "Distance",
         "Carbon_Footprint"]),
    "plane": lambda path, con: _sheet_trips(
        path, con, "plane_trips",
        ["Origin", "Destination", "Date", "Airline", "Plane", "Distance",
         "Carbon_Footprint"]),
    "car": _car,
}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--garmin", type=Path, required=True)
    parser.add_argument("--activity", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    for name in EXTRA_EXTRACTORS:
        if name == "car":
            parser.add_argument("--car", type=Path, nargs="+", default=None)
        else:
            parser.add_argument(f"--{name}", type=Path, default=None)
    args = parser.parse_args(argv)
    extra = {name: getattr(args, name) for name in EXTRA_EXTRACTORS}
    counts = build(args.garmin, args.activity, args.out, extra=extra)
    size = args.out.stat().st_size
    print(json.dumps({"out": str(args.out), "bytes": size, "rows": counts}))
    return 0


if __name__ == "__main__":
    sys.exit(main())


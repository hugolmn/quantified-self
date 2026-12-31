#!/usr/bin/env python3
"""Construit garmin.sqlite depuis les bruts immuables.

Sources, par ordre de priorité :
1. data/raw/ : bruts de l'API personnelle Garmin (activités, FIT, santé,
   incrémental quotidien, réhydratations cold storage). Font foi pour
   tout ce que l'API expose.
2. data/export/garmin-export-2026-12-17.zip : export complet du compte
   (17/12/2026), ingéré le 17/12/2026 pour ce que l'API n'exposait pas :
   FC et stress intraday des fichiers monitoring_b (minute brute,
   26/08/2022→16/12/2026 + 14 journées 2016), tension artérielle,
   records personnels, équipement, entraînements, parcours, objectifs,
   zones, seuil lactique, instantanés santé, biométrie historique,
   4 pesées 2012-2014, 130 journées UDS activité seule.
   NON ingérés depuis l'export (archive API égale ou supérieure, ou
   vide) : UDS bien-être, sommeil, poids récent, VO2max max-met,
   âge fitness, FIT d'activités ré-encodés, nutrition.

Règle FC intraday (table intraday_hr, ts_utc = epoch secondes UTC,
source 0 = export, 1 = API) : l'export fait foi sur sa plage ; la
série API (~2 min, lissée) n'est ingérée que pour les journées
locales >= 2026-12-16 (dernier jour export, partiel) et seulement
sur les timestamps absents de l'export. Les bruts API fc-intraday
restent archivés intégralement dans health_day. Stress intraday :
export uniquement (l'API quotidienne ne donne que des agrégats),
donc la table s'arrête au 16/12/2026 jusqu'à un prochain export.

Révisions d'activités (depuis le 18/12/2026, vérification hebdomadaire
src/check_activity_edits.py) : Hugo corrige parfois une activité après
coup (marche sur tapis, distance). La version révisée est archivée sans
écraser l'originale sous data/raw/activities/revisions/<id>/<date>.json
(+ FIT révisé si différent). Pour la table activities, la révision la
plus récente fait foi : résumé, détail, nom, type, distance, durée et,
s'il existe, FIT révisé remplacent les valeurs d'origine ;
revision_detected_at et last_update_date (metadataDTO) tracent la
correction. Les bruts d'origine restent intacts dans data/raw/.

Régénérable à tout moment : la base est un dérivé, les bruts font foi.
Chaque enregistrement JSON garde son brut complet à côté des colonnes
clés. Reconstruction complète quotidienne confirmée par Hugo le
17/12/2026.
"""
import hashlib
import io
import os
import json
import sqlite3
import zipfile
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parent.parent  # pipelines/garmin
# Données personnelles gitignored, hors du repo public (modèle Spotify).
ROOT = CODE_ROOT.parents[1] / "data" / "garmin-archive"
DB = ROOT / "data/processed/garmin.sqlite"
EXPORT = ROOT / "data/export/garmin-export-2026-12-17.zip"
# Dernier jour couvert par l'export (partiel) : l'API prend le relais FC.
EXPORT_LAST_DAY = "2026-12-16"

SCHEMA = """
DROP TABLE IF EXISTS activities;
DROP TABLE IF EXISTS health_range;
DROP TABLE IF EXISTS health_day;
DROP TABLE IF EXISTS snapshots;
DROP TABLE IF EXISTS daily;
DROP TABLE IF EXISTS intraday_hr;
DROP TABLE IF EXISTS intraday_stress;
DROP TABLE IF EXISTS blood_pressure;
DROP TABLE IF EXISTS personal_records;
DROP TABLE IF EXISTS gear;
DROP TABLE IF EXISTS gear_activities;
DROP TABLE IF EXISTS workouts_saved;
DROP TABLE IF EXISTS courses;
DROP TABLE IF EXISTS user_goals;
DROP TABLE IF EXISTS zones;
DROP TABLE IF EXISTS health_snapshots;
DROP TABLE IF EXISTS biometrics_history;
DROP TABLE IF EXISTS uds_activity_only;
CREATE TABLE activities (
  activity_id INTEGER PRIMARY KEY,
  start_local TEXT, start_gmt TEXT, type_key TEXT, name TEXT,
  distance_m REAL, duration_s REAL,
  summary_json TEXT, detail_json TEXT, workouts_json TEXT,
  fit_file TEXT, fit_size INTEGER, fit_sha256 TEXT,
  revision_detected_at TEXT, last_update_date TEXT
);
CREATE INDEX idx_activities_start ON activities(start_local);
CREATE INDEX idx_activities_type ON activities(type_key);
CREATE TABLE health_range (
  endpoint TEXT, start TEXT, end TEXT, raw_json TEXT,
  PRIMARY KEY (endpoint, start, end)
);
CREATE TABLE health_day (
  endpoint TEXT, date TEXT, raw_json TEXT,
  PRIMARY KEY (endpoint, date)
);
CREATE INDEX idx_health_day_date ON health_day(date);
CREATE TABLE snapshots (
  name TEXT, date TEXT, raw_json TEXT, PRIMARY KEY (name, date)
);
CREATE TABLE daily (
  date TEXT PRIMARY KEY,
  steps INTEGER, steps_distance_m REAL, floors INTEGER,
  calories_total REAL, calories_active REAL,
  hr_min INTEGER, hr_max INTEGER, hr_resting INTEGER,
  intensity_moderate INTEGER, intensity_vigorous INTEGER,
  stress_avg REAL, body_battery_charged INTEGER,
  body_battery_drained INTEGER, body_battery_max INTEGER,
  hydration_ml INTEGER, respiration_avg REAL,
  sleep_seconds INTEGER, sleep_deep_seconds INTEGER,
  sleep_rem_seconds INTEGER, sleep_score INTEGER,
  weight_g REAL, vo2max REAL
);
-- FC intraday : ts_utc epoch secondes, source 0=export monitoring_b,
-- 1=API fc-intraday (relais après l'export, voir docstring).
CREATE TABLE intraday_hr (
  ts_utc INTEGER PRIMARY KEY, bpm INTEGER NOT NULL, source INTEGER NOT NULL
) WITHOUT ROWID;
-- Stress intraday export uniquement (messages stress_level monitoring_b).
CREATE TABLE intraday_stress (
  ts_utc INTEGER PRIMARY KEY, stress_level INTEGER NOT NULL,
  source INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE blood_pressure (
  measured_local TEXT, systolic INTEGER, diastolic INTEGER, pulse INTEGER,
  raw_json TEXT
);
CREATE TABLE personal_records (
  record_id INTEGER PRIMARY KEY, activity_id INTEGER, type TEXT,
  value REAL, current INTEGER, confirmed INTEGER,
  start_gmt TEXT, created_date TEXT, raw_json TEXT
);
CREATE TABLE gear (
  gear_pk INTEGER PRIMARY KEY, model TEXT, type TEXT, status TEXT,
  date_begin TEXT, date_end TEXT, retired_date TEXT, raw_json TEXT
);
CREATE TABLE gear_activities (
  gear_pk INTEGER, activity_id INTEGER,
  PRIMARY KEY (gear_pk, activity_id)
);
CREATE TABLE workouts_saved (
  workout_id INTEGER PRIMARY KEY, name TEXT, sport_key TEXT,
  created_date TEXT, updated_date TEXT, raw_json TEXT
);
CREATE TABLE courses (
  name TEXT, created_date TEXT, updated_date TEXT,
  elevation_gain_m REAL, elevation_loss_m REAL, raw_json TEXT
);
CREATE TABLE user_goals (
  category TEXT, type TEXT, start_date TEXT, end_date TEXT,
  goal_value TEXT, raw_json TEXT
);
CREATE TABLE zones (kind TEXT, sport TEXT, raw_json TEXT);
CREATE TABLE health_snapshots (
  date TEXT, name TEXT, type TEXT, raw_json TEXT
);
CREATE TABLE biometrics_history (
  date TEXT, field TEXT, value REAL, raw_json TEXT
);
CREATE INDEX idx_biometrics_field_date ON biometrics_history(field, date);
CREATE TABLE uds_activity_only (
  date TEXT PRIMARY KEY, distance_m INTEGER,
  calories_total REAL, calories_active REAL, raw_json TEXT
);
"""


def load(path):
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def load_json_text(text):
    try:
        return json.loads(text)
    except Exception:
        return None


def load_activity_revisions(root=ROOT):
    """Dernière révision archivée par activité : {id: contenu}.

    Révisions écrites par src/check_activity_edits.py sous
    data/raw/activities/revisions/<id>/<date-de-constat>.json.
    La plus récente (detected_at) fait foi pour la table activities.
    """
    revisions = {}
    rev_root = root / "data/raw/activities/revisions"
    if rev_root.exists():
        for f in sorted(rev_root.glob("*/*.json")):
            content = load(f)
            if not content or content.get("activity_id") is None:
                continue
            aid = content["activity_id"]
            prev = revisions.get(aid)
            if prev is None or content.get("detected_at", "") >= prev.get("detected_at", ""):
                revisions[aid] = content
    return revisions


# --- Parseur FIT minimal (monitoring_b : FC + stress intraday) ---
# Adapté de src/export/analyse_fit.py. Sortie anticipée dès que le
# type file_id est connu et différent de monitoring_b (32).
FIT_EPOCH = 631065600  # 1989-12-31 00:00 UTC
_WANT = {(0, 0), (55, 253), (55, 27), (55, 26), (227, 0), (227, 1)}


def parse_monitoring_fit(data):
    """Retourne (hr, stress) : listes de (ts_utc, valeur), ou None si
    le fichier n'est pas un monitoring_b."""
    if len(data) < 14 or data[8:12] != b".FIT":
        return None
    hdr = data[0]
    end = min(len(data), hdr + int.from_bytes(data[4:8], "little"))
    pos = hdr
    defs = {}
    last_ts = None
    hr, stress = [], []
    while pos < end:
        b = data[pos]
        pos += 1
        if b & 0x80:  # en-tête timestamp compressé
            local = (b >> 5) & 0x3
            if last_ts is not None:
                ts = (last_ts & ~0x1F) | (b & 0x1F)
                if ts < last_ts:
                    ts += 0x20
                last_ts = ts
        elif b & 0x40:  # définition
            local = b & 0x0F
            endian = "big" if data[pos + 1] else "little"
            gnum = int.from_bytes(data[pos + 2:pos + 4], endian)
            nfields = data[pos + 4]
            pos += 5
            fields, off = {}, 0
            for _ in range(nfields):
                fnum, fsize = data[pos], data[pos + 1]
                if (gnum, fnum) in _WANT:
                    fields[fnum] = (off, fsize, endian)
                off += fsize
                pos += 3
            if b & 0x20:  # champs développeur
                for _ in range(data[pos]):
                    off += data[pos + 1]
                    pos += 3
            defs[local] = (gnum, off, fields)
            continue
        else:
            local = b & 0x0F
        d = defs.get(local)
        if d is None:
            break
        gnum, size, fields = d
        start = pos
        pos += size
        if pos > end + 2:
            break
        if not fields:
            continue

        def val(fnum):
            f = fields.get(fnum)
            if f is None:
                return None
            o, s, e = f
            return int.from_bytes(data[start + o:start + o + s], e)

        ts_field = val(253)
        if ts_field is not None and ts_field != 0xFFFFFFFF \
                and ts_field > 0x10000000:
            last_ts = ts_field + FIT_EPOCH
        ts16 = val(26) if gnum == 55 else None
        if ts16 is not None and ts16 != 0xFFFF and last_ts is not None:
            fit_last = last_ts - FIT_EPOCH
            cand = (fit_last & ~0xFFFF) | ts16
            if cand < fit_last - 32768:
                cand += 0x10000
            elif cand > fit_last + 32768:
                cand -= 0x10000
            last_ts = cand + FIT_EPOCH
        if gnum == 0:
            t = val(0)
            if t is not None and t != 0xFF and t != 32:
                return None  # pas un monitoring_b
        elif gnum == 55:
            bpm = val(27)
            if bpm is not None and bpm != 0xFF and bpm > 0 and last_ts:
                hr.append((last_ts, bpm))
        elif gnum == 227:
            sv, st = val(0), val(1)
            if sv is not None and sv != 0x7FFF and st \
                    and st != 0xFFFFFFFF:
                if sv >= 0x8000:
                    sv -= 0x10000
                if sv >= 0:
                    stress.append((st + FIT_EPOCH, sv))
    return hr, stress


def export_load(z, pattern):
    """Tous les enregistrements JSON de l'export dont le nom contient
    pattern (listes aplaties)."""
    out = []
    for n in sorted(z.namelist()):
        if pattern in n and n.endswith(".json"):
            d = json.loads(z.read(n))
            out += d if isinstance(d, list) else [d]
    return out


def export_load_inner(z, pattern, key):
    out = []
    for item in export_load(z, pattern):
        out += item.get(key) or []
    return out


def ingest_export(cur, daily):
    """Ingère les uniques de l'export complet. daily : dict des lignes
    quotidiennes en cours de construction (pour les 4 pesées anciennes)."""
    if not EXPORT.exists():
        print("export absent, ingestion export sautée")
        return
    z = zipfile.ZipFile(EXPORT)

    # FC + stress intraday des monitoring_b (déduplication par timestamp)
    hr, stress = {}, {}
    for part in sorted(n for n in z.namelist() if n.endswith(".zip")
                       and "UploadedFiles" in n):
        inner = zipfile.ZipFile(io.BytesIO(z.read(part)))
        for info in inner.infolist():
            if not info.filename.lower().endswith(".fit"):
                continue
            r = parse_monitoring_fit(inner.read(info.filename))
            if r is None:
                continue
            for ts, bpm in r[0]:
                hr[ts] = bpm
            for ts, sv in r[1]:
                stress[ts] = sv
    cur.executemany("INSERT INTO intraday_hr VALUES (?,?,0)",
                    sorted(hr.items()))
    cur.executemany("INSERT INTO intraday_stress VALUES (?,?,0)",
                    sorted(stress.items()))

    # Relais API FC : journées >= dernier jour export, timestamps absents
    api_hr = {}
    for f in sorted((ROOT / "data/raw/incremental").glob(
            "*/health-jour/fc-intraday.json")):
        if f.parent.parent.name < EXPORT_LAST_DAY:
            continue
        for ms, bpm in (load(f) or {}).get("heartRateValues") or []:
            if bpm:
                api_hr.setdefault(ms // 1000, bpm)
    cur.executemany("INSERT OR IGNORE INTO intraday_hr VALUES (?,?,1)",
                    sorted(api_hr.items()))

    # Tension artérielle
    for b in export_load(z, "BloodPressure"):
        cd = b["metaData"]["calendarDate"]
        measured = (f"{cd[0]:04d}-{cd[1]:02d}-{cd[2]:02d}T"
                    f"{cd[3]:02d}:{cd[4]:02d}:{cd[5]:02d}"
                    if isinstance(cd, list) else str(cd))
        bp = b.get("bloodPressure") or {}
        cur.execute("INSERT INTO blood_pressure VALUES (?,?,?,?,?)",
                    (measured, bp.get("systolic"), bp.get("diastolic"),
                     bp.get("pulse"), json.dumps(b, ensure_ascii=False)))

    # Records personnels
    for p in export_load_inner(z, "personalRecord", "personalRecords"):
        cur.execute(
            "INSERT OR REPLACE INTO personal_records VALUES (?,?,?,?,?,?,?,?,?)",
            (p.get("personalRecordId"), p.get("activityId"),
             p.get("personalRecordType"), p.get("value"),
             1 if p.get("current") else 0,
             1 if p.get("confirmed") else 0,
             p.get("prStartTimeGMT"), p.get("createdDate"),
             json.dumps(p, ensure_ascii=False)))

    # Équipement + liens activité
    for g in export_load_inner(z, "_gear", "gearDTOS"):
        cur.execute("INSERT OR REPLACE INTO gear VALUES (?,?,?,?,?,?,?,?)",
                    (g.get("gearPk"), g.get("customMakeModel"),
                     g.get("gearTypeName"), g.get("gearStatusName"),
                     g.get("dateBegin"), g.get("dateEnd"),
                     g.get("retiredDate"),
                     json.dumps(g, ensure_ascii=False)))
    for item in export_load(z, "_gear"):
        for links in (item.get("gearActivityDTOs") or {}).values():
            for link in links:
                cur.execute(
                    "INSERT OR IGNORE INTO gear_activities VALUES (?,?)",
                    (link.get("gearPk"), link.get("activityId")))

    # Entraînements sauvegardés, parcours, objectifs
    for w in export_load_inner(z, "_workout", "workoutList"):
        cur.execute(
            "INSERT OR REPLACE INTO workouts_saved VALUES (?,?,?,?,?,?)",
            (w.get("workoutId"), w.get("workoutName"),
             (w.get("sportType") or {}).get("sportTypeKey"),
             w.get("createdDate"), w.get("updatedDate"),
             json.dumps(w, ensure_ascii=False)))
    for c in export_load(z, "courses"):
        cur.execute("INSERT INTO courses VALUES (?,?,?,?,?,?)",
                    (c.get("courseName"), c.get("createDate"),
                     c.get("updateDate"), c.get("elevationGainMeter"),
                     c.get("elevationLossMeter"),
                     json.dumps(c, ensure_ascii=False)))
    for g in export_load(z, "UserGoal"):
        cur.execute("INSERT INTO user_goals VALUES (?,?,?,?,?,?)",
                    (g.get("userGoalCategory"), g.get("userGoalType"),
                     (g.get("startDate") or {}).get("date"),
                     (g.get("endDate") or {}).get("date"),
                     g.get("goalValue"),
                     json.dumps(g, ensure_ascii=False)))

    # Zones FC / puissance + seuil lactique
    for kind, pattern in (("heart_rate", "heartRateZones"),
                          ("power", "powerZones"),
                          ("lactate_threshold", "bioMetrics_latest")):
        for item in export_load(z, pattern):
            cur.execute("INSERT INTO zones VALUES (?,?,?)",
                        (kind, item.get("sport"),
                         json.dumps(item, ensure_ascii=False)))

    # Instantanés santé (wellnessActivities)
    for s in export_load(z, "wellnessActivities"):
        cur.execute("INSERT INTO health_snapshots VALUES (?,?,?,?)",
                    (s.get("calendarDate"), s.get("activityName"),
                     s.get("wellnessActivityType"),
                     json.dumps(s, ensure_ascii=False)))

    # Biométrie historique (hors poids récent, déjà dans daily via API ;
    # les pesées antérieures à l'archive rejoignent daily + cette table)
    archive_weight_min = min(
        (d for d, r in daily.items() if r.get("weight_g")), default=None)
    for b in export_load(z, "userBioMetrics.json"):
        day = b["metaData"]["calendarDate"][:10]
        raw = json.dumps(b, ensure_ascii=False)
        for field in ("vo2MaxRunning", "vo2MaxCycling", "height",
                      "activityClass", "lactateThresholdSpeed",
                      "lactateThresholdHearRate"):
            if isinstance(b.get(field), (int, float)) and b[field] > 0:
                cur.execute(
                    "INSERT INTO biometrics_history VALUES (?,?,?,?)",
                    (day, field, b[field], raw))
        weight = (b.get("weight") or {}).get("weight")
        if weight and archive_weight_min and day < archive_weight_min:
            cur.execute("INSERT INTO biometrics_history VALUES (?,?,?,?)",
                        (day, "weight_g", weight, raw))
            daily.setdefault(day, {"date": day})["weight_g"] = weight

    # Journées UDS activité seule (distance/calories, pas de bien-être :
    # absentes de la série pas API)
    for u in export_load(z, "UDSFile"):
        if u.get("includesActivityData") \
                and not u.get("includesWellnessData"):
            cur.execute(
                "INSERT OR REPLACE INTO uds_activity_only VALUES (?,?,?,?,?)",
                (u["calendarDate"], u.get("totalDistanceMeters"),
                 u.get("totalKilocalories"), u.get("activeKilocalories"),
                 json.dumps(u, ensure_ascii=False)))


def schema_gate(path):
    """Contract gate (exit 5 on drift): 18-table SQLite schema, read-only."""
    import sys as _sys
    _sys.path.insert(0, str(CODE_ROOT))
    from contracts.validators import validate_garmin_sqlite
    result = validate_garmin_sqlite(path)
    if not result.ok:
        raise SystemExit(5)
    return result


def main():
    DB.parent.mkdir(parents=True, exist_ok=True)
    # Pre-build gate: DDL in this file must match the 18-table contract
    # (validating the old DB would block a rebuild that fixes drift).
    import re as _re, sys as _sys
    _sys.path.insert(0, str(CODE_ROOT))
    from contracts._core import load_schema as _load
    _ddl = set(_re.findall(r"CREATE TABLE (\w+)", SCHEMA))
    if _ddl != set(_load("garmin_sqlite")["tables"]):
        print("contrat SQLite: DDL != contrat 18 tables (exit 5)")
        raise SystemExit(5)
    tmp_db = DB.with_suffix(DB.suffix + ".tmp")
    tmp_db.unlink(missing_ok=True)
    con = sqlite3.connect(tmp_db)
    con.executescript(SCHEMA)
    cur = con.cursor()

    # Activités
    summaries = {}
    for f in sorted((ROOT / "data/raw/activities/search").glob("*.json")):
        for a in load(f) or []:
            summaries[a["activityId"]] = a
    for f in sorted((ROOT / "data/raw/incremental").glob("*/activities-search.json")):
        for a in load(f) or []:
            summaries[a["activityId"]] = a
    revisions = load_activity_revisions()
    for aid, a in summaries.items():
        detail_p = ROOT / "data/raw/activities/detail" / f"{aid}.json"
        workouts_p = ROOT / "data/raw/activities/workouts" / f"{aid}.json"
        fit_p = ROOT / "data/raw/fit" / f"{aid}.zip"
        detail_json = detail_p.read_text() if detail_p.exists() else None
        revision_detected_at = None
        # Révision la plus récente : elle fait foi (voir docstring).
        rev = revisions.get(aid)
        if rev:
            if rev.get("summary"):
                a = rev["summary"]
            if rev.get("detail"):
                detail_json = json.dumps(rev["detail"], ensure_ascii=False)
            revision_detected_at = rev.get("detected_at")
            rev_fit = (rev.get("fit") or {}).get("file")
            if rev_fit and (ROOT / rev_fit).exists():
                fit_p = ROOT / rev_fit
        fit_size = fit_sha = None
        if fit_p.exists():
            data = fit_p.read_bytes()
            fit_size = len(data)
            fit_sha = hashlib.sha256(data).hexdigest()
        last_update_date = None
        if detail_json:
            detail_obj = load_json_text(detail_json)
            last_update_date = ((detail_obj or {}).get("metadataDTO") or {}).get("lastUpdateDate")
        cur.execute(
            "INSERT INTO activities VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, a.get("startTimeLocal"), a.get("startTimeGMT"),
             (a.get("activityType") or {}).get("typeKey"),
             a.get("activityName"), a.get("distance"), a.get("duration"),
             json.dumps(a, ensure_ascii=False),
             detail_json,
             workouts_p.read_text() if workouts_p.exists() else None,
             str(fit_p.relative_to(ROOT)) if fit_p.exists() else None,
             fit_size, fit_sha, revision_detected_at, last_update_date))

    # Santé en plages
    for endpoint_dir in sorted((ROOT / "data/raw/health").iterdir()):
        for f in sorted(endpoint_dir.glob("*.json")):
            start, end = f.stem.split("_")
            cur.execute("INSERT INTO health_range VALUES (?,?,?,?)",
                        (endpoint_dir.name, start, end, f.read_text()))

    # Santé jour par jour
    day_root = ROOT / "data/raw/health-jour"
    if day_root.exists():
        for endpoint_dir in sorted(day_root.iterdir()):
            for f in sorted(endpoint_dir.glob("*.json")):
                cur.execute("INSERT INTO health_day VALUES (?,?,?)",
                            (endpoint_dir.name, f.stem, f.read_text()))

    # Instantanés
    for f in sorted((ROOT / "data/raw/snapshots").glob("*.json")):
        name, _, day = f.stem.rpartition("_")
        cur.execute("INSERT INTO snapshots VALUES (?,?,?)",
                    (name, day, f.read_text()))

    # Incrémental quotidien : journées terminées, fait foi sur le rattrapage
    inc = ROOT / "data/raw/incremental"
    if inc.exists():
        for day_dir in sorted(inc.iterdir()):
            day = day_dir.name
            for f in sorted((day_dir / "health").glob("*.json")):
                cur.execute("INSERT OR REPLACE INTO health_range VALUES (?,?,?,?)",
                            (f.stem, day, day, f.read_text()))
            for f in sorted((day_dir / "health-jour").glob("*.json")):
                cur.execute("INSERT OR REPLACE INTO health_day VALUES (?,?,?)",
                            (f.stem, day, f.read_text()))
            for f in sorted((day_dir / "snapshots").glob("*.json")):
                cur.execute("INSERT OR REPLACE INTO snapshots VALUES (?,?,?)",
                            (f.stem, day, f.read_text()))

    # Réhydratations cold storage (séries récupérées après rechargement app)
    reh = ROOT / "data/raw/rehydration"
    if reh.exists():
        for endpoint_dir in sorted(reh.iterdir()):
            for f in sorted(endpoint_dir.glob("*.json")):
                cur.execute("INSERT OR REPLACE INTO health_day VALUES (?,?,?)",
                            (endpoint_dir.name, f.stem, f.read_text()))

    # Table quotidienne extraite
    daily = {}

    def row(day):
        return daily.setdefault(day, {"date": day})

    for f in sorted((ROOT / "data/raw/health/resumes-quotidiens").glob("*.json")) + sorted((ROOT / "data/raw/incremental").glob("*/health/resumes-quotidiens.json")):
        for i in (load(f) or {}).get("data", []):
            r = row(i["calendarDate"])
            mv, cal = i.get("movement") or {}, i.get("calories") or {}
            hr, im = i.get("heartRate") or {}, i.get("intensityMinutes") or {}
            st, bb = i.get("stress") or {}, i.get("bodyBattery") or {}
            hy, rp = i.get("hydration") or {}, i.get("respiration") or {}
            r.update(steps=(mv.get("steps") or {}).get("value") if isinstance(mv.get("steps"), dict) else mv.get("steps"),
                     steps_distance_m=(mv.get("steps") or {}).get("distanceInMeters") if isinstance(mv.get("steps"), dict) else None,
                     floors=(mv.get("floorsAscended") or {}).get("value") if isinstance(mv.get("floorsAscended"), dict) else mv.get("floorsAscended"),
                     calories_total=cal.get("burnedTotal"),
                     calories_active=cal.get("burnedActive"),
                     hr_min=hr.get("minValue"), hr_max=hr.get("maxValue"),
                     hr_resting=hr.get("restingValue"),
                     intensity_moderate=im.get("moderate"),
                     intensity_vigorous=im.get("vigorous"),
                     stress_avg=st.get("avgLevel"),
                     body_battery_charged=bb.get("chargedValue"),
                     body_battery_drained=bb.get("drainedValue"),
                     body_battery_max=bb.get("maxValue"),
                     hydration_ml=hy.get("consumedInMl"),
                     respiration_avg=rp.get("avgValue"))
    sleep_items = []
    for f in sorted((ROOT / "data/raw/health/sommeil").glob("*.json")) + sorted((ROOT / "data/raw/incremental").glob("*/health/sommeil.json")):
        sleep_items += load(f) or []
    # Révisions sommeil a posteriori (23/12/2026) : la plus récente fait foi,
    # lues après les bruts d'origine donc écrasent dans le dict daily.
    for f in sorted((ROOT / "data/raw/health/sommeil-revisions").glob("*/*.json")):
        content = load(f) or {}
        if content.get("sleep"):
            sleep_items.append(content["sleep"])
    for i in sleep_items:
        if not i.get("sleepTimeSeconds"):
            continue
        r = row(i["calendarDate"])
        r.update(sleep_seconds=i.get("sleepTimeSeconds"),
                 sleep_deep_seconds=i.get("deepSleepSeconds"),
                 sleep_rem_seconds=i.get("remSleepSeconds"),
                 sleep_score=((i.get("sleepScores") or {})
                              .get("overall") or {}).get("value"))
    for f in sorted((ROOT / "data/raw/health/poids").glob("*.json")) + sorted((ROOT / "data/raw/incremental").glob("*/health/poids.json")):
        for day in (load(f) or {}).get("dailyWeightSummaries") or []:
            latest = day.get("latestWeight") or {}
            # latestWeight est un dict {weight: grammes, ...}
            if latest.get("weight"):
                row(day["summaryDate"])["weight_g"] = latest["weight"]
    for f in sorted((ROOT / "data/raw/health/max-met").glob("*.json")) + sorted((ROOT / "data/raw/incremental").glob("*/health/max-met.json")):
        for i in load(f) or []:
            g = i.get("generic") or {}
            if g.get("calendarDate") and g.get("vo2MaxPreciseValue"):
                row(g["calendarDate"])["vo2max"] = g["vo2MaxPreciseValue"]

    # Uniques de l'export complet (peut ajouter des lignes daily anciennes)
    ingest_export(cur, daily)

    cols = ["date", "steps", "steps_distance_m", "floors", "calories_total", "calories_active",
            "hr_min", "hr_max", "hr_resting", "intensity_moderate",
            "intensity_vigorous", "stress_avg", "body_battery_charged",
            "body_battery_drained", "body_battery_max", "hydration_ml",
            "respiration_avg", "sleep_seconds", "sleep_deep_seconds",
            "sleep_rem_seconds", "sleep_score", "weight_g", "vo2max"]
    cur.executemany(
        f"INSERT INTO daily ({','.join(cols)}) "
        f"VALUES ({','.join('?' * len(cols))})",
        [[r.get(c) if isinstance(r.get(c), (int, float, str)) or r.get(c) is None
          else None for c in cols] for r in daily.values()])

    con.commit()
    for table in ["activities", "health_range", "health_day",
                  "snapshots", "daily", "intraday_hr", "intraday_stress",
                  "blood_pressure", "personal_records", "gear",
                  "gear_activities", "workouts_saved", "courses",
                  "user_goals", "zones", "health_snapshots",
                  "biometrics_history", "uds_activity_only"]:
        n = cur.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        print(table, n)
    integrity = cur.execute("PRAGMA integrity_check").fetchone()[0]
    print("intégrité:", integrity)
    con.close()
    if integrity != "ok":
        tmp_db.unlink(missing_ok=True)
        raise SystemExit(f"intégrité SQLite en échec ({integrity}) : base précédente conservée")
    try:
        schema_gate(tmp_db)  # post-build gate before atomic replace
    except SystemExit:
        tmp_db.unlink(missing_ok=True)
        print("contrat SQLite en échec (exit 5) : base précédente conservée")
        raise
    try:
        os.replace(tmp_db, DB)
    except BaseException:
        tmp_db.unlink(missing_ok=True)
        raise
    print("taille Mo:", round(DB.stat().st_size / 1e6, 1))


if __name__ == "__main__":
    main()

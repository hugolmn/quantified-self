#!/usr/bin/env python3
"""Passage quotidien Garmin : journées entièrement terminées uniquement.

Ne récupère jamais la journée en cours (Europe/Paris). Pour chaque journée
terminée non encore traitée : archive tous les bruts sous
data/raw/incremental/<date>/ (activités du jour + FIT/détail/entraînements
des nouvelles activités dans data/raw/, santé en plage d'un jour, santé
jour par jour, instantanés), reconstruit data/processed/garmin.sqlite
depuis les bruts, puis maintient la synchro Drive Muse/Garmin (
bruts en lots mensuels, reste en miroir exact, voir sync_to_drive.py).
Reprenable : les fichiers présents sont sautés, les manquants des 7
derniers jours sont retentés. La reconstruction SQLite ingère aussi
les uniques de l'export complet du 17/12/2026 (FC/stress intraday
monitoring_b, tension, records…) ; la FC API quotidienne prend le
relais de la table intraday_hr après le 16/12/2026 (voir
build_sqlite.py).
"""
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from garmin_api import GarminClient, GarminError
from garmin_lock import acquire as acquire_lock, GarminLockBusy
import bilan as _bilan

CODE_ROOT = Path(__file__).resolve().parent.parent  # pipelines/garmin
# Données personnelles gitignored, hors du repo public (modèle Spotify).
ROOT = CODE_ROOT.parents[1] / "data" / "garmin-archive"
STATE = ROOT / "state/daily-state.json"
MAX_DAYS_PER_RUN = 14

client = GarminClient()
calls = 0
failures = []

RANGE_TYPES = [
    ("resumes-quotidiens", lambda s, e: ("/usersummary-service/v2/dailysummaries",
     {"startDate": str(s), "endDate": str(e)})),
    ("sommeil", lambda s, e: ("/sleep-service/sleep/dailySleepSummariesByDate",
     {"startDate": str(s), "endDate": str(e)})),
    ("body-battery", lambda s, e: ("/wellness-service/wellness/bodyBattery/reports/daily",
     {"startDate": str(s), "endDate": str(e)})),
    ("stress", lambda s, e: (f"/usersummary-service/stats/stress/daily/{s}/{e}", None)),
    ("pas", lambda s, e: (f"/usersummary-service/stats/steps/daily/{s}/{e}", None)),
    ("hydratation", lambda s, e: (f"/usersummary-service/stats/hydration/daily/{s}/{e}", None)),
    ("hrv", lambda s, e: (f"/hrv-service/hrv/daily/{s}/{e}", None)),
    ("poids", lambda s, e: (f"/weight-service/weight/range/{s}/{e}", None)),
    ("poids-detail", lambda s, e: (f"/weight-service/weight/range/{s}/{e}",
     {"includeAll": "true"})),
    ("objectifs-poids", lambda s, e: (f"/goal-service/goal/user/effective/weightgoal/{s}/{e}", None)),
    ("max-met", lambda s, e: (f"/metrics-service/metrics/maxmet/daily/{s}/{e}", None)),
]
PER_DAY = {
    "resume-jour": lambda d: ("/usersummary-service/usersummary/daily",
                              {"calendarDate": d}),
    "fc-intraday": lambda d: ("/wellness-service/wellness/dailyHeartRate",
                              {"date": d}),
    "spo2": lambda d: (f"/wellness-service/wellness/daily/spo2acclimation/{d}", None),
    "hrv-jour": lambda d: (f"/hrv-service/hrv/{d}", None),
    "age-fitness": lambda d: (f"/fitnessage-service/fitnessage/v2/{d}", None),
    # nutrition retirée le 16/12/2026 à la demande de Hugo : jamais utilisée
}
SNAPSHOTS = [
    ("types-activites", "/activity-service/activity/activityTypes/simple"),
    ("zones-fc", "/biometric-service/heartRateZones/v2"),
    ("reglages-utilisateur", "/userprofile-service/userprofile/settings"),
]


def call(fn, *args):
    global calls
    from retry_policy import RateLimitHardStop, backoff_s, is_hard_stop, should_retry
    for attempt in range(4):
        try:
            calls += 1
            result = fn(*args)
            time.sleep(0.3)
            return result
        except GarminError as e:
            if is_hard_stop(e.status):  # 429: hard stop, never retry
                raise RateLimitHardStop(str(e)) from e
            if e.status == 401 and attempt == 0:
                client.token = __import__("garmin_api").exchange_token()
                continue
            if should_retry(e.status, attempt):
                time.sleep(backoff_s(attempt))
                continue
            raise


def atomic_write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(text)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def save_raw(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return False
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_bytes(data)
        tmp.rename(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return True


def fetch_to(path, url, params, label):
    if path.exists():
        return False
    try:
        _ctype, body = call(client.get_bytes, url, params)
        return save_raw(path, body if body.strip() else b"null")
    except GarminError as e:
        failures.append({"label": label, "error": str(e)[:200]})
        return False


def fetch_day(day):
    """Archive tous les bruts d'une journée terminée. Retourne les nouvelles activités."""
    base = ROOT / "data/raw/incremental" / str(day)
    new_activities = []
    # Activités du jour
    search_path = base / "activities-search.json"
    if search_path.exists():
        activities = json.loads(search_path.read_text())
    else:
        try:
            activities = call(
                client.get_json,
                "/activitylist-service/activities/search/activities",
                {"startDate": str(day), "endDate": str(day),
                 "start": 0, "limit": 99,
                 "sortBy": "startLocal", "sortOrder": "asc"}) or []
            save_raw(search_path,
                     json.dumps(activities, ensure_ascii=False).encode())
        except GarminError as e:
            failures.append({"label": f"activites {day}", "error": str(e)[:200]})
            activities = []
    for a in activities:
        aid = a["activityId"]
        is_new = not (ROOT / "data/raw/fit" / f"{aid}.zip").exists()
        fetch_to(ROOT / "data/raw/fit" / f"{aid}.zip",
                 f"/download-service/files/activity/{aid}", None, f"fit {aid}")
        fetch_to(ROOT / "data/raw/activities/detail" / f"{aid}.json",
                 f"/activity-service/activity/{aid}", None, f"detail {aid}")
        fetch_to(ROOT / "data/raw/activities/workouts" / f"{aid}.json",
                 f"/activity-service/activity/{aid}/workouts", None,
                 f"workouts {aid}")
        if is_new:
            new_activities.append({"id": aid, "name": a.get("activityName"),
                                   "type": (a.get("activityType") or {}).get("typeKey"),
                                   "start": a.get("startTimeLocal")})
    # Santé en plage d'un jour
    for name, path_fn in RANGE_TYPES:
        url, params = path_fn(day, day)
        fetch_to(base / "health" / f"{name}.json", url, params,
                 f"{name} {day}")
    # Santé jour par jour
    for name, path_fn in PER_DAY.items():
        url, params = path_fn(str(day))
        fetch_to(base / "health-jour" / f"{name}.json", url, params,
                 f"{name} {day}")
    # Instantanés
    for name, url in SNAPSHOTS:
        fetch_to(base / "snapshots" / f"{name}.json", url, None,
                 f"{name} {day}")
    return new_activities




def _fetch_days(days, retry_days, report, failed_days):
    for day in sorted(days + retry_days):
        before = len(failures)
        new = fetch_day(day)
        report["new_activities"].extend(new)
        if day in days:
            report["days_processed"].append(str(day))
        if len(failures) > before:
            failed_days.append(str(day))


def main():
    today = datetime.now(ZoneInfo("Europe/Paris")).date()
    yesterday = today - timedelta(days=1)  # jamais la journée en cours
    state = (json.loads(STATE.read_text()) if STATE.exists()
             else {"last_completed": "2026-12-14"})
    last = date.fromisoformat(state["last_completed"])
    days = []
    cur = last + timedelta(days=1)
    while cur <= yesterday and len(days) < MAX_DAYS_PER_RUN:
        days.append(cur)
        cur += timedelta(days=1)
    # Retenter les fichiers manquants des 7 derniers jours terminés
    retry_days = [yesterday - timedelta(days=i) for i in range(7)
                  if yesterday - timedelta(days=i) not in days
                  and (ROOT / "data/raw/incremental"
                       / str(yesterday - timedelta(days=i))).exists()]
    # Journées en échec d'un passage précédent : retentées jusqu'à
    # réussite, même au-delà de la fenêtre de 7 jours.
    for iso in state.get("pending_days", []):
        d = date.fromisoformat(iso)
        if d <= yesterday and d not in days and d not in retry_days:
            retry_days.append(d)
    report = {"run_date": str(today), "days_processed": [],
              "new_activities": [], "failures": [], "drive": []}
    failed_days = []
    rate_limited = False
    try:
        _fetch_days(days, retry_days, report, failed_days)
    except Exception as e:
        if type(e).__name__ != "RateLimitHardStop":
            raise
        rate_limited = True
        failures.append({"label": "rate-limit", "error": f"429 hard stop: {e}"[:200]})
    # last_completed n'avance que sur les journées sans échec, dans
    # l'ordre ; les journées en échec restent en pending_days.
    for day in days:
        if str(day) in failed_days:
            break
        state["last_completed"] = str(day)
    state["pending_days"] = sorted(set(failed_days))
    report["pending_days"] = state["pending_days"]
    state["last_run"] = datetime.now(ZoneInfo("Europe/Paris")).isoformat()
    atomic_write_text(STATE, json.dumps(state, indent=2, ensure_ascii=False))
    # Ingestion SQLite depuis les bruts (sautée si hard stop 429)
    if rate_limited:
        report["sqlite"] = []
        report["drive"] = "sauté (429 hard stop)"
        report["failures"] = failures
        report["calls"] = calls
        report["last_completed"] = state["last_completed"]
        report["rate_limited"] = True
        atomic_write_text(ROOT / "state/daily-report.json",
                          json.dumps(report, indent=2, ensure_ascii=False))
        try:
            _bilan.emit_daily(report, ROOT)
        except Exception as e:
            print(f"diagnostics en échec : {e}", file=sys.stderr)
        print(json.dumps(report, ensure_ascii=False))
        return 7
    build = subprocess.run(
        [sys.executable, str(CODE_ROOT / "src/build_sqlite.py")],
        capture_output=True, text=True, timeout=600)
    report["sqlite"] = build.stdout.strip().splitlines()
    if build.returncode:
        report["sqlite_error"] = build.stderr[-500:]
    # Synchro Drive : bruts en lots mensuels (bundle_garmin via
    # sync_to_drive), reste en miroir exact fichier par fichier.
    if "--no-drive" in sys.argv:
        report["drive"] = "sauté (--no-drive)"
    else:
        import sync_to_drive
        # Base en échec de reconstruction : ne pas écraser la bonne
        # copie Drive ; le reste (lots, état) se synchronise quand même.
        exclude = (("data/processed/garmin.sqlite",)
                   if build.returncode else ())
        report["drive"] = sync_to_drive.mirror(progress=False,
                                               exclude=exclude)
    report["failures"] = failures
    report["calls"] = calls
    report["last_completed"] = state["last_completed"]
    atomic_write_text(ROOT / "state/daily-report.json",
                      json.dumps(report, indent=2, ensure_ascii=False))
    try:
        _bilan.emit_daily(report, ROOT)
    except Exception as e:  # diagnostics must never break the archive
        print(f"diagnostics en échec : {e}", file=sys.stderr)
    print(json.dumps(report, ensure_ascii=False))
    drive = report.get("drive")
    drive_errors = drive.get("errors") if isinstance(drive, dict) else None
    if any("429" in str(e) or "quota" in str(e).lower()
           for e in (drive_errors or [])):
        return 7
    return 1 if (failures or build.returncode or drive_errors) else 0


if __name__ == "__main__":
    try:
        _lock = acquire_lock()
    except GarminLockBusy as e:
        try:
            _bilan.emit_blocked("daily", "python3 src/daily_garmin.py",
                                str(e), ROOT)
        except Exception:
            pass
        print(json.dumps({"failures": [{"label": "verrou",
                                        "error": str(e)}]},
                         ensure_ascii=False))
        sys.exit(3)  # LOCK_BUSY, contrat diagnostics
    sys.exit(main())

#!/usr/bin/env python3
"""Archivage complet Garmin : activités (résumés + FIT) et santé (plages).

Reprenable : tout fichier déjà présent est sauté, les bruts ne sont jamais
écrasés. Journal des échecs dans failures.jsonl, bilan dans summary.json.
"""
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from garmin_api import GarminClient, GarminError

CODE_ROOT = Path(__file__).resolve().parent.parent  # pipelines/garmin
# Données personnelles gitignored, hors du repo public (modèle Spotify).
ROOT = CODE_ROOT.parents[1] / "data" / "garmin-archive"
START = date(2014, 8, 1)
THROTTLE = 0.3

client = GarminClient()
stats = {"calls": 0, "activities": 0, "fit_ok": 0, "fit_skip": 0,
         "fit_fail": 0, "health_files": 0, "health_skip": 0}
failures = []


def call(fn, *args):
    from retry_policy import RateLimitHardStop, backoff_s, is_hard_stop, should_retry
    for attempt in range(4):
        try:
            stats["calls"] += 1
            result = fn(*args)
            time.sleep(THROTTLE)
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


def save_raw(path, data_bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return False
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_bytes(data_bytes)
        tmp.rename(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return True


def fetch_activities_window(start, end):
    """Retourne les résumés d'activités de la fenêtre, en découpant si besoin."""
    path = ROOT / "data/raw/activities/search" / f"{start}_{end}.json"
    if path.exists():
        return json.loads(path.read_text())
    items, offset = [], 0
    while True:
        try:
            page = call(client.get_json,
                        "/activitylist-service/activities/search/activities",
                        {"startDate": str(start), "endDate": str(end),
                         "start": offset, "limit": 99,
                         "sortBy": "startLocal", "sortOrder": "asc"})
        except GarminError as e:
            if e.status == 500 and end > start:
                mid = start + (end - start) / 2
                return (fetch_activities_window(start, mid)
                        + fetch_activities_window(mid + timedelta(days=1), end))
            raise
        page = page or []
        items.extend(page)
        if len(page) < 99:
            break
        offset += 99
    save_raw(path, json.dumps(items, ensure_ascii=False).encode())
    return items


def month_windows(start, end):
    cur = start.replace(day=1)
    while cur <= end:
        nxt = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
        yield max(cur, start), min(nxt - timedelta(days=1), end)
        cur = nxt


def fetch_health(name, path_fn, chunk_days, today):
    cur = START
    while cur <= today:
        end = min(cur + timedelta(days=chunk_days - 1), today)
        fetch_health_chunk(name, path_fn, cur, end)
        cur = end + timedelta(days=1)


def fetch_health_chunk(name, path_fn, start, end):
    path = ROOT / "data/raw/health" / name / f"{start}_{end}.json"
    if path.exists():
        stats["health_skip"] += 1
        return
    url, params = path_fn(start, end)
    try:
        _ctype, body = call(client.get_bytes, url, params)
    except GarminError as e:
        if e.status == 400 and end > start:
            mid = start + (end - start) / 2
            fetch_health_chunk(name, path_fn, start, mid)
            fetch_health_chunk(name, path_fn, mid + timedelta(days=1), end)
            return
        failures.append({"kind": "health", "name": name,
                         "start": str(start), "end": str(end),
                         "error": str(e)[:200]})
        return
    if save_raw(path, body if body.strip() else b"null"):
        stats["health_files"] += 1


def fetch_activity_extras(unique):
    """Détail complet et entraînements liés, par activité."""
    for i, a in enumerate(unique, 1):
        aid = a["activityId"]
        for kind, url in [
            ("detail", f"/activity-service/activity/{aid}"),
            ("workouts", f"/activity-service/activity/{aid}/workouts"),
        ]:
            path = ROOT / "data/raw/activities" / kind / f"{aid}.json"
            if path.exists():
                continue
            try:
                _ctype, body = call(client.get_bytes, url)
                save_raw(path, body if body.strip() else b"null")
            except GarminError as e:
                failures.append({"kind": kind, "activityId": aid,
                                 "error": str(e)[:200]})
        if i % 200 == 0:
            print(f"  détail activités {i}/{len(unique)}", flush=True)


def fetch_snapshots(today):
    for name, url in [
        ("types-activites", "/activity-service/activity/activityTypes/simple"),
        ("zones-fc", "/biometric-service/heartRateZones/v2"),
        ("reglages-utilisateur", "/userprofile-service/userprofile/settings"),
    ]:
        path = ROOT / "data/raw/snapshots" / f"{name}_{today}.json"
        if path.exists():
            continue
        try:
            _ctype, body = call(client.get_bytes, url)
            save_raw(path, body if body.strip() else b"null")
        except GarminError as e:
            failures.append({"kind": "snapshot", "name": name,
                             "error": str(e)[:200]})


def present_days():
    """Jours où Garmin a des données, d'après résumés quotidiens et sommeil."""
    days = set()
    for path in (ROOT / "data/raw/health/resumes-quotidiens").glob("*.json"):
        try:
            data = json.loads(path.read_text())
            for item in (data or {}).get("data", []):
                if item.get("calendarDate"):
                    days.add(item["calendarDate"])
        except Exception:
            pass
    for path in (ROOT / "data/raw/health/sommeil").glob("*.json"):
        try:
            for item in json.loads(path.read_text()) or []:
                if item.get("calendarDate"):
                    days.add(item["calendarDate"])
        except Exception:
            pass
    return sorted(days)


PER_DAY = {
    "fc-intraday":
        lambda d: ("/wellness-service/wellness/dailyHeartRate", {"date": d}),
    "spo2":
        lambda d: (f"/wellness-service/wellness/daily/spo2acclimation/{d}", None),
    "age-fitness":
        lambda d: (f"/fitnessage-service/fitnessage/v2/{d}", None),
    "nutrition":
        lambda d: (f"/nutrition-service/food/logs/{d}", None),
    "resume-jour":
        lambda d: ("/usersummary-service/usersummary/daily",
                   {"calendarDate": d}),
    "hrv-jour":
        lambda d: (f"/hrv-service/hrv/{d}", None),
}


def fetch_per_day(days, name):
    """Un type jour par jour, exhaustivement, jours avec données seulement."""
    path_fn = PER_DAY[name]
    for i, day in enumerate(days, 1):
        path = ROOT / "data/raw/health-jour" / name / f"{day}.json"
        if path.exists():
            continue
        url, params = path_fn(day)
        try:
            _ctype, body = call(client.get_bytes, url, params)
            save_raw(path, body if body.strip() else b"null")
        except GarminError as e:
            failures.append({"kind": "jour", "name": name, "date": day,
                             "error": str(e)[:200]})
        if i % 500 == 0:
            print(f"  {name} {i}/{len(days)}", flush=True)
    stats["per_day_days"] = len(days)


PROGRESS = {}


def report(type_name, detail=""):
    PROGRESS[type_name] = {"calls_cumules": stats["calls"], "detail": detail}
    (ROOT / "state/progress.json").write_text(
        json.dumps(PROGRESS, indent=2, ensure_ascii=False))
    print(f"[type terminé] {type_name} {detail} "
          f"(appels Garmin cumulés: {stats['calls']})", flush=True)



def main(selected=None):
    today = date.today()
    def wanted(name):
        return selected is None or selected == name

    # Type 1 : activités, exhaustif (résumés, FIT, détail, entraînements)
    unique = []
    if wanted("activites"):
        activities = []
        for start, end in month_windows(START, today):
            activities.extend(fetch_activities_window(start, end))
        seen, unique = set(), []
        for a in activities:
            if a["activityId"] not in seen:
                seen.add(a["activityId"])
                unique.append(a)
        stats["activities"] = len(unique)
        for i, a in enumerate(unique, 1):
            aid = a["activityId"]
            path = ROOT / "data/raw/fit" / f"{aid}.zip"
            if path.exists():
                stats["fit_skip"] += 1
                continue
            try:
                _ctype, body = call(client.get_bytes,
                                    f"/download-service/files/activity/{aid}")
                if save_raw(path, body):
                    stats["fit_ok"] += 1
            except GarminError as e:
                stats["fit_fail"] += 1
                failures.append({"kind": "fit", "activityId": aid,
                                 "startTimeLocal": a.get("startTimeLocal"),
                                 "error": str(e)[:200]})
            if i % 100 == 0:
                print(f"  FIT {i}/{len(unique)}", flush=True)
        fetch_activity_extras(unique)
        report("activites",
               f"{len(unique)} activités {unique[0]['startTimeLocal']} -> "
               f"{unique[-1]['startTimeLocal']}, FIT ok={stats['fit_ok']} "
               f"déjà là={stats['fit_skip']} échecs={stats['fit_fail']}")

    # Types santé en plages, un par un
    range_types = [
        ("resumes-quotidiens",
         lambda s, e: ("/usersummary-service/v2/dailysummaries",
                       {"startDate": str(s), "endDate": str(e)}), 28),
        ("sommeil",
         lambda s, e: ("/sleep-service/sleep/dailySleepSummariesByDate",
                       {"startDate": str(s), "endDate": str(e)}), 28),
        ("body-battery",
         lambda s, e: ("/wellness-service/wellness/bodyBattery/reports/daily",
                       {"startDate": str(s), "endDate": str(e)}), 28),
        ("stress",
         lambda s, e: (f"/usersummary-service/stats/stress/daily/{s}/{e}", None), 28),
        ("pas",
         lambda s, e: (f"/usersummary-service/stats/steps/daily/{s}/{e}", None), 28),
        ("hydratation",
         lambda s, e: (f"/usersummary-service/stats/hydration/daily/{s}/{e}", None), 28),
        ("hrv-plage",
         lambda s, e: (f"/hrv-service/hrv/daily/{s}/{e}", None), 364),
        ("poids",
         lambda s, e: (f"/weight-service/weight/range/{s}/{e}", None), 364),
        ("poids-detail",
         lambda s, e: (f"/weight-service/weight/range/{s}/{e}",
                        {"includeAll": "true"}), 364),
        ("objectifs-poids",
         lambda s, e: (f"/goal-service/goal/user/effective/weightgoal/{s}/{e}",
                       None), 364),
        ("max-met",
         lambda s, e: (f"/metrics-service/metrics/maxmet/daily/{s}/{e}", None), 364),
    ]
    # renommer le dossier hrv-plage en hrv pour la lisibilité
    for name, path_fn, chunk in range_types:
        if not wanted(name):
            continue
        fetch_health("hrv" if name == "hrv-plage" else name,
                     path_fn, chunk, today)
        report(name)

    # Types jour par jour, un par un, jours avec données seulement
    if selected is None or selected in PER_DAY:
        days = present_days()
        print(f"jours avec données: {len(days)} "
              f"({days[0] if days else '-'} -> {days[-1] if days else '-'})",
              flush=True)
        for name in ["resume-jour", "fc-intraday", "spo2", "hrv-jour",
                     "age-fitness", "nutrition"]:
            if not wanted(name):
                continue
            fetch_per_day(days, name)
            report(name, f"{len(days)} jours")

    if wanted("instantanes"):
        fetch_snapshots(today)
        report("instantanes")

    (ROOT / "state/failures.jsonl").write_text(
        "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in failures))
    summary = {**stats, "failures": len(failures), "selected": selected,
               "run_date": str(today)}
    (ROOT / "state/summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv) > 1 else None)
    except Exception as e:
        if type(e).__name__ != "RateLimitHardStop":
            raise
        print(json.dumps({"failures": [{"error": "429 hard stop"}]}))
        sys.exit(7)

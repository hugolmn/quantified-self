#!/usr/bin/env python3
"""Vérification hebdomadaire des modifications d'activités Garmin récentes.

Hugo corrige parfois des activités après coup (marche sur tapis : distance
parcourue). Le passage quotidien n'archive chaque journée qu'une fois et ne
revoit jamais les activités déjà archivées : ce script compare, pour les
activités des 4 dernières semaines (28 journées terminées, Europe/Paris),
l'état actuel côté API Garmin avec le dernier état archivé.

Détection, champ par champ : metadataDTO.lastUpdateDate du détail, nom,
type, distance, durées, calories, FC, pas, vitesses (résumé de recherche
comparé au résumé archivé, summaryDTO du détail comparé au détail archivé,
pour éviter les faux écarts d'arrondi entre les deux représentations).

Pour chaque activité modifiée : la version révisée est archivée SANS écraser
l'originale sous data/raw/activities/revisions/<id>/<date-de-constat>.json
(résumé + détail + écarts constatés), plus le FIT révisé
(<date-de-constat>.fit.zip) si l'API le fournit différent de l'archivé.
build_sqlite.py utilise ensuite la révision la plus récente pour la table
activities (voir sa docstring) ; la base est reconstruite ici même quand au
moins une révision a été archivée.

Sommeil (ajouté le 23/12/2026, Hugo : les données de sommeil sont aussi
modifiables a posteriori — horaires de coucher/lever corrigés dans Garmin
Connect) : même fenêtre, comparaison champ par champ du résumé sommeil API
au dernier état archivé ; révision archivée sans écraser l'original sous
data/raw/health/sommeil-revisions/<date>/<date-de-constat>.json, et
build_sqlite.py fait foi à la révision la plus récente.

Activités nouvelles (présentes côté API, absentes de l'archive) et activités
disparues (archivées, absentes côté API) : signalées seulement, rien n'est
ajouté ni supprimé — le passage quotidien reste seul maître des ajouts.

La comparaison se fait contre le dernier état connu (révision la plus
récente si elle existe, sinon brut d'origine) : une correction déjà
intégrée n'est pas re-signalée chaque semaine.

Rapport JSON imprimé et sauvé dans state/activity-edits-report.json,
historique append-only dans state/activity-edits-history.jsonl.
Le miroir Drive est laissé au passage quotidien.
"""
import argparse
import hashlib
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from garmin_lock import acquire as acquire_lock, GarminLockBusy
from garmin_api import GarminClient, GarminError
import bilan as _bilan

CODE_ROOT = Path(__file__).resolve().parent.parent  # pipelines/garmin
# Données personnelles gitignored, hors du repo public (modèle Spotify).
ROOT = CODE_ROOT.parents[1] / "data" / "garmin-archive"
PARIS = ZoneInfo("Europe/Paris")

# Champs comparés dans le résumé de recherche (activitylist-service).
SUMMARY_FIELDS = [
    "activityName", "distance", "duration", "elapsedDuration",
    "movingDuration", "calories", "bmrCalories", "averageHR", "maxHR",
    "steps", "averageSpeed", "maxSpeed", "averageRunningCadenceInStepsPerMinute",
    "maxRunningCadenceInStepsPerMinute", "avgStrideLength", "lapCount",
    "startTimeLocal", "startTimeGMT", "isFavorite", "favorite",
    "isManualActivity", "manualActivity", "elevationCorrected",
    "isElevationCorrected", "differenceBodyBattery",
]
# Champs comparés dans summaryDTO du détail (activity-service).
DETAIL_FIELDS = [
    "distance", "duration", "elapsedDuration", "movingDuration",
    "calories", "bmrCalories", "averageHR", "maxHR", "minHR", "steps",
    "averageSpeed", "maxSpeed", "averageMovingSpeed", "averageRunCadence",
    "maxRunCadence", "waterEstimated", "startTimeLocal", "startTimeGMT",
]

SLEEP_FIELDS = [
    "sleepTimeSeconds", "napTimeSeconds", "deepSleepSeconds",
    "lightSleepSeconds", "remSleepSeconds", "awakeSleepSeconds",
    "unmeasurableSleepSeconds", "sleepStartTimestampGMT",
    "sleepEndTimestampGMT", "sleepStartTimestampLocal",
    "sleepEndTimestampLocal", "awakeCount", "avgSleepStress",
    "averageRespirationValue", "sleepWindowConfirmed",
    "sleepWindowConfirmationType",
]

client = None
calls = 0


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


def values_differ(old, new):
    if isinstance(old, (int, float)) and isinstance(new, (int, float)) \
            and not isinstance(old, bool) and not isinstance(new, bool):
        return abs(old - new) > 0.01
    return old != new


def compare_activity(old_summary, old_detail, new_summary, new_detail):
    """Écarts champ par champ entre dernier état archivé et état API actuel.

    Retourne {champ: {"avant": ..., "apres": ...}}. Vide = inchangée.
    """
    changes = {}
    for field in SUMMARY_FIELDS:
        old, new = (old_summary or {}).get(field), (new_summary or {}).get(field)
        if values_differ(old, new):
            changes[field] = {"avant": old, "apres": new}
    old_type = ((old_summary or {}).get("activityType") or {}).get("typeKey")
    new_type = ((new_summary or {}).get("activityType") or {}).get("typeKey")
    if old_type != new_type:
        changes["activityType"] = {"avant": old_type, "apres": new_type}

    old_sd = (old_detail or {}).get("summaryDTO") or {}
    new_sd = (new_detail or {}).get("summaryDTO") or {}
    for field in DETAIL_FIELDS:
        old, new = old_sd.get(field), new_sd.get(field)
        if values_differ(old, new):
            # Le résumé de recherche fait foi pour l'affichage ; on ne
            # duplique pas un écart déjà vu sous le même nom.
            changes.setdefault(f"detail.{field}", {"avant": old, "apres": new})
    old_name = (old_detail or {}).get("activityName")
    new_name = (new_detail or {}).get("activityName")
    if old_name != new_name:
        changes.setdefault("detail.activityName",
                           {"avant": old_name, "apres": new_name})
    old_dtype = ((old_detail or {}).get("activityTypeDTO") or {}).get("typeKey")
    new_dtype = ((new_detail or {}).get("activityTypeDTO") or {}).get("typeKey")
    if old_dtype != new_dtype:
        changes.setdefault("detail.activityType",
                           {"avant": old_dtype, "apres": new_dtype})
    old_upd = ((old_detail or {}).get("metadataDTO") or {}).get("lastUpdateDate")
    new_upd = ((new_detail or {}).get("metadataDTO") or {}).get("lastUpdateDate")
    if old_upd != new_upd:
        changes["lastUpdateDate"] = {"avant": old_upd, "apres": new_upd}
    return changes


def load_archived_summaries(root=ROOT):
    summaries = {}
    for f in sorted((root / "data/raw/activities/search").glob("*.json")):
        for a in json.loads(f.read_text()) or []:
            summaries[a["activityId"]] = a
    for f in sorted((root / "data/raw/incremental").glob("*/activities-search.json")):
        for a in json.loads(f.read_text()) or []:
            summaries[a["activityId"]] = a
    return summaries


def load_latest_revisions(root=ROOT):
    """Dernière révision archivée par activité : {id: (chemin, contenu)}."""
    revisions = {}
    rev_root = root / "data/raw/activities/revisions"
    if rev_root.exists():
        for f in sorted(rev_root.glob("*/*.json")):
            try:
                content = json.loads(f.read_text())
            except (ValueError, OSError):
                continue
            aid = content.get("activity_id")
            if aid is None:
                continue
            prev = revisions.get(aid)
            if prev is None or content.get("detected_at", "") >= prev[1].get("detected_at", ""):
                revisions[aid] = (f, content)
    return revisions


def archived_state(aid, summaries, revisions, root=ROOT):
    """Dernier état connu : révision la plus récente, sinon bruts d'origine."""
    if aid in revisions:
        content = revisions[aid][1]
        return content.get("summary"), content.get("detail")
    detail_p = root / "data/raw/activities/detail" / f"{aid}.json"
    detail = json.loads(detail_p.read_text()) if detail_p.exists() else None
    return summaries.get(aid), detail


def load_archived_sleep(root=ROOT):
    """Dernier état sommeil archivé par calendarDate (révisions incluses)."""
    by_date = {}
    for f in sorted((root / "data/raw/health/sommeil").glob("*.json")) + \
            sorted((root / "data/raw/incremental").glob("*/health/sommeil.json")):
        for item in json.loads(f.read_text()) or []:
            if item.get("calendarDate"):
                by_date[item["calendarDate"]] = item
    rev_root = root / "data/raw/health/sommeil-revisions"
    if rev_root.exists():
        for f in sorted(rev_root.glob("*/*.json")):
            try:
                content = json.loads(f.read_text())
            except (ValueError, OSError):
                continue
            item = content.get("sleep") or {}
            if item.get("calendarDate"):
                by_date[item["calendarDate"]] = item
    return by_date


def compare_sleep(old, new):
    changes = {}
    for field in SLEEP_FIELDS:
        if values_differ((old or {}).get(field), (new or {}).get(field)):
            changes[field] = {"avant": (old or {}).get(field),
                              "apres": (new or {}).get(field)}
    old_score = (((old or {}).get("sleepScores") or {}).get("overall") or {}).get("value")
    new_score = (((new or {}).get("sleepScores") or {}).get("overall") or {}).get("value")
    if values_differ(old_score, new_score):
        changes["sleepScore"] = {"avant": old_score, "apres": new_score}
    return changes


def fetch_window(start, end):
    activities, offset = [], 0
    while True:
        page = call(client.get_json,
                    "/activitylist-service/activities/search/activities",
                    {"startDate": str(start), "endDate": str(end),
                     "start": offset, "limit": 99,
                     "sortBy": "startLocal", "sortOrder": "asc"}) or []
        activities.extend(page)
        if len(page) < 99:
            return activities
        offset += len(page)


def save_new(path, data_bytes):
    """Écrit sans jamais écraser ; suffixe horaire si le nom est pris."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        stamp = datetime.now(PARIS).strftime("%H%M%S")
        path = path.with_name(f"{path.stem}-{stamp}{path.suffix}")
        if path.exists():
            return None
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_bytes(data_bytes)
        tmp.rename(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path


def main():
    global client
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=28,
                        help="fenêtre en journées terminées (défaut 28)")
    parser.add_argument("--end", help="dernier jour examiné (AAAA-MM-JJ), "
                                      "défaut : hier, Europe/Paris")
    parser.add_argument("--dry-run", action="store_true",
                        help="détecter sans archiver de révision ni reconstruire")
    parser.add_argument("--no-rebuild", action="store_true",
                        help="archiver les révisions sans reconstruire SQLite")
    args = parser.parse_args()

    now = datetime.now(PARIS)
    end = (datetime.strptime(args.end, "%Y-%m-%d").date() if args.end
           else now.date() - timedelta(days=1))
    start = end - timedelta(days=args.days - 1)

    client = GarminClient()
    current = fetch_window(start, end)
    summaries = load_archived_summaries()
    revisions = load_latest_revisions()

    current_ids = {a["activityId"] for a in current}
    archived_in_window = {
        aid for aid, a in summaries.items()
        if start.isoformat() <= (a.get("startTimeLocal") or "")[:10] <= end.isoformat()
    }

    report = {
        "checked_at": now.isoformat(),
        "window": {"start": str(start), "end": str(end), "days": args.days},
        "examined": 0, "modified": [], "new_not_archived": [],
        "disappeared": [], "failures": [], "dry_run": args.dry_run,
    }

    for a in current:
        aid = a["activityId"]
        if aid not in summaries:
            report["new_not_archived"].append({
                "id": aid, "name": a.get("activityName"),
                "type": (a.get("activityType") or {}).get("typeKey"),
                "start": a.get("startTimeLocal"),
                "distance_m": a.get("distance")})
            continue
        report["examined"] += 1
        try:
            detail = call(client.get_json, f"/activity-service/activity/{aid}")
        except GarminError as e:
            report["failures"].append({"id": aid, "error": str(e)[:200]})
            continue
        old_summary, old_detail = archived_state(aid, summaries, revisions)
        changes = compare_activity(old_summary, old_detail, a, detail)
        if not changes:
            continue

        entry = {
            "id": aid, "name": a.get("activityName"),
            "type": (a.get("activityType") or {}).get("typeKey"),
            "start": a.get("startTimeLocal"),
            "changes": changes, "revision_file": None, "fit_revised": False,
        }
        if not args.dry_run:
            rev_dir = ROOT / "data/raw/activities/revisions" / str(aid)
            # FIT révisé, seulement s'il diffère de l'archivé.
            fit_info = None
            try:
                _ctype, body = call(client.get_bytes,
                                    f"/download-service/files/activity/{aid}")
                sha = hashlib.sha256(body).hexdigest()
                orig_p = ROOT / "data/raw/fit" / f"{aid}.zip"
                orig_sha = (hashlib.sha256(orig_p.read_bytes()).hexdigest()
                            if orig_p.exists() else None)
                if sha != orig_sha:
                    fit_p = save_new(rev_dir / f"{now.date()}.fit.zip", body)
                    if fit_p is not None:
                        entry["fit_revised"] = True
                        fit_info = {"file": str(fit_p.relative_to(ROOT)),
                                    "size": len(body), "sha256": sha,
                                    "original_sha256": orig_sha}
            except GarminError as e:
                report["failures"].append(
                    {"id": aid, "error": f"fit révisé : {str(e)[:160]}"})
            revision = {
                "activity_id": aid,
                "detected_at": now.isoformat(),
                "window": report["window"],
                "changes": changes,
                "summary": a,
                "detail": detail,
                "fit": fit_info,
            }
            rev_p = save_new(
                rev_dir / f"{now.date()}.json",
                json.dumps(revision, ensure_ascii=False, indent=1).encode())
            entry["revision_file"] = (str(rev_p.relative_to(ROOT))
                                      if rev_p else None)
        report["modified"].append(entry)

    for aid in sorted(archived_in_window - current_ids):
        a = summaries[aid]
        report["disappeared"].append({
            "id": aid, "name": a.get("activityName"),
            "type": (a.get("activityType") or {}).get("typeKey"),
            "start": a.get("startTimeLocal"),
            "distance_m": a.get("distance")})

    # Sommeil : même fenêtre, révisions a posteriori (Hugo, 23/12/2026).
    report["sleep_examined"] = 0
    report["sleep_modified"] = []
    try:
        current_sleep = call(
            client.get_json,
            "/sleep-service/sleep/dailySleepSummariesByDate",
            {"startDate": str(start), "endDate": str(end)}) or []
    except GarminError as e:
        current_sleep = []
        report["failures"].append({"error": f"sommeil : {str(e)[:160]}"})
    archived_sleep = load_archived_sleep()
    for item in current_sleep:
        date = item.get("calendarDate")
        if not date or date not in archived_sleep:
            continue
        report["sleep_examined"] += 1
        changes = compare_sleep(archived_sleep[date], item)
        if not changes:
            continue
        entry = {"date": date, "changes": changes, "revision_file": None}
        if not args.dry_run:
            revision = {"calendarDate": date, "detected_at": now.isoformat(),
                        "window": report["window"], "changes": changes,
                        "sleep": item}
            rev_p = save_new(
                ROOT / "data/raw/health/sommeil-revisions" / date
                / f"{now.date()}.json",
                json.dumps(revision, ensure_ascii=False, indent=1).encode())
            entry["revision_file"] = (str(rev_p.relative_to(ROOT))
                                      if rev_p else None)
        report["sleep_modified"].append(entry)

    report["api_calls"] = calls
    report["rebuilt_sqlite"] = False
    if (report["modified"] or report["sleep_modified"]) and not args.dry_run and not args.no_rebuild:
        proc = subprocess.run(
            [sys.executable, str(CODE_ROOT / "src/build_sqlite.py")],
            capture_output=True, text=True, timeout=600)
        report["rebuilt_sqlite"] = proc.returncode == 0
        if proc.returncode != 0:
            report["failures"].append(
                {"error": f"build_sqlite : {proc.stderr[-300:]}"})

    if not args.dry_run:
        state = ROOT / "state"
        state.mkdir(parents=True, exist_ok=True)
        (state / "activity-edits-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=1))
        with open(state / "activity-edits-history.jsonl", "a") as fh:
            fh.write(json.dumps(report, ensure_ascii=False) + "\n")
        try:
            _bilan.emit_monday(report, ROOT)
        except Exception as e:  # diagnostics must never break the check
            print(f"diagnostics en échec : {e}", file=sys.stderr)

    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    try:
        _lock = acquire_lock()
    except GarminLockBusy as e:
        try:
            _bilan.emit_blocked("monday",
                                "python3 src/check_activity_edits.py",
                                str(e), ROOT)
        except Exception:
            pass
        print(json.dumps({"failures": [{"error": str(e)}]},
                         ensure_ascii=False))
        sys.exit(3)  # LOCK_BUSY, contrat diagnostics
    try:
        sys.exit(main())
    except Exception as e:
        if type(e).__name__ != "RateLimitHardStop":
            raise
        try:
            _bilan.emit_monday(
                {"window": {}, "examined": 0, "modified": [],
                 "failures": [{"error": f"429 hard stop: {e}"[:200]}],
                 "api_calls": calls}, ROOT)
        except Exception:
            pass
        print(json.dumps({"failures": [{"error": "429 hard stop"}]}))
        sys.exit(7)

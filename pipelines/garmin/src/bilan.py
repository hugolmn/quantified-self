"""Bilans templatés + émission diagnostics pour garmin-archive.

Le harvest, les lots, SQLite et la synchro Drive sont inchangés
(``daily_garmin.py``, ``check_activity_edits.py``, ``sync_to_drive.py``) ;
ce module ne fait que transformer leur rapport JSON structuré en bilan
français déterministe (succès/partiel/échec) et écrire le contrat
diagnostics : ``state/last-run.json``/``.md`` (+ variantes
``last-run-daily.*`` / ``last-run-monday.*``), ``state/runs.jsonl``
borné, et le bilan prêt à envoyer (``state/bilan-quotidien.md`` /
``state/bilan-lundi.md``). Ces sorties vivent sous ``state/`` :
gitignorées et exclues du miroir Drive.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from diagnostics_adapter import RunRecorder, atomic_write_text

CODE_ROOT = Path(__file__).resolve().parent.parent  # pipelines/garmin
# Données personnelles gitignored, hors du repo public (modèle Spotify).
ROOT = CODE_ROOT.parents[1] / "data" / "garmin-archive"
STATE_DIR = ROOT / "state"
DIAGNOSE_CMD = (
    "cd ~/workspace/quantified-self/pipelines/garmin"
    " && .venv/bin/python scripts/diagnose.py --json"
)


def _drive_errors(report: dict[str, Any]) -> list[Any]:
    drive = report.get("drive")
    if isinstance(drive, dict):
        return list(drive.get("errors") or [])
    return []


def daily_status(report: dict[str, Any]) -> str:
    """Map a daily report to a diagnostic status.

    Parameters
    ----------
    report : dict
        ``state/daily-report.json`` content.

    Returns
    -------
    str
        ``success``, ``partial`` or ``failed``.
    """
    problems = (
        bool(report.get("failures"))
        or bool(report.get("sqlite_error"))
        or bool(_drive_errors(report))
    )
    if not problems:
        return "success"
    progressed = bool(report.get("days_processed")) or isinstance(
        report.get("drive"), dict
    )
    return "partial" if progressed else "failed"


def monday_status(report: dict[str, Any]) -> str:
    """Map a Monday activity-edits report to a diagnostic status.

    Parameters
    ----------
    report : dict
        ``state/activity-edits-report.json`` content.

    Returns
    -------
    str
        ``success``, ``partial`` or ``failed``.
    """
    if not report.get("failures"):
        return "success"
    return "partial" if report.get("examined") else "failed"


def render_daily(report: dict[str, Any]) -> str:
    """Render the templated daily bilan from the structured report.

    Parameters
    ----------
    report : dict
        ``state/daily-report.json`` content.

    Returns
    -------
    str
        Short French bilan (success, partial and failed variants).
    """
    status = daily_status(report)
    days = report.get("days_processed") or []
    new = report.get("new_activities") or []
    lines = [f"Archivage Garmin — {report.get('run_date', '?')}"]
    if status == "failed":
        lines.append("**Échec du passage quotidien** (détail ci-dessous).")
    elif status == "partial":
        lines.append("**Passage partiel** : échecs signalés ci-dessous.")
    lines.append(
        "- Journée(s) archivée(s) : "
        + (", ".join(days) if days else "aucune nouvelle")
        + f" ; dernière journée complète : {report.get('last_completed', '?')}"
    )
    lines.append(f"- Nouvelles activités : {len(new)}")
    sqlite = report.get("sqlite") or []
    integrity = next((s for s in sqlite if "intégrité" in str(s)), None)
    activities = next((s for s in sqlite if str(s).startswith("activities")), None)
    size = next((s for s in sqlite if str(s).startswith("taille")), None)
    if sqlite:
        lines.append(
            "- Base SQLite reconstruite"
            + (f" ({activities})" if activities else "")
            + (f", {integrity}" if integrity else "")
            + (f", {size}" if size else "")
        )
    if report.get("sqlite_error"):
        lines.append(f"- **SQLite en échec** : {str(report['sqlite_error'])[-200:]}")
    drive = report.get("drive")
    if isinstance(drive, dict):
        bundles = drive.get("bundles") or {}
        regenerated = bundles.get("regenerated") or []
        closed = bundles.get("closed_months_regenerated") or []
        lines.append(
            f"- Drive à jour : {drive.get('uploaded', 0)} envoyé(s), "
            f"{drive.get('updated', 0)} mis à jour, "
            f"{drive.get('skipped', 0)} inchangé(s)"
            + (f" ; lots régénérés : {', '.join(regenerated)}" if regenerated else "")
            + (f" ; **mois fermés régénérés : {', '.join(closed)}**" if closed else "")
        )
        for err in _drive_errors(report):
            lines.append(f"- **Erreur Drive** : {err}")
    elif drive:
        lines.append(f"- Drive : {drive}")
    pending = report.get("pending_days") or []
    if pending:
        lines.append(f"- Journées en attente de reprise : {', '.join(pending)}")
    for failure in report.get("failures") or []:
        lines.append(f"- **Échec** : {failure}")
    lines.append(f"- Appels API : {report.get('calls', '?')}")
    return "\n".join(lines)


def _fmt_change(change: dict[str, Any]) -> str:
    field = change.get("field", "?")
    old, new = change.get("old"), change.get("new")
    if (
        field == "distance"
        and isinstance(old, (int, float))
        and isinstance(new, (int, float))
    ):
        return f"distance {old / 1000:.2f} → {new / 1000:.2f} km"
    return f"{field} {old} → {new}"


def render_monday(report: dict[str, Any]) -> str:
    """Render the templated Monday bilan (sent even with no modification).

    Parameters
    ----------
    report : dict
        ``state/activity-edits-report.json`` content.

    Returns
    -------
    str
        Short French bilan (success, partial and failed variants).
    """
    status = monday_status(report)
    window = report.get("window") or {}
    modified = report.get("modified") or []
    lines = [
        "Activités Garmin modifiées — vérification hebdomadaire",
        f"- Fenêtre examinée : {window.get('start', '?')} → "
        f"{window.get('end', '?')} ({window.get('days', '?')} jours), "
        f"{report.get('examined', 0)} activité(s) examinée(s)",
    ]
    if status != "success":
        lines.append("**Vérification partielle/en échec** (détail ci-dessous).")
    if not modified:
        lines.append("- Aucune modification détectée.")
    else:
        lines.append(f"- {len(modified)} correction(s) intégrée(s) :")
        for entry in modified:
            raw = entry.get("changes") or {}
            if isinstance(raw, dict):
                raw = [{"field": k, "old": (v or {}).get("avant"),
                        "new": (v or {}).get("apres")} for k, v in raw.items()]
            changes = "; ".join(_fmt_change(c) for c in raw)
            lines.append(
                f"  - {entry.get('name', '?')} ({str(entry.get('start', ''))[:10]})"
                f" : {changes}"
            )
    sleep_mod = report.get("sleep_modified") or []
    if sleep_mod:
        lines.append(
            f"- Sommeil : {len(sleep_mod)} nuit(s) modifiée(s) a posteriori "
            f"sur {report.get('sleep_examined', 0)} examinée(s) : "
            + "; ".join(
                f"{e.get('date')} ({', '.join((e.get('changes') or {}).keys())})"
                for e in sleep_mod))
    elif report.get("sleep_examined"):
        lines.append(
            f"- Sommeil : aucune modification sur "
            f"{report['sleep_examined']} nuit(s) examinée(s).")
    for label, key in (
        ("Nouvelles non archivées", "new_not_archived"),
        ("Disparues", "disappeared"),
    ):
        rows = report.get(key) or []
        if rows:
            lines.append(
                f"- {label} ({len(rows)}) : "
                + "; ".join(
                    f"{r.get('name', '?')} ({str(r.get('start', ''))[:10]})"
                    for r in rows
                )
            )
    if report.get("rebuilt_sqlite"):
        lines.append("- Base SQLite reconstruite avec les révisions.")
    for failure in report.get("failures") or []:
        lines.append(f"- **Échec** : {failure}")
    lines.append(f"- Appels API : {report.get('api_calls', '?')}")
    return "\n".join(lines)


def render_failure(label: str, errors: list[dict[str, Any]]) -> str:
    """Render the structured failure message for Hugo.

    Parameters
    ----------
    label : str
        Pipeline label, e.g. ``"Archivage Garmin quotidien"``.
    errors : list[dict]
        Diagnostic error entries.

    Returns
    -------
    str
        Short structured message naming codes and remediation.
    """
    lines = [f"{label} — **échec**"]
    for err in errors:
        lines.append(
            f"- [{err['error_code']}] {err['stage']} : {err['message']} "
            f"→ {err['remediation']}"
        )
    lines.append("Détail : state/last-run.md ; diagnose : scripts/diagnose.py --json.")
    return "\n".join(lines)


def _emit(
    variant: str,
    command: str,
    report: dict[str, Any],
    status: str,
    bilan_text: str,
    bilan_name: str,
    stages: list[tuple[str, str, dict[str, Any]]],
    summary: list[str],
    root: Path,
) -> dict[str, Any]:
    state_dir = root / "state"
    recorder = RunRecorder(
        project="garmin-archive",
        root=root,
        state_dir=state_dir,
        command=command,
        variant=variant,
        # Envelope is an estimate: Drive quota unknown (~2700-5400/day).
        budget_envelope={"requests": 500.0, "runtime_s": 1800.0},
    )
    _drive: dict[str, Any] = (
        report["drive"] if isinstance(report.get("drive"), dict) else {}
    )
    _api = float(report.get("calls") or report.get("api_calls") or 0)
    _drv = float(_drive.get("drive_requests") or 0)
    recorder.set_metrics(
        api_calls=_api,
        drive_requests=_drv,
        failures=float(len(report.get("failures") or [])),
    )
    recorder.set_budget_actuals(requests=_api + _drv)
    for name, stage_status, counts in stages:
        recorder.stage(name, stage_status, counts=counts)
    for failure in report.get("failures") or []:
        message = (
            str(failure.get("error") or failure.get("label") or failure)
            if isinstance(failure, dict)
            else str(failure)
        )
        label = failure.get("label") if isinstance(failure, dict) else None
        recorder.error("harvest", f"{label + ' : ' if label else ''}{message}")
    if report.get("sqlite_error"):
        recorder.error(
            "sqlite",
            f"build_sqlite : {str(report['sqlite_error'])[-300:]}",
            code="SCHEMA",
            retryable=True,
            remediation="Inspect build_sqlite stderr in the daily report; "
            "raws are preserved, rerun daily_garmin.py after fixing. The "
            "good Drive SQLite copy was not overwritten.",
        )
    for err in _drive_errors(report):
        recorder.error(
            "drive-sync",
            str(err),
            remediation="Drive sync is idempotent and resumable; retry "
            "once. Rate limit = hard stop until the next scheduled run.",
        )
    recorder.summary.extend(summary)
    bilan_path = state_dir / bilan_name
    atomic_write_text(bilan_path, bilan_text + "\n")
    recorder.add_output(bilan_path)
    recorder.artifacts.append(f"state/{bilan_name}")
    next_step = (
        ""
        if status == "success"
        else "Lire state/last-run.md, lancer scripts/diagnose.py --json, "
        "n'appliquer que les correctifs sûrs (retry unique si idempotent, "
        "verrou prouvé périmé) ; rate-limit = arrêt dur."
    )
    return recorder.finish(status, next_step=next_step, diagnose_cmd=DIAGNOSE_CMD)


def emit_daily(report: dict[str, Any], root: Path = ROOT) -> dict[str, Any]:
    """Emit diagnostics + templated bilan for a daily run.

    Parameters
    ----------
    report : dict
        Daily report as written to ``state/daily-report.json``.
    root : Path
        Project root.

    Returns
    -------
    dict
        The diagnostic record.
    """
    status = daily_status(report)
    drive = report.get("drive")
    stages = [
        (
            "harvest",
            "failed" if report.get("failures") else "success",
            {
                "days": len(report.get("days_processed") or []),
                "new_activities": len(report.get("new_activities") or []),
                "failures": len(report.get("failures") or []),
                "api_calls": report.get("calls"),
            },
        ),
        (
            "sqlite",
            "failed" if report.get("sqlite_error") else "success",
            {"lines": len(report.get("sqlite") or [])},
        ),
        (
            "drive-sync",
            "failed" if _drive_errors(report) else "success",
            {
                "uploaded": drive.get("uploaded") if isinstance(drive, dict) else None,
                "updated": drive.get("updated") if isinstance(drive, dict) else None,
                "skipped": drive.get("skipped") if isinstance(drive, dict) else None,
            },
        ),
    ]
    summary = [
        f"Journées archivées : {report.get('days_processed') or 'aucune'} ; "
        f"dernière complète {report.get('last_completed', '?')}",
        f"Nouvelles activités : {len(report.get('new_activities') or [])}",
    ]
    return _emit(
        "daily",
        "python3 src/daily_garmin.py",
        report,
        status,
        render_daily(report),
        "bilan-quotidien.md",
        stages,
        summary,
        root,
    )


def emit_monday(report: dict[str, Any], root: Path = ROOT) -> dict[str, Any]:
    """Emit diagnostics + templated bilan for the Monday check.

    Parameters
    ----------
    report : dict
        Monday report as written to ``state/activity-edits-report.json``.
    root : Path
        Project root.

    Returns
    -------
    dict
        The diagnostic record.
    """
    status = monday_status(report)
    stages = [
        (
            "harvest",
            "failed" if report.get("failures") else "success",
            {
                "examined": report.get("examined"),
                "modified": len(report.get("modified") or []),
                "new_not_archived": len(report.get("new_not_archived") or []),
                "disappeared": len(report.get("disappeared") or []),
                "api_calls": report.get("api_calls"),
            },
        ),
        (
            "sqlite",
            "success",
            {"rebuilt": bool(report.get("rebuilt_sqlite"))},
        ),
    ]
    summary = [
        f"{report.get('examined', 0)} activité(s) examinée(s), "
        f"{len(report.get('modified') or [])} modification(s)"
    ]
    return _emit(
        "monday",
        "python3 src/check_activity_edits.py",
        report,
        status,
        render_monday(report),
        "bilan-lundi.md",
        stages,
        summary,
        root,
    )


def emit_blocked(
    variant: str, command: str, message: str, root: Path = ROOT
) -> dict[str, Any]:
    """Emit a blocked (lock-busy) diagnostic record.

    Parameters
    ----------
    variant : str
        ``"daily"`` or ``"monday"``.
    command : str
        Command that was blocked.
    message : str
        Lock error message.
    root : Path
        Project root.

    Returns
    -------
    dict
        The diagnostic record (status blocked, exit code 3).
    """
    recorder = RunRecorder(
        project="garmin-archive",
        root=root,
        state_dir=root / "state",
        command=command,
        variant=variant,
    )
    recorder.stage("lock", "blocked")
    recorder.error("lock", message, code="LOCK_BUSY", retryable=True)
    recorder.summary.append("Passage bloqué par le verrou Garmin.")
    return recorder.finish(
        "blocked",
        next_step="Vérifier qu'aucun passage n'est en cours ; ne retirer "
        "le verrou que s'il est prouvé périmé, puis relancer une fois.",
        diagnose_cmd=DIAGNOSE_CMD,
    )

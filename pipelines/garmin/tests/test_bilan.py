"""Templated bilan + diagnostic emission tests (fixtures, no live data)."""

import json

import bilan

DAILY_OK = {
    "run_date": "2026-12-21",
    "days_processed": ["2026-12-20"],
    "new_activities": [],
    "failures": [],
    "drive": {
        "uploaded": 0,
        "updated": 5,
        "skipped": 172,
        "errors": [],
        "bundles": {"regenerated": ["2026-12"], "closed_months_regenerated": []},
    },
    "sqlite": ["activities 1402", "intégrité: ok", "taille Mo: 84.6"],
    "calls": 20,
    "last_completed": "2026-12-20",
    "pending_days": [],
}
MONDAY_OK = {
    "window": {"start": "2026-11-23", "end": "2026-12-20", "days": 28},
    "examined": 28,
    "modified": [],
    "new_not_archived": [],
    "disappeared": [],
    "failures": [],
    "api_calls": 29,
    "rebuilt_sqlite": False,
}


def test_daily_bilan_success():
    text = bilan.render_daily(DAILY_OK)
    assert "2026-12-20" in text and "Nouvelles activités : 0" in text
    assert "Drive à jour" in text and "2026-12" in text
    assert bilan.daily_status(DAILY_OK) == "success"


def test_daily_bilan_partial_and_failed():
    partial = dict(DAILY_OK, failures=[{"label": "sommeil", "error": "timeout"}])
    assert bilan.daily_status(partial) == "partial"
    assert "Passage partiel" in bilan.render_daily(partial)
    failed = dict(
        DAILY_OK, days_processed=[], drive=[], failures=[{"error": "401 unauthorized"}]
    )
    assert bilan.daily_status(failed) == "failed"
    assert "Échec du passage" in bilan.render_daily(failed)


def test_monday_bilan_even_no_modification():
    text = bilan.render_monday(MONDAY_OK)
    assert "Aucune modification" in text and "28" in text
    assert bilan.monday_status(MONDAY_OK) == "success"


def test_monday_bilan_correction_distance_km():
    report = dict(
        MONDAY_OK,
        modified=[
            {
                "name": "Tapis",
                "start": "2026-12-18T07:00:00",
                "changes": [{"field": "distance", "old": 5000, "new": 5500}],
            }
        ],
        rebuilt_sqlite=True,
    )
    text = bilan.render_monday(report)
    assert "5.00 → 5.50 km" in text and "reconstruite" in text


def test_emit_daily_writes_contract(tmp_path):
    record = bilan.emit_daily(DAILY_OK, root=tmp_path)
    assert record["status"] == "success" and record["exit_code"] == 0
    state = tmp_path / "state"
    for name in (
        "last-run.json",
        "last-run.md",
        "runs.jsonl",
        "bilan-quotidien.md",
    ):
        assert (state / name).is_file(), name
    saved = json.loads((state / "last-run.json").read_text())
    assert saved["variant"] == "daily" and saved["project"] == "garmin-archive"


def test_emit_monday_and_blocked(tmp_path):
    record = bilan.emit_monday(MONDAY_OK, root=tmp_path)
    assert record["variant"] == "monday"
    # Watchdog path: monday owns last-run-monday.*, never last-run.*
    assert (tmp_path / "state" / "last-run-monday.json").is_file()
    assert not (tmp_path / "state" / "last-run.json").exists()
    assert (tmp_path / "state" / "bilan-lundi.md").is_file()
    blocked = bilan.emit_blocked("daily", "cmd", "verrou occupé", root=tmp_path)
    assert blocked["status"] == "blocked" and blocked["exit_code"] == 3
    assert blocked["errors"][0]["error_code"] == "LOCK_BUSY"


def test_render_failure_structured():
    text = bilan.render_failure(
        "Archivage Garmin",
        [
            {
                "error_code": "RATE_LIMIT",
                "stage": "drive-sync",
                "message": "429",
                "remediation": "hard stop",
            }
        ],
    )
    assert "[RATE_LIMIT]" in text and "hard stop" in text

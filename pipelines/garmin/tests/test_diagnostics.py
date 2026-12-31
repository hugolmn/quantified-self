"""Diagnostic contract tests: atomicity, redaction, schema, diagnose."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from diagnostics_adapter import (
    RunRecorder,
    atomic_write_json,
    classify_error,
    diagnose,
    redact,
)


def _recorder(tmp_path: Path) -> RunRecorder:
    return RunRecorder(
        project="test-proj",
        root=tmp_path,
        state_dir=tmp_path / "state",
        command="run --token=supersecretvalue",
    )


def test_atomic_write_no_tmp_left(tmp_path):
    target = tmp_path / "sub" / "x.json"
    atomic_write_json(target, {"a": 1})
    assert json.loads(target.read_text()) == {"a": 1}
    assert not list(tmp_path.rglob("*.tmp"))


def test_redaction_keys_and_text():
    payload = {
        "api_token": "abc",
        "nested": {"password": "x", "note": "mail hugo@example.fr ou 06 12 34 56 78"},
        "header": "Bearer abc123",
    }
    dumped = json.dumps(redact(payload))
    assert "abc" not in dumped.replace("[redacted]", "")
    assert "hugo@example.fr" not in dumped
    assert "06 12" not in dumped
    assert "abc123" not in dumped
    assert payload["api_token"] == "abc"  # input untouched


def test_record_schema_and_files(tmp_path):
    rec = _recorder(tmp_path)
    rec.stage("fetch", "success", counts={"items": 3})
    rec.summary.append("3 items")
    record = rec.finish("success", diagnose_cmd="diagnose --json")
    for key in (
        "schema_version",
        "project",
        "run_id",
        "started_utc",
        "started_paris",
        "finished_utc",
        "finished_paris",
        "command",
        "git_commit",
        "status",
        "exit_code",
        "stages",
        "inputs",
        "outputs",
        "warnings",
        "errors",
        "artifacts",
    ):
        assert key in record, key
    assert record["exit_code"] == 0
    assert "supersecretvalue" not in json.dumps(record)
    state = tmp_path / "state"
    assert json.loads((state / "last-run.json").read_text())["status"] == "success"
    assert "last run (success)" in (state / "last-run.md").read_text()
    lines = (state / "runs.jsonl").read_text().strip().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["run_id"] == record["run_id"]


def test_exit_codes(tmp_path):
    for status, code in [
        ("partial", 2),
        ("unverified", 2),
        ("blocked", 2),
        ("failed", 1),
    ]:
        assert _recorder(tmp_path).finish(status)["exit_code"] == code


def test_classify_rate_limit_hard_stop():
    code, retryable, fix = classify_error("HTTP 429 too many requests")
    assert code == "RATE_LIMIT" and retryable is False and "Hard stop" in fix


def test_diagnose_success(tmp_path):
    _recorder(tmp_path).finish("success")
    verdict = diagnose("test-proj", tmp_path / "state", cadence_hours=24)
    assert verdict["last_status"] == "success"
    assert verdict["stale"] is False
    assert verdict["health"]["last_run_parseable"] is True


def test_diagnose_failure(tmp_path):
    rec = _recorder(tmp_path)
    rec.stage("fetch", "failed")
    rec.error("fetch", "connection timeout")
    rec.finish("failed", next_step="retry")
    verdict = diagnose("test-proj", tmp_path / "state", cadence_hours=24)
    assert verdict["last_status"] == "failed"
    assert verdict["failing_stage"] == "fetch"
    assert verdict["error_codes"] == ["NETWORK"]
    assert any("Retry" in s["step"] for s in verdict["fix_steps"])
    assert all("requires_hugo" in s for s in verdict["fix_steps"])


def test_diagnose_stale_and_missing(tmp_path):
    verdict = diagnose("test-proj", tmp_path / "state", cadence_hours=24)
    assert verdict["last_status"] == "unverified" and verdict["stale"] is True
    _recorder(tmp_path).finish("success")
    later = datetime.now(UTC) + timedelta(hours=72)
    verdict = diagnose("test-proj", tmp_path / "state", 24, now=later)
    assert verdict["stale"] is True and verdict["age_hours"] > 36

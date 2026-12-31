"""Deterministic offline failure injection for garmin diagnostics.

429, 403 expired session, truncated download/state, schema drift,
stale lock, simulated disk-full, timezone/clock edges, interrupted
atomic write. tmp_path only; archive and live state untouched.
"""

import errno
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from diagnostics_adapter import (
    RunRecorder,
    atomic_write_text,
    classify_error,
    diagnose,
    exit_code_for,
    validate_record,
)

PARIS = ZoneInfo("Europe/Paris")
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def _failed_run(tmp_path: Path, message: str) -> Path:
    recorder = RunRecorder(
        project="garmin-archive",
        root=tmp_path,
        state_dir=tmp_path / "state",
        command="fake",
    )
    recorder.stage("fetch", "failed")
    recorder.error("fetch", message)
    recorder.finish("failed", next_step="see test")
    return tmp_path / "state"


def test_429_rate_limit_hard_stop(tmp_path):
    code, retryable, remediation = classify_error("HTTP 429 Too Many Requests")
    assert code == "RATE_LIMIT"
    assert retryable is False
    assert "do not retry" in remediation
    assert exit_code_for("failed", [code]) == 7
    state = _failed_run(tmp_path, "429 rate limit")
    verdict = diagnose("garmin-archive", state, 24, now=NOW)
    assert verdict["error_codes"] == ["RATE_LIMIT"]
    assert any("hard stop" in s["step"] for s in verdict["fix_steps"])
    assert all(
        not s["requires_hugo"] for s in verdict["fix_steps"] if "hard stop" in s["step"]
    )


def test_403_expired_session_requires_hugo(tmp_path):
    code, retryable, _ = classify_error("HTTP 403 Forbidden")
    assert code == "AUTH_EXPIRED"
    assert retryable is False
    state = _failed_run(tmp_path, "403 forbidden")
    verdict = diagnose("garmin-archive", state, 24, now=NOW)
    assert verdict["error_codes"] == ["AUTH_EXPIRED"]
    auth_steps = [s for s in verdict["fix_steps"] if "secure flow" in s["step"]]
    assert auth_steps and auth_steps[0]["requires_hugo"] is True


def test_truncated_state_unparseable(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "last-run.json").write_text('{"schema_version": 1, "sta')
    verdict = diagnose("garmin-archive", state, 24, now=NOW)
    assert verdict["last_status"] == "unverified"
    assert verdict["error_codes"] == ["NO_DIAGNOSTIC_STATE"]
    assert verdict["health"]["last_run_parseable"] is False


def test_schema_drift_detected():
    problems = validate_record(
        {"schema_version": 99, "status": "great", "errors": [{}], "stages": [{}]}
    )
    assert "schema_version:unsupported" in problems
    assert any(p.startswith("status:invalid") for p in problems)
    assert "errors:missing_error_code" in problems
    assert exit_code_for("failed", ["SCHEMA_MISMATCH"]) == 5


def test_stale_lock_fix_step(tmp_path):
    recorder = RunRecorder(
        project="garmin-archive",
        root=tmp_path,
        state_dir=tmp_path / "state",
        command="fake",
    )
    recorder.stage("daily", "success")
    recorder.finish("success")
    lock = tmp_path / "daily.lock"
    lock.write_text("pid")
    old = NOW.timestamp() - 3 * 3600
    os.utime(lock, (old, old))
    verdict = diagnose(
        "garmin-archive",
        tmp_path / "state",
        24,
        lock_path=lock,
        now=NOW,
    )
    assert verdict["health"]["lock_stale"] is True
    assert any("stale lock" in s["step"] for s in verdict["fix_steps"])
    fresh = NOW.timestamp() - 60
    os.utime(lock, (fresh, fresh))
    verdict = diagnose(
        "garmin-archive",
        tmp_path / "state",
        24,
        lock_path=lock,
        now=NOW,
    )
    assert verdict["health"]["lock_stale"] is False


def test_disk_full_preserves_original(tmp_path, monkeypatch):
    target = tmp_path / "out.json"
    atomic_write_text(target, "original")

    def enospc(self, *args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "write_text", enospc)
    with pytest.raises(OSError, match="No space"):
        atomic_write_text(target, "new")
    monkeypatch.undo()
    assert target.read_text() == "original"


def test_interrupted_atomic_write_preserves_original(tmp_path, monkeypatch):
    target = tmp_path / "out.json"
    atomic_write_text(target, "original")

    def crash(self, *args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "replace", crash)
    with pytest.raises(KeyboardInterrupt):
        atomic_write_text(target, "torn")
    monkeypatch.undo()
    assert target.read_text() == "original"
    # Fixed: temp file cleaned up on replace failure, original intact.
    assert not list(tmp_path.glob(".out.json.*.tmp"))


def test_timezone_and_clock_edges(tmp_path):
    # DST 2026: Paris +01 before 2026-03-29 01:00 UTC, +02 after.
    before = datetime(2026, 3, 29, 0, 30, tzinfo=UTC)
    after = datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    assert before.astimezone(PARIS).utcoffset() == timedelta(hours=1)
    assert after.astimezone(PARIS).utcoffset() == timedelta(hours=2)
    # Stale boundary: exactly 1.5x cadence is not stale, +1s is.
    state = _failed_run(tmp_path, "network timeout")
    record = json.loads((state / "last-run.json").read_text())
    finished = datetime.fromisoformat(record["finished_utc"])
    verdict = diagnose("garmin-archive", state, 24, now=finished + timedelta(hours=36))
    assert verdict["stale"] is False
    verdict = diagnose(
        "garmin-archive", state, 24, now=finished + timedelta(hours=36, seconds=1)
    )
    assert verdict["stale"] is True
    # Clock skew: diagnose before finish -> negative age, not stale.
    verdict = diagnose("garmin-archive", state, 24, now=finished - timedelta(hours=1))
    assert verdict["stale"] is False
    assert verdict["age_hours"] < 0

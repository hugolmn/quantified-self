"""Package D: contracts, idempotency, budgets, canonical diagnostics."""

import doctest
import hashlib
import json

import diagnostics
import diagnostics_adapter
import retry_policy
from contracts import validators


def _manifest(tmp_path):
    files = []
    for name, data in [("data/raw/a.json", b"{}"), ("data/raw/b.json", b"[]")]:
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        files.append(
            {
                "path": name,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    return {
        "dataset": "fixture",
        "raw_file_count": 2,
        "bundles": [
            {
                "month": "2026-12",
                "file": "raw-2026-12.tar.gz",
                "size": 10,
                "sha256": "0" * 64,
                "inner_file_count": 2,
                "inner_total_bytes": sum(int(f["size"]) for f in files),
                "inner_files": files,
            }
        ],
    }


def test_raw_manifest_reconciles_and_rejects_duplicates(tmp_path):
    manifest = _manifest(tmp_path)
    ok = validators.validate_raw_manifest(
        manifest, root=tmp_path, raw_count=3, exclusions=["explained tmp"]
    )
    assert ok.ok and ok.exit_code == 0
    manifest["bundles"][0]["inner_files"].append(
        dict(manifest["bundles"][0]["inner_files"][0])
    )
    bad = validators.validate_raw_manifest(manifest)
    assert bad.exit_code == 5
    assert any(p.startswith("DUPLICATE_PATH") for p in bad.problems)


def test_raw_manifest_non_monotonic_and_count_mismatch(tmp_path):
    manifest = _manifest(tmp_path)
    manifest["bundles"].append(
        dict(manifest["bundles"][0], month="2026-11", inner_files=[])
    )
    manifest["raw_file_count"] = 99
    bad = validators.validate_raw_manifest(manifest, raw_count=5)
    assert any("NON_MONOTONIC" in p for p in bad.problems)
    assert any("RECONCILIATION" in p for p in bad.problems)


def test_manifest_rerun_byte_stable(tmp_path):
    manifest = _manifest(tmp_path)
    blob = json.dumps(manifest, sort_keys=True).encode()
    for _ in range(2):
        assert validators.validate_raw_manifest(manifest, root=tmp_path).ok
        assert json.dumps(manifest, sort_keys=True).encode() == blob


def test_canonical_record_correlation_metrics_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRELATION_ID", "corr-fixture")
    rec = diagnostics_adapter.RunRecorder(
        project="garmin-archive",
        root=tmp_path,
        state_dir=tmp_path / "state",
        command="fixture",
        variant="daily",
        budget_envelope={"requests": 10.0},
    )
    rec.set_metrics(api_calls=3)
    rec.set_budget_actuals(requests=3)
    record = rec.finish("success")
    assert record["correlation_id"] == "corr-fixture"
    assert record["metrics"]["api_calls"] == 3.0
    assert record["budget"]["actual"]["requests"] == 3.0
    assert record["budget"]["over_budget"] == []
    assert diagnostics.validate_record(record) == []
    assert (tmp_path / "state" / "last-run.json").is_file()


def test_legacy_nested_record_accepted_and_metrics_validated():
    legacy = {
        "schema_version": 1,
        "project": "x",
        "run_id": "r",
        "started": {"utc": "2026-01-01T00:00:00+00:00", "paris": "p"},
        "finished": {"utc": "2026-01-01T01:00:00+00:00", "paris": "p2"},
        "command": "c",
        "status": "success",
        "exit_code": 0,
        "stages": [],
        "inputs": [],
        "outputs": [],
        "warnings": [],
        "errors": [],
        "artifacts": [],
        "metrics": {"bad": -1},
    }
    problems = diagnostics.validate_record(legacy)
    assert problems == ["metrics.bad:negative"]


def test_retry_policy_429_hard_stop():
    assert retry_policy.is_hard_stop(429)
    assert not retry_policy.should_retry(429, 0)
    assert retry_policy.should_retry(503, 0)
    assert retry_policy.RateLimitHardStop.exit_code == 7


def test_doctests():
    for module in (retry_policy, validators, diagnostics, diagnostics_adapter):
        result = doctest.testmod(module, verbose=False)
        assert result.failed == 0, module.__name__

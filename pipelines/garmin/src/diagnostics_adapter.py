"""Garmin-specific adapter over canonical vendored ``diagnostics``.

``src/diagnostics.py`` is the canonical ``hugo_diag`` 1.1.1 copy
(drift-checked by ``sync_diagnostics.py``; adapt only ``PROJECT`` /
``EXPECTED_CADENCE_HOURS`` there). This module preserves the
Garmin pipeline semantics the canonical module does not carry:

- daily/monday variants: daily owns ``state/last-run.*``, monday owns
  ``state/last-run-monday.*`` and must never mask daily freshness;
- free-text error classification into stable uppercase codes
  (``RATE_LIMIT`` hard stop, ``AUTH_EXPIRED`` requires Hugo, ...);
- the bilan-facing recorder shape (``summary`` list, string
  ``artifacts``, ``stage(name, status, counts=...)``,
  ``error(stage, message, code=...)``, ``finish(diagnose_cmd=...)``);
- phone-number redaction and temp-file cleanup on failed atomic
  writes (canonical 1.1.1 cleans up too; kept at this boundary);
- the diagnose verdict shape consumed by the cron bilans
  (``last_status``, ``fix_steps`` with ``requires_hugo``, stale
  beyond 1.5x cadence, lock stale beyond 2 h).

Record construction, schema validation, budget/metrics blocks and
history bounding are delegated to the canonical module; this adapter
only translates at the boundary and rewrites the variant files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import diagnostics as _canonical

SCHEMA_VERSION = _canonical.SCHEMA_VERSION
STATUSES = _canonical.STATUSES
RUNS_JSONL_MAX = _canonical.MAX_RUNS_LINES
_ERROR_EXIT_CODES = {
    "LOCK": 3,
    "CONFIG": 4,
    "SCHEMA": 5,
    "NETWORK": 6,
    "RATE_LIMIT": 7,
    "AUTH_EXPIRED": 4,
}
_PHONE = re.compile(r"\b(?:\+33|0)[1-9](?:[ .-]?\d{2}){4}\b")

# Stable error codes: (code, message pattern, retryable, remediation).
_ERROR_RULES: list[tuple[str, re.Pattern[str], bool, str]] = [
    (
        "RATE_LIMIT",
        re.compile(r"(?i)\b429\b|rate.?limit|too many requests|quota"),
        False,
        "Hard stop: do not retry this provider now; wait for the next "
        "scheduled run or Hugo's instruction.",
    ),
    (
        "AUTH_EXPIRED",
        re.compile(r"(?i)\b401\b|\b403\b|unauthor|forbidden|auth|credential"),
        False,
        "Credentials likely expired or revoked; Hugo must renew them "
        "through the secure flow, never via chat.",
    ),
    (
        "LOCK_BUSY",
        re.compile(r"(?i)lock|verrou|already running|en cours"),
        True,
        "Another run holds the lock; clear it only if proven stale "
        "(old mtime and no live process), then retry once.",
    ),
    (
        "NETWORK",
        re.compile(
            r"(?i)timeout|timed out|connection|network|dns|ssl|unreachable"
            r"|\b50[234]\b"
        ),
        True,
        "Transient network/server error; retry once, then report.",
    ),
    (
        "CONFIG",
        re.compile(r"(?i)config|missing.*(file|key|setting)|not configured"),
        False,
        "Fix the named configuration, then rerun; do not guess values.",
    ),
    (
        "SCHEMA",
        re.compile(r"(?i)schema|parse|invalid json|unexpected.*(format|field)"),
        False,
        "Input format changed; inspect the named input against the "
        "parser before rerunning. Never treat unparsed as absent/empty.",
    ),
]


def exit_code_for(status: str, error_codes: list[str] | None = None) -> int:
    """Map a run status (and uppercase stable codes) to the exit code.

    Parameters
    ----------
    status : str
        One of :data:`STATUSES`.
    error_codes : list[str], optional
        Stable uppercase error codes recorded during the run.

    Returns
    -------
    int
        0 success, 2 partial/blocked/unverified, 1 failure, or a
        distinct 3-7 code for lock/config/schema/network/rate-limit.
    """
    if status != "success":
        for code in error_codes or []:
            for prefix, exit_code in _ERROR_EXIT_CODES.items():
                if code.startswith(prefix) or f"_{prefix}" in code:
                    return exit_code
    return _canonical.EXIT_CODES.get(status, 1)


def classify_error(message: str) -> tuple[str, bool, str]:
    """Map a free-text error to a stable code, retryable flag, remediation.

    Parameters
    ----------
    message : str
        Raw error text (redacted by callers before storage).

    Returns
    -------
    tuple[str, bool, str]
        ``(error_code, retryable, remediation)``.
    """
    for code, pattern, retryable, remediation in _ERROR_RULES:
        if pattern.search(message):
            return code, retryable, remediation
    return (
        "UNKNOWN",
        False,
        "Read state/last-run.md, run diagnose --json, inspect the failing "
        "stage inputs; escalate to Hugo if the cause is not evident.",
    )


def redact(value: Any) -> Any:  # noqa: ANN401 - JSON-shaped dynamic data
    """Return a redacted copy, canonical rules plus phone numbers.

    Parameters
    ----------
    value : object
        JSON-like structure (dict, list, str, number, bool, None).

    Returns
    -------
    object
        Redacted copy; the input is not mutated.
    """
    cleaned = _canonical.redact(value)
    if isinstance(cleaned, Mapping):
        return {key: redact(item) for key, item in cleaned.items()}
    if isinstance(cleaned, list):
        return [redact(item) for item in cleaned]
    if isinstance(cleaned, str):
        return _PHONE.sub("[phone redacted]", cleaned)
    return cleaned


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` atomically, cleaning the temp file on failure.

    Canonical 1.1.1 removes its temp file when replace fails; this
    wrapper keeps the same cleanup semantics at the Garmin boundary
    (state dir mirrored/excluded by name, so leftovers would pile up).

    Parameters
    ----------
    path : Path
        Destination file; parent directories are created.
    text : str
        Full file content.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, payload: object) -> None:
    """Write ``payload`` as JSON to ``path`` atomically.

    Parameters
    ----------
    path : Path
        Destination file.
    payload : object
        JSON-serializable payload (redacted by the caller if needed).
    """
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=1) + "\n")


def fingerprint(path: Path, root: Path | None = None) -> dict[str, Any]:
    """Fingerprint a file for the inputs/outputs lists.

    Parameters
    ----------
    path : Path
        File to fingerprint; missing files are reported, not raised.
    root : Path, optional
        Project root used to render a relative path.

    Returns
    -------
    dict
        ``path``, ``exists`` and, when present, ``size``, ``sha256``
        (skipped above 64 MiB, Garmin bundles) and ``mtime`` (UTC ISO).
    """
    shown = (
        str(path.relative_to(root)) if root and path.is_relative_to(root) else str(path)
    )
    if not path.is_file():
        return {"path": shown, "exists": False}
    stat = path.stat()
    entry: dict[str, Any] = {
        "path": shown,
        "exists": True,
        "size": stat.st_size,
        "mtime": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
    }
    if stat.st_size <= 64 * 1024 * 1024:
        entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entry


def correlation_from_env(explicit: str | None = None) -> str | None:
    """Return correlation id: explicit, else CORRELATION_ID/MUSE_ variant."""
    return (
        explicit
        or os.environ.get("CORRELATION_ID")
        or os.environ.get("MUSE_CORRELATION_ID")
    )


def normalize_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return canonical flat record; accept legacy nested timestamps.

    >>> normalize_record({"started": {"utc": "2026-01-01T00:00:00+00:00",
    ...                   "paris": "p"},
    ...                   "finished": {"utc": "2026-01-01T01:00:00+00:00",
    ...                   "paris": "p2"}})["started_utc"]
    '2026-01-01T00:00:00+00:00'
    """
    out = dict(record)
    ts = out.get("timestamps")
    if isinstance(ts, Mapping):
        for key in ("started_utc", "finished_utc", "started_paris", "finished_paris"):
            out.setdefault(key, ts.get(key))
    return _canonical.normalize_record(out)


def validate_record(record: Mapping[str, Any]) -> list[str]:
    """Return schema problems in a last-run record (empty = valid)."""
    return _canonical.validate_record(normalize_record(record))


def render_last_run_md(record: Mapping[str, Any]) -> str:
    """Render the compact LLM-readable summary of a run record.

    Parameters
    ----------
    record : Mapping
        A record as produced by :meth:`RunRecorder.finish`.

    Returns
    -------
    str
        Markdown summary: what ran, what changed, what failed, the
        exact next step and reproduce/diagnose commands.
    """
    summary = record.get("summary") or []
    if isinstance(summary, str):
        summary = [summary] if summary else []
    lines = [
        f"# {record['project']} — last run ({record['status']})",
        "",
        f"- finished: {record['finished_paris']} (Europe/Paris), "
        f"run {record['run_id']}, exit {record['exit_code']}, "
        f"commit {record.get('git_commit') or 'n/a'}",
        f"- command: `{record['command']}`",
    ]
    if summary:
        lines += ["", "## What happened", *[f"- {s}" for s in summary]]
    if record.get("stages"):
        lines += ["", "## Stages"]
        for stage in record["stages"]:
            counts = ", ".join(
                f"{k}={v}" for k, v in (stage.get("counts") or {}).items()
            )
            lines.append(
                f"- {stage['name']}: {stage['status']}"
                + (f" ({counts})" if counts else "")
            )
    if record.get("warnings"):
        lines += ["", "## Warnings", *[f"- {w}" for w in record["warnings"]]]
    if record.get("errors"):
        lines += ["", "## Errors"]
        for err in record["errors"]:
            lines.append(
                f"- [{err['error_code']}] {err['stage']}: {err['message']} "
                f"(retryable={err['retryable']}) — {err['remediation']}"
            )
    lines += ["", "## Next step", record.get("next_step") or "None; run succeeded."]
    lines += [
        "",
        "## Reproduce / diagnose",
        f"- reproduce: `{record.get('reproduce') or record['command']}`",
    ]
    if record.get("diagnose"):
        lines.append(f"- diagnose: `{record['diagnose']}`")
    return "\n".join(lines) + "\n"


class RunRecorder:
    """Bilan-facing recorder delegating record building to canonical.

    Parameters
    ----------
    project : str
        Stable project name, e.g. ``"garmin-archive"``.
    root : Path
        Project root (for relative paths and git commit).
    state_dir : Path
        Directory receiving ``last-run*.json``/``.md`` and ``runs.jsonl``.
    command : str
        Command line that produced the run, without secrets.
    variant : str, optional
        Pipeline variant (``"daily"``/``"monday"``); non-daily variants
        write ``last-run-<variant>.*`` only, never ``last-run.*``.
    correlation_id : str, optional
        Explicit correlation id; env names resolved by the adapter.
    budget_envelope : dict, optional
        Per-run budget envelope (requests/runtime_s).
    params : Mapping, optional
        Run parameters for the reproducible manifest.
    seed : int, optional
        Random seed when the pipeline uses randomness.
    """

    def __init__(
        self,
        project: str,
        root: Path,
        state_dir: Path,
        command: str,
        variant: str = "",
        correlation_id: str | None = None,
        budget_envelope: dict[str, float] | None = None,
        params: Mapping[str, Any] | None = None,
        seed: int | None = None,
    ) -> None:
        """Initialise an empty recorder for one run."""
        self.project = project
        self.root = root
        self.state_dir = state_dir
        self.command = command
        self.variant = variant
        self.correlation_id = correlation_from_env(correlation_id)
        self.budget_envelope = dict(budget_envelope or {})
        self.params: dict[str, Any] = dict(params or {})
        self.seed = seed
        self.stages: list[dict[str, Any]] = []
        self.errors: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.inputs: list[dict[str, Any]] = []
        self.outputs: list[dict[str, Any]] = []
        self.artifacts: list[str] = []
        self.summary: list[str] = []
        self.metrics: dict[str, float] = {}
        self.budget_actual: dict[str, float] = {}

    def set_metrics(self, **metrics: float) -> None:
        """Record finite non-negative metrics (validated at finish)."""
        self.metrics.update({k: float(v) for k, v in metrics.items()})

    def set_budget_actuals(self, **actuals: float) -> None:
        """Record budget actuals (requests/runtime_s/latency_ms...)."""
        self.budget_actual.update({k: float(v) for k, v in actuals.items()})

    def stage(
        self,
        name: str,
        status: str = "success",
        duration_s: float | None = None,
        counts: dict[str, Any] | None = None,
    ) -> None:
        """Record one finished pipeline stage.

        Parameters
        ----------
        name : str
            Stage name.
        status : str
            One of :data:`STATUSES` (or ``"blocked"`` for the lock stage).
        duration_s : float, optional
            Stage duration in seconds when measured.
        counts : dict, optional
            Stage counters (items seen/written/failed...).
        """
        self.stages.append(
            {
                "name": name,
                "status": status,
                "duration_s": duration_s,
                "counts": counts or {},
            }
        )

    def error(
        self,
        stage: str,
        message: str,
        code: str | None = None,
        retryable: bool | None = None,
        remediation: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        """Record an error with a stable code and remediation.

        Parameters
        ----------
        stage : str
            Failing stage name.
        message : str
            Human-readable message; redacted before storage.
        code : str, optional
            Stable uppercase error code; classified when omitted.
        retryable : bool, optional
            Whether one idempotent retry is safe.
        remediation : str, optional
            Exact next step for a human or LLM.
        context : dict, optional
            Redacted structured context.
        """
        auto_code, auto_retry, auto_fix = classify_error(message)
        self.errors.append(
            {
                "error_code": code or auto_code,
                "stage": stage,
                "message": message,
                "context": context or {},
                "retryable": auto_retry if retryable is None else retryable,
                "remediation": remediation or auto_fix,
            }
        )

    def warn(self, message: str) -> None:
        """Record a non-fatal warning (redacted before storage)."""
        self.warnings.append(message)

    def add_input(self, path: Path) -> None:
        """Fingerprint an input file."""
        self.inputs.append(fingerprint(path, self.root))

    def add_output(self, path: Path) -> None:
        """Fingerprint an output file."""
        self.outputs.append(fingerprint(path, self.root))

    def add_artifact(self, path: Path) -> None:
        """Record an artifact path (string form, bilan-facing shape)."""
        shown = (
            str(path.relative_to(self.root))
            if path.is_relative_to(self.root)
            else str(path)
        )
        self.artifacts.append(shown)

    def finish(
        self,
        status: str,
        next_step: str = "",
        reproduce: str = "",
        diagnose_cmd: str = "",
    ) -> dict[str, Any]:
        """Write variant last-run files, append runs.jsonl, return record.

        Parameters
        ----------
        status : str
            One of :data:`STATUSES`.
        next_step : str
            Exact next step (empty on clean success).
        reproduce : str
            Command reproducing the run.
        diagnose_cmd : str
            Command producing the diagnose JSON.

        Returns
        -------
        dict
            The redacted run record as written, with Garmin fields
            (``variant``, ``summary`` list, string ``artifacts``,
            ``reproduce``, ``diagnose``) restored over the canonical
            record.
        """
        if status not in STATUSES:
            raise ValueError(f"unknown status: {status!r}")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        # Canonical always writes last-run.* in its state_dir; give it a
        # scratch dir so a monday run can never mask daily freshness,
        # then publish the final record under the variant name.
        scratch = Path(
            tempfile.mkdtemp(prefix=".diagnostics-scratch-", dir=self.state_dir)
        )
        try:
            recorder = _canonical.RunRecorder(
                project=self.project,
                root=self.root,
                state_dir=scratch,
                command=str(redact(self.command)),
                params=redact(self.params),
                seed=self.seed,
                budget_envelope=self.budget_envelope,
                correlation_id=self.correlation_id,
            )
            for stage in self.stages:
                recorder.add_stage(
                    stage["name"],
                    stage["status"],
                    stage["duration_s"],
                    redact(stage["counts"]),
                )
            for warning in self.warnings:
                recorder.warn(str(redact(warning)))
            for err in self.errors:
                recorder.error(
                    err["error_code"],
                    err["stage"],
                    str(redact(err["message"])),
                    context=redact(err["context"]),
                    retryable=err["retryable"],
                    remediation=str(redact(err["remediation"])),
                )
            recorder.inputs.extend(redact(self.inputs))
            recorder.outputs.extend(redact(self.outputs))
            if self.metrics:
                recorder.set_metrics(**self.metrics)
            known = {
                k: self.budget_actual[k]
                for k in ("requests", "tokens_estimate", "runtime_s")
                if k in self.budget_actual
            }
            if known:
                recorder.set_budget_actuals(
                    requests=known.get("requests"),
                    tokens_estimate=known.get("tokens_estimate"),
                    runtime_s=known.get("runtime_s"),
                )
            record = recorder.finish(
                status,
                exit_code=exit_code_for(status, [e["error_code"] for e in self.errors]),
                summary="\n".join(str(redact(s)) for s in self.summary),
                next_step=str(redact(next_step)),
                diagnose_command=diagnose_cmd,
            )
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        # Restore Garmin-facing fields over the canonical record.
        record["variant"] = self.variant or None
        record["summary"] = [str(redact(s)) for s in self.summary]
        record["artifacts"] = [str(redact(a)) for a in self.artifacts]
        record["reproduce"] = reproduce or self.command
        record["diagnose"] = diagnose_cmd
        extra_actual = {k: v for k, v in self.budget_actual.items() if k not in known}
        if extra_actual:
            record["budget"]["actual"].update(extra_actual)
            record["budget"]["over_budget"] = _canonical.budget_overruns(
                record["budget"]
            )
        problems = validate_record(record)
        if problems:
            raise ValueError(f"invalid diagnostic record: {problems}")
        record = redact(record)
        name = (
            f"last-run-{self.variant}"
            if self.variant not in ("", "daily")
            else "last-run"
        )
        atomic_write_json(self.state_dir / f"{name}.json", record)
        atomic_write_text(self.state_dir / f"{name}.md", render_last_run_md(record))
        runs_path = self.state_dir / "runs.jsonl"
        history = (
            runs_path.read_text(encoding="utf-8").splitlines()
            if runs_path.is_file()
            else []
        )
        history.append(json.dumps(record, ensure_ascii=False))
        atomic_write_text(runs_path, "\n".join(history[-RUNS_JSONL_MAX:]) + "\n")
        return record


def _load_record(state_dir: Path, variant: str) -> dict[str, Any] | None:
    """Load the variant record, marking unparseable state explicitly."""
    name = (
        f"last-run-{variant}.json" if variant not in ("", "daily") else "last-run.json"
    )
    path = state_dir / name
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"_unparseable": str(path)}
    return (
        normalize_record(data)
        if isinstance(data, dict)
        else {"_unparseable": str(path)}
    )


def diagnose(
    project: str,
    state_dir: Path,
    cadence_hours: float,
    variant: str = "",
    lock_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build the compact diagnose verdict for a Garmin pipeline.

    Parameters
    ----------
    project : str
        Stable project name.
    state_dir : Path
        Directory holding the diagnostic contract files.
    cadence_hours : float
        Expected interval between runs; stale beyond 1.5x cadence.
    variant : str, optional
        Pipeline variant whose ``last-run-<variant>.json`` to read.
    lock_path : Path, optional
        Lock file to check for staleness (mtime older than 2 h).
    now : datetime, optional
        Reference instant (tests); defaults to current UTC time.

    Returns
    -------
    dict
        JSON-ready verdict with health checks and fix steps ordered
        safe to risky, each flagged ``requires_hugo`` when needed.
    """
    now = now or datetime.now(UTC)
    record = _load_record(state_dir, variant)
    health: dict[str, Any] = {
        "state_dir_exists": state_dir.is_dir(),
        "last_run_present": record is not None,
        "last_run_parseable": bool(record) and "_unparseable" not in record,
        "schema_version_ok": bool(record)
        and record.get("schema_version") == SCHEMA_VERSION,
        "schema_problems": validate_record(record)
        if record and "_unparseable" not in record
        else ["unparseable"],
        "runs_jsonl_present": (state_dir / "runs.jsonl").is_file(),
        "lock_stale": None,
        "outputs_present": None,
    }
    if lock_path is not None:
        health["lock_stale"] = bool(
            lock_path.is_file()
            and now.timestamp() - lock_path.stat().st_mtime > 2 * 3600
        )
    verdict: dict[str, Any] = {
        "project": project,
        "variant": variant or None,
        "checked_at_utc": now.isoformat(),
        "cadence_hours": cadence_hours,
        "health": health,
        "last_status": None,
        "stale": True,
        "age_hours": None,
        "failing_stage": None,
        "error_codes": [],
        "remediation": [],
        "fix_steps": [],
        "stale_label": "unknown",
    }
    fix: list[dict[str, Any]] = verdict["fix_steps"]
    if not health["last_run_parseable"]:
        verdict["last_status"] = "unverified"
        verdict["error_codes"] = ["NO_DIAGNOSTIC_STATE"]
        verdict["remediation"] = [
            "No parseable last-run record: the pipeline has not run with "
            "diagnostics yet, or state is corrupt. Run the pipeline once "
            "manually and read state/last-run.md."
        ]
        fix.append(
            {
                "step": "Run the pipeline command once and read state/last-run.md",
                "risk": "safe",
                "requires_hugo": False,
            }
        )
        return verdict
    assert record is not None  # noqa: S101 - narrowed above
    verdict["last_status"] = record.get("status")
    verdict["run_id"] = record.get("run_id")
    verdict["correlation_id"] = record.get("correlation_id")
    verdict["metrics"] = record.get("metrics") or {}
    verdict["budget"] = record.get("budget") or {}
    verdict["finished_paris"] = record.get("finished_paris")
    finished = record.get("finished_utc")
    if isinstance(finished, str):
        try:
            age = (now - datetime.fromisoformat(finished)).total_seconds() / 3600
            verdict["age_hours"] = round(age, 2)
            verdict["stale"] = age > cadence_hours * 1.5
        except ValueError:
            verdict["stale"] = True
    verdict["stale_label"] = "stale" if verdict["stale"] else "fresh"
    outputs = record.get("outputs") or []
    if outputs:
        health["outputs_present"] = all(
            o.get("exists") for o in outputs if isinstance(o, Mapping)
        )
    errors = record.get("errors") or []
    verdict["error_codes"] = sorted({e.get("error_code", "UNKNOWN") for e in errors})
    verdict["remediation"] = sorted(
        {e.get("remediation", "") for e in errors if e.get("remediation")}
    )
    failing = [s for s in record.get("stages") or [] if s.get("status") != "success"]
    verdict["failing_stage"] = (
        errors[0].get("stage") if errors else (failing[0]["name"] if failing else None)
    )
    codes = set(verdict["error_codes"])
    if verdict["stale"]:
        fix.append(
            {
                "step": "Last run is stale versus cadence: check the cron "
                "is enabled, then run the pipeline once",
                "risk": "safe",
                "requires_hugo": False,
            }
        )
    if "RATE_LIMIT" in codes:
        fix.append(
            {
                "step": "Rate limit hit: hard stop, no retry; wait for "
                "the next scheduled run",
                "risk": "safe",
                "requires_hugo": False,
            }
        )
    if health["lock_stale"]:
        fix.append(
            {
                "step": "Clear the proven-stale lock file, then retry once",
                "risk": "low",
                "requires_hugo": False,
            }
        )
    if codes & {"NETWORK", "LOCK_BUSY"}:
        fix.append(
            {
                "step": "Retry the idempotent pipeline command once",
                "risk": "low",
                "requires_hugo": False,
            }
        )
    if "AUTH_EXPIRED" in codes:
        fix.append(
            {
                "step": "Renew credentials through the secure flow",
                "risk": "high",
                "requires_hugo": True,
            }
        )
    if codes & {"SCHEMA", "CONFIG", "UNKNOWN"}:
        fix.append(
            {
                "step": "Inspect failing-stage inputs/config against the "
                "code; fix, add a regression test, rerun",
                "risk": "medium",
                "requires_hugo": False,
            }
        )
    if verdict["last_status"] == "success" and not verdict["stale"]:
        fix.append(
            {"step": "None; pipeline healthy", "risk": "safe", "requires_hugo": False}
        )
    return verdict


def diagnose_main(
    argv: list[str] | None,
    project: str,
    state_dir: Path,
    cadence_hours: float,
    variants: dict[str, float] | None = None,
    lock_path: Path | None = None,
) -> int:
    """CLI entry point for ``scripts/diagnose.py`` (variant-aware).

    Parameters
    ----------
    argv : list[str] or None
        Command-line arguments (``--json``, ``--variant``).
    project : str
        Stable project name.
    state_dir : Path
        Diagnostic state directory.
    cadence_hours : float
        Default cadence when no variant is selected.
    variants : dict, optional
        Variant name to cadence hours; all are reported by default.
    lock_path : Path, optional
        Lock file for staleness checks.

    Returns
    -------
    int
        0 when every reported pipeline is fresh and successful, else 2.
    """
    parser = argparse.ArgumentParser(description=f"Diagnose {project} runs.")
    parser.add_argument("--json", action="store_true", help="compact JSON output")
    parser.add_argument("--variant", default="", help="single pipeline variant")
    args = parser.parse_args(argv)
    if variants and not args.variant:
        verdicts = {
            name: diagnose(project, state_dir, hours, name, lock_path)
            for name, hours in variants.items()
        }
        payload: Any = {"project": project, "variants": verdicts}
        healthy = all(
            v["last_status"] == "success" and not v["stale"] for v in verdicts.values()
        )
    else:
        cadence = (variants or {}).get(args.variant, cadence_hours)
        payload = diagnose(project, state_dir, cadence, args.variant, lock_path)
        healthy = payload["last_status"] == "success" and not payload["stale"]
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
    return 0 if healthy else 2


if __name__ == "__main__":
    sys.exit(
        diagnose_main(
            sys.argv[1:],
            project="garmin-archive",
            state_dir=Path("state"),
            cadence_hours=24,
        )
    )

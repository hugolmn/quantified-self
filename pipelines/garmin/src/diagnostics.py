#!/usr/bin/env python3
"""Stdlib-only run diagnostics: last-run record, history and diagnose CLI.

Canonical implementation: ``hugo_diag`` shared package
(``tools/python-quality/shared/``); vendored per repo as a stdlib-only
``diagnostics.py`` copy (adapt only ``PROJECT`` and
``EXPECTED_CADENCE_HOURS``; drift-checked by ``sync_diagnostics.py``).
``diagnostics_template.py`` is a byte-identical copy of this module.
Every runnable pipeline records one
structured, redacted run so an LLM can see what ran, what changed, what
failed and the exact next step without reconstructing it from chat:

- ``state/last-run.json`` (atomic), canonical flat form (ADR-0009):
  schema_version, project, run_id, correlation_id, started_utc,
  finished_utc, started_paris, finished_paris, duration_s, status
  (success/partial/failed/blocked/unverified), exit_code, stages,
  inputs, outputs, warnings, errors (stable ``error_code`` +
  remediation), artifacts, params, seed,
  ``budget{envelope, actual, tokens_source, over_budget}`` and
  ``metrics{rows_processed, warnings_count, requests[, latency_ms_p50]}``
  (simple numerics only), plus command/git_commit. Readers accept the
  legacy nested ``started{utc,paris}``/``finished{utc,paris}`` variant
  and records missing the additive fields, and normalize them via
  :func:`normalize_record`; ``schema_version`` therefore stays 1
  (additive change, backward-compatible reader).
- ``state/last-run.md``: compact LLM-readable summary of the same record.
- ``state/runs.jsonl``: append-only history, bounded to the last
  ``MAX_RUNS_LINES`` records (older lines dropped atomically on write;
  the file is a diagnostic aid, never an archive of record).

Redaction is applied to everything persisted: secret-looking keys and
values (tokens, passwords, cookies, authorization, sessions), e-mail
addresses and URL query strings never reach disk. Identifiers are hashed
or masked, never stored raw. Diagnostic outputs live under ``state/``
and are gitignored; only fake-data fixtures are tracked.

Exit codes: 0 success, 2 partial/blocked/unverified, 1 failure, plus
distinct codes where the distinction drives the next action: 3 locked,
4 config, 5 schema, 6 network, 7 rate-limit/account-lock. A rate-limit
or account-lock is a hard stop: record it, never retry-loop.
"""

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

PROJECT = "garmin-archive"  # adapt per repo
EXPECTED_CADENCE_HOURS: float | None = None  # adapt: None = on-demand only
SCHEMA_VERSION = 1  # additive-only; see ADR-0009
DIAGNOSTICS_VERSION = "1.1.1"
MAX_RUNS_LINES = 500
PARIS = ZoneInfo("Europe/Paris")
STATUSES = ("success", "partial", "failed", "blocked", "unverified")
EXIT_CODES = {
    "success": 0,
    "partial": 2,
    "blocked": 2,
    "unverified": 2,
    "failed": 1,
}
# Distinct codes keyed by stable error_code prefix; the status code above
# applies when no prefix matches. Rate-limit/account-lock = hard stop.
# Order matters: account_locked must win over the locked substring.
ERROR_EXIT_CODES = {
    "rate_limit": 7,
    "account_locked": 7,
    "locked": 3,
    "lock_held": 3,
    "config": 4,
    "schema": 5,
    "network": 6,
}
_SECRET_KEY = re.compile(
    r"(secret|token|password|passwd|cookie|authorization|auth|credential|"
    r"api[_-]?key|session|private[_-]?key)",
    re.IGNORECASE,
)
_SECRET_VALUE = re.compile(
    r"(bearer\s+\S+|(?:password|passwd|token|secret|api[_-]?key|cookie)"
    r"\s*[:=]\s*\S+)",
    re.IGNORECASE,
)
_SECRET_FLAG = re.compile(
    r"(--(?:password|passwd|token|secret|api[_-]?key|cookie)\s+)\S+",
    re.IGNORECASE,
)
# Budget keys contain "token" but are counts, not secrets; allowlist
# them so redaction does not destroy the budget envelope/actuals.
_BUDGET_KEYS = frozenset(
    {
        "tokens_estimate",
        "tokens_estimate_per_run",
        "tokens_estimate_per_week",
        "tokens_budget_per_run",
        "tokens_budget_per_week",
        "tokens_source",
    }
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_URL_QUERY = re.compile(r"(https?://[^\s?]+)\?[^\s]*")


def redact(value: Any) -> Any:  # noqa: ANN401 - JSON-shaped dynamic data
    """Return a copy of ``value`` with secrets and identifiers masked.

    Parameters
    ----------
    value : object
        JSON-shaped data (dict/list/str/number/bool/None).

    Returns
    -------
    object
        Same shape; secret-looking keys/values replaced by
        ``"[REDACTED]"``, e-mails masked, URL query strings stripped,
        home directory shortened to ``~``. SHA-256 hex digests are kept:
        they identify content without revealing it.
    """
    if isinstance(value, Mapping):
        return {
            str(k): "[REDACTED]"
            if str(k) not in _BUDGET_KEYS and _SECRET_KEY.search(str(k))
            else redact(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        text = _SECRET_FLAG.sub(r"\1[REDACTED]", value)
        text = _SECRET_VALUE.sub("[REDACTED]", text)
        text = _EMAIL.sub("[email-redacted]", text)
        text = _URL_QUERY.sub(r"\1?[redacted]", text)
        home = str(Path.home())
        return text.replace(home, "~") if home else text
    return value


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically (temp file + rename).

    A crash mid-write must never leave a torn last-run record: readers
    see either the previous complete file or the new one. On any
    failure the temp file is removed (best effort) so ``state/`` does
    not accumulate orphan ``.tmp`` files; the original error re-raises.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except BaseException:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def fingerprint(path: Path, root: Path | None = None) -> dict[str, Any]:
    """Fingerprint one input/output file for the run manifest.

    Parameters
    ----------
    path : pathlib.Path
        File to describe; missing files are reported, not raised.
    root : pathlib.Path, optional
        When given and ``path`` is inside it, store the relative path.

    Returns
    -------
    dict
        ``path``, ``exists`` and, when present, ``size``, ``sha256``
        and ``mtime_utc``.
    """
    shown = str(path)
    if root is not None:
        try:
            shown = str(path.resolve().relative_to(root.resolve()))
        except ValueError:
            shown = str(path)
    if not path.is_file():
        return {"path": shown, "exists": False}
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    stat = path.stat()
    mtime = dt.datetime.fromtimestamp(stat.st_mtime, dt.UTC)
    return {
        "path": shown,
        "exists": True,
        "size": stat.st_size,
        "sha256": digest.hexdigest(),
        "mtime_utc": mtime.isoformat(),
    }


def git_commit(root: Path) -> str | None:
    """Return the HEAD commit of the repo at ``root``, or None."""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = out.stdout.strip()
    return commit if out.returncode == 0 and commit else None


def exit_code_for(status: str, error_codes: Sequence[str] = ()) -> int:
    """Map a run status (and stable error codes) to the contract exit code."""
    for code in error_codes:
        for prefix, exit_code in ERROR_EXIT_CODES.items():
            if code.startswith(prefix) or f"_{prefix}" in code:
                return exit_code
    return EXIT_CODES.get(status, 1)


def budget_overruns(budget: Mapping[str, Any] | None) -> list[str]:
    """Return envelope keys whose reported actual exceeds the limit.

    Envelope/actual share keys (``runtime_s``, ``requests``,
    ``tokens_estimate``); unreported actuals never overrun. Token
    figures are estimates unless ``tokens_source`` says measured.
    """
    if not isinstance(budget, Mapping):
        return []
    envelope = budget.get("envelope") or {}
    actual = budget.get("actual") or {}
    return sorted(
        str(key)
        for key, limit in envelope.items()
        if isinstance(limit, (int, float))
        and isinstance(actual.get(key), (int, float))
        and float(actual[key]) > float(limit)
    )


def _nested_ts(record: Mapping[str, Any], key: str, sub: str) -> Any:  # noqa: ANN401
    """Return ``record[key][sub]`` when the legacy nested shape is used."""
    value = record.get(key)
    return value.get(sub) if isinstance(value, Mapping) else None


def normalize_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return the canonical flat form of a last-run record.

    Accepts the legacy nested-timestamp variant
    (``started{utc,paris}``/``finished{utc,paris}``) and records
    predating the additive ``correlation_id``/``budget``/``metrics``
    fields; fills documented defaults (``correlation_id`` falls back
    to ``run_id``, budget/metrics to empty/zero) without inventing
    measured values. Unknown extra fields are preserved.
    """
    out = dict(record)
    for flat, nested, sub in (
        ("started_utc", "started", "utc"),
        ("started_paris", "started", "paris"),
        ("finished_utc", "finished", "utc"),
        ("finished_paris", "finished", "paris"),
    ):
        if not out.get(flat):
            legacy = _nested_ts(record, nested, sub)
            if legacy:
                out[flat] = legacy
    out.pop("started", None)
    out.pop("finished", None)
    out.setdefault("correlation_id", out.get("run_id"))
    out.setdefault("params", {})
    out.setdefault("seed", None)
    if out.get("duration_s") is None:
        try:
            start = dt.datetime.fromisoformat(str(out["started_utc"]))
            finish = dt.datetime.fromisoformat(str(out["finished_utc"]))
            out["duration_s"] = round((finish - start).total_seconds(), 3)
        except (KeyError, ValueError):
            out["duration_s"] = None
    budget = out.get("budget")
    if not isinstance(budget, Mapping):
        budget = {}
    budget = {
        "envelope": dict(budget.get("envelope") or {}),
        "actual": dict(budget.get("actual") or {}),
        "tokens_source": budget.get("tokens_source") or "not_reported",
        "over_budget": list(budget.get("over_budget") or budget_overruns(budget)),
    }
    out["budget"] = budget
    metrics = out.get("metrics")
    if not isinstance(metrics, Mapping):
        metrics = {}
    metrics = dict(metrics)
    metrics.setdefault("rows_processed", 0)
    metrics.setdefault("warnings_count", len(out.get("warnings") or []))
    if "requests" not in metrics:
        actual_requests = budget["actual"].get("requests")
        metrics["requests"] = actual_requests if actual_requests is not None else 0
    out["metrics"] = metrics
    return out


def validate_record(record: Mapping[str, Any]) -> list[str]:
    """Return schema problems in a last-run record (empty = valid).

    The record is normalized first, so the legacy nested variant and
    pre-additive records validate; genuinely missing identity/status/
    timestamp fields still fail.
    """
    record = normalize_record(record)
    problems: list[str] = []
    required = (
        "schema_version",
        "project",
        "run_id",
        "correlation_id",
        "started_utc",
        "finished_utc",
        "started_paris",
        "finished_paris",
        "duration_s",
        "status",
        "exit_code",
        "stages",
        "inputs",
        "outputs",
        "warnings",
        "errors",
        "artifacts",
        "params",
        "seed",
        "budget",
        "metrics",
    )
    for key in required:
        # seed may legitimately be null; everything else must be present
        # and non-null after normalization.
        if key not in record or (record[key] is None and key != "seed"):
            problems.append(f"missing:{key}")
    if record.get("schema_version") != SCHEMA_VERSION:
        problems.append("schema_version:unsupported")
    if record.get("status") not in STATUSES:
        problems.append(f"status:invalid:{record.get('status')!r}")
    for err in record.get("errors", []):
        if not isinstance(err, Mapping) or not err.get("error_code"):
            problems.append("errors:missing_error_code")
    for stage in record.get("stages", []):
        if not isinstance(stage, Mapping) or not stage.get("name"):
            problems.append("stages:missing_name")
    budget = record.get("budget") or {}
    for section in ("envelope", "actual"):
        values = budget.get(section, {})
        if not isinstance(values, Mapping):
            problems.append(f"budget.{section}:not_a_mapping")
            continue
        for key, value in values.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                problems.append(f"budget.{section}.{key}:not_numeric")
            elif value < 0:
                problems.append(f"budget.{section}.{key}:negative")
    metrics = record.get("metrics") or {}
    if not isinstance(metrics, Mapping):
        problems.append("metrics:not_a_mapping")
    else:
        for key, value in metrics.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                problems.append(f"metrics.{key}:not_numeric")
            elif value < 0:
                problems.append(f"metrics.{key}:negative")
    return problems


def render_markdown(record: Mapping[str, Any]) -> str:
    """Render the compact LLM-readable ``last-run.md`` summary."""
    lines = [
        f"# Last run — {record.get('project')} — {record.get('status')}",
        "",
        (
            f"- run_id: `{record.get('run_id')}` "
            f"correlation_id: `{record.get('correlation_id')}` "
            f"exit_code: {record.get('exit_code')}"
        ),
        f"- started: {record.get('started_paris')} (Europe/Paris)",
        f"- finished: {record.get('finished_paris')} (Europe/Paris)",
        f"- command: `{record.get('command')}`",
        f"- git: `{record.get('git_commit')}`",
    ]
    if record.get("metrics"):
        lines.append(f"- metrics: {json.dumps(record['metrics'], ensure_ascii=False)}")
    if record.get("budget"):
        over = budget_overruns(record["budget"])
        lines.append(
            f"- budget: {json.dumps(record['budget'], ensure_ascii=False)}"
            + (f" OVER: {', '.join(over)}" if over else "")
        )
    if record.get("summary"):
        lines += ["", "## What ran / what changed", "", str(record["summary"])]
    if record.get("stages"):
        lines += ["", "## Stages", ""]
        for stage in record["stages"]:
            counts = stage.get("counts") or {}
            suffix = (
                f" counts={json.dumps(counts, ensure_ascii=False)}" if counts else ""
            )
            lines.append(
                f"- {stage.get('name')}: {stage.get('status')} "
                f"({stage.get('duration_s')}s){suffix}"
            )
    if record.get("warnings"):
        lines += ["", "## Warnings", ""]
        lines += [f"- {w}" for w in record["warnings"]]
    if record.get("errors"):
        lines += ["", "## Errors", ""]
        for err in record["errors"]:
            lines.append(
                f"- `{err.get('error_code')}` stage={err.get('stage')} "
                f"retryable={err.get('retryable')}: {err.get('message')}"
            )
            if err.get("remediation"):
                lines.append(f"  - next: {err['remediation']}")
    for key in ("inputs", "outputs", "artifacts"):
        if record.get(key):
            lines += ["", f"## {key.capitalize()}", ""]
            for item in record[key]:
                if isinstance(item, Mapping):
                    lines.append(
                        f"- `{item.get('path')}` size={item.get('size')} "
                        f"sha256={str(item.get('sha256'))[:12]}"
                    )
                else:
                    lines.append(f"- `{item}`")
    lines += ["", "## Exact next step", "", str(record.get("next_step") or "None.")]
    if record.get("diagnose_command"):
        lines += [
            "",
            "## Diagnose / reproduce",
            "",
            f"```bash\n{record['diagnose_command']}\n```",
        ]
    return "\n".join(lines) + "\n"


class RunRecorder:
    """Collect one run's stages/errors and persist the diagnostic record.

    Parameters
    ----------
    project : str
        Stable project name written into every record.
    root : pathlib.Path
        Project root; input/output paths are stored relative to it.
    state_dir : pathlib.Path, optional
        Directory for last-run.json/.md and runs.jsonl
        (default ``root / "state"``, gitignored).
    command : str, optional
        Command line that launched the run (redacted on write).
    params : mapping, optional
        Run parameters for the reproducible manifest (redacted).
    budget_envelope : mapping, optional
        Per-run limits keyed ``runtime_s`` / ``requests`` /
        ``tokens_estimate`` (SLO source: tools/watchdog/slo.json).
        The canonical ``budget`` block is always emitted (empty
        envelope/actuals when unreported, never invented).
    correlation_id : str, optional
        Cross-run/automation correlation id. Defaults to the
        ``MUSE_CORRELATION_ID`` env var (the automation join key,
        honoured first so wrappers passing it explicitly keep the
        same precedence), else ``CORRELATION_ID``, else ``RUN_ID``,
        else ``run_id``.
    metrics : mapping, optional
        Simple numeric metrics (``rows_processed``, ``requests``,
        optional ``latency_ms_p50``); ``warnings_count`` is derived.
    seed : int, optional
        Random seed when the pipeline uses randomness.
    started : datetime.datetime, optional
        Run start (timezone-aware); defaults to now (UTC).
    """

    def __init__(
        self,
        project: str = PROJECT,
        root: Path | None = None,
        state_dir: Path | None = None,
        command: str = "",
        params: Mapping[str, Any] | None = None,
        seed: int | None = None,
        started: dt.datetime | None = None,
        budget_envelope: Mapping[str, float] | None = None,
        correlation_id: str | None = None,
        metrics: Mapping[str, float] | None = None,
    ) -> None:
        """Initialise an empty recorder for one run."""
        self.project = project
        self.root = (root or Path.cwd()).resolve()
        self.state_dir = state_dir or (self.root / "state")
        self.command = command
        self.params = dict(params or {})
        self.seed = seed
        self.started = started or dt.datetime.now(dt.UTC)
        self.run_id = (
            self.started.astimezone(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
            + "-"
            + uuid.uuid4().hex[:8]
        )
        self.stages: list[dict[str, Any]] = []
        self.inputs: list[dict[str, Any]] = []
        self.outputs: list[dict[str, Any]] = []
        self.artifacts: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.errors: list[dict[str, Any]] = []
        self.budget_envelope = dict(budget_envelope or {})
        self.budget_actual: dict[str, float] = {}
        self.tokens_source: str | None = None
        self.correlation_id = (
            correlation_id
            or os.environ.get("MUSE_CORRELATION_ID")
            or os.environ.get("CORRELATION_ID")
            or os.environ.get("RUN_ID")
            or self.run_id
        )
        self.metrics: dict[str, float] = dict(metrics or {})

    def add_stage(
        self,
        name: str,
        status: str = "success",
        duration_s: float | None = None,
        counts: Mapping[str, Any] | None = None,
    ) -> None:
        """Record one finished stage with its duration and counts."""
        self.stages.append(
            {
                "name": name,
                "status": status,
                "duration_s": round(duration_s, 3) if duration_s is not None else None,
                "counts": dict(counts or {}),
            }
        )

    @contextmanager
    def stage(self, name: str) -> Generator[dict[str, Any]]:
        """Time a stage; on exception record it failed and re-raise.

        Yields a mutable counts dict the stage body may fill.
        """
        counts: dict[str, Any] = {}
        t0 = time.monotonic()
        try:
            yield counts
        except BaseException:
            self.add_stage(name, "failed", time.monotonic() - t0, counts)
            raise
        self.add_stage(name, "success", time.monotonic() - t0, counts)

    def set_budget_actuals(
        self,
        requests: float | None = None,
        tokens_estimate: float | None = None,
        tokens_source: str = "estimate",
        runtime_s: float | None = None,
    ) -> None:
        """Report budget actuals for this run (all optional).

        ``runtime_s`` defaults to the measured wall time at finish.
        Token counts are estimates unless a measured source exists;
        label them via ``tokens_source`` and never invent telemetry.
        """
        if requests is not None:
            self.budget_actual["requests"] = float(requests)
        if tokens_estimate is not None:
            self.budget_actual["tokens_estimate"] = float(tokens_estimate)
            self.tokens_source = tokens_source
        if runtime_s is not None:
            self.budget_actual["runtime_s"] = float(runtime_s)

    def set_metrics(self, **values: float) -> None:
        """Set simple numeric metrics (rows_processed, requests, ...).

        ``warnings_count`` is derived at finish and must not be set
        here; values must be non-negative numbers.
        """
        for key, value in values.items():
            if key == "warnings_count":
                raise ValueError("warnings_count is derived from warnings")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"metric {key} must be numeric")
            if value < 0:
                raise ValueError(f"metric {key} must be >= 0")
            self.metrics[key] = float(value) if isinstance(value, float) else value

    def warn(self, message: str) -> None:
        """Append one warning string."""
        self.warnings.append(message)

    def error(
        self,
        error_code: str,
        stage: str,
        message: str,
        context: Mapping[str, Any] | None = None,
        retryable: bool = False,
        remediation: str = "",
    ) -> None:
        """Append one structured error with a stable ``error_code``."""
        self.errors.append(
            {
                "error_code": error_code,
                "stage": stage,
                "message": message,
                "context": dict(context or {}),
                "retryable": retryable,
                "remediation": remediation,
            }
        )

    def add_input(self, path: Path) -> None:
        """Fingerprint and record one input file."""
        self.inputs.append(fingerprint(path, self.root))

    def add_output(self, path: Path) -> None:
        """Fingerprint and record one output file."""
        self.outputs.append(fingerprint(path, self.root))

    def add_artifact(self, path: Path) -> None:
        """Fingerprint and record one artifact file."""
        self.artifacts.append(fingerprint(path, self.root))

    def finish(
        self,
        status: str,
        exit_code: int | None = None,
        summary: str = "",
        next_step: str = "",
        diagnose_command: str = "",
        finished: dt.datetime | None = None,
    ) -> dict[str, Any]:
        """Persist last-run.json/.md + runs.jsonl and return the record.

        Writes are atomic; the history file is bounded to the last
        ``MAX_RUNS_LINES`` records. Everything is redacted first.
        """
        if status not in STATUSES:
            raise ValueError(f"invalid status {status!r}; expected one of {STATUSES}")
        done = finished or dt.datetime.now(dt.UTC)
        if exit_code is None:
            exit_code = exit_code_for(
                status, [str(e["error_code"]) for e in self.errors]
            )
        record: dict[str, Any] = redact(
            {
                "schema_version": SCHEMA_VERSION,
                "project": self.project,
                "run_id": self.run_id,
                "correlation_id": self.correlation_id,
                "started_utc": self.started.astimezone(dt.UTC).isoformat(),
                "finished_utc": done.astimezone(dt.UTC).isoformat(),
                "started_paris": self.started.astimezone(PARIS).isoformat(),
                "finished_paris": done.astimezone(PARIS).isoformat(),
                "duration_s": round((done - self.started).total_seconds(), 3),
                "command": self.command,
                "git_commit": git_commit(self.root),
                "status": status,
                "exit_code": exit_code,
                "stages": self.stages,
                "inputs": self.inputs,
                "outputs": self.outputs,
                "warnings": self.warnings,
                "errors": self.errors,
                "artifacts": self.artifacts,
                "params": self.params,
                "seed": self.seed,
                "summary": summary,
                "next_step": next_step,
                "diagnose_command": diagnose_command,
            }
        )
        actual = dict(self.budget_actual)
        actual.setdefault("runtime_s", round((done - self.started).total_seconds(), 3))
        budget: dict[str, Any] = {
            "envelope": self.budget_envelope,
            "actual": actual,
            "tokens_source": self.tokens_source or "not_reported",
        }
        budget["over_budget"] = budget_overruns(budget)
        record["budget"] = redact(budget)
        metrics: dict[str, Any] = dict(self.metrics)
        metrics.setdefault("rows_processed", 0)
        if "requests" not in metrics:
            metrics["requests"] = actual.get("requests", 0)
        metrics["warnings_count"] = len(self.warnings)
        record["metrics"] = metrics
        problems = validate_record(record)
        if problems:  # never persist a record diagnose cannot parse
            raise ValueError(f"invalid diagnostic record: {problems}")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            self.state_dir / "last-run.json",
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
        )
        atomic_write_text(self.state_dir / "last-run.md", render_markdown(record))
        history = self.state_dir / "runs.jsonl"
        lines: list[str] = []
        if history.is_file():
            lines = history.read_text(encoding="utf-8").splitlines()
        lines.append(json.dumps(record, ensure_ascii=False))
        atomic_write_text(history, "\n".join(lines[-MAX_RUNS_LINES:]) + "\n")
        return record


def write_run_manifest(
    *,
    project: str,
    root: Path,
    status: str,
    inputs: Sequence[Path] = (),
    outputs: Sequence[Path] = (),
    params: Mapping[str, Any] | None = None,
    seed: int | None = None,
    summary: str = "",
    command: str = "",
    state_dir: Path | None = None,
    budget_envelope: Mapping[str, float] | None = None,
    correlation_id: str | None = None,
    metrics: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """One-shot manifest for flat scripts that cannot wrap their body.

    Records input/output fingerprints, params and seed at the end of a
    successful (or partial) run; failure paths should use RunRecorder
    with an explicit error instead.
    """
    recorder = RunRecorder(
        project=project,
        root=root,
        state_dir=state_dir,
        command=command or " ".join(sys.argv),
        params=params,
        seed=seed,
        budget_envelope=budget_envelope,
        correlation_id=correlation_id,
        metrics=metrics,
    )
    for path in inputs:
        recorder.add_input(path)
    for path in outputs:
        recorder.add_output(path)
    return recorder.finish(status, summary=summary)


def _suggested_steps(record: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Ordered safe-to-risky autonomous fix steps for a record."""
    steps: list[dict[str, Any]] = [
        {
            "step": "Read state/last-run.md and the failing stage/error_code",
            "requires_hugo": False,
        }
    ]
    codes = [str(e.get("error_code", "")) for e in (record or {}).get("errors", [])]
    for code in codes:
        if code.startswith(("rate_limit", "account_locked")):
            steps.append(
                {
                    "step": "HARD STOP: rate-limit/account-lock; do not retry, "
                    "report and wait for the window/Hugo",
                    "requires_hugo": True,
                }
            )
        elif code.startswith("locked"):
            steps.append(
                {
                    "step": "Check whether a run is genuinely in progress; "
                    "never delete a lock blindly",
                    "requires_hugo": False,
                }
            )
            steps.append(
                {"step": "Remove a proven-stale lock file", "requires_hugo": True}
            )
        elif code.startswith("config"):
            steps.append(
                {
                    "step": "Inspect config presence/shape (never print values)",
                    "requires_hugo": False,
                }
            )
            steps.append(
                {
                    "step": "Provide/rotate credentials or account access",
                    "requires_hugo": True,
                }
            )
        elif code.startswith("schema"):
            steps.append(
                {
                    "step": "Diff the input schema against the parser's "
                    "expectations; fix the parser, add a fixture test",
                    "requires_hugo": False,
                }
            )
        elif code.startswith("network"):
            steps.append(
                {
                    "step": "One bounded retry after checking the endpoint; "
                    "429/403-rate-limit becomes a hard stop",
                    "requires_hugo": False,
                }
            )
        else:
            steps.append(
                {
                    "step": f"Reproduce stage locally for error_code={code}, "
                    "fix, rerun unit tests, then rerun the pipeline once",
                    "requires_hugo": False,
                }
            )
    steps.append(
        {
            "step": "Any destructive, external-send or credential action",
            "requires_hugo": True,
        }
    )
    return steps


def diagnose(
    root: Path,
    state_dir: Path | None = None,
    expected_cadence_hours: float | None = EXPECTED_CADENCE_HOURS,
    now: dt.datetime | None = None,
    lock_path: Path | None = None,
    config_paths: Sequence[Path] = (),
    output_paths: Sequence[Path] = (),
    deps: Sequence[str] = (),
) -> dict[str, Any]:
    """Return a compact health report for the last recorded run.

    Checks: last-run present/parseable/schema-valid, staleness versus
    the expected cadence, failing stage and error codes, config files
    present, lock staleness, expected outputs present, dependencies
    importable. ``healthy`` is True only for a fresh successful run
    with all checks green.
    """
    state = state_dir or (root / "state")
    moment = now or dt.datetime.now(dt.UTC)
    health: dict[str, Any] = {
        "config_present": {str(p): p.exists() for p in config_paths},
        "outputs_present": {str(p): p.exists() for p in output_paths},
        "deps_importable": {
            name: importlib.util.find_spec(name) is not None for name in deps
        },
        "lock": None,
    }
    if lock_path is not None:
        if lock_path.exists():
            age_h = (moment.timestamp() - lock_path.stat().st_mtime) / 3600
            health["lock"] = {
                "path": str(lock_path),
                "present": True,
                "age_hours": round(age_h, 2),
                "stale_suspect": age_h > 6,
            }
        else:
            health["lock"] = {"path": str(lock_path), "present": False}
    last_run = state / "last-run.json"
    report: dict[str, Any] = {
        "project": PROJECT,
        "checked_paris": moment.astimezone(PARIS).isoformat(),
        "state_dir": str(state),
        "health": health,
    }
    if not last_run.is_file():
        report.update(
            status="no_run_recorded",
            healthy=False,
            stale=True,
            error_codes=["config_no_run_recorded"],
            failing_stage=None,
            remediation="Run the pipeline once, or check state_dir/cron wiring.",
            suggested_steps=_suggested_steps(None),
        )
        return redact(report)
    try:
        record = json.loads(last_run.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        report.update(
            status="unparseable",
            healthy=False,
            stale=None,
            error_codes=["schema_last_run_unparseable"],
            failing_stage=None,
            remediation=f"Inspect {last_run} ({type(exc).__name__}); "
            "rerun the pipeline to regenerate it.",
            suggested_steps=_suggested_steps(None),
        )
        return redact(report)
    problems = validate_record(record)
    record = normalize_record(record)
    try:
        finished = dt.datetime.fromisoformat(str(record.get("finished_utc")))
    except ValueError:
        finished = moment
    age_hours = (moment - finished).total_seconds() / 3600
    stale = expected_cadence_hours is not None and age_hours > expected_cadence_hours
    failing = next(
        (
            s.get("name")
            for s in record.get("stages", [])
            if s.get("status") == "failed"
        ),
        None,
    )
    if failing is None and record.get("errors"):
        failing = record["errors"][0].get("stage")
    over_budget = budget_overruns(record.get("budget"))
    checks_green = (
        all(health["config_present"].values())
        and all(health["outputs_present"].values())
        and all(health["deps_importable"].values())
        and not problems
        and not over_budget
    )
    report.update(
        status=record.get("status"),
        healthy=bool(record.get("status") == "success" and not stale and checks_green),
        stale=stale,
        age_hours=round(age_hours, 2),
        expected_cadence_hours=expected_cadence_hours,
        run_id=record.get("run_id"),
        correlation_id=record.get("correlation_id"),
        metrics=record.get("metrics"),
        finished_paris=record.get("finished_paris"),
        exit_code=record.get("exit_code"),
        failing_stage=failing,
        error_codes=[e.get("error_code") for e in record.get("errors", [])],
        warnings=record.get("warnings", []),
        schema_problems=problems,
        budget=record.get("budget"),
        over_budget=over_budget,
        remediation=(
            record["errors"][0].get("remediation")
            if record.get("errors")
            else ("Stale: check the scheduler/cron." if stale else "None.")
        ),
        next_step=record.get("next_step"),
        suggested_steps=_suggested_steps(record),
    )
    return redact(report)


def main(argv: Sequence[str] | None = None) -> int:
    """Diagnose CLI: print compact JSON, exit per the contract codes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent))
    parser.add_argument("--state-dir")
    parser.add_argument("--cadence-hours", type=float)
    parser.add_argument("--lock")
    parser.add_argument("--config", action="append", default=[])
    parser.add_argument("--output", action="append", default=[])
    parser.add_argument("--dep", action="append", default=[])
    args = parser.parse_args(argv)
    root = Path(args.root)
    report = diagnose(
        root=root,
        state_dir=Path(args.state_dir) if args.state_dir else None,
        expected_cadence_hours=(
            args.cadence_hours
            if args.cadence_hours is not None
            else EXPECTED_CADENCE_HOURS
        ),
        lock_path=Path(args.lock) if args.lock else None,
        config_paths=[Path(p) for p in args.config],
        output_paths=[Path(p) for p in args.output],
        deps=args.dep,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["healthy"]:
        return 0
    if report["status"] in ("failed", "unparseable"):
        return exit_code_for("failed", report.get("error_codes") or ())
    return 2


if __name__ == "__main__":
    sys.exit(main())

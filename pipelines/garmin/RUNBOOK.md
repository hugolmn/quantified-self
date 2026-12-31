# RUNBOOK — Garmin archive (`garmin-archive`)

_Docs only, 2026-12-21. Contract: `~/workspace/tools/python-quality/DIAGNOSTICS.md`._

## Purpose
Complete personal Garmin archive: official personal API + full export, immutable raw, derived SQLite, Drive replication in monthly bundles (dedicated account).

## Normal run / cadence
Daily ~07:00 (completed Europe/Paris days only, missing last 7 days retried, SQLite rebuilt, Drive sync ~5 uploads/day); Monday ~07:30 activity-edits check over 28 days, bilan even if unchanged.

## Diagnose
`.venv/bin/python scripts/diagnose.py --json` — compact JSON: status, stale vs cadence, failing stage, error codes, safe→risky fixes with `requires_hugo` flags. Read this before touching anything.

## Last-run records
`state/last-run.{json,md}`, `state/runs.jsonl`; `state/daily-report.json`, `state/activity-edits-report.json`. Atomic `last-run.json` + `last-run.md`, bounded `runs.jsonl` (500), redacted, gitignored.

## Common error codes + safe fixes
| Exit / code | Meaning | Safe fix |
|---|---|---|
| 0 | success / healthy | none |
| 2 | partial / blocked / unverified / stale | read `last-run.md`; fix named stage, rerun once if idempotent |
| 1 | failure | read `errors[].error_code` + `remediation`; fix cause, rerun |
| 3 `lock_stale`/locked | another run holds the lock | verify no run is active before clearing a proven-stale lock |
| 4 config | missing/invalid config or input | restore expected input/config; never invent values |
| 5 schema | input/output shape changed | stop; adapt parser deliberately with a test, never coerce silently |
| 6 network | fetch failed | one bounded retry if idempotent; report if persistent |
| 7 rate-limit / account-lock | provider limit or lock | **hard stop**: record, report, never retry-loop or route around |

Project-specific: `sqlite_error`: rebuild SQLite from raw (derived, ~33 s). Drive request-quota block: stop, sequence uploads next day, never loop. API auth failure: credential gate (see inventory), do not retry-loop.

## Rollback
Raw + bundles are immutable with SHA-256 manifest; SQLite regenerable from raw/bundles. Closed monthly bundles immutable except a touching revision (signalled).

## Requires-Hugo gates
Drive trash/deletion/sharing changes, credential rotation, any history rewrite: Hugo. Restore drill conclusions beyond sampled bundles need Hugo-approved scope. Also always: credential rotation, external sends, deletions/trash, sharing changes, cron schedule changes, commits/pushes.

## What NOT to do
Do not overwrite raw or revised-activity originals; do not include incomplete current day; do not re-add nutrition (removed 16/12/2026); secrets never in code/logs.

## Contracts / budgets / threat model (Package D)
- Watchdog paths: daily writes `state/last-run.json`, Monday writes
  `state/last-run-monday.json` (Monday never masks daily freshness).
  Canonical flat timestamps + `correlation_id` (env
  `CORRELATION_ID`/`MUSE_CORRELATION_ID`) + `metrics` + `budget`
  actuals; legacy nested timestamps accepted by diagnose.
- Validate (read-only): `.venv/bin/python -m contracts.validators garmin_sqlite data/processed/garmin.sqlite` and `... garmin_raw_manifest bundles/MANIFESTE-MENSUEL.json` (exit 5 on drift; both also gate live builds).
- 429/quota = hard stop exit 7 (no retry). See `docs/DEPENDENCIES.md`,
  `docs/AUDIT.md`, `THREAT-MODEL.md`.

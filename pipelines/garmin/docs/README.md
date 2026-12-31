# Docs — Garmin archive (Diátaxis-lite)

## Tutorial
Start with `../README.md` (what this is, how it runs), then
`../RUNBOOK.md` (normal run, diagnose, error codes).

## How-to
- Diagnose a run: `.venv/bin/python scripts/diagnose.py --json`
  (read-only; stale is labelled, fix steps flag `requires_hugo`).
- Validate contracts / manifests: see `../RUNBOOK.md` contract
  commands (exit 0 valid, 5 schema drift, 7 rate-limit hard stop).
- Replay safely: rerun is idempotent/resumable per `AUDIT.md`;
  never test against live services — fixtures/fakes only.

## Reference
- `AUDIT.md` — idempotency/replay/reconciliation table.
- `DEPENDENCIES.md` — dependency inventory, timeouts, retries,
  request budgets (quota figures labelled estimates).
- `../THREAT-MODEL.md` — assets, boundaries, retention, gates.
- Diagnostics contract: canonical flat `state/last-run.json`
  (`started_utc`/`finished_utc`/`started_paris`/`finished_paris`,
  `correlation_id` from `CORRELATION_ID`/`MUSE_CORRELATION_ID`,
  `metrics`, `budget` envelope/actual/over_budget; legacy nested
  timestamps accepted by diagnose/validate).

## Explanation
Raw data is immutable and manifests reconcile counts/hashes before
anything is replaced or uploaded; derived outputs are regenerable.
Rate-limit/quota is a hard stop (exit 7), never a retry loop.

# Idempotency / replay / reconciliation audit — garmin-archive

| Path | Idempotency | Replay | Reconciliation |
|---|---|---|---|
| Daily harvest | Existing raw files skipped; missing 7 days + pending retried | Rerun same day: no new raw, same report shape | `last_completed` only advances over failure-free days |
| Monday edits | Revision files never overwrite; compared vs latest revision | Rerun: already-integrated correction not re-signalled | examined/modified/new/disappeared counts in report |
| SQLite build | Full rebuild from raw to tmp, contract gate, atomic replace | Same raw => same schema/counts (byte identity not claimed: SQLite header) | 18-table contract + integrity_check before replace |
| Monthly bundles | Deterministic tar.gz (sorted, mtime=0); unchanged month not regenerated | Rerun fixture: byte-stable bundle+manifest | raw = bundled + explained exclusions (none); manifest gate |
| Drive mirror | MD5 skip, update in place, resumable | Rerun after quota stop resumes via inventory | local/remote counts, errors, not_attempted |
| Diagnostics | Atomic last-run (daily=`last-run.json`, monday=`last-run-monday.json`), runs.jsonl bounded 500 | Fixture rerun byte-stable except timestamps/run_id | metrics/budget actuals vs envelope |

Content-hash idempotency: SHA-256 (raw manifest, bundles), MD5
(Drive mirror skip). Atomic-write temp files are cleaned on
replace failure (tested). 429/quota: hard stop exit 7.

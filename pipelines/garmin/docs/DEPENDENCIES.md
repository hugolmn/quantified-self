# Dependency inventory & budgets — garmin-archive

| Dependency | Calls | Timeout | Retry | Hard stop |
|---|---|---|---|---|
| Garmin personal API (`garmin_api.py`) | counted + latency in `STATS`/diagnostics metrics | 60 s | 502/503/504 bounded (4 attempts, backoff+jitter, idempotent GETs); one 401 token refresh | 429 => exit 7, no retry |
| Drive CLI (`sync_to_drive.py`) | counted + latency (`CLI_STATS`, stats.drive_requests) | 900 s | none (uploads not blindly retried); resumable via MD5 inventory | quota markers stop sends, exit 7 |
| SQLite rebuild subprocess | 1/run | 600 s | none | contract exit 5 |
| Bundle build | local only | — | — | manifest contract exit 5 |

Budget envelope (diagnostics): requests 500/run, runtime 1800 s —
**estimate**. Drive connector quota unknown, observed
~2,700-5,400 requests/day (estimate only); daily run is ~5 uploads.
No live calls in tests (fakes/fixtures).

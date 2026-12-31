# Threat model — garmin-archive

## Assets
Health data (activities, FIT/GPS tracks, sleep, HR, SpO2, weight,
blood pressure), full account export, derived SQLite, Drive bundles.
GPS tracks reveal home location/routines: treat as sensitive.

## Boundaries / least privilege
- Garmin personal API key lives in the Muse secure vault (surrogate
  injection); 24 h JWT in memory only, never on disk/logs. Scope and
  expiry of the personal key: **unknown — gated** (verify with Hugo
  before rotation/revocation; rotation is `requires_hugo`).
- Drive replica is the dedicated account archive (`Muse/Garmin`),
  read-shared to Hugo's main account; no public links. Sharing,
  trash/deletion and permission changes: `requires_hugo`, audited in
  the bilan/diagnostics (external send/delete audit).
- Raw files immutable; revisions never overwrite originals. Closed
  monthly bundles immutable except a touching revision (signalled).
- Diagnostics redact secrets/emails/phones; `state/` gitignored and
  excluded from the Drive mirror.
- Known gate: an email literal exists in this repo's git history.
  Do **not** rewrite history unilaterally; removal/rotation decision
  is Hugo's (`requires_hugo`).

## Retention / deletion
Retention is indefinite by design (personal archive). Deletion of
raw/bundles/SQLite/Drive copies, and any history rewrite:
`requires_hugo`. SQLite is derived and regenerable from raw.

## Abuse / failure cases
429/quota = hard stop exit 7 (no retry loop, no routing around).
Contract drift (SQLite 18 tables, raw manifest) = exit 5, previous
good DB/manifest preserved. Lock prevents concurrent harvests.

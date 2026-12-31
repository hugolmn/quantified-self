# Data contracts (wired gates)

Versioned JSON schemas in `schemas/` + stdlib-only validators.
Wired live (21/12/2026): `garmin_sqlite` (18 tables, read-only) is
the pre/post-build gate in `src/build_sqlite.py` (tmp DB validated
before atomic replace; mismatch = exit 5, previous DB preserved);
`garmin_raw_manifest` gates `src/bundle_garmin.py` manifest writes
(monotonic months, duplicate paths rejected, hash/size/count
reconciliation, raw = bundled + explained exclusions).

```bash
.venv/bin/python -m contracts.validators garmin_sqlite <path>
.venv/bin/python -m contracts.validators garmin_raw_manifest <path>
# exit 0 = valid, 5 = SCHEMA_MISMATCH (drift listed as JSON)
```

Drift never raises: `ContractResult.error_code == "SCHEMA_MISMATCH"`.
Bump the schema version (`*.v2.json`) instead of editing a published
version in place.

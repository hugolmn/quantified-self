"""Validators for Garmin archive contracts (wired gates + CLI).

SQLite schema (18 tables, read-only) is a pre/post-build gate in
``src/build_sqlite.py``; the raw bundle manifest contract gates
``src/bundle_garmin.py`` writes. CLI exits 0 (valid) or 5
(SCHEMA_MISMATCH). Drift never raises.
"""

import hashlib
import json
import math
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from contracts._core import ContractResult, load_schema, validate_sqlite_file

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MONTH = re.compile(r"^20\d\d-(0[1-9]|1[0-2])$")


def validate_garmin_sqlite(path: str | Path) -> ContractResult:
    """Validate Garmin SQLite tables/columns (read-only, schema only)."""
    return validate_sqlite_file(path, load_schema("garmin_sqlite"))


def _nonneg_int(value: Any) -> bool:  # noqa: ANN401 - JSON data
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value >= 0
        and math.isfinite(value)
    )


def reconcile_counts(raw: int, bundled: int, exclusions: Iterable[str]) -> list[str]:
    """Assert raw == bundled + explained exclusions.

    >>> reconcile_counts(3, 2, ["tmp file"])
    []
    >>> reconcile_counts(3, 2, [])
    ['RECONCILIATION:raw=3 bundled=2 exclusions=0']
    """
    excluded = list(exclusions)
    if raw == bundled + len(excluded):
        return []
    return [f"RECONCILIATION:raw={raw} bundled={bundled} exclusions={len(excluded)}"]


def validate_raw_manifest(
    data: Mapping[str, Any],
    root: str | Path | None = None,
    *,
    raw_count: int | None = None,
    exclusions: Iterable[str] = (),
) -> ContractResult:
    """Validate a monthly-bundle raw manifest and reconcile it.

    Invariants: months strictly increasing (monotonic), no duplicate
    inner paths, SHA-256/size well-formed and finite/non-negative,
    per-bundle and total counts/bytes reconcile, and — when ``root``
    is given — every inner file exists with matching size/hash.
    ``raw_count`` + ``exclusions`` assert raw = bundled + explained.
    """
    problems: list[str] = []
    bundles = data.get("bundles")
    if not isinstance(bundles, list):
        return ContractResult("garmin_raw_manifest", 1, ("MISSING_FIELD:$.bundles",))
    months: list[str] = []
    seen: set[str] = set()
    total_files = 0
    total_bytes = 0
    for bundle in bundles:
        if not isinstance(bundle, Mapping):
            problems.append("TYPE_MISMATCH:bundle:not_a_mapping")
            continue
        month = str(bundle.get("month", ""))
        if not _MONTH.match(month):
            problems.append(f"PATTERN_MISMATCH:month:{month!r}")
        months.append(month)
        if not _SHA256.match(str(bundle.get("sha256", ""))):
            problems.append(f"HASH_MISMATCH:bundle:{month}:sha256")
        if not _nonneg_int(bundle.get("size")):
            problems.append(f"RANGE:bundle:{month}:size")
        inner = bundle.get("inner_files")
        if not isinstance(inner, list):
            problems.append(f"MISSING_FIELD:bundle:{month}:inner_files")
            continue
        inner_bytes = 0
        for entry in inner:
            if not isinstance(entry, Mapping):
                problems.append(f"TYPE_MISMATCH:inner:{month}")
                continue
            path = str(entry.get("path", ""))
            if path in seen:
                problems.append(f"DUPLICATE_PATH:{path}")
            seen.add(path)
            if not _SHA256.match(str(entry.get("sha256", ""))):
                problems.append(f"HASH_MISMATCH:{path}:sha256")
            if not _nonneg_int(entry.get("size")):
                problems.append(f"RANGE:{path}:size")
                continue
            inner_bytes += int(entry["size"])
            if root is not None:
                file_path = Path(root) / path
                if not file_path.is_file():
                    problems.append(f"MISSING_FILE:{path}")
                elif file_path.stat().st_size != entry["size"] or (
                    hashlib.sha256(file_path.read_bytes()).hexdigest()
                    != entry["sha256"]
                ):
                    problems.append(f"CONTENT_MISMATCH:{path}")
        if bundle.get("inner_file_count") != len(inner):
            problems.append(f"COUNT_MISMATCH:bundle:{month}:inner_file_count")
        if bundle.get("inner_total_bytes") != inner_bytes:
            problems.append(f"COUNT_MISMATCH:bundle:{month}:inner_total_bytes")
        total_files += len(inner)
        total_bytes += inner_bytes
    if months != sorted(months) or len(set(months)) != len(months):
        problems.append("NON_MONOTONIC:months")
    if data.get("raw_file_count") != total_files:
        problems.append(
            f"COUNT_MISMATCH:raw_file_count={data.get('raw_file_count')} "
            f"bundled={total_files}"
        )
    if raw_count is not None:
        problems += reconcile_counts(raw_count, total_files, exclusions)
    counts = {
        "bundles": len(bundles),
        "bundled_files": total_files,
        "bundled_bytes": total_bytes,
    }
    return ContractResult("garmin_raw_manifest", 1, tuple(problems), (), counts)


def validate_raw_manifest_file(
    path: str | Path, root: str | Path | None = None
) -> ContractResult:
    """Validate a manifest JSON file (truncated JSON is drift)."""
    p = Path(path)
    if not p.is_file():
        return ContractResult("garmin_raw_manifest", 1, (f"MISSING_FILE:{p.name}",))
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return ContractResult(
            "garmin_raw_manifest",
            1,
            (f"TRUNCATED_OR_INVALID_JSON:{p.name}:{type(exc).__name__}",),
        )
    if not isinstance(data, dict):
        return ContractResult("garmin_raw_manifest", 1, ("TYPE_MISMATCH:$:object",))
    return validate_raw_manifest(data, root=root)


def main(argv: Sequence[str] | None = None) -> int:
    """Validate one file: ``validators <contract> <path>``."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] not in _DISPATCH:
        print("usage: validators <" + "|".join(_DISPATCH) + "> <path>")
        return 4
    result = _DISPATCH[args[0]](Path(args[1]))
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return result.exit_code


_DISPATCH = {
    "garmin_sqlite": validate_garmin_sqlite,
    "garmin_raw_manifest": validate_raw_manifest_file,
}

if __name__ == "__main__":
    sys.exit(main())

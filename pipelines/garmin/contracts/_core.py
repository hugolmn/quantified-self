"""Stdlib-only data-contract validators (shadow/opt-in, never live-wired).

Schemas live in ``schemas/<contract>.v<version>.json`` next to this
module and are the source of truth: column names/types/nullability for
CSV and SQLite contracts, a JSON-Schema subset for JSON contracts.
Validators never raise on drift; they return a :class:`ContractResult`
whose ``error_code`` is the stable ``SCHEMA_MISMATCH`` (diagnostics
exit code 5) with one problem string per drift found. Warnings record
tolerated quirks of real producers (preamble/footer rows, blank
separator rows, header whitespace) so they stay visible, not silent.
"""

import csv
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
EXIT_SCHEMA = 5
_SCHEMAS = Path(__file__).resolve().parent / "schemas"
_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%b %d, %Y", "%d %b %Y")


@dataclass(frozen=True)
class ContractResult:
    """Outcome of one contract validation.

    Parameters
    ----------
    contract : str
        Contract name, e.g. ``"msp_export"``.
    version : int
        Contract version validated against.
    problems : tuple of str
        Drift found, ``CODE:path:detail`` strings; empty means valid.
    warnings : tuple of str
        Tolerated producer quirks, same shape.
    counts : dict
        Bounded tallies (rows/tables checked, variant, ...).
    """

    contract: str
    version: int
    problems: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    counts: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """Return True when no drift was found."""
        return not self.problems

    @property
    def error_code(self) -> str | None:
        """Return the stable error code, or None when valid."""
        return None if self.ok else SCHEMA_MISMATCH

    @property
    def exit_code(self) -> int:
        """Return the diagnostics exit code (0 valid, 5 schema)."""
        return 0 if self.ok else EXIT_SCHEMA

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready dict of this result."""
        return {
            "contract": self.contract,
            "version": self.version,
            "ok": self.ok,
            "error_code": self.error_code,
            "exit_code": self.exit_code,
            "problems": list(self.problems),
            "warnings": list(self.warnings),
            "counts": self.counts,
        }


def load_schema(name: str, version: int = 1) -> dict[str, Any]:
    """Load ``schemas/<name>.v<version>.json`` as a dict."""
    path = _SCHEMAS / f"{name}.v{version}.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _result(
    schema: dict[str, Any],
    problems: list[str],
    warnings: list[str],
    counts: dict[str, Any],
) -> ContractResult:
    """Build a ContractResult from a schema document and findings."""
    return ContractResult(
        contract=str(schema.get("contract", "unknown")),
        version=int(schema.get("version", 1)),
        problems=tuple(problems),
        warnings=tuple(warnings),
        counts=counts,
    )


# ------------------------------------------------------------------ JSON
def _type_ok(value: Any, kind: str) -> bool:  # noqa: ANN401 - JSON data
    """Return True when a JSON value matches a schema type name."""
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "null":
        return value is None
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return False


def _check_json(
    value: Any,  # noqa: ANN401 - JSON data
    spec: dict[str, Any],
    path: str,
    problems: list[str],
) -> None:
    """Append drift problems for one JSON value against a schema node."""
    if "anyOf" in spec:
        for option in spec["anyOf"]:
            trial: list[str] = []
            _check_json(value, option, path, trial)
            if not trial:
                return
        problems.append(f"TYPE_MISMATCH:{path}:matches no anyOf option")
        return
    kind = spec.get("type")
    if kind and not _type_ok(value, str(kind)):
        problems.append(
            f"TYPE_MISMATCH:{path}:expected {kind}, got {type(value).__name__}"
        )
        return
    if "enum" in spec and value not in spec["enum"]:
        problems.append(f"ENUM_MISMATCH:{path}:{value!r} not in {spec['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in spec and value < spec["minimum"]:
            problems.append(f"RANGE:{path}:{value} < {spec['minimum']}")
        if "maximum" in spec and value > spec["maximum"]:
            problems.append(f"RANGE:{path}:{value} > {spec['maximum']}")
    if isinstance(value, str):
        if len(value) < int(spec.get("minLength", 0)):
            problems.append(f"TOO_SHORT:{path}")
        pattern = spec.get("pattern")
        if pattern and not re.search(str(pattern), value):
            problems.append(f"PATTERN_MISMATCH:{path}:{value!r}")
    if isinstance(value, dict):
        for key in spec.get("required", []):
            if key not in value:
                problems.append(f"MISSING_FIELD:{path}.{key}")
        props = spec.get("properties", {})
        if spec.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    problems.append(f"EXTRA_FIELD:{path}.{key}")
        for key, subspec in props.items():
            if key in value:
                _check_json(value[key], subspec, f"{path}.{key}", problems)
    if isinstance(value, list) and "items" in spec:
        for index, item in enumerate(value):
            _check_json(item, spec["items"], f"{path}[{index}]", problems)


def validate_json_data(
    data: Any,  # noqa: ANN401 - JSON data
    schema: dict[str, Any],
) -> ContractResult:
    """Validate parsed JSON data against a contract schema document."""
    problems: list[str] = []
    _check_json(data, schema.get("schema", {}), "$", problems)
    counts: dict[str, Any] = {}
    variant = _detect_variant(data, schema)
    if variant:
        counts["variant"] = variant
    warnings = [f"VARIANT:{variant}"] if variant == "nested" else []
    return _result(schema, problems, warnings, counts)


def _detect_variant(
    data: Any,  # noqa: ANN401 - JSON data
    schema: dict[str, Any],
) -> str | None:
    """Return the declared variant a record matches, if the schema has any."""
    variants = schema.get("variants")
    if not variants or not isinstance(data, dict):
        return None
    for name, keys in variants.items():
        if all(key in data for key in keys):
            return str(name)
    return "unknown"


def validate_json_file(path: str | Path, schema: dict[str, Any]) -> ContractResult:
    """Validate a JSON file; truncated/invalid JSON is drift, not a crash."""
    p = Path(path)
    if not p.is_file():
        return _result(schema, [f"MISSING_FILE:{p.name}"], [], {})
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _result(
            schema,
            [f"TRUNCATED_OR_INVALID_JSON:{p.name}:{type(exc).__name__}"],
            [],
            {},
        )
    return validate_json_data(data, schema)


# ------------------------------------------------------------------- CSV
def _cell_ok(value: str, kind: str) -> bool:
    """Return True when a non-empty CSV cell parses as the column type."""
    text = value.strip()
    if kind == "string":
        return True
    if kind in ("number", "integer"):
        cleaned = text.replace(",", "").replace("%", "").strip()
        try:
            number = Decimal(cleaned)
        except InvalidOperation:
            return False
        if not number.is_finite():
            return False
        return kind == "number" or number == number.to_integral_value()
    if kind == "date":
        try:
            date.fromisoformat(text[:10])
            return True
        except ValueError:
            pass
        for fmt in _DATE_FORMATS:
            try:
                datetime.strptime(text, fmt)  # noqa: DTZ007 - date only
                return True
            except ValueError:
                continue
        return False
    if kind == "time":
        return bool(re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", text))
    if kind == "boolean":
        return text.lower() in ("true", "false", "1", "0", "oui", "non")
    return False


def validate_csv_file(
    path: str | Path,
    schema: dict[str, Any],
    *,
    file_key: str | None = None,
    max_rows: int = 20000,
) -> ContractResult:
    """Validate one CSV file against a contract (or one file of a set).

    Parameters
    ----------
    path : str or pathlib.Path
        CSV file to read (read-only).
    schema : dict
        Contract schema document; for ``csv_set`` contracts pass
        ``file_key`` to select the member specification.
    file_key : str, optional
        Member name inside a ``csv_set`` schema.
    max_rows : int, default 20000
        Bound on data rows type-checked (header always checked).

    Returns
    -------
    ContractResult
        Drift as problems; producer quirks (preamble, footer, blank
        separator rows, header whitespace) as warnings.
    """
    spec = schema["files"][file_key] if file_key else schema
    p = Path(path)
    problems: list[str] = []
    warnings: list[str] = []
    if not p.is_file():
        return _result(schema, [f"MISSING_FILE:{p.name}"], [], {})
    try:
        lines = p.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return _result(schema, [f"UNREADABLE:{p.name}:{type(exc).__name__}"], [], {})
    prefix = spec.get("header_prefix")
    start = 0
    if prefix:
        start = next((i for i, line in enumerate(lines) if line.startswith(prefix)), -1)
        if start < 0:
            return _result(schema, [f"HEADER_NOT_FOUND:{p.name}:{prefix}"], [], {})
        if start:
            warnings.append(f"PREAMBLE_ROWS:{p.name}:{start}")
    rows = list(csv.reader(lines[start:]))
    if not rows:
        return _result(schema, [f"EMPTY_INPUT:{p.name}"], warnings, {})
    raw_header = rows[0]
    header = [name.strip() for name in raw_header]
    if header != raw_header:
        warnings.append(f"HEADER_WHITESPACE:{p.name}")
    columns: list[dict[str, Any]] = spec["columns"]
    expected = [str(col["name"]) for col in columns]
    for name in expected:
        if name not in header:
            problems.append(f"MISSING_COLUMN:{p.name}:{name}")
    optional = spec.get("optional_columns", [])
    for name in header:
        if name and name not in expected:
            if name in optional:
                warnings.append(f"OPTIONAL_COLUMN_PRESENT:{p.name}:{name}")
            else:
                problems.append(f"EXTRA_COLUMN:{p.name}:{name}")
    if header != expected and not problems:
        warnings.append(f"COLUMN_ORDER:{p.name}")
    index = {name: i for i, name in enumerate(header)}
    checked = blank = footer = 0
    for row in rows[1:]:
        if checked >= max_rows:
            break
        if not row or all(not cell.strip() for cell in row):
            blank += 1
            continue
        if len(row) == 1 or len(row[0]) > 200:
            footer += 1
            continue
        checked += 1
        if len(row) != len(header):
            problems.append(
                f"RAGGED_ROW:{p.name}:row {checked} has {len(row)} "
                f"fields, header has {len(header)}"
            )
            continue
        for col in columns:
            name = str(col["name"])
            if name not in index:
                continue
            value = row[index[name]].strip()
            if value in ("", "-"):
                if col.get("required"):
                    problems.append(f"EMPTY_REQUIRED:{p.name}:{name}:row {checked}")
                elif col.get("warn_if_empty"):
                    warnings.append(f"EMPTY_WARN:{p.name}:{name}:row {checked}")
                continue
            if not _cell_ok(value, str(col.get("type", "string"))):
                problems.append(
                    f"TYPE_MISMATCH:{p.name}:{name}:row {checked}:{value[:40]!r}"
                )
            enum = col.get("enum")
            if enum and value not in enum:
                problems.append(f"ENUM_MISMATCH:{p.name}:{name}:{value!r}")
        if len(problems) > 50:  # bounded report; drift already proven
            problems.append(f"TRUNCATED_REPORT:{p.name}:more problems omitted")
            break
    if blank:
        warnings.append(f"BLANK_ROWS_SKIPPED:{p.name}:{blank}")
    if footer:
        warnings.append(f"FOOTER_ROWS_IGNORED:{p.name}:{footer}")
    if checked == 0:
        problems.append(f"NO_DATA_ROWS:{p.name}")
    counts = {"rows_checked": checked, "blank_rows": blank, "footer_rows": footer}
    return _result(schema, problems, warnings, counts)


def validate_csv_set(directory: str | Path, schema: dict[str, Any]) -> ContractResult:
    """Validate every member file of a ``csv_set`` contract in a directory."""
    problems: list[str] = []
    warnings: list[str] = []
    counts: dict[str, Any] = {}
    for key, spec in schema["files"].items():
        member = validate_csv_file(
            Path(directory) / str(spec["filename"]), schema, file_key=key
        )
        problems.extend(member.problems)
        warnings.extend(member.warnings)
        counts[key] = member.counts
    return _result(schema, problems, warnings, counts)


# ---------------------------------------------------------------- SQLite
def validate_sqlite_file(path: str | Path, schema: dict[str, Any]) -> ContractResult:
    """Validate a SQLite database's tables/columns (opened read-only)."""
    p = Path(path)
    problems: list[str] = []
    warnings: list[str] = []
    if not p.is_file():
        return _result(schema, [f"MISSING_FILE:{p.name}"], [], {})
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            expected: dict[str, Any] = schema["tables"]
            for name in expected:
                if name not in tables:
                    problems.append(f"MISSING_TABLE:{name}")
            for name in sorted(tables - set(expected)):
                if not name.startswith("sqlite_"):
                    warnings.append(f"EXTRA_TABLE:{name}")
            for name, spec in expected.items():
                if name not in tables:
                    continue
                actual = {
                    row[1]: str(row[2]).upper()
                    for row in con.execute(f'PRAGMA table_info("{name}")')
                }
                for col, kind in spec["columns"].items():
                    if col not in actual:
                        problems.append(f"MISSING_COLUMN:{name}.{col}")
                    elif actual[col] != str(kind).upper():
                        problems.append(
                            f"TYPE_MISMATCH:{name}.{col}:"
                            f"expected {kind}, got {actual[col]}"
                        )
                for col in actual:
                    if col not in spec["columns"]:
                        warnings.append(f"EXTRA_COLUMN:{name}.{col}")
            counts = {"tables_present": len(tables & set(expected))}
        finally:
            con.close()
    except sqlite3.Error as exc:
        return _result(
            schema, [f"UNREADABLE_SQLITE:{p.name}:{type(exc).__name__}"], [], {}
        )
    return _result(schema, problems, warnings, counts)

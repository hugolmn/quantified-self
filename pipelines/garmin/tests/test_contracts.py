"""Golden contract tests for the derived Garmin SQLite schema.

Fake DB in tmp_path; real DB validated schema-only, read-only, when
present (skipped in CI where the personal archive is absent).
"""

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from contracts._core import load_schema  # noqa: E402
from contracts.validators import validate_garmin_sqlite  # noqa: E402


def _fake_db(
    path: Path, *, drop_table: str | None = None, extra_column: bool = False
) -> None:
    schema = load_schema("garmin_sqlite")
    con = sqlite3.connect(path)
    for table, spec in schema["tables"].items():
        if table == drop_table:
            continue
        cols = ", ".join(f'"{name}" {kind}' for name, kind in spec["columns"].items())
        if extra_column and table == "daily":
            cols += ', "surprise" TEXT'
        con.execute(f'CREATE TABLE "{table}" ({cols})')
    con.commit()
    con.close()


def test_fake_golden_db(tmp_path):
    db = tmp_path / "garmin.sqlite"
    _fake_db(db)
    result = validate_garmin_sqlite(db)
    assert result.ok, result.problems
    assert result.counts["tables_present"] == 18


def test_missing_table_is_schema_mismatch(tmp_path):
    db = tmp_path / "garmin.sqlite"
    _fake_db(db, drop_table="activities")
    result = validate_garmin_sqlite(db)
    assert result.error_code == "SCHEMA_MISMATCH"
    assert result.exit_code == 5
    assert "MISSING_TABLE:activities" in result.problems


def test_extra_column_is_warning_not_drift(tmp_path):
    db = tmp_path / "garmin.sqlite"
    _fake_db(db, extra_column=True)
    result = validate_garmin_sqlite(db)
    assert result.ok
    assert "EXTRA_COLUMN:daily.surprise" in result.warnings


def test_truncated_db_file_is_drift_not_crash(tmp_path):
    db = tmp_path / "garmin.sqlite"
    db.write_bytes(b"SQLite format 3\x00truncated")
    result = validate_garmin_sqlite(db)
    assert result.error_code == "SCHEMA_MISMATCH"


REAL_DB = (
    ROOT.parents[1] / "data" / "garmin-archive" / "data" / "processed" / "garmin.sqlite"
)


@pytest.mark.skipif(not REAL_DB.exists(), reason="no real Garmin DB")
def test_real_db_schema_readonly():
    before = REAL_DB.stat().st_mtime_ns
    result = validate_garmin_sqlite(REAL_DB)
    assert result.ok, result.problems
    assert REAL_DB.stat().st_mtime_ns == before


def test_validators_cli_exit_codes(tmp_path, capsys):
    from contracts import validators

    db = tmp_path / "garmin.sqlite"
    _fake_db(db)
    assert validators.main(["garmin_sqlite", str(db)]) == 0
    assert '"ok": true' in capsys.readouterr().out
    assert validators.main(["bogus", str(db)]) == 4

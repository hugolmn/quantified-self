"""Unit tests for pure helpers in bundle_garmin (no live data)."""

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import bundle_garmin  # noqa: E402


def test_sha256_helpers(tmp_path: Path) -> None:
    """sha256_bytes/file agree with hashlib on known content."""
    data = b"garmin"
    f = tmp_path / "x.bin"
    f.write_bytes(data)
    assert bundle_garmin.sha256_bytes(data) == hashlib.sha256(data).hexdigest()
    assert bundle_garmin.sha256_file(f) == bundle_garmin.sha256_bytes(data)


def test_month_of_incremental_and_daily() -> None:
    """Month assignment follows the documented path conventions."""
    assert bundle_garmin.month_of("incremental/2026-12-01/x.json", {}) == "2026-12"
    assert bundle_garmin.month_of("daily/2024-03-05.json", {}) == "2024-03"


def test_month_of_unknown_activity_raises() -> None:
    """An activity without a known date is an explicit error."""
    with pytest.raises(ValueError, match="sans date"):
        bundle_garmin.month_of("activities/detail/123.json", {})

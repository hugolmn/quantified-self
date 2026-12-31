"""Data contracts: versioned schemas + stdlib validators (wired gates).

SQLite + raw-manifest validators gate build_sqlite/bundle writes;
drift returns ``error_code=SCHEMA_MISMATCH`` (exit 5), never raises.
"""

from contracts._core import (
    EXIT_SCHEMA,
    SCHEMA_MISMATCH,
    ContractResult,
    load_schema,
    validate_csv_file,
    validate_csv_set,
    validate_json_data,
    validate_json_file,
    validate_sqlite_file,
)

__all__ = [
    "EXIT_SCHEMA",
    "SCHEMA_MISMATCH",
    "ContractResult",
    "load_schema",
    "validate_csv_file",
    "validate_csv_set",
    "validate_json_data",
    "validate_json_file",
    "validate_sqlite_file",
]

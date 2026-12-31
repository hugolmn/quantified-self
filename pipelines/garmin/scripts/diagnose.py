#!/usr/bin/env python3
"""Diagnose garmin-archive pipelines from diagnostic state.

Usage: .venv/bin/python scripts/diagnose.py --json [--variant daily|monday]
Exit 0 when reported pipelines are fresh and successful, 2 otherwise.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from diagnostics_adapter import diagnose_main  # noqa: E402

ROOT = Path(__file__).resolve().parents[3] / "data" / "garmin-archive"

if __name__ == "__main__":
    sys.exit(
        diagnose_main(
            sys.argv[1:],
            project="garmin-archive",
            state_dir=ROOT / "state",
            cadence_hours=24,
            variants={"daily": 24, "monday": 168},
        )
    )

"""Tests for the Spotify poller (unittest, no network)."""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poll import PollError, diagnose, run_poll, slim_play  # noqa: E402


def make_item(played_at, uri="spotify:track:abc", name="Song"):
    return {
        "played_at": played_at,
        "track": {
            "uri": uri,
            "name": name,
            "artists": [{"name": "Artist"}],
            "album": {"name": "Album"},
            "duration_ms": 200000,
        },
        "context": {"type": "playlist", "uri": "spotify:playlist:xyz"},
    }


def fake_fetch(items, current=None):
    def fetch(path):
        if "recently-played" in path:
            return 200, {"items": items}
        return (200, current) if current else (204, None)

    return fetch


class PollTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.now = datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()

    def plays(self):
        path = self.root / "data" / "processed" / "plays.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_slim_play(self):
        play = slim_play(make_item("2026-12-31T08:00:00Z"))
        self.assertEqual(play["artists"], ["Artist"])
        self.assertEqual(play["album_name"], "Album")
        self.assertEqual(play["context_type"], "playlist")

    def test_poll_appends_and_dedupes(self):
        items = [
            make_item("2026-12-31T08:10:00Z", "spotify:track:b"),
            make_item("2026-12-31T08:00:00Z", "spotify:track:a"),
        ]
        record = run_poll(self.root, fake_fetch(items), self.now)
        self.assertEqual(record["new_plays"], 2)
        self.assertEqual(
            [p["track_uri"] for p in self.plays()],
            ["spotify:track:a", "spotify:track:b"],
        )
        again = run_poll(self.root, fake_fetch(items), self.now)
        self.assertEqual(again["new_plays"], 0)
        self.assertEqual(len(self.plays()), 2)

    def test_possible_gap_flagged_on_full_window(self):
        first = [make_item("2026-12-30T08:00:00Z")]
        run_poll(self.root, fake_fetch(first), self.now)
        full = [
            make_item(f"2026-12-31T08:{minute:02d}:00Z", f"spotify:track:{minute}")
            for minute in range(50)
        ]
        record = run_poll(self.root, fake_fetch(full), self.now)
        self.assertTrue(record["possible_gap"])

    def test_now_playing_snapshot_archived(self):
        current = {
            "is_playing": True,
            "progress_ms": 60000,
            "currently_playing_type": "episode",
            "item": {
                "uri": "spotify:episode:e1",
                "name": "Chapter 1",
                "type": "episode",
                "show": {"name": "Some Book"},
                "duration_ms": 3600000,
            },
            "context": {"uri": "spotify:show:s1"},
        }
        record = run_poll(self.root, fake_fetch([], current), self.now)
        self.assertTrue(record["now_playing"])
        lines = (
            self.root / "data" / "raw" / "now-playing" / "2026-12.jsonl"
        ).read_text().splitlines()
        snapshot = json.loads(lines[0])["snapshot"]
        self.assertEqual(snapshot["show_name"], "Some Book")

    def test_auth_failure_writes_diagnostics(self):
        def failing(path):
            raise PollError("auth_rejected", 4, "rejected")

        with self.assertRaises(PollError):
            run_poll(self.root, failing, self.now)
        last = json.loads((self.root / "state" / "last-run.json").read_text())
        self.assertEqual(last["status"], "error")
        self.assertEqual(last["error_code"], "auth_rejected")

    def test_diagnose_before_first_poll(self):
        report = diagnose(self.root)
        self.assertFalse(report["healthy"])
        self.assertEqual(report["total_plays"], 0)


if __name__ == "__main__":
    unittest.main()

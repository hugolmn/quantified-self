"""Poll Spotify recently-played + currently-playing into a local archive.

The extended streaming history export is the ground truth (lifetime,
``ms_played``, skips). This poller only bridges the gap between exports so
the Quantified Self serving database stays fresh: the Web API returns at
most the last 50 played tracks, with no listening duration and no podcast
episodes in recently-played. A currently-playing snapshot (tracks and
episodes) is archived alongside, which is the only API trace of podcast /
audiobook listening between exports.

Layout (relative to the project root):

- ``data/spotify-archive/data/raw/polls/YYYY-MM.jsonl``: one slimmed record per poll.
- ``data/spotify-archive/data/raw/now-playing/YYYY-MM.jsonl``: one snapshot per poll.
- ``data/spotify-archive/data/processed/plays.jsonl``: deduplicated plays, append-only,
  keyed by ``(played_at, track_uri)``.
- ``data/spotify-archive/state/state.json``: watermark and totals.
- ``data/spotify-archive/state/last-run.json`` / ``last-run.md`` / ``runs.jsonl``: diagnostics.

Exit codes: 0 success, 1 failure, 4 auth/config, 6 network,
7 rate limit (hard stop, never retry-loop).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")

API = "https://api.spotify.com"
CONNECTOR = "custom.spotify-history"
ROOT = Path(__file__).resolve().parents[2] / "data" / "spotify-archive"

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_AUTH = 4
EXIT_NETWORK = 6
EXIT_RATE_LIMIT = 7


class PollError(Exception):
    """A poll failure carrying a stable error code and exit code."""

    def __init__(self, error_code: str, exit_code: int, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.exit_code = exit_code


def fetch(path: str) -> tuple[int, dict | None]:
    """GET a Spotify API path through the registered custom connector.

    Returns ``(status, body)``; ``body`` is None on 204. Raises PollError
    on auth, rate-limit and network failures.
    """
    from dynamic_credentials import (
        DynamicCredentialError,
        add_surrogate_to_request,
        read_json_response,
    )

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):  # noqa: ANN002, ANN202
            raise PollError("redirect_refused", EXIT_FAILURE, "redirect refused")

    request = urllib.request.Request(API + path, method="GET")
    try:
        add_surrogate_to_request(
            request, CONNECTOR, allowed_hosts=["api.spotify.com"]
        )
    except DynamicCredentialError as exc:
        raise PollError(
            "credential_missing",
            EXIT_AUTH,
            "no Spotify credential stored yet; complete the secure setup first",
        ) from exc
    # One retry on a network timeout: the surrogate exchange can be slow
    # on a cold start, and a read-only GET is safe to repeat once.
    for attempt in (1, 2):
        try:
            with urllib.request.build_opener(NoRedirect()).open(
                request, timeout=60
            ) as response:
                if response.status == 204:
                    return 204, None
                return response.status, read_json_response(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise PollError(
                    "rate_limited",
                    EXIT_RATE_LIMIT,
                    "Spotify rate limit (429); hard stop",
                ) from exc
            if exc.code in (401, 403):
                raise PollError(
                    "auth_rejected",
                    EXIT_AUTH,
                    f"Spotify rejected the credential ({exc.code}); "
                    "reconnect needed",
                ) from exc
            raise PollError(
                "http_error", EXIT_FAILURE, f"Spotify HTTP {exc.code} on {path}"
            ) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt == 2:
                raise PollError("network_error", EXIT_NETWORK, str(exc)) from exc
            time.sleep(5)
    raise AssertionError("unreachable")


def slim_play(item: dict) -> dict:
    """Reduce one recently-played item to the fields worth archiving."""
    track = item.get("track") or {}
    context = item.get("context") or {}
    return {
        "played_at": item.get("played_at"),
        "track_uri": track.get("uri"),
        "track_name": track.get("name"),
        "artists": [a.get("name") for a in track.get("artists") or []],
        "album_name": (track.get("album") or {}).get("name"),
        "duration_ms": track.get("duration_ms"),
        "context_type": context.get("type"),
        "context_uri": context.get("uri"),
    }


def slim_now_playing(body: dict | None) -> dict | None:
    """Reduce a currently-playing body to an archivable snapshot."""
    if not body:
        return None
    item = body.get("item") or {}
    return {
        "is_playing": body.get("is_playing"),
        "progress_ms": body.get("progress_ms"),
        "currently_playing_type": body.get("currently_playing_type"),
        "item_uri": item.get("uri"),
        "item_name": item.get("name"),
        "item_type": item.get("type"),
        "show_name": (item.get("show") or {}).get("name"),
        "artists": [a.get("name") for a in item.get("artists") or []],
        "duration_ms": item.get("duration_ms"),
        "context_uri": (body.get("context") or {}).get("uri"),
    }


def play_key(play: dict) -> tuple[str, str]:
    """Stable deduplication key for one play."""
    return (play.get("played_at") or "", play.get("track_uri") or "")


def load_known_keys(plays_path: Path) -> set[tuple[str, str]]:
    """Read the deduplication keys of already archived plays."""
    keys: set[tuple[str, str]] = set()
    if plays_path.exists():
        for line in plays_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                keys.add(play_key(json.loads(line)))
    return keys


def append_jsonl(path: Path, records: list[dict]) -> None:
    """Append records as JSON lines, creating parent folders."""
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def atomic_write(path: Path, text: str) -> None:
    """Write text atomically via a temporary sibling file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def sha256_of(path: Path) -> str | None:
    """SHA-256 of a file, or None when it does not exist."""
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_poll(root: Path = ROOT, fetch_fn=fetch, now: datetime | None = None) -> dict:
    """Run one poll and return the diagnostics record.

    Raises PollError after writing diagnostics when the poll fails.
    """
    now = now or datetime.now(timezone.utc)
    polled_at = now.isoformat(timespec="seconds")
    month = now.strftime("%Y-%m")
    state_path = root / "state" / "state.json"
    state = (
        json.loads(state_path.read_text(encoding="utf-8"))
        if state_path.exists()
        else {}
    )
    record: dict = {
        "polled_at": polled_at,
        "status": "ok",
        "new_plays": 0,
        "returned_plays": 0,
        "possible_gap": False,
        "now_playing": False,
    }
    try:
        _, recent = fetch_fn("/v1/me/player/recently-played?limit=50")
        _, current = fetch_fn(
            "/v1/me/player/currently-playing?additional_types=episode"
        )
    except PollError as exc:
        record.update(
            status="error", error_code=exc.error_code, error=str(exc)
        )
        write_diagnostics(root, record)
        raise

    plays = [slim_play(item) for item in (recent or {}).get("items") or []]
    record["returned_plays"] = len(plays)
    snapshot = slim_now_playing(current)
    record["now_playing"] = bool(snapshot and snapshot.get("is_playing"))

    append_jsonl(
        root / "data" / "raw" / "polls" / f"{month}.jsonl",
        [{"polled_at": polled_at, "plays": plays}],
    )
    append_jsonl(
        root / "data" / "raw" / "now-playing" / f"{month}.jsonl",
        [{"polled_at": polled_at, "snapshot": snapshot}],
    )

    plays_path = root / "data" / "processed" / "plays.jsonl"
    known = load_known_keys(plays_path)
    new_plays = [p for p in plays if play_key(p) not in known]
    new_plays.sort(key=lambda p: p.get("played_at") or "")
    append_jsonl(plays_path, new_plays)
    record["new_plays"] = len(new_plays)

    previous_watermark = state.get("last_played_at")
    if plays:
        oldest = min(p.get("played_at") or "" for p in plays)
        newest = max(p.get("played_at") or "" for p in plays)
        # A full window whose oldest play is newer than the previous
        # watermark means plays may have fallen off between polls.
        record["possible_gap"] = bool(
            previous_watermark
            and len(plays) >= 50
            and oldest > previous_watermark
        )
        state["last_played_at"] = max(newest, previous_watermark or "")
    state["last_polled_at"] = polled_at
    state["total_plays"] = len(known) + len(new_plays)
    state["polls"] = state.get("polls", 0) + 1
    if record["possible_gap"]:
        state["possible_gaps"] = state.get("possible_gaps", 0) + 1
    atomic_write(state_path, json.dumps(state, indent=2) + "\n")

    record["total_plays"] = state["total_plays"]
    record["plays_sha256"] = sha256_of(plays_path)
    write_diagnostics(root, record)
    return record


def write_diagnostics(root: Path, record: dict) -> None:
    """Write last-run diagnostics and a bounded run history."""
    state_dir = root / "state"
    atomic_write(
        state_dir / "last-run.json", json.dumps(record, indent=2) + "\n"
    )
    lines = [
        "# Spotify poller — last run",
        "",
        f"- Polled at: {record['polled_at']}",
        f"- Status: {record['status']}",
        f"- New plays: {record.get('new_plays', 0)}"
        f" (returned {record.get('returned_plays', 0)},"
        f" total {record.get('total_plays', '?')})",
        f"- Possible gap since previous poll: {record.get('possible_gap', False)}",
    ]
    if record["status"] != "ok":
        lines.append(f"- Error: {record.get('error_code')}: {record.get('error')}")
    atomic_write(state_dir / "last-run.md", "\n".join(lines) + "\n")

    runs_path = state_dir / "runs.jsonl"
    history = (
        runs_path.read_text(encoding="utf-8").splitlines()
        if runs_path.exists()
        else []
    )
    history.append(json.dumps(record, ensure_ascii=False))
    atomic_write(runs_path, "\n".join(history[-500:]) + "\n")


def diagnose(root: Path = ROOT) -> dict:
    """Report poller health: last poll, staleness, totals, gaps."""
    state_path = root / "state" / "state.json"
    state = (
        json.loads(state_path.read_text(encoding="utf-8"))
        if state_path.exists()
        else {}
    )
    last = state.get("last_polled_at")
    stale_hours = None
    if last:
        delta = datetime.now(timezone.utc) - datetime.fromisoformat(last)
        stale_hours = round(delta.total_seconds() / 3600, 2)
    return {
        "last_polled_at": last,
        "stale_hours": stale_hours,
        "total_plays": state.get("total_plays", 0),
        "polls": state.get("polls", 0),
        "possible_gaps": state.get("possible_gaps", 0),
        "healthy": stale_hours is not None and stale_hours < 3,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: ``poll`` (default) or ``diagnose``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="poll",
                        choices=["poll", "diagnose"])
    args = parser.parse_args(argv)
    if args.command == "diagnose":
        print(json.dumps(diagnose(), indent=2))
        return EXIT_OK
    try:
        record = run_poll()
    except PollError as exc:
        print(f"error {exc.error_code}: {exc}", file=sys.stderr)
        return exc.exit_code
    print(
        f"ok new={record['new_plays']} returned={record['returned_plays']}"
        f" total={record['total_plays']} gap={record['possible_gap']}"
    )
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())

# Spotify archive

Archives Hugo's Spotify listening history as a Quantified Self source.

Two layers:

1. **Extended streaming history export** (ground truth): lifetime audio,
   video and podcasts with `ms_played`, skips and start/end reasons,
   requested from Spotify's Account privacy page. The raw ZIP is kept
   immutable with a SHA-256 manifest, outside shared Drive folders
   because each play carries IP address, platform and user agent.
   Refreshed roughly yearly.
2. **API polling** (bridge between exports): `pipelines/spotify/poll.py`
   polls recently-played (last 50 tracks, no duration, no episodes) and
   currently-playing (tracks and episodes) through the registered
   `custom.spotify-history` connector, whose credential lives in Muse's
   Secure Vault. Plays are deduplicated append-only in
   `data/spotify-archive/data/processed/plays.jsonl`; slimmed raw polls and now-playing
   snapshots land in `data/spotify-archive/data/raw/`. A full 50-play window newer than the
   previous watermark flags a possible gap in `data/spotify-archive/state/state.json`; gaps
   are healed by the next extended export.

Spotify refresh tokens expire six months after the original
authorization, so the connector needs re-authorizing twice a year.
Development Mode apps also require the app owner to hold Premium.

## Run

```bash
python3 pipelines/spotify/poll.py          # one poll
python3 pipelines/spotify/poll.py diagnose # health / staleness
python3 -m unittest tests.test_spotify_poll        # tests (no network)
```

Exit codes: 0 ok, 1 failure, 4 auth/config, 6 network, 7 rate limit
(hard stop). Diagnostics: `data/spotify-archive/state/last-run.json`, `last-run.md`,
bounded `runs.jsonl`.

Data folder (`data/spotify-archive/`) is personal and gitignored
(the repo ignores `data/*`). Merged from the standalone
`spotify-archive` project on 31 December 2026.

"""Shared helpers for the Quantified Self Streamlit app.

Garmin data comes from a single serving SQLite database
(qs-serving.sqlite.gz, built by scripts/build_serving_db.py and stored
on Google Drive). The app downloads it at cold start, caches it, and
queries it locally. There is no database server anymore.
"""

from __future__ import annotations

import gzip
import io
import os
import sqlite3
from pathlib import Path

import pandas as pd
import streamlit as st

PRIMARY = "#3B97F3"
SECONDARY = "#F27716"
SERVING_FILE = "qs-serving.sqlite.gz"
# First day of continuous watch wear (resting HR + stress + sleep score,
# no HR gaps since). Earlier Garmin data is sporadic; Garmin charts
# start here. Identified from coverage, 30/12/2026.
WATCH_START = "2022-08-26"
DRIVE_SCOPE = ["https://www.googleapis.com/auth/drive.readonly"]


def _credentials():
    """Google service-account credentials from Streamlit secrets (lazy)."""
    from google.oauth2 import service_account

    return service_account.Credentials.from_service_account_info(
        st.secrets["gcp_service_account"], scopes=DRIVE_SCOPE
    )


def find_file_id(q: str = "") -> list[dict]:
    """Drive files matching q, most recently modified first."""
    from googleapiclient.discovery import build

    service = build("drive", "v3", credentials=_credentials())
    files, page_token = [], None
    while True:
        response = (
            service.files()
            .list(
                q=q,
                spaces="drive",
                fields="nextPageToken, files(id, name, modifiedTime)",
                orderBy="modifiedTime desc",
                pageToken=page_token,
            )
            .execute()
        )
        files.extend(response.get("files", []))
        page_token = response.get("nextPageToken")
        if page_token is None:
            return files


def download_file(file_id: str) -> io.BytesIO:
    """Download a Drive file into memory."""
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload

    service = build("drive", "v3", credentials=_credentials())
    request = service.files().get_media(fileId=file_id)
    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    buffer.seek(0)
    return buffer


@st.cache_resource(ttl=60 * 60 * 12, show_spinner="Loading data…")
def serving_db_path() -> str:
    """Local path of the serving SQLite database.

    QS_SERVING_DB (path to a .sqlite or .sqlite.gz) wins, for local
    development and tests. Otherwise the file is downloaded from
    Google Drive and decompressed to /tmp.
    """
    local = os.environ.get("QS_SERVING_DB")
    if local:
        return _materialize(Path(local).read_bytes(), local.endswith(".gz"))
    matches = find_file_id(f"name = '{SERVING_FILE}' and trashed = false")
    if not matches:
        raise FileNotFoundError(
            f"{SERVING_FILE} not found on Google Drive for the service account"
        )
    return _materialize(download_file(matches[0]["id"]).read(), gzipped=True)


def _materialize(payload: bytes, gzipped: bool) -> str:
    target = Path("/tmp/qs-serving.sqlite")
    target.write_bytes(gzip.decompress(payload) if gzipped else payload)
    return str(target)


@st.cache_data(ttl=60 * 60 * 12, show_spinner=False)
def query(sql: str) -> pd.DataFrame:
    """Run a read-only query against the serving database."""
    con = sqlite3.connect(f"file:{serving_db_path()}?mode=ro", uri=True)
    try:
        return pd.read_sql(sql, con)
    finally:
        con.close()


def data_through(source: str) -> str | None:
    """Latest data date for a source, from the serving DB metadata."""
    df = query(f"SELECT data_through FROM sources WHERE source = '{source}'")
    return df.data_through.iloc[0] if len(df) else None


def freshness_caption(source: str) -> None:
    through = data_through(source)
    if through:
        st.caption(f"Data through {through} · serving SQLite, refreshed daily")


def load_css() -> None:
    st.markdown(
        """
        <style>
        div[data-testid="metric-container"] {
            background-color: rgba(59, 151, 243, 0.05);
            border: 1px solid rgba(59, 151, 243, 0.25);
            padding: 5% 5% 5% 10%;
            border-radius: 5px;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

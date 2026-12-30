"""Fasting page, parked in the Garmin-only v1 revival."""

import streamlit as st

from utils import load_css

st.set_page_config(layout="wide")
load_css()
st.title("Fasting")
st.info(
    "Parked for now: Fasting history is not part of the Garmin-only v1, "
    "because the last Zero export on Drive is from December 2023. The previous implementation is in git history; "
    "it can return as aggregate tables in the serving SQLite database."
)

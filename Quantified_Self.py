"""Quantified Self home page."""

import streamlit as st

from utils import data_through, load_css

st.set_page_config(
    page_title="Quantified Self",
    menu_items={
        "About": "# Quantified Self. Personal data collection and reporting.",
    },
)
load_css()
st.title("Quantified Self")
st.markdown("This project aims at collecting, storing and reporting my personal data.")

through = data_through("garmin_daily")
if through:
    st.caption(f"Garmin data through {through} · refreshed daily")

st.markdown(
    """
    ### Available pages
    - [Activity](/Activity): steps history and activities.
    - [Body Stress](/Body_Stress): stress level from Garmin.
    - [Heart Rate](/Heart_Rate): resting heart rate.
    - [Sleep](/Sleep): sleep data from Garmin.
    - [Weight](/Weight): weight history.
    - [Anki](/Anki): Chinese vocabulary reviews and HSK progress.
    - [Podcasts](/Podcasts): Podcast Addict listening history.
    - [Finance](/Finance): dividends collected.
    - [Carbon Footprint](/Carbon_Footprint): car, train and plane emissions.

    Parked for now: Fasting.

    ### Architecture
    Garmin, Fit, Anki, Podcast Addict, My Stock Portfolio, Train, Plane
    and Car (Fuelio) archives are the sources of truth. One small serving
    SQLite database with only the aggregates these pages chart is built
    from them, stored on
    Google Drive, and downloaded by this app at cold start. No database
    server, no per-query cost.
    """
)

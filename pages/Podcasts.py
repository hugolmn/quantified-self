"""Podcasts page: Podcast Addict listening history (serving aggregates)."""

import altair as alt
import pandas as pd
import streamlit as st

from utils import PRIMARY, freshness_caption, load_css, query

st.set_page_config(layout="wide")
load_css()
st.title("Podcast Addict data")
freshness_caption("podcast")

episodes = query(
    "SELECT podcast, episode, duration_h, playback_date, thumbnail_url"
    " FROM podcast_episodes ORDER BY playback_date DESC"
)
episodes["playback_date"] = pd.to_datetime(episodes.playback_date)

st.metric("Hours listened", f"{episodes.duration_h.sum():,.0f} h",
          delta=f"{len(episodes):,} episodes", delta_color="off")

st.subheader("Podcast listening chart")
chart = (
    alt.Chart(episodes)
    .mark_bar(color=PRIMARY)
    .encode(
        x=alt.X("yearmonth(playback_date):O", title="Month"),
        y=alt.Y("sum(duration_h):Q", title="Hours listened"),
        tooltip=[alt.Tooltip("yearmonth(playback_date):O", title="Month"),
                 alt.Tooltip("sum(duration_h):Q", title="hours", format=".0f")],
    )
)
st.altair_chart(chart, width="stretch", theme="streamlit")

years = sorted(episodes.playback_date.dt.year.unique(), reverse=True)
tabs = st.tabs(["All Time"] + [str(y) for y in years])
for tab, year in zip(tabs, [None] + years):
    with tab:
        frame = episodes if year is None else episodes[
            episodes.playback_date.dt.year == year]
        top = (
            frame.groupby("podcast", as_index=False)
            .agg(hours=("duration_h", "sum"), episodes=("episode", "count"),
                 thumbnail_url=("thumbnail_url", "first"))
            .sort_values("hours", ascending=False)
            .head(20)
        )
        top["icon"] = top.thumbnail_url.apply(
            lambda url: f'<img src="{url}" width="75">' if pd.notna(url) else "")
        st.markdown(
            top[["icon", "podcast", "hours", "episodes"]]
            .round({"hours": 1})
            .to_html(escape=False, index=False),
            unsafe_allow_html=True,
        )

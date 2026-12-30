"""Anki page: reviews per deck and HSK progress (serving aggregates)."""

import altair as alt
import pandas as pd
import streamlit as st

from utils import PRIMARY, freshness_caption, load_css, query

st.set_page_config(layout="wide")
load_css()
st.title("Anki")
freshness_caption("anki")
st.write("Anki is an app I use every day to learn Chinese vocabulary.")

daily = query("SELECT date, deck, reviews, time_ms FROM anki_daily ORDER BY date")
daily["date"] = pd.to_datetime(daily.date)
hsk_daily = daily[daily.deck.str.contains("HSK", na=False)]

st.header("Overall metrics (HSK deck)")
total_time = hsk_daily.time_ms.sum() // 1000
for col, label, value in zip(
    st.columns(3),
    ["Cards reviewed", "Days studied", "Total time spent"],
    [
        f"{hsk_daily.reviews.sum():,}",
        f"{hsk_daily.date.nunique()} days",
        f"{total_time // 3600}h {(total_time // 60) % 60}min",
    ],
):
    col.metric(label, value)

st.header("HSK progress")
progress = query("SELECT hsk, cards, mature_cards FROM anki_hsk_progress ORDER BY hsk")
for col, row in zip(st.columns(len(progress)), progress.itertuples()):
    col.metric(row.hsk, f"{row.mature_cards / row.cards:.0%}",
               delta=f"{row.mature_cards}/{row.cards} mature", delta_color="off")

history = (
    alt.Chart(hsk_daily.groupby("date", as_index=False).reviews.sum())
    .mark_point(color=PRIMARY, size=5, clip=True)
    .encode(
        x=alt.X("yearmonthdate(date):T", title="",
                axis=alt.Axis(format="%Y", tickCount="year", grid=True)),
        y=alt.Y("reviews:Q", title="Cards Reviewed"),
        tooltip=["date", "reviews"],
    )
    .interactive(bind_y=False)
)
st.altair_chart(history, width="stretch", theme="streamlit")

cumulative = query(
    "SELECT date, hsk, cards_seen FROM anki_hsk_cumulative ORDER BY date")
cumulative["date"] = pd.to_datetime(cumulative.date)
chart = (
    alt.Chart(cumulative)
    .mark_line()
    .encode(
        x=alt.X("yearmonthdate(date):T", title="",
                axis=alt.Axis(format="%Y", tickCount="year", grid=True)),
        y=alt.Y("cards_seen:Q", title="Cumulative cards seen"),
        color=alt.Color("hsk:N", title="HSK level",
                        legend=alt.Legend(orient="top")),
        tooltip=["date", "hsk", "cards_seen"],
    )
)
st.altair_chart(chart, width="stretch", theme="streamlit")

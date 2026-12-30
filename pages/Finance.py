"""Finance page: dividends collected (My Stock Portfolio export)."""

import altair as alt
import pandas as pd
import streamlit as st

from utils import PRIMARY, SECONDARY, freshness_caption, load_css, query

st.set_page_config(layout="wide")
load_css()
st.title("Finance")
freshness_caption("msp")

st.header("Dividends")
dividends = query(
    "SELECT date, symbol, name, amount, currency, portfolio"
    " FROM msp_dividends WHERE currency = 'EUR' ORDER BY date"
)
dividends["date"] = pd.to_datetime(dividends.date)
# Complete months only, as in the original page.
dividends = dividends[
    dividends.date < pd.Timestamp.now().normalize().replace(day=1)]

scale = st.selectbox("Scale", options=["Yearly", "Monthly"], index=1)
transformation = {"Yearly": "year", "Monthly": "yearmonth"}[scale]
chart = (
    alt.Chart(dividends)
    .mark_bar()
    .encode(
        x=alt.X(f"{transformation}(date):T", title="",
                axis=alt.Axis(format="%Y", tickCount="year", grid=True)),
        y=alt.Y("sum(amount):Q", title=f"{scale} dividends (€)",
                axis=alt.Axis(format="€,.0f")),
        color=alt.Color("portfolio:N", title="Portfolio",
                        legend=alt.Legend(orient="top")),
        tooltip=[alt.Tooltip(f"{transformation}(date):O", title="Date"),
                 alt.Tooltip("sum(amount):Q", title="Dividends", format="€,.0f"),
                 "portfolio"],
    )
)
st.altair_chart(chart, width="stretch", theme="streamlit")

st.metric("Total dividends (EUR, complete months)",
          f"€{dividends.amount.sum():,.0f}")

"""Heart rate page: resting heart rate (Garmin daily)."""

import altair as alt
import pandas as pd
import streamlit as st

from utils import PRIMARY, SECONDARY, WATCH_START, freshness_caption, load_css, query

st.set_page_config(layout="wide")
load_css()
st.title("Heart Rate")
freshness_caption("garmin_daily")

st.header("Resting Heart Rate (RHR)")
rhr = query(
    "SELECT date, hr_resting AS resting_heart_rate FROM daily_garmin"
    f" WHERE hr_resting IS NOT NULL AND date >= '{WATCH_START}' ORDER BY date"
)
rhr["date"] = pd.to_datetime(rhr.date)
st.write(
    f"{len(rhr)} days since {WATCH_START} (continuous watch wear). "
    "RHR is calculated using the "
    "lowest 30 minute average in a 24 hour period."
)

all_time = rhr.resting_heart_rate.mean()
for (label, days), col in zip(
    [("Weekly RHR", 7), ("Monthly RHR", 30), ("Quarterly RHR", 90),
     ("All Time RHR", None)],
    st.columns(4),
):
    value = rhr.resting_heart_rate.tail(days).mean() if days else all_time
    col.metric(
        label,
        f"{value:.1f} bpm",
        delta=f"{value - all_time:+.1f} bpm vs all time" if days else None,
        delta_color="inverse",
    )

scatter = (
    alt.Chart(rhr)
    .mark_point(color="#FFFFFF", size=2)
    .encode(
        x=alt.X("yearmonthdate(date):T", title="",
                axis=alt.Axis(format="%Y", tickCount="year", grid=True)),
        y=alt.Y("resting_heart_rate:Q", title="Resting Heart Rate",
                scale=alt.Scale(zero=False)),
        tooltip=["date", "resting_heart_rate"],
    )
    .interactive(bind_y=False)
)
rhr["Weekly Mean"] = rhr.resting_heart_rate.rolling(
    7, min_periods=1, center=True).mean()
rhr["Monthly Mean"] = rhr.resting_heart_rate.rolling(
    30, min_periods=1, center=True).mean()
rolling = (
    alt.Chart(rhr.melt("date", value_vars=["Weekly Mean", "Monthly Mean"],
                       var_name="rolling", value_name="value"))
    .mark_line()
    .encode(
        x=alt.X("date:T", title=""),
        y=alt.Y("value:Q", title=""),
        color=alt.Color("rolling:N", title="",
                        scale=alt.Scale(range=[PRIMARY, SECONDARY]),
                        legend=alt.Legend(orient="top")),
    )
)
st.altair_chart(scatter + rolling, width="stretch", theme="streamlit")

histogram = (
    alt.Chart(rhr)
    .mark_bar(color=PRIMARY)
    .encode(
        x=alt.X("resting_heart_rate:N", title="Resting Heart Rate"),
        y=alt.Y("count()", title="Count"),
    )
)
st.altair_chart(histogram, width="stretch", theme="streamlit")

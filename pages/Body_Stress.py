"""Body stress page: stress duration mix and average stress (Garmin)."""

import altair as alt
import pandas as pd
import streamlit as st

from utils import PRIMARY, freshness_caption, load_css, query

st.set_page_config(layout="wide")
load_css()
st.title("Body Stress")
freshness_caption("garmin_daily")

st.header("Stress")
selected_period = st.selectbox(
    "Period", options=["Week", "Month", "Year", "All Time"], index=2
)
n_days = {"Week": 7, "Month": 30, "Year": 365, "All Time": 365 * 100}[
    selected_period
]

stress = query(
    """SELECT date, stress_rest_seconds AS rest, stress_low_seconds AS low,
              stress_medium_seconds AS medium, stress_high_seconds AS high,
              stress_avg AS average_stress_level
       FROM daily_garmin
       WHERE stress_rest_seconds IS NOT NULL
       ORDER BY date"""
)
stress["date"] = pd.to_datetime(stress.date)
period = stress.tail(n_days)

mix = (
    period[["rest", "low", "medium", "high"]]
    .mean()
    .rename("duration")
    .reset_index()
    .rename(columns={"index": "level"})
)
mix["duration"] = mix.duration / mix.duration.sum()
mix["order"] = range(len(mix))
donut = (
    alt.Chart(mix)
    .mark_arc(innerRadius=100)
    .encode(
        theta=alt.Theta("duration:Q"),
        color=alt.Color(
            "level:N", title="Stress level",
            scale=alt.Scale(domain=["rest", "low", "medium", "high"],
                            range=[PRIMARY, "#FFB154", "#F27716", "#DE5809"]),
        ),
        order=alt.Order("order", sort="descending"),
        tooltip=["level", alt.Tooltip("duration:Q", format=".0%")],
    )
)
st.altair_chart(donut, width="stretch")

history = period.melt(
    "date", value_vars=["rest", "low", "medium", "high"],
    var_name="stress_level", value_name="duration",
)
history["duration"] = history.duration / history.groupby("date")[
    "duration"
].transform("sum")
area = (
    alt.Chart(history)
    .mark_area(opacity=0.85, interpolate="step")
    .encode(
        x=alt.X("date:T", title=""),
        y=alt.Y("duration:Q", title="Percentage of day", stack="normalize",
                axis=alt.Axis(format="%")),
        color=alt.Color(
            "stress_level:N", title="Stress level",
            scale=alt.Scale(domain=["rest", "low", "medium", "high"],
                            range=[PRIMARY, "#FFB154", "#F27716", "#DE5809"]),
            legend=None,
        ),
        tooltip=["date", "stress_level",
                 alt.Tooltip("duration:Q", format=".0%")],
    )
)
average = (
    alt.Chart(period.assign(legend="7-day mean"))
    .mark_line(color="#FFFFFF")
    .transform_window(rolling_mean="mean(average_stress_level)", frame=[-7, 0])
    .encode(
        x=alt.X("date:T"),
        y=alt.Y("rolling_mean:Q", title="Average Stress Level",
                scale=alt.Scale(domain=(0, 100))),
        color=alt.Color("legend", title="Rolling Mean",
                        scale=alt.Scale(range=["#FFFFFF"]),
                        legend=alt.Legend(orient="bottom-left")),
    )
)
st.altair_chart(
    alt.layer(area, average).resolve_scale(y="independent", color="independent"),
    width="stretch",
    theme="streamlit",
)

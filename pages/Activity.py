"""Activity page: daily steps (multi-source consolidated) and activities."""

import altair as alt
import pandas as pd
import streamlit as st

from utils import PRIMARY, SECONDARY, freshness_caption, load_css, query

st.set_page_config(layout="wide")
load_css()
st.title("Activity")
freshness_caption("consolidated_daily")

steps = query(
    "SELECT date, steps, steps_source FROM daily_consolidated"
    " WHERE steps IS NOT NULL ORDER BY date"
)
steps["date"] = pd.to_datetime(steps.date)
# Default window: Dec 2019 onwards is continuously covered; earlier
# years are shown too, gaps are real gaps (no tracker), not zeros.
all_time_mean = steps.steps.mean()

st.header("Steps")
for (label, days), col in zip(
    [("Week", 7), ("Month", 30), ("Year", 365), ("All Time", None)],
    st.columns(4),
):
    if days:
        window = steps[steps.date > steps.date.max() - pd.Timedelta(days=days)]
        value = window.steps.mean()
        col.metric(
            label,
            f"{value / 1000:.1f}K",
            delta=f"{(value - all_time_mean) / 1000:+.1f}k vs all time",
        )
    else:
        col.metric(label, f"{all_time_mean / 1000:.1f}K")

points = (
    alt.Chart(steps)
    .mark_point(color=PRIMARY, size=5, clip=True)
    .encode(
        x=alt.X("yearmonthdate(date):T", title="",
                axis=alt.Axis(format="%Y", tickCount="year", grid=True)),
        y=alt.Y("steps:Q", title="Daily Steps"),
        tooltip=["date", "steps", "steps_source"],
    )
    .interactive(bind_y=False)
)
trend = (
    alt.Chart(steps.assign(legend="30-day average"))
    .mark_line(interpolate="basis")
    .transform_window(rolling_mean="mean(steps)", frame=[-15, 15])
    .encode(
        x=alt.X("yearmonthdate(date):T"),
        y=alt.Y("rolling_mean:Q", title=""),
        color=alt.Color("legend", title="Trend Line",
                        scale=alt.Scale(range=[SECONDARY]),
                        legend=alt.Legend(orient="top")),
    )
)
st.altair_chart(points + trend, width="stretch", theme="streamlit")

st.header("Steps by weekday")
weekday = (
    steps.assign(weekday=steps.date.dt.day_name())
    .groupby("weekday", as_index=False)
    .steps.mean()
)
order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
         "Saturday", "Sunday"]
weekday_chart = (
    alt.Chart(weekday)
    .mark_bar(color=PRIMARY)
    .encode(
        x=alt.X("weekday:N", sort=order, title=""),
        y=alt.Y("steps:Q", title="Mean daily steps"),
        tooltip=["weekday", alt.Tooltip("steps:Q", format=",.0f")],
    )
)
st.altair_chart(weekday_chart, width="stretch", theme="streamlit")

st.header("Activities")
activities = query(
    "SELECT start_local, type_key, distance_m, duration_s FROM activities"
    " ORDER BY start_local"
)
activities["date"] = pd.to_datetime(activities.start_local)
by_year = (
    activities.assign(year=activities.date.dt.year)
    .groupby(["year", "type_key"], as_index=False)
    .size()
    .rename(columns={"size": "count"})
)
activity_chart = (
    alt.Chart(by_year)
    .mark_bar()
    .encode(
        x=alt.X("year:O", title=""),
        y=alt.Y("count:Q", title="Activities"),
        color=alt.Color("type_key:N", title="Type",
                        legend=alt.Legend(orient="top")),
        tooltip=["year", "type_key", "count"],
    )
)
st.altair_chart(activity_chart, width="stretch", theme="streamlit")

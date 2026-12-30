"""Sleep page: duration, stages, score and sleep stress (Garmin)."""

import altair as alt
import pandas as pd
import streamlit as st

from utils import PRIMARY, WATCH_START, freshness_caption, load_css, query

st.set_page_config(layout="wide")
load_css()
st.title("Sleep")
freshness_caption("sleep")
st.caption(f"Continuous watch wear since {WATCH_START}")

sleep = query(
    f"SELECT * FROM sleep_night WHERE date >= '{WATCH_START}' ORDER BY date")
sleep["date"] = pd.to_datetime(sleep.date)
sleep["duration_h"] = sleep.sleep_seconds / 3600

recent = sleep[sleep.date > sleep.date.max() - pd.Timedelta(days=365)]
for (label, frame), col in zip(
    [("Last year duration", recent), ("All time duration", sleep)],
    st.columns(2),
):
    col.metric(label, f"{frame.duration_h.mean():.2f} h")
for (label, frame), col in zip(
    [("Last year score", recent), ("All time score", sleep)],
    st.columns(2),
):
    col.metric(label, f"{frame.score.mean():.0f}")

st.header("Duration vs sleep stress")
chart = (
    alt.Chart(sleep.dropna(subset=["avg_stress", "score"]))
    .mark_point()
    .encode(
        x=alt.X("duration_h:Q", title="Sleep Duration (h)",
                scale=alt.Scale(zero=False)),
        y=alt.Y("avg_stress:Q", title="Average Sleep Stress",
                scale=alt.Scale(zero=False)),
        color=alt.Color("score:Q", title="Sleep Score",
                        scale=alt.Scale(scheme="viridis"),
                        legend=alt.Legend(orient="top")),
        tooltip=["date", alt.Tooltip("duration_h:Q", format=".2f"),
                 "avg_stress", "score"],
    )
    .interactive(bind_y=False, bind_x=False)
)
st.altair_chart(chart, width="stretch", theme="streamlit")

st.header("Sleep stages (monthly mean)")
stages = sleep.assign(month=sleep.date.dt.to_period("M").dt.to_timestamp())
monthly = (
    stages.groupby("month")[["deep_seconds", "light_seconds",
                             "rem_seconds", "awake_seconds"]]
    .mean()
    .div(3600)
    .reset_index()
    .melt("month", var_name="stage", value_name="hours")
)
monthly["stage"] = monthly.stage.str.replace("_seconds", "").str.title()
stage_chart = (
    alt.Chart(monthly)
    .mark_area(opacity=0.85)
    .encode(
        x=alt.X("month:T", title=""),
        y=alt.Y("hours:Q", title="Hours", stack="zero"),
        color=alt.Color(
            "stage:N", title="Stage",
            scale=alt.Scale(
                domain=["Deep", "Light", "Rem", "Awake"],
                range=["#004ba0", PRIMARY, "#ac06bc", "#ed79d5"],
            ),
            legend=alt.Legend(orient="top"),
        ),
        tooltip=["month", "stage", alt.Tooltip("hours:Q", format=".2f")],
    )
)
st.altair_chart(stage_chart, width="stretch", theme="streamlit")

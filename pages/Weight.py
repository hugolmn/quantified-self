"""Weight page: multi-source consolidated weight."""

import altair as alt
import pandas as pd
import streamlit as st

from utils import PRIMARY, freshness_caption, load_css, query

st.set_page_config(layout="wide")
load_css()
st.title("Weight")
freshness_caption("consolidated_daily")

weight = query(
    "SELECT date, weight_kg AS weight, weight_source FROM daily_consolidated"
    " WHERE weight_kg IS NOT NULL ORDER BY date"
)
weight["date"] = pd.to_datetime(weight.date)
weight["rolling_median"] = weight.weight.rolling(
    30, min_periods=1, center=True).median()

latest = weight.iloc[-1]
st.metric("Latest", f"{latest.weight:.1f} kg",
          delta=f"{latest.date.date()} · {latest.weight_source}",
          delta_color="off")

points = (
    alt.Chart(weight)
    .mark_point(color="#FFFFFF", size=10)
    .encode(
        x=alt.X("date:T", title="",
                axis=alt.Axis(format="%Y", tickCount="year", grid=True)),
        y=alt.Y("weight:Q", title="Weight (kg)", scale=alt.Scale(zero=False)),
        tooltip=["date", alt.Tooltip("weight:Q", format=".1f"), "weight_source"],
    )
    .interactive(bind_y=False)
)
trend = (
    alt.Chart(weight)
    .mark_line(color=PRIMARY, interpolate="basis")
    .encode(x=alt.X("date:T"), y=alt.Y("rolling_median:Q", title=""))
)
st.altair_chart(points + trend, width="stretch", theme="streamlit")

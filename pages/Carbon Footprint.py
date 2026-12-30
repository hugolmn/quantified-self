"""Carbon footprint page: car, train and plane (serving aggregates)."""

import altair as alt
import pandas as pd
import streamlit as st

from utils import freshness_caption, load_css, query

st.set_page_config(layout="wide")
load_css()
st.title("Carbon Footprint")
st.caption("Car: Fuelio log, 2.28 kg CO2/litre halved for load factor. "
           "Train/plane: sheet factors.")
freshness_caption("train")

car = query("SELECT date, distance_km AS Distance, carbon_kg AS Carbon_Footprint"
            " FROM car_fuel WHERE distance_km IS NOT NULL")
train = query('SELECT Date AS date, Distance, Carbon_Footprint FROM train_trips')
plane = query('SELECT Date AS date, Distance, Carbon_Footprint FROM plane_trips')
frames = []
for frame, transport in [(car, "Car"), (train, "Train"), (plane, "Plane")]:
    frame = frame.assign(date=pd.to_datetime(frame.date), Transport=transport)
    frames.append(frame[["date", "Distance", "Carbon_Footprint", "Transport"]])
df = pd.concat(frames)
df = df[df.date < pd.Timestamp.now()]

chart = (
    alt.Chart(df)
    .mark_bar()
    .encode(
        x=alt.X("year(date):T", title="Year"),
        y=alt.Y("sum(Carbon_Footprint):Q",
                title="Carbon Footprint (kg CO2)"),
        color=alt.Color("Transport:N", legend=alt.Legend(orient="top")),
        tooltip=[alt.Tooltip("year(date):O", title="Year"), "Transport",
                 alt.Tooltip("sum(Carbon_Footprint):Q", format=",.0f"),
                 alt.Tooltip("sum(Distance):Q", title="Distance (km)",
                             format=",.0f")],
    )
)
st.altair_chart(chart, width="stretch", theme="streamlit")

totals = df.groupby("Transport")[["Distance", "Carbon_Footprint"]].sum()
for col, (transport, row) in zip(st.columns(3), totals.iterrows()):
    col.metric(transport, f"{row.Carbon_Footprint:,.0f} kg CO2",
               delta=f"{row.Distance:,.0f} km", delta_color="off")

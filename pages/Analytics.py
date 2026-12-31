"""Analytics page: sleep/activity effects (from garmin-analytics, 2026).

Recomputes the December 2026 Garmin analytics report live from the
serving database instead of the standalone pickles: rolling timeline,
sleep duration/steps bins, adjusted effects on sleep score (OLS with
Newey-West SEs, trend + weekday/month + post-newborn controls),
monthly weight vs steps, circadian HR/stress profile, and the
newborn-period trajectory. Observational only.
"""

import math

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

from utils import PRIMARY, SECONDARY, WATCH_START, freshness_caption, load_css, query

st.set_page_config(layout="wide")
load_css()
st.title("Analytics")
freshness_caption("garmin")
st.caption(
    f"Continuous watch wear since {WATCH_START}. Adjusted effects are "
    "observational associations, not causal estimates.")

NEWBORN = pd.Timestamp("2025-10-22")
REGIME = pd.Timestamp("2025-11-01")


@st.cache_data(ttl=60 * 60 * 12)
def load_daily() -> pd.DataFrame:
    """Daily Garmin + sleep frame with previous-day predictors."""
    daily = query(
        "SELECT date, steps, stress_avg, intensity_moderate, "
        "intensity_vigorous, hr_resting, weight_kg FROM daily_garmin "
        f"WHERE date >= '{WATCH_START}' ORDER BY date")
    sleep = query(
        "SELECT date, sleep_seconds, awake_seconds, score AS sleep_score, "
        f"start_utc FROM sleep_night WHERE date >= '{WATCH_START}' "
        "ORDER BY date")
    frame = daily.merge(sleep, on="date", how="outer")
    frame["date"] = pd.to_datetime(frame.date)
    frame = frame.sort_values("date").reset_index(drop=True)
    frame["sleep_h"] = frame.sleep_seconds / 3600
    frame["awake_min"] = frame.awake_seconds / 60
    frame["intensity_min"] = (
        frame.intensity_moderate.fillna(0)
        + 2 * frame.intensity_vigorous.fillna(0))
    start = pd.to_datetime(frame.start_utc, unit="s", utc=True)
    local = start.dt.tz_convert("Europe/Paris")
    hour = local.dt.hour + local.dt.minute / 60
    # Bedtime as hours after 18:00, so after-midnight stays ordered.
    frame["bedtime"] = (hour - 18) % 24
    frame.loc[frame.bedtime > 12, "bedtime"] = np.nan
    for col in ["steps", "stress_avg", "intensity_min"]:
        frame[f"prev_{col}"] = frame[col].shift(1)
    frame["prev_steps_k"] = frame.prev_steps / 1000
    frame["steps28_k"] = frame.steps.rolling(28, min_periods=14).mean() / 1000
    activities = query(
        "SELECT start_local, type_key, duration_s FROM activities")
    activities["start"] = pd.to_datetime(activities.start_local)
    activities["date"] = activities.start.dt.normalize()
    evening = activities[
        (activities.start.dt.hour >= 18)
        & activities.type_key.isin(
            ["running", "trail_running", "street_running", "treadmill_running",
             "cycling", "indoor_cardio", "lap_swimming", "badminton"])]
    badminton = activities[activities.type_key == "badminton"]
    walk = activities[
        (activities.start.dt.hour < 18)
        & activities.type_key.isin(["walking", "hiking"])
        & (activities.duration_s >= 900)]
    for name, subset in [("evening_sport", evening),
                         ("badminton_day", badminton),
                         ("walk_day", walk)]:
        days = subset.groupby("date").size()
        frame[name] = frame.date.map(days).fillna(0).clip(upper=1)
        frame[f"prev_{name}"] = frame[name].shift(1)
    frame["trend"] = (frame.date - frame.date.min()).dt.days / 365.25
    frame["post_baby"] = (frame.date >= REGIME).astype(float)
    return frame


def ols(frame: pd.DataFrame, outcome: str, predictors: list[str]) -> dict:
    """OLS with trend/weekday/month/post-newborn controls, NW(7) SEs."""
    data = frame.dropna(subset=[outcome] + predictors).copy()
    parts = [pd.Series(1.0, index=data.index, name="const")]
    parts += [data[p].astype(float).rename(p) for p in predictors]
    parts.append(data.trend.rename("trend"))
    parts.append(data.post_baby.rename("post"))
    parts += [(data.date.dt.dayofweek == d).astype(float).rename(f"dow{d}")
              for d in range(1, 7)]
    parts += [(data.date.dt.month == m).astype(float).rename(f"mon{m}")
              for m in range(2, 13)]
    design = pd.concat(parts, axis=1).values
    target = data[outcome].values.astype(float)
    inverse = np.linalg.pinv(design.T @ design)
    beta = inverse @ (design.T @ target)
    scores = design * (target - design @ beta)[:, None]
    meat = scores.T @ scores
    for lag in range(1, 8):
        weight = 1 - lag / 8
        cross = scores[lag:].T @ scores[:-lag]
        meat += weight * (cross + cross.T)
    errors = np.sqrt(np.maximum(np.diag(inverse @ meat @ inverse), 0))
    return {p: (beta[i + 1], errors[i + 1])
            for i, p in enumerate(predictors)} | {"n": len(data)}


daily = load_daily()

st.header("Rolling 28-day timeline")
rolling = (daily.set_index("date")[["steps", "sleep_score", "awake_min"]]
           .rolling(28, min_periods=14).mean().reset_index()
           .melt("date", var_name="metric", value_name="value"))
st.altair_chart(
    alt.Chart(rolling.dropna()).mark_line().encode(
        x="date:T", y=alt.Y("value:Q", scale=alt.Scale(zero=False)),
        color=alt.Color("metric:N", legend=alt.Legend(orient="top")),
        tooltip=["date:T", "metric", alt.Tooltip("value:Q", format=".1f")],
    ).properties(height=260).facet(row=alt.Row("metric:N", title=None))
    .resolve_scale(y="independent"),
    width="stretch", theme="streamlit")
st.caption("Dashed regime change in the original report: November 2025.")

st.header("Sleep duration and score")
bins = [0, 6, 6.5, 7, 7.5, 8, 8.5, 9, 13]
labels = ["<6", "6–6.5", "6.5–7", "7–7.5", "7.5–8", "8–8.5", "8.5–9", ">9"]
grouped = (daily.groupby(pd.cut(daily.sleep_h, bins, labels=labels),
                         observed=True)
           .agg(score=("sleep_score", "mean"),
                se=("sleep_score",
                    lambda x: x.std() / math.sqrt(x.count())),
                n=("sleep_score", "count")).reset_index())
grouped["lo"] = grouped.score - 1.96 * grouped.se
grouped["hi"] = grouped.score + 1.96 * grouped.se
bars = alt.Chart(grouped).mark_bar(color=PRIMARY).encode(
    x=alt.X("sleep_h:N", sort=labels, title="Sleep duration (hours)"),
    y=alt.Y("score:Q", title="Mean sleep score",
            scale=alt.Scale(domain=[0, 100])),
    tooltip=["sleep_h", alt.Tooltip("score:Q", format=".1f"), "n"])
errors = alt.Chart(grouped).mark_errorbar().encode(
    x=alt.X("sleep_h:N", sort=labels), y="lo:Q", y2="hi:Q")
st.altair_chart(bars + errors, width="stretch", theme="streamlit")

st.header("Previous day's steps and that night")
bins2 = [0, 5, 7.5, 10, 12.5, 15, 20, 60]
labels2 = ["<5k", "5–7.5k", "7.5–10k", "10–12.5k", "12.5–15k",
           "15–20k", ">20k"]
grouped2 = (daily.groupby(pd.cut(daily.prev_steps_k, bins2, labels=labels2),
                          observed=True)
            .agg(score=("sleep_score", "mean"),
                 duration=("sleep_h", "mean"),
                 n=("sleep_score", "count")).reset_index())
score_line = alt.Chart(grouped2).mark_line(
    color=PRIMARY, point=True).encode(
    x=alt.X("prev_steps_k:N", sort=labels2,
            title="Previous day's steps"),
    y=alt.Y("score:Q", title="Sleep score",
            scale=alt.Scale(zero=False)),
    tooltip=["prev_steps_k", alt.Tooltip("score:Q", format=".1f"),
             alt.Tooltip("duration:Q", format=".2f"), "n"])
duration_line = alt.Chart(grouped2).mark_line(
    color=SECONDARY, point=True).encode(
    x=alt.X("prev_steps_k:N", sort=labels2),
    y=alt.Y("duration:Q", title="Sleep duration (h)",
            scale=alt.Scale(zero=False)))
st.altair_chart(
    alt.layer(score_line, duration_line).resolve_scale(y="independent"),
    width="stretch", theme="streamlit")

st.header("Adjusted effects on sleep score")
effects = [
    ("Daytime stress +5 pts", ["prev_stress_avg"], 5),
    ("28-day avg steps +2,000/day", ["steps28_k"], 2),
    ("Yesterday steps +2,000", ["prev_steps_k"], 2),
    ("Intensity +30 min yesterday", ["prev_intensity_min"], 30),
    ("Evening sport", ["prev_evening_sport"], 1),
    ("Badminton day", ["prev_badminton_day"], 1),
    ("Daytime walk/hike ≥15 min", ["prev_walk_day"], 1),
    ("Bedtime 1h later", ["bedtime"], 1),
]
rows = []
for label, predictors, scale in effects:
    result = ols(daily, "sleep_score", predictors)
    beta, error = result[predictors[0]]
    rows.append({"effect": label, "estimate": beta * scale,
                 "lo": (beta - 1.96 * error) * scale,
                 "hi": (beta + 1.96 * error) * scale, "n": result["n"]})
forest = pd.DataFrame(rows)
order = forest.sort_values("estimate").effect.tolist()
points = alt.Chart(forest).mark_point(filled=True, size=90,
                                      color=PRIMARY).encode(
    y=alt.Y("effect:N", sort=order, title=None),
    x=alt.X("estimate:Q", title="Sleep score points (95% CI)"),
    tooltip=["effect", alt.Tooltip("estimate:Q", format="+.2f"),
             alt.Tooltip("lo:Q", format="+.2f"),
             alt.Tooltip("hi:Q", format="+.2f"), "n"])
intervals = alt.Chart(forest).mark_errorbar().encode(
    y=alt.Y("effect:N", sort=order), x="lo:Q", x2="hi:Q")
zero = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(
    color="gray", strokeDash=[4, 4]).encode(x="x:Q")
st.altair_chart(intervals + points + zero,
                width="stretch", theme="streamlit")
st.caption("One predictor at a time; controls: trend, weekday, month, "
           "post-November-2025. Newey-West (7-day) standard errors.")

st.header("Monthly weight and steps")
monthly = (daily.assign(month=daily.date.dt.to_period("M").dt.to_timestamp())
           .groupby("month")
           .agg(weight=("weight_kg", "median"), steps=("steps", "mean"))
           .reset_index())
weight_line = alt.Chart(monthly.dropna(subset=["weight"])).mark_line(
    color=PRIMARY, point=True).encode(
    x="month:T", y=alt.Y("weight:Q", title="Weight (kg, monthly median)",
                         scale=alt.Scale(zero=False)),
    tooltip=["month:T", alt.Tooltip("weight:Q", format=".1f"),
             alt.Tooltip("steps:Q", format=",.0f")])
steps_line = alt.Chart(monthly).mark_line(
    color=SECONDARY, point=True).encode(
    x="month:T", y=alt.Y("steps:Q", title="Steps/day (monthly mean)",
                         scale=alt.Scale(zero=False)))
st.altair_chart(
    alt.layer(weight_line, steps_line).resolve_scale(y="independent"),
    width="stretch", theme="streamlit")
st.caption("Connected-scale readings below 55 kg are already filtered "
           "out of the serving data.")

st.header("Circadian profile (hour of day, Europe/Paris)")


@st.cache_data(ttl=60 * 60 * 12)
def hourly_profile() -> pd.DataFrame:
    """Mean HR and stress by local hour over the watch era."""
    frames = []
    for table, label in [("hr_hourly", "Heart rate"),
                         ("stress_hourly", "Stress")]:
        hourly = query(
            f"SELECT hour_utc, avg_value FROM {table} "
            f"WHERE hour_utc >= {int(pd.Timestamp(WATCH_START).timestamp())}")
        moment = pd.to_datetime(hourly.hour_utc, unit="s", utc=True)
        hourly["hour"] = moment.dt.tz_convert("Europe/Paris").dt.hour
        profile = hourly.groupby("hour").avg_value.mean().reset_index()
        profile["metric"] = label
        frames.append(profile)
    return pd.concat(frames)


st.altair_chart(
    alt.Chart(hourly_profile()).mark_line(point=True).encode(
        x=alt.X("hour:Q", title="Hour (Europe/Paris)",
                scale=alt.Scale(domain=[0, 23])),
        y=alt.Y("avg_value:Q", title="Mean",
                scale=alt.Scale(zero=False)),
        color=alt.Color("metric:N", legend=alt.Legend(orient="top")),
        tooltip=["hour", "metric",
                 alt.Tooltip("avg_value:Q", format=".1f")],
    ).properties(height=280),
    width="stretch", theme="streamlit")
st.caption("Stress hourly coverage ends earlier than HR hourly; "
           "see the Body Stress page for daily durations.")

st.header("Newborn period trajectory (weekly)")
window = daily[(daily.date >= NEWBORN - pd.Timedelta(days=270))
               & (daily.date <= NEWBORN + pd.Timedelta(days=270))]
weekly = (window.assign(week=window.date.dt.to_period("W").dt.start_time)
          .groupby("week")[["sleep_score", "sleep_h", "awake_min"]]
          .mean().reset_index()
          .melt("week", var_name="metric", value_name="value"))
weekly = weekly.dropna()
weekly["marker"] = NEWBORN
trajectory = alt.Chart(weekly).mark_line(point=True).encode(
    x="week:T", y=alt.Y("value:Q", scale=alt.Scale(zero=False)),
    color=alt.Color("metric:N", legend=alt.Legend(orient="top")),
    tooltip=["week:T", "metric", alt.Tooltip("value:Q", format=".1f")])
marker = alt.Chart(weekly).mark_rule(
    color=SECONDARY, strokeDash=[4, 4]).encode(x="marker:T")
st.altair_chart(
    alt.layer(trajectory, marker, data=weekly).properties(height=140)
    .facet(row=alt.Row("metric:N", title=None))
    .resolve_scale(y="independent"),
    width="stretch", theme="streamlit")
st.caption(f"Dashed line: {NEWBORN.date()} (birth). Weekly means, "
           "±270 days.")

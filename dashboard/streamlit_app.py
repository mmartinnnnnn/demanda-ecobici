"""Dashboard del pronóstico de demanda de Ecobici.

Lee los archivos que publica el workflow Entrenamiento en el release `dashboard-latest`
del repo (métricas del backtest y predicciones vs. real del último mes evaluado). No
necesita base de datos ni credenciales: corre gratis en Streamlit Community Cloud.

    streamlit run dashboard/streamlit_app.py
    DASHBOARD_DATA=artifacts/dashboard streamlit run dashboard/streamlit_app.py   # local
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import altair as alt
import pandas as pd
import pydeck as pdk
import streamlit as st

REPO = os.environ.get("DASHBOARD_REPO", "mmartinnnnnn/demanda-ecobici")
RELEASE_URL = os.environ.get(
    "DASHBOARD_RELEASE_URL", f"https://github.com/{REPO}/releases/download/dashboard-latest"
)
LOCAL_DIR = os.environ.get("DASHBOARD_DATA")
# Solo para tests sin red: clima de un archivo en vez de la API de Open-Meteo.
WEATHER_FILE = os.environ.get("DASHBOARD_WEATHER_FILE")
DAILY_FILES = [
    "daily_dep.json",
    "daily_arr.json",
    "daily_hist.parquet",
    "daily_levels.parquet",
    "daily_stations.parquet",
    "daily_meta.json",
]
FORECAST_DAYS = 7
TZ = "America/Argentina/Buenos_Aires"

KINDS = {"dep": "Salidas", "arr": "Llegadas"}
# Orden fijo de la paleta categórica (no se recicla): el modelo, después los baselines.
MODELS = {
    "xgboost": ("XGBoost", "#257de0"),
    "promedio_historico": ("Promedio histórico", "#f47230"),
    "misma_hora_semana_pasada": ("Misma hora sem. pasada", "#00b894"),
    "persistencia": ("Persistencia", "#f2a600"),
}
ACTUAL = ("Real", "#191919")
SEQUENTIAL = ["#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"]  # azul, claro a oscuro
TEXT_SECONDARY = "#666666"


@st.cache_data(ttl=6 * 3600, show_spinner="Bajando los datos del último entrenamiento…")
def read_bytes(name: str) -> bytes:
    if LOCAL_DIR:
        return (Path(LOCAL_DIR) / name).read_bytes()
    with urllib.request.urlopen(f"{RELEASE_URL}/{name}", timeout=60) as r:  # noqa: S310
        return r.read()


@st.cache_data(ttl=6 * 3600)
def load() -> dict:
    preds = pd.read_parquet(io.BytesIO(read_bytes("predictions.parquet")))
    preds["station_id"] = preds["station_id"].astype(str)
    preds["kind"] = preds["kind"].astype(str)
    preds["hora"] = pd.to_datetime(preds["target_hour"], utc=True).dt.tz_convert(TZ)
    stations = pd.read_csv(io.BytesIO(read_bytes("stations.csv")), dtype={"station_id": str})
    return {
        "meta": json.loads(read_bytes("meta.json")),
        "summary": pd.read_csv(io.BytesIO(read_bytes("backtest_summary.csv"))),
        "folds": pd.read_csv(io.BytesIO(read_bytes("backtest_folds.csv"))),
        "preds": preds,
        "stations": stations,
    }


@st.cache_resource(ttl=6 * 3600, show_spinner="Cargando el modelo de próximos días…")
def daily_model():
    from ecobici.daily.model import DailyModel

    tmp = Path(tempfile.mkdtemp(prefix="daily-"))
    for name in DAILY_FILES:
        (tmp / name).write_bytes(read_bytes(name))
    return DailyModel.load(tmp)


@st.cache_data(ttl=3600, show_spinner="Bajando el pronóstico del clima…")
def weather_forecast() -> pd.DataFrame:
    if WEATHER_FILE:
        w = pd.read_csv(WEATHER_FILE)
    else:
        from dataclasses import asdict

        from ecobici.ingest.weather import OpenMeteoClient

        with OpenMeteoClient() as client:
            hours = client.forecast(past_days=0, forecast_days=FORECAST_DAYS + 1)
        w = pd.DataFrame([asdict(h) for h in hours]).rename(columns={"ts": "hour_start"})
    w["hour_start"] = pd.to_datetime(w["hour_start"], utc=True)
    now = pd.Timestamp(datetime.now(UTC)).floor("h")
    w = w[(w["hour_start"] >= now) & (w["hour_start"] < now + timedelta(days=FORECAST_DAYS))]
    return w.reset_index(drop=True)


@st.cache_data(ttl=3600, show_spinner="Pronosticando…")
def daily_forecast() -> pd.DataFrame:
    weather = weather_forecast()
    pred = daily_model().predict(weather)
    pred["hora"] = pred["hour_start"].dt.tz_convert(TZ)
    return pred.merge(weather, on="hour_start", how="left")


def model_scale() -> alt.Scale:
    return alt.Scale(
        domain=[name for name, _ in MODELS.values()], range=[c for _, c in MODELS.values()]
    )


def results_tab(data: dict) -> None:
    summary = data["summary"].copy()
    summary["Modelo"] = summary["model"].map(lambda m: MODELS[m][0])
    summary["Target"] = summary["kind"].map(KINDS)
    summary["Horizonte"] = summary["h"].astype(str) + " h"

    st.markdown(
        "Error absoluto medio (MAE) en bicis por estación y hora, promedio de los meses "
        f"del backtest ({', '.join(data['meta']['folds'])}). Cada mes se predice con un "
        "modelo entrenado solo con datos anteriores. **Menos es mejor.**"
    )
    hover = alt.selection_point(fields=["Modelo"], on="pointerover", clear="pointerout")
    base = alt.Chart(summary).encode(
        x=alt.X("Horizonte:N", title="Horizonte", axis=alt.Axis(labelAngle=0)),
        y=alt.Y("mae:Q", title="MAE (bicis)", scale=alt.Scale(zero=False)),
        color=alt.Color("Modelo:N", scale=model_scale(), legend=alt.Legend(orient="top")),
        detail="Modelo:N",
        tooltip=[
            alt.Tooltip("Modelo:N"),
            alt.Tooltip("Target:N"),
            alt.Tooltip("Horizonte:N"),
            alt.Tooltip("mae:Q", title="MAE", format=".3f"),
            alt.Tooltip("rmse:Q", title="RMSE", format=".3f"),
        ],
    )
    lines = base.mark_line(strokeWidth=2).encode(
        opacity=alt.condition(hover, alt.value(1), alt.value(0.35))
    )
    points = base.mark_point(filled=True, size=70).add_params(hover)
    chart = (
        (lines + points)
        .properties(height=280, width=300)
        .facet(column=alt.Column("Target:N", title=None, sort=["Salidas", "Llegadas"]))
    )
    st.altair_chart(chart, width="content")

    table = summary.pivot_table(
        index=["Target", "Horizonte"], columns="Modelo", values="mae"
    ).reindex(columns=[name for name, _ in MODELS.values()])
    table["Mejora XGBoost vs. prom. histórico"] = (
        1 - table["XGBoost"] / table["Promedio histórico"]
    ).map("{:+.1%}".format)
    st.dataframe(
        table.style.format("{:.3f}", subset=[name for name, _ in MODELS.values()]),
        width="stretch",
    )


def map_tab(data: dict) -> None:
    preds, stations = data["preds"], data["stations"]
    c1, c2, c3 = st.columns([1, 1, 2])
    kind = c1.radio("Qué", list(KINDS), format_func=KINDS.get, horizontal=True, key="map_kind")
    h = c2.radio("Anticipación", [1, 2, 3], format_func=lambda x: f"{x} h", horizontal=True)
    hours = sorted(preds["hora"].unique())
    # Por defecto, un día hábil a las 8: la hora pico de la mañana.
    default = next((x for x in hours if x.hour == 8 and x.day_of_week < 5), hours[0])
    hour = c3.select_slider(
        "Hora (Buenos Aires)",
        options=hours,
        value=default,
        format_func=lambda x: x.strftime("%a %d/%m %H:%M"),
    )

    sel = preds[(preds["kind"] == kind) & (preds["h"] == h) & (preds["hora"] == hour)]
    sel = sel.merge(stations, on="station_id", how="inner").dropna(subset=["lat", "lon"])
    if sel.empty:
        st.info("No hay predicciones para esa hora.")
        return
    top = max(float(sel["xgboost"].max()), 0.5)
    bins = pd.cut(sel["xgboost"], bins=len(SEQUENTIAL), labels=False, include_lowest=True)
    sel = sel.assign(
        color=[_rgb(SEQUENTIAL[int(b)]) for b in bins.fillna(0)],
        radius=40 + 260 * (sel["xgboost"] / top) ** 0.5,
        pred_txt=sel["xgboost"].map("{:.1f}".format),
        real_txt=sel["actual"].map("{:.0f}".format),
    )
    layer = pdk.Layer(
        "ScatterplotLayer",
        sel,
        get_position=["lon", "lat"],
        get_radius="radius",
        get_fill_color="color",
        get_line_color=[255, 255, 255],
        line_width_min_pixels=1,
        stroked=True,
        pickable=True,
        opacity=0.85,
    )
    st.pydeck_chart(
        pdk.Deck(
            layers=[layer],
            initial_view_state=pdk.ViewState(latitude=-34.605, longitude=-58.43, zoom=11.3),
            tooltip={"text": "{name}\nPronóstico: {pred_txt}\nReal: {real_txt}"},
            map_style=None,
        )
    )
    mae = (sel["xgboost"] - sel["actual"]).abs().mean()
    st.caption(
        f"{KINDS[kind]} pronosticadas con {h} h de anticipación para las "
        f"{hour.strftime('%H:%M del %d/%m')}. Tamaño y color: pronóstico (más oscuro, más "
        f"bicis). En esta hora: {sel['xgboost'].sum():.0f} pronosticadas, "
        f"{sel['actual'].sum():.0f} reales, MAE {mae:.2f} por estación."
    )


def _rgb(hex_color: str) -> list[int]:
    return [int(hex_color[i : i + 2], 16) for i in (1, 3, 5)]


def station_tab(data: dict) -> None:
    preds, stations = data["preds"], data["stations"]
    names = stations.set_index("station_id")["name"].to_dict()
    ids = sorted(preds["station_id"].unique(), key=lambda s: (len(s), s))
    # La estación con más movimiento, para arrancar con algo interesante.
    busiest = preds[preds["kind"] == "dep"].groupby("station_id")["actual"].sum().idxmax()
    c1, c2, c3 = st.columns([2, 1, 1])
    station = c1.selectbox(
        "Estación", ids, index=ids.index(busiest), format_func=lambda s: names.get(s, s)
    )
    kind = c2.radio("Qué", list(KINDS), format_func=KINDS.get, horizontal=True, key="st_kind")
    h = c3.radio(
        "Anticipación", [1, 2, 3], format_func=lambda x: f"{x} h", horizontal=True, key="st_h"
    )
    sel = preds[(preds["station_id"] == station) & (preds["kind"] == kind) & (preds["h"] == h)]
    days = sorted(sel["hora"].dt.normalize().unique())
    start, end = st.select_slider(
        "Días",
        options=days,
        value=(days[0], days[min(6, len(days) - 1)]),
        format_func=lambda x: x.strftime("%a %d/%m"),
    )
    sel = sel[(sel["hora"] >= start) & (sel["hora"] < end + pd.Timedelta(days=1))]

    long = sel.melt(
        id_vars=["hora"], value_vars=["actual", "xgboost", "promedio_historico"], var_name="serie"
    )
    labels = {"actual": ACTUAL[0], "xgboost": MODELS["xgboost"][0]}
    labels["promedio_historico"] = MODELS["promedio_historico"][0]
    long["Serie"] = long["serie"].map(labels)
    long["hora_local"] = long["hora"].dt.tz_localize(None)
    domain = [ACTUAL[0], MODELS["xgboost"][0], MODELS["promedio_historico"][0]]
    colors = [ACTUAL[1], MODELS["xgboost"][1], MODELS["promedio_historico"][1]]

    nearest = alt.selection_point(
        nearest=True, on="pointerover", fields=["hora_local"], empty=False, clear="pointerout"
    )
    base = alt.Chart(long).encode(
        x=alt.X("hora_local:T", title=None, axis=alt.Axis(format="%a %d %Hh", grid=False)),
        y=alt.Y("value:Q", title=f"{KINDS[kind]} por hora"),
        color=alt.Color(
            "Serie:N",
            scale=alt.Scale(domain=domain, range=colors),
            legend=alt.Legend(orient="top", title=None),
        ),
    )
    lines = base.mark_line(strokeWidth=2, interpolate="linear").encode(
        strokeDash=alt.condition(
            alt.datum.Serie == MODELS["promedio_historico"][0], alt.value([4, 3]), alt.value([1, 0])
        )
    )
    wide = long.pivot_table(index="hora_local", columns="Serie", values="value").reset_index()
    rule = (
        alt.Chart(wide)
        .mark_rule(color=TEXT_SECONDARY, strokeWidth=1)
        .encode(
            x="hora_local:T",
            opacity=alt.condition(nearest, alt.value(0.6), alt.value(0)),
            tooltip=[alt.Tooltip("hora_local:T", title="Hora", format="%a %d/%m %H:%M")]
            + [alt.Tooltip(f"{d}:Q", format=".1f") for d in domain],
        )
        .add_params(nearest)
    )
    st.altair_chart((lines + rule).properties(height=320), width="stretch")

    err = lambda col: (sel[col] - sel["actual"]).abs().mean()  # noqa: E731
    m1, m2, m3 = st.columns(3)
    m1.metric("MAE XGBoost", f"{err('xgboost'):.2f}")
    m2.metric("MAE promedio histórico", f"{err('promedio_historico'):.2f}")
    m3.metric(f"{KINDS[kind]} reales en el período", f"{sel['actual'].sum():.0f}")


def upcoming_tab(data: dict) -> None:
    try:
        model = daily_model()
        pred = daily_forecast()
    except Exception as e:  # noqa: BLE001
        st.warning(f"El pronóstico de los próximos días no está disponible: {e}")
        return
    if pred.empty:
        st.info("No hay pronóstico del clima para los próximos días.")
        return
    names = data["stations"].set_index("station_id")["name"].to_dict()
    until = pd.Timestamp(model.meta["trained_until"]).tz_convert(TZ)
    st.markdown(
        f"Pronóstico por hora de los próximos {FORECAST_DAYS} días con el clima de Open-Meteo, "
        "el calendario y el patrón de cada estación. No usa recorridos recientes (se publican "
        f"una vez por mes): el nivel de cada estación es el de los 28 días hasta el "
        f"{until:%d/%m/%Y}."
    )
    kind = st.radio("Qué", list(KINDS), format_func=KINDS.get, horizontal=True, key="up_kind")

    # Total de la red por hora, con la lluvia pronosticada debajo.
    total = pred.groupby("hora", as_index=False).agg(
        total=(kind, "sum"), lluvia=("precipitation_mm", "first"), temp=("temperature_c", "first")
    )
    total["hora_local"] = total["hora"].dt.tz_localize(None)
    nearest = alt.selection_point(
        nearest=True, on="pointerover", fields=["hora_local"], empty=False, clear="pointerout"
    )
    x = alt.X("hora_local:T", title=None, axis=alt.Axis(format="%d/%m %Hh", grid=False))
    line = (
        alt.Chart(total)
        .mark_line(strokeWidth=2, color=MODELS["xgboost"][1])
        .encode(x=x, y=alt.Y("total:Q", title=f"{KINDS[kind]} por hora, toda la red"))
    )
    rule = (
        alt.Chart(total)
        .mark_rule(color=TEXT_SECONDARY)
        .encode(
            x="hora_local:T",
            opacity=alt.condition(nearest, alt.value(0.6), alt.value(0)),
            tooltip=[
                alt.Tooltip("hora_local:T", title="Hora", format="%a %d/%m %H:%M"),
                alt.Tooltip("total:Q", title=KINDS[kind], format=".0f"),
                alt.Tooltip("temp:Q", title="Temperatura (°C)", format=".1f"),
                alt.Tooltip("lluvia:Q", title="Lluvia (mm)", format=".1f"),
            ],
        )
        .add_params(nearest)
    )
    rain = (
        alt.Chart(total)
        .mark_bar(color=SEQUENTIAL[2], width=3)
        .encode(x=x, y=alt.Y("lluvia:Q", title="Lluvia (mm)"))
        .properties(height=80)
    )
    st.altair_chart(
        alt.vconcat((line + rule).properties(height=260), rain).resolve_scale(x="shared"),
        width="stretch",
    )

    # Por estación: las 2 series de la semana.
    ids = sorted(pred["station_id"].unique(), key=lambda s: (len(s), s))
    busiest = pred.groupby("station_id")["dep"].sum().idxmax()
    station = st.selectbox(
        "Estación",
        ids,
        index=ids.index(busiest),
        format_func=lambda s: names.get(s, s),
        key="up_station",
    )
    one = pred[pred["station_id"] == station].melt(
        id_vars=["hora"], value_vars=["dep", "arr"], var_name="k"
    )
    one["Serie"] = one["k"].map(KINDS)
    one["hora_local"] = one["hora"].dt.tz_localize(None)
    chart = (
        alt.Chart(one)
        .mark_line(strokeWidth=2)
        .encode(
            x=x,
            y=alt.Y("value:Q", title="Bicis por hora"),
            color=alt.Color(
                "Serie:N",
                scale=alt.Scale(
                    domain=list(KINDS.values()),
                    range=[MODELS["xgboost"][1], MODELS["promedio_historico"][1]],
                ),
                legend=alt.Legend(orient="top", title=None),
            ),
            tooltip=[
                alt.Tooltip("hora_local:T", title="Hora", format="%a %d/%m %H:%M"),
                alt.Tooltip("Serie:N"),
                alt.Tooltip("value:Q", title="Pronóstico", format=".1f"),
            ],
        )
        .properties(height=260)
    )
    st.altair_chart(chart, width="stretch")
    day_tot = pred[pred["station_id"] == station]
    c1, c2 = st.columns(2)
    c1.metric("Salidas en la semana", f"{day_tot['dep'].sum():.0f}")
    c2.metric("Llegadas en la semana", f"{day_tot['arr'].sum():.0f}")


def main() -> None:
    st.set_page_config(page_title="Demanda Ecobici", page_icon="🚲", layout="wide")
    st.title("Pronóstico de demanda de Ecobici")
    try:
        data = load()
    except Exception as e:  # noqa: BLE001
        st.error(f"No pude cargar los datos del último entrenamiento: {e}")
        st.stop()
    meta = data["meta"]
    st.caption(
        f"Salidas y llegadas por estación a 1, 2 y 3 horas · {meta['stations']} estaciones · "
        f"datos de {meta['data_from'][:10]} a {meta['data_until'][:10]} · "
        f"[código]({f'https://github.com/{REPO}'})"
    )

    s = data["summary"].set_index(["kind", "h", "model"])["mae"]
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("MAE salidas a 1 h", f"{s[('dep', 1, 'xgboost')]:.2f} bicis")
    k2.metric(
        "Mejora vs. promedio histórico",
        f"{1 - s[('dep', 1, 'xgboost')] / s[('dep', 1, 'promedio_historico')]:+.1%}",
        help="Salidas a 1 h. El promedio histórico por estación, día y hora es el mejor baseline.",
    )
    k3.metric("MAE llegadas a 1 h", f"{s[('arr', 1, 'xgboost')]:.2f} bicis")
    k4.metric("Filas de entrenamiento", f"{meta['rows'] / 1e6:.1f} M")

    t0, t1, t2, t3 = st.tabs(["Próximos días", "Resultados", "Mapa", "Por estación"])
    with t0:
        upcoming_tab(data)
    with t1:
        results_tab(data)
    with t2:
        map_tab(data)
    with t3:
        station_tab(data)

    st.caption(
        "El clima de las horas pronosticadas es el observado (pronóstico perfecto): con el "
        "pronóstico real el error sería algo mayor."
    )


main()

"""Offline grid map for one verified B event and its A case cube."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from src.member_c.share_paths import resolve_source_path
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import xarray as xr
from shapely.geometry import shape

from src.member_b.publish_stage2_handoff import ROOT
from src.member_c.page_reader import DashboardData, event_features
from src.member_c.map_style import FIELDS, PALETTE


COASTLINE = ROOT / "assets/map/natural_earth_50m_land_118E_132E_20N_34N.geojson"
BOUNDS = (117.5, 132.5, 19.5, 34.5)  # west, east, south, north


def _polygons(geometry):
    if geometry.geom_type == "Polygon":
        yield geometry
    elif hasattr(geometry, "geoms"):
        for part in geometry.geoms:
            yield from _polygons(part)


def _checked_cube(source: DashboardData) -> Path:
    ref = source.manifest["sources"]["input"]
    path = resolve_source_path(ref["path"])
    if not path.is_relative_to(ROOT) or not path.is_file():
        raise ValueError("案例格点数据不存在或路径越界")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != ref["sha256"]:
        raise ValueError("案例格点数据哈希不一致，已停止地图绘制")
    return path


def grid_frame(source: DashboardData, case_id: str, time_utc: pd.Timestamp,
               field_name: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, str]:
    """Read an exact UTC slice with the shared fixed color limit."""
    variable, valid_name, unit, zmax = FIELDS[field_name]
    moment = pd.Timestamp(time_utc)
    if moment.tzinfo is None:
        raise ValueError("地图时次必须带 UTC 时区")
    moment = moment.tz_convert("UTC")
    with xr.open_dataset(_checked_cube(source), engine="h5netcdf") as ds:
        if ds.attrs.get("case_id") != case_id or ds[variable].attrs.get("units") != unit:
            raise ValueError("案例身份或格点变量单位不一致")
        exact = np.datetime64(moment.tz_localize(None).to_datetime64(), "ns")
        if exact not in ds["valid_time"].values:
            raise ValueError("所选时次不在来源案例格点数据中")
        full = ds[variable].where(ds[valid_name] == 1)
        maximum = float(full.max(skipna=True).item())
        if not np.isfinite(maximum):
            raise ValueError("来源案例没有有效格点值")
        frame = full.sel(valid_time=exact).values
        lat = ds["latitude"].values
        lon = ds["longitude"].values
    order = np.argsort(lat)
    return lat[order], lon, frame[order, :], zmax, unit


def build_event_map(source: DashboardData, catalog_event: dict, source_event_id: str,
                    time_utc: pd.Timestamp, field_name: str, node_rows: pd.DataFrame) -> go.Figure:
    lat, lon, values, zmax, unit = grid_frame(
        source, catalog_event["canonical_case_id"], time_utc, field_name,
    )
    scale = PALETTE[field_name]
    stops = scale["stops"]
    if scale.get("mode") == "step":
        # Plotly interpolates between stops. Put both colors at each band boundary.
        colors = [[edge / zmax, color]
                  for (lower, color), (upper, _) in zip(stops, stops[1:])
                  for edge in (lower, upper)]
    else:
        colors = [[value / zmax, color] for value, color in stops]
    fig = go.Figure()
    fig.add_trace(go.Heatmap(
        x=lon, y=lat, z=values, zmin=0, zmax=zmax, colorscale=colors,
        colorbar=dict(title=f"{field_name} ({unit})", len=0.8, tickvals=scale["ticks"],
                      ticktext=[f"{value:g}" for value in scale["ticks"][:-1]] + [f"{zmax:g}+"],
                      ticksuffix=""),
        hovertemplate=f"%{{y:.1f}}°N, %{{x:.1f}}°E<br>{field_name} %{{z:.2f}} {unit}<extra></extra>",
        name=f"ERA5 {field_name}", showscale=True,
    ))

    land = json.loads(COASTLINE.read_text(encoding="utf-8"))
    if land.get("type") != "FeatureCollection" or not land.get("features"):
        raise ValueError("本地海岸线数据不完整")
    for index, feature in enumerate(land["features"]):
        for polygon in _polygons(shape(feature["geometry"])):
            points = np.asarray(polygon.exterior.coords)
            fig.add_trace(go.Scatter(
                x=points[:, 0], y=points[:, 1], mode="lines", fill="toself",
                fillcolor="#27434c", line=dict(color="#d5e8e7", width=1.2),
                name="Natural Earth 陆地/海岸线", showlegend=index == 0, hoverinfo="skip",
            ))

    footprint = event_features(source, source_event_id, time_utc)
    first_outline = True
    for feature in footprint["features"]:
        for polygon in _polygons(shape(feature["geometry"])):
            points = np.asarray(polygon.exterior.coords)
            fig.add_trace(go.Scatter(
                x=points[:, 0], y=points[:, 1], mode="lines",
                line=dict(color="#fff6cf", width=2.5), name="当前时次事件轮廓",
                showlegend=first_outline, hoverinfo="skip",
            ))
            first_outline = False

    if not source.track.empty:
        track = source.track.sort_values("valid_time_utc")
        segments = track["valid_time_utc"].diff().ne(pd.Timedelta(hours=3)).cumsum()
        for index, (_, segment) in enumerate(track.groupby(segments)):
            fig.add_trace(go.Scatter(
                x=segment["longitude"], y=segment["latitude"],
                mode="lines+markers" if len(segment) > 1 else "markers",
                line=dict(color="#ffbd59", width=2), marker=dict(size=5, color="#ffbd59"),
                name="JMA 路径源定位", showlegend=index == 0,
                hovertext=segment["valid_time_utc"].dt.strftime("%Y-%m-%d %H:%M UTC"), hoverinfo="text",
            ))
        exact_fix = track.loc[track["valid_time_utc"].eq(pd.Timestamp(time_utc))]
        if not exact_fix.empty:
            fig.add_trace(go.Scatter(
                x=exact_fix["longitude"], y=exact_fix["latitude"], mode="markers",
                marker=dict(size=14, color="#ffbd59", symbol="diamond", line=dict(color="white", width=1)),
                name="当前时次真实定位",
            ))

    if not node_rows.empty:
        fig.add_trace(go.Scatter(
            x=node_rows["longitude"], y=node_rows["latitude"], mode="markers",
            marker=dict(size=7, color="white", line=dict(color="#0c6574", width=1)),
            name="对象质心",
        ))
    for peak_key, label, color, symbol in (
        ("wind_peak", "事件风峰", "#fa5555", "x"),
        ("wave_peak", "事件浪峰", "#8d79f5", "star"),
    ):
        peak = catalog_event[peak_key]
        fig.add_trace(go.Scatter(
            x=[peak["longitude"]], y=[peak["latitude"]], mode="markers",
            marker=dict(size=15, color=color, symbol=symbol, line=dict(color="white", width=1)),
            name=label, hovertext=f"{label} · {peak['time_utc']} · {peak['value']:.2f} {peak['unit']}",
            hoverinfo="text",
        ))

    west, east, south, north = BOUNDS
    fig.update_layout(
        title=f"{pd.Timestamp(time_utc).tz_convert('UTC'):%Y-%m-%d %H:%M} UTC · {field_name}格点场",
        xaxis=dict(title="经度 (°E)", range=[west, east], dtick=2, showgrid=True, gridcolor="#35515d"),
        yaxis=dict(title="纬度 (°N)", range=[south, north], dtick=2, showgrid=True,
                   gridcolor="#35515d", scaleanchor="x", scaleratio=1.12),
        height=670, margin=dict(l=25, r=15, t=65, b=35),
        paper_bgcolor="#091c26", plot_bgcolor="#0a2a3b", font=dict(color="#e4f4f7"),
        legend=dict(orientation="h", y=-0.12),
    )
    return fig

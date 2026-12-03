"""Satellite globe presentation of existing verified results; no scientific recomputation."""
from __future__ import annotations

import numpy as np
import pandas as pd
import streamlit.components.v1 as components

from src.member_b.publish_stage2_handoff import ROOT
from src.member_c.map_layers import grid_frame
from src.member_c.map_style import PALETTE, PEAK_COLORS
from src.member_c.page_reader import event_features
from src.member_c.v2_view import CASE_NAMES



def feature(geometry, **properties):
    return {"type": "Feature", "geometry": geometry, "properties": properties}


def collection(features):
    return {"type": "FeatureCollection", "features": features}


def rectangle(west, south, east, north):
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south],
             [east, north], [west, north], [west, south]]]}


def build_map_payload(source, catalog_event, source_event_id, time_utc, field_name, node_rows):
    # Reuse the existing hash/identity/unit checks, exact UTC slice and fixed color limit.
    lat, lon, values, zmax, unit = grid_frame(
        source, catalog_event["canonical_case_id"], time_utc, field_name)
    dx = float(abs(np.diff(lon).min()) / 2)
    dy = float(abs(np.diff(lat).min()) / 2)
    cells = []
    for i, y in enumerate(lat):
        for j, x in enumerate(lon):
            if np.isfinite(values[i, j]):
                cells.append(feature(rectangle(float(x-dx), float(y-dy), float(x+dx), float(y+dy)),
                                     value=float(values[i, j]), lon=float(x), lat=float(y)))
    tracks, fixes = [], []
    if not source.track.empty:
        track = source.track.sort_values("valid_time_utc")
        groups = track.valid_time_utc.diff().ne(pd.Timedelta(hours=3)).cumsum()
        for _, segment in track.groupby(groups):
            if len(segment) > 1:
                tracks.append(feature({"type": "LineString", "coordinates":
                    segment[["longitude", "latitude"]].values.tolist()}))
        for _, row in track.iterrows():
            tracks.append(feature({"type": "Point", "coordinates": [float(row.longitude), float(row.latitude)]},
                                  time=pd.Timestamp(row.valid_time_utc).isoformat()))
            if pd.Timestamp(row.valid_time_utc) == pd.Timestamp(time_utc):
                fixes.append(feature({"type": "Point", "coordinates": [float(row.longitude), float(row.latitude)]},
                                     label="当前时次台风源定位"))
    peaks = []
    for key, label in [("wind_peak", "全事件风峰"), ("wave_peak", "全事件浪峰")]:
        p = catalog_event[key]
        peaks.append(feature({"type": "Point", "coordinates": [p["longitude"], p["latitude"]]},
            label=label, color=PEAK_COLORS[key], peak_key=key, value=p['value'], unit=p['unit'],
            time_utc=p['time_utc'], latitude=p['latitude'], longitude=p['longitude'],
            detail=f"{p['value']:.2f} {p['unit']} · {p['time_utc']}"))
    centers = [feature({"type": "Point", "coordinates": [float(r.longitude), float(r.latitude)]}, label="当前事件对象质心")
               for _, r in node_rows.iterrows()]
    bounds = [float(lon.min()-dx), float(lat.min()-dy), float(lon.max()+dx), float(lat.max()+dy)]
    return dict(dataset_version=source.run_id, allow_peak_jump=True, case=catalog_event["canonical_case_id"],
        case_label=CASE_NAMES.get(catalog_event["canonical_case_id"], catalog_event["canonical_case_id"]), event=source_event_id,
        time=pd.Timestamp(time_utc).tz_convert("UTC").strftime("%Y-%m-%d %H:%M UTC"),
        field=field_name, unit=unit, zmax=zmax, bounds=bounds, palette=PALETTE,
        clipped_cell_count=int(np.count_nonzero(np.isfinite(values) & (values > zmax))),
        cells=collection(cells), footprint=event_features(source, source_event_id, time_utc),
        study=collection([feature(rectangle(*bounds))]), track=collection(tracks),
        current=collection(fixes), peaks=collection(peaks), centers=collection(centers))


_component = components.declare_component("windwave_satellite", path=str(ROOT / "assets/map"))


def render_satellite_map(source, catalog_event, source_event_id, time_utc, field_name, node_rows, on_peak_jump=None):
    payload = build_map_payload(source, catalog_event, source_event_id, time_utc, field_name, node_rows)
    request = _component(payload=payload, key="satellite_map_"+source.run_id+"_"+catalog_event["canonical_case_id"], default=None)
    if on_peak_jump and isinstance(request, dict):
        on_peak_jump(request)
    return payload

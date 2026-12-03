"""Pure VIS-01 diagnostics for a frozen full-window physical cube.

This module computes point/area summaries and reads already-published event
membership. It never identifies new regional events, loads files or publishes.
Input physical values and their stored precision are retained in ``frames``.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import xarray as xr


DIMS = ("valid_time", "latitude", "longitude")
STATE_LABELS = ("insufficient_data", "neither", "wind_only", "wave_only", "compound")
ALGORITHM_VERSION = "vis-diagnostics-1.0.0"
SPEED_UNITS = {"m/s", "m s**-1", "m s-1", "m s^-1"}


def _utc(value):
    return pd.Timestamp(value).isoformat() + "Z"


def _axis(ds, name):
    if name not in ds.coords or ds[name].dims != (name,):
        raise ValueError(f"{name} must be a one-dimensional coordinate")
    values = np.asarray(ds[name].values, dtype=float)
    if not len(values) or not np.isfinite(values).all() or len(np.unique(values)) != len(values):
        raise ValueError(f"{name} must contain finite unique coordinates")
    steps = np.diff(values)
    if steps.size and not ((steps > 0).all() or (steps < 0).all()):
        raise ValueError(f"{name} must be strictly monotonic")
    if steps.size and not np.allclose(steps, steps[0], rtol=1e-9, atol=1e-9):
        raise ValueError(f"{name} must be regularly spaced; regridding is prohibited")
    if name == "latitude" and (np.abs(values) > 90).any():
        raise ValueError("latitude centres must be between -90 and 90 degrees")
    return values


def _validate(ds):
    lat, lon = _axis(ds, "latitude"), _axis(ds, "longitude")
    if "valid_time" not in ds.coords or ds.valid_time.dims != ("valid_time",):
        raise ValueError("valid_time must be a one-dimensional datetime coordinate")
    if not np.issubdtype(ds.valid_time.dtype, np.datetime64):
        raise ValueError("valid_time must use datetime64 UTC timestamps")
    times = ds.valid_time.values.astype("datetime64[ns]")
    if not len(times) or np.isnat(times).any() or not (np.diff(times) > np.timedelta64(0, "ns")).all():
        raise ValueError("valid_time must be nonempty, unique and strictly increasing")
    for name in ("u10", "v10", "u10_speed", "hs", "wind_threshold_ms", "hs_threshold_m"):
        if name not in ds or ds[name].dims != DIMS or not np.issubdtype(ds[name].dtype, np.number):
            raise ValueError(f"{name} must be a numeric variable with dimensions {DIMS}")
        allowed = {"m"} if name in ("hs", "hs_threshold_m") else SPEED_UNITS
        if ds[name].attrs.get("units") not in allowed:
            raise ValueError(f"Unsupported or missing units for {name}")
    for name in ("wind_valid", "wave_valid", "joint_valid", "analysis_valid",
                 "wind_threshold_valid", "wave_threshold_valid", "threshold_valid",
                 "wind_analysis_valid", "wave_analysis_valid"):
        if name in ds and ds[name].dims != DIMS:
            raise ValueError(f"{name} must have dimensions {DIMS}")
    finite = np.isfinite(ds.u10.values) & np.isfinite(ds.v10.values) & np.isfinite(ds.u10_speed.values)
    expected = np.hypot(ds.u10.values, ds.v10.values)
    if not np.allclose(ds.u10_speed.values[finite], expected[finite], rtol=1e-6, atol=1e-7):
        raise ValueError("u10_speed is inconsistent with hypot(u10,v10)")
    return times, lat, lon


def _areas(ds, lat, lon, supplied):
    shape = (len(lat), len(lon))
    if supplied is not None:
        area = np.array(supplied, dtype=float, copy=True)
        method = "supplied_published_cell_area_km2"
    elif "cell_area_km2" in ds:
        if ds.cell_area_km2.dims != ("latitude", "longitude"):
            raise ValueError("cell_area_km2 must have latitude,longitude dimensions")
        if ds.cell_area_km2.attrs.get("units") not in {"km2", "km^2", "km**2"}:
            raise ValueError("Published cell_area_km2 has unsupported or missing units")
        area = np.array(ds.cell_area_km2.values, dtype=float, copy=True)
        method = "input_published_cell_area_km2"
    else:
        dy = abs(lat[1] - lat[0]) if len(lat) > 1 else .5
        dx = abs(lon[1] - lon[0]) if len(lon) > 1 else .5
        if np.isclose(dy, .5) and np.isclose(dx, .5) and np.max(np.abs(lat)) <= 89.75:
            # Match the existing source event geometry/area convention exactly.
            from .forecast_events import cell_areas
            area = cell_areas(ds)[0]
            method = "forecast_events.cell_areas_R6371.0088_0p5"
        else:
            from .identify_events import R
            lower = np.clip(lat - dy/2, -90, 90)
            upper = np.clip(lat + dy/2, -90, 90)
            strips = R**2 * np.deg2rad(dx) * (np.sin(np.deg2rad(upper)) - np.sin(np.deg2rad(lower)))
            area = np.broadcast_to(strips[:, None], shape).copy()
            method = "regular_grid_spherical_area_R6371.0088_exact_axis_spacing"
        if len(lat) == 1 or len(lon) == 1:
            method += ";singleton_axis_uses_frozen_0p5_degree_spacing"
    if area.shape != shape or not np.isfinite(area).all() or not (area > 0).all():
        raise ValueError("cell_area_km2 must match the grid and be positive and finite")
    return area, method


def _provider(ds, name, shape):
    return ds[name].values == 1 if name in ds else np.ones(shape, dtype=bool)


def _statistics(values, valid):
    valid = np.asarray(valid, dtype=bool)
    samples = values[valid]
    if not samples.size:
        return {"n_valid": 0, "maximum": None, "mean": None, "median": None,
                "std_ddof0": None, "peak_frame_indices": []}
    maximum = samples.max()
    precise = samples.astype(np.float64)
    return {"n_valid": int(samples.size), "maximum": float(maximum),
            "mean": float(precise.mean()), "median": float(np.median(precise)),
            "std_ddof0": float(precise.std(ddof=0)),
            "peak_frame_indices": np.flatnonzero(valid & (values == maximum)).tolist()}


def _segments(compound, times):
    accepted, rejected = [], []
    start = None
    for i in range(len(times) + 1):
        present = i < len(times) and bool(compound[i])
        continuous = i == 0 or i == len(times) or times[i] - times[i-1] == np.timedelta64(3, "h")
        if start is not None and (not present or not continuous):
            end = i - 1
            row = {"start_index": int(start), "end_index": int(end), "n": int(end-start+1),
                   "span_hours": float((times[end]-times[start]) / np.timedelta64(1, "h")),
                   "start_utc": _utc(times[start]), "end_utc": _utc(times[end])}
            (accepted if row["n"] >= 3 and row["span_hours"] >= 6 else rejected).append(row)
            start = None
        if present and start is None:
            start = i
    return accepted, rejected


def _peak(values, valid, times, lat, lon, unit, frame=None):
    valid = np.asarray(valid, dtype=bool)
    samples = values[valid]
    if not samples.size:
        return {"value": None, "unit": unit, "occurrences": []}
    maximum = samples.max()
    indices = np.argwhere(valid & (values == maximum))
    occurrences = []
    for index in indices:
        t, y, x = (int(v) for v in index) if frame is None else (int(frame), int(index[0]), int(index[1]))
        occurrences.append({"frame_index": t, "valid_time_utc": _utc(times[t]),
                            "latitude_index": y, "longitude_index": x,
                            "latitude": float(lat[y]), "longitude": float(lon[x])})
    return {"value": float(maximum), "unit": unit, "occurrences": occurrences}


def build_diagnostics(ds: xr.Dataset, event_masks: dict[str, np.ndarray], *,
                      cell_area_km2: np.ndarray | None = None) -> dict:
    """Return frames, membership, all-grid point stats and regional summaries.

    The caller supplies canonical event-family IDs and unions source masks that
    belong to the same family. Membership is kept independent of instantaneous
    exceedance and qualified point segments. Missing flags accept only value 1;
    a supplied published support mask can narrow, but never widen, analysis.
    Segment indices include both endpoints and refer to the full frame axis.
    """
    if not isinstance(ds, xr.Dataset) or not isinstance(event_masks, dict):
        raise TypeError("ds must be an xarray Dataset and event_masks a dictionary")
    times, lat, lon = _validate(ds)
    shape = (len(times), len(lat), len(lon))
    area, area_method = _areas(ds, lat, lon, cell_area_km2)
    U, H = ds.u10_speed.values, ds.hs.values
    wind = _provider(ds, "wind_valid", shape) & np.isfinite(ds.u10.values) & np.isfinite(ds.v10.values) & np.isfinite(U)
    wave = _provider(ds, "wave_valid", shape) & np.isfinite(H) & (H >= 0)
    joint = wind & wave
    wt, ht = ds.wind_threshold_ms.values, ds.hs_threshold_m.values
    w_threshold = np.isfinite(wt) & (wt > 0) & _provider(ds, "wind_threshold_valid", shape)
    h_threshold = np.isfinite(ht) & (ht > 0) & _provider(ds, "wave_threshold_valid", shape)
    threshold = w_threshold & h_threshold & _provider(ds, "threshold_valid", shape)
    w_analysis = wind & w_threshold & _provider(ds, "wind_analysis_valid", shape)
    h_analysis = wave & h_threshold & _provider(ds, "wave_analysis_valid", shape)
    analysis = joint & threshold & w_analysis & h_analysis & _provider(ds, "analysis_valid", shape)
    w_exceeds, h_exceeds = U >= wt, H >= ht
    state = np.zeros(shape, dtype=np.uint8)
    state[analysis] = 1
    state[analysis & w_exceeds & ~h_exceeds] = 2
    state[analysis & ~w_exceeds & h_exceeds] = 3
    state[analysis & w_exceeds & h_exceeds] = 4
    compound = state == 4

    frames = ds.copy(deep=True)
    masks = {"wind_valid": wind, "wave_valid": wave, "joint_valid": joint,
             "wind_threshold_valid": w_threshold, "wave_threshold_valid": h_threshold,
             "threshold_valid": threshold, "wind_analysis_valid": w_analysis,
             "wave_analysis_valid": h_analysis, "analysis_valid": analysis}
    for name, mask in masks.items():
        if name in ds:
            frames["source_" + name] = ds[name].copy(deep=True)
        frames[name] = (DIMS, mask.astype(np.uint8), {"meaning": "1=valid; 0=unknown or unsupported"})
    direction_valid = wind & (U != 0)
    direction_to = np.full(shape, np.nan)
    direction_to[direction_valid] = np.mod(np.degrees(np.arctan2(ds.u10.values[direction_valid], ds.v10.values[direction_valid])), 360.)
    direction_from = np.mod(direction_to + 180., 360.)
    frames["wind_to_deg"] = (DIMS, direction_to, {"units": "degrees", "meaning": "motion to; clockwise from north"})
    frames["wind_from_deg"] = (DIMS, direction_from, {"units": "degrees", "meaning": "meteorological from; clockwise from north"})
    frames["compound_state"] = (DIMS, state, {"state_labels_json": json.dumps(dict(enumerate(STATE_LABELS)))})
    frames["cell_area_km2"] = (("latitude", "longitude"), area, {"units": "km2", "method": area_method})
    frames["utc_month"] = ("valid_time", pd.DatetimeIndex(times).month.to_numpy(dtype=np.uint8))
    frames["frame_index"] = ("valid_time", np.arange(len(times), dtype=np.int32))
    frames.attrs.update(vis_algorithm_version=ALGORITHM_VERSION, timezone="UTC", area_method=area_method,
                        compound_state_precedence="insufficient_data_before_threshold_comparison")

    import dask.array as da
    lazy_members = any(isinstance(mask, da.Array) for mask in event_masks.values())
    ids, member_arrays = [], []
    for event_id, mask in event_masks.items():
        if not isinstance(event_id, str) or not event_id:
            raise ValueError("Event-family IDs must be nonempty strings")
        original_mask = mask
        mask = np.asarray(mask)
        if mask.shape != shape or not np.isin(mask, [0, 1]).all():
            raise ValueError(f"Event mask must have shape {shape} and only 0/1: {event_id}")
        ids.append(event_id)
        member_arrays.append(original_mask.astype(np.uint8) if lazy_members else mask.astype(np.uint8, copy=True))
    members = (da.stack(member_arrays) if lazy_members else np.stack(member_arrays)) if member_arrays else np.zeros((0, *shape), dtype=np.uint8)
    membership = xr.Dataset({"member": (("event", *DIMS), members)},
                            coords={"event": np.asarray(ids, dtype=str), "valid_time": times,
                                    "latitude": ds.latitude.copy(deep=True), "longitude": ds.longitude.copy(deep=True)},
                            attrs={"status": "available", "identity": "caller_supplied_canonical_published_event_family_ids",
                                   "zero_events": int(len(ids) == 0), "algorithm_version": ALGORITHM_VERSION})
    union = np.asarray(members.any(axis=0))
    active_counts = np.asarray(members.any(axis=(2,3)).sum(axis=0))
    points = {}
    for y, latitude in enumerate(lat):
        for x, longitude in enumerate(lon):
            n_analysis = int(analysis[:, y, x].sum())
            compound_count = int(compound[:, y, x].sum())
            segments, rejected = _segments(compound[:, y, x], times)
            points[f"{y}:{x}"] = {
                "latitude_index": y, "longitude_index": x,
                "latitude": float(latitude), "longitude": float(longitude),
                "n_total": len(times), "n_wind_valid": int(wind[:, y, x].sum()),
                "n_wave_valid": int(wave[:, y, x].sum()), "n_joint_valid": int(joint[:, y, x].sum()),
                "n_analysis_valid": n_analysis, "n_unknown": len(times)-n_analysis,
                "wind": _statistics(U[:, y, x], wind[:, y, x]),
                "wave": _statistics(H[:, y, x], wave[:, y, x]),
                "compound_count": compound_count,
                "compound_fraction": compound_count/n_analysis if n_analysis else None,
                "segments": segments, "rejected_short_runs": rejected,
            }
    represented = float(area[ds.domain_covered.values == 1].sum()) if 'domain_covered' in ds else float(area.sum())
    regional = []
    for t in range(len(times)):
        analysis_area = float(area[analysis[t]].sum())
        joint_area = float(area[compound[t]].sum())
        regional.append({
            "frame_index": t, "valid_time_utc": _utc(times[t]),
            "wind_peak": _peak(U[t], wind[t], times, lat, lon, "m/s", t),
            "wave_peak": _peak(H[t], wave[t], times, lat, lon, "m", t),
            "represented_area_km2": represented, "analysis_area_km2": analysis_area,
            "analysis_coverage_fraction": analysis_area/represented,
            "joint_exceedance_area_km2": joint_area,
            "joint_exceedance_fraction": joint_area/analysis_area if analysis_area else None,
            "formal_event_union_area_km2": float(area[union[t]].sum()),
            "active_event_family_count": int(active_counts[t]),
            "wind_valid_area_km2": float(area[wind[t]].sum()),
            "wave_valid_area_km2": float(area[wave[t]].sum()),
            "n_wind_valid": int(wind[t].sum()), "n_wave_valid": int(wave[t].sum()),
            "n_analysis_valid": int(analysis[t].sum()),
        })
    summary = {"domain": {"scope": "domain_window", "represented_area_km2": represented,
                          "wind_peak": _peak(U, wind, times, lat, lon, "m/s"),
                          "wave_peak": _peak(H, wave, times, lat, lon, "m")},
               "events": {event_id: {"scope": "event_mask_window",
                                     "wind_peak": _peak(U, wind & (members[i] == 1), times, lat, lon, "m/s"),
                                     "wave_peak": _peak(H, wave & (members[i] == 1), times, lat, lon, "m")}
                          for i, event_id in enumerate(ids)}}
    return {"frames": frames, "membership": membership, "points": points,
            "regional_series": regional, "summary": summary}

"""Same-target wind/wave comparison on explicit relative UTC time axes."""

from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots


TARGET = (27.0, 125.0)


def aligned_point_series(frame: pd.DataFrame, anchor_utc: str, window_hours: int = 72) -> pd.DataFrame:
    if frame.empty or not frame.latitude.eq(TARGET[0]).all() or not frame.longitude.eq(TARGET[1]).all():
        raise ValueError("Comparison series must use the same verified 27°N, 125°E target")
    times = pd.to_datetime(frame.time_utc, utc=True)
    if not times.is_unique or not times.is_monotonic_increasing:
        raise ValueError("Point series time axis invalid")
    anchor = pd.Timestamp(anchor_utc)
    if anchor.tzinfo is None:
        raise ValueError("Alignment anchor must be UTC-aware")
    anchor = anchor.tz_convert("UTC")
    result = frame.copy()
    result["relative_hours"] = (times-anchor).dt.total_seconds()/3600
    result = result.loc[result.relative_hours.between(-window_hours, window_hours)].copy()
    if result.empty:
        raise ValueError("No point samples around the selected regional-event anchor")
    return result


def same_target_window_metrics(frame: pd.DataFrame, anchor_utc: str, window_hours: int = 72) -> dict:
    """Report both peak times at one target, within the explicitly shown window."""
    data = aligned_point_series(frame, anchor_utc, window_hours)
    peaks = {}
    for label, value_key, valid_key in (("wind", "wind_speed_ms", "wind_valid"),
                                        ("wave", "hs_m", "wave_valid")):
        valid = data.loc[data[valid_key].astype(bool) & data[value_key].notna()]
        if valid.empty:
            peaks[label] = None
        else:
            row = valid.loc[valid[value_key].idxmax()]
            peaks[label] = {"value": float(row[value_key]), "time_utc": pd.Timestamp(row.time_utc).isoformat(),
                            "relative_hours": float(row.relative_hours)}
    lag = None
    if peaks["wind"] is not None and peaks["wave"] is not None:
        lag = (pd.Timestamp(peaks["wave"]["time_utc"])-pd.Timestamp(peaks["wind"]["time_utc"])).total_seconds()/3600
    return {"target_latitude": TARGET[0], "target_longitude": TARGET[1],
            "window_hours_each_side": window_hours, "sample_count": len(data),
            "wind_valid_count": int(data.wind_valid.astype(bool).sum()),
            "wave_valid_count": int(data.wave_valid.astype(bool).sum()),
            "joint_valid_count": int(data.joint_valid.astype(bool).sum()),
            "wind_peak": peaks["wind"], "wave_peak": peaks["wave"],
            "wave_minus_wind_peak_hours": lag}


def comparison_figure(query: pd.DataFrame, candidate: pd.DataFrame,
                      query_anchor: str, candidate_anchor: str,
                      query_label: str, candidate_label: str,
                      anchor_label: str, window_hours: int = 72) -> go.Figure:
    q = aligned_point_series(query, query_anchor, window_hours)
    c = aligned_point_series(candidate, candidate_anchor, window_hours)
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=.1,
                        subplot_titles=("27°N，125°E 风速", "27°N，125°E 有效波高"))
    for data, label, color, dash in ((q, query_label, "#ffbd59", "solid"),
                                     (c, candidate_label, "#58c9df", "dash")):
        for row, field, threshold in ((1, "wind_speed_ms", "wind_threshold_ms"),
                                      (2, "hs_m", "hs_threshold_m")):
            values = pd.to_numeric(data[field], errors="coerce")
            valid = data["wind_valid"] if row == 1 else data["wave_valid"]
            values = values.where(valid.astype(bool), np.nan)
            fig.add_trace(go.Scatter(x=data.relative_hours, y=values, mode="lines+markers", name=label,
                                     legendgroup=label, showlegend=row == 1, connectgaps=False,
                                     line=dict(color=color, dash=dash, width=2), marker=dict(size=4)), row=row, col=1)
            fig.add_trace(go.Scatter(x=data.relative_hours, y=data[threshold], mode="lines",
                                     name=f"{label} P95 阈值", legendgroup=f"{label}-threshold", showlegend=row == 1,
                                     line=dict(color=color, dash="dot", width=1), opacity=.45), row=row, col=1)
    fig.add_vline(x=0, line_dash="dot", line_color="#ffffff", opacity=.75)
    fig.update_yaxes(title_text="m/s", row=1, col=1)
    fig.update_yaxes(title_text="m", row=2, col=1)
    fig.update_xaxes(title_text=f"相对 {anchor_label} 的小时数；0 h 为各自事件的对齐时刻", row=2, col=1)
    fig.update_layout(height=620, hovermode="x unified", paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="#0c2632", font=dict(color="#e7f8fa"),
                      legend=dict(orientation="h", y=1.08), margin=dict(l=30,r=20,t=60,b=30))
    return fig

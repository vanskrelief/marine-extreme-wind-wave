"""Align expanded event statistics to the verified forecast window."""
import numpy as np

ARTIFACT = "event_series.json"
METRICS = ("area_km2", "wind_peak_ms", "wave_peak_m")
ACTIVE = "active"
ABSENT = "no_event"
UNKNOWN = "insufficient_support"


def event_rows(frames, member, source=None):
    """Preserve source samples and verify them against the exact member cells."""
    support = frames.analysis_valid.values == 1
    mask = member.values == 1
    if np.any(mask & ~support):
        raise ValueError("Event member outside common analysis support")
    times = np.datetime_as_string(frames.valid_time.values, unit="s")
    area, wind, wave = frames.cell_area_km2.values, frames.u10_speed.values, frames.hs.values
    rows = []
    remaining = None if source is None else dict(source)
    for index, (time, selected, valid) in enumerate(zip(times, mask, support, strict=True)):
        stamp = time + "Z"
        count = int(selected.sum())
        status = ACTIVE if count else ABSENT if valid.any() else UNKNOWN
        metrics = (None, None, None)
        if status == ACTIVE:
            metrics = (float(area[selected].sum()), float(wind[index][selected].max()),
                       float(wave[index][selected].max()))
            if not np.isfinite(metrics).all():
                raise ValueError(f"Event member has invalid metrics at {stamp}")
            if remaining is not None:
                original = remaining.pop(stamp, None)
                if (original is None or not np.isclose(original["area_km2"], metrics[0], rtol=1e-12, atol=0)
                        or any(original[key] != value for key, value in zip(METRICS[1:], metrics[1:]))):
                    raise ValueError(f"Published event series differs from its mask at {stamp}")
                metrics = tuple(original[key] for key in METRICS)
        elif status == ABSENT:
            metrics = (0.0, None, None)
        rows.append({"frame_index": index, "valid_time_utc": stamp, "event_status": status,
                     "member_cells": None if status == UNKNOWN else count, **dict(zip(METRICS, metrics))})
    if remaining:
        raise ValueError("Published event series includes a nonmember or out-of-window frame")
    return rows


def event_table(frames, membership, source_rows):
    grouped = {str(event): {} for event in membership.event.values}
    for row in source_rows:
        event, stamp = row["event_version_id"], row["valid_time_utc"]
        if event not in grouped or stamp in grouped[event]:
            raise ValueError("Unknown or duplicate published event/time")
        grouped[event][stamp] = row
    return {event: event_rows(frames, membership.member.sel(event=event), source)
            for event, source in grouped.items()}


def regional_rows(rows):
    """Represent unassessed exceedance/event quantities as null on expanded windows."""
    unavailable = ("joint_exceedance_area_km2", "joint_exceedance_fraction",
                   "formal_event_union_area_km2", "active_event_family_count")
    return [row if row["n_analysis_valid"] else {**row, **dict.fromkeys(unavailable)} for row in rows]

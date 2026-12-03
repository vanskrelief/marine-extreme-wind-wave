"""The published global event catalog in the main application."""

from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import streamlit as st
import streamlit.components.v1 as components

from src.member_c.forecast_labels import cycle_label, time_label
from src.member_c.global_event_catalog import INDEX, load_global_event_catalog
from src.member_c.vis_reader import ROOT


_globe = components.declare_component("global_event_catalog_globe", path=str(ROOT / "assets/map"))
_COMPONENT = "global_event_catalog_globe"
_FILTERS = "global_catalog_saved_filters"
_HANDLED = "global_catalog_last_selection"
LEAD_STOPS = ((0, "#FF9476"), (24, "#F9D56E"), (48, "#79D7B6"), (72, "#72ACF5"))
OUTSIDE_REFERENCE = "#93A6B7"


@lru_cache(maxsize=128)
def _lead_color(hours):
    if hours is None:
        return OUTSIDE_REFERENCE
    if hours <= LEAD_STOPS[0][0]:
        return LEAD_STOPS[0][1]
    for (lo, left), (hi, right) in zip(LEAD_STOPS, LEAD_STOPS[1:]):
        if hours <= hi:
            fraction = (hours - lo) / (hi - lo)
            first, second = (bytes.fromhex(color[1:]) for color in (left, right))
            return "#" + "".join(f"{round(a + (b - a) * fraction):02X}" for a, b in zip(first, second))
    return LEAD_STOPS[-1][1]


def _utc_key(time):
    return time.isoformat().replace("+00:00", "Z")


def _default_window(cycles):
    recent = cycles[-6:]
    shared_start = max(cycle.valid_times[0] for cycle in recent)
    shared_end = min(cycle.valid_times[-1] for cycle in recent)
    if shared_start <= shared_end:
        return shared_start, shared_end
    last = recent[-1].valid_times
    cutoff = last[-1] - timedelta(hours=48)
    return next(time for time in last if time >= cutoff), last[-1]


def _normalize_filters(catalog, saved, request):
    times = {_utc_key(time): time for time in catalog.valid_times}
    start, end = _default_window(catalog.cycles)
    filters = {"start": _utc_key(start), "end": _utc_key(end), "at": None,
               "highlighted": [], "hidden": []}
    for candidate in (saved, request):
        if not isinstance(candidate, dict):
            continue
        first, last = candidate.get("start"), candidate.get("end")
        if not (isinstance(first, str) and isinstance(last, str) and
                first in times and last in times and times[first] <= times[last]):
            continue
        start, end = times[first], times[last]
        at = candidate.get("at")
        if not (isinstance(at, str) and at in times and start <= times[at] <= end):
            at = None
        filters.update(start=first, end=last, at=at)
        for name in ("highlighted", "hidden"):
            ids = candidate.get(name)
            filters[name] = {cycle for cycle in ids if isinstance(cycle, str)} if isinstance(ids, (tuple, list)) else set()
    overlapping = catalog.overlapping_cycles(start, end)
    for name in ("highlighted", "hidden"):
        filters[name] = [cycle.cycle_id for cycle in reversed(overlapping) if cycle.cycle_id in filters[name]]
    return filters, start, end, times.get(filters["at"]), overlapping


def _catalog_payload(catalog, saved, request):
    filters, start, end, at, overlapping = _normalize_filters(catalog, saved, request)
    reference = at if at is not None else end
    markers = catalog.select(at, at) if at is not None else catalog.select(start, end)
    counts = Counter(marker.cycle_id for marker in markers)
    hidden = set(filters["hidden"])
    highlighted = (set(filters["highlighted"]) - hidden) & counts.keys()
    versions = {}
    for cycle in reversed(overlapping):
        init = datetime.strptime(cycle.cycle_id, "%Y%m%d%H").replace(tzinfo=timezone.utc)
        lead = (reference - init).total_seconds() / 3600 if reference in cycle.valid_times else None
        versions[cycle.cycle_id] = {
            "id": cycle.cycle_id, "label": cycle_label(cycle.cycle_id), "lead_hours": lead,
            "color": _lead_color(lead), "count": counts[cycle.cycle_id],
            "highlighted": cycle.cycle_id in highlighted, "hidden": cycle.cycle_id in hidden,
        }
    by_key = {f"{m.cycle_id}/{m.event_id}/{m.valid_time}": m for m in markers if m.cycle_id not in hidden}
    points = [
        {"key": key, "lon": marker.longitude, "lat": marker.latitude,
         "cycle_label": versions[marker.cycle_id]["label"], "event_id": marker.event_id,
         "event_number": marker.event_number, "time_label": time_label(marker.valid_time),
         "wind_peak_ms": marker.wind_peak_ms, "wave_peak_m": marker.wave_peak_m, "area_km2": marker.area_km2,
         "lead_hours": versions[marker.cycle_id]["lead_hours"], "color": versions[marker.cycle_id]["color"],
         "highlighted": marker.cycle_id in highlighted,
         "dimmed": bool(highlighted) and marker.cycle_id not in highlighted}
        for key, marker in by_key.items()
    ]
    return ({
        "mode": "global_event_catalog", "points": points, "filters": filters,
        "times": [(_utc_key(time), time.strftime("%m-%d %H:%M")) for time in catalog.valid_times],
        "versions": list(versions.values()), "lead_stops": LEAD_STOPS,
        "visible_versions": len(counts.keys() - hidden),
    }, by_key)


def render_global_event_catalog(on_event):
    st.set_page_config(page_title="全球事件目录", layout="wide")
    st.title("全球事件目录")
    st.caption("拖动地球查看各海域，悬停在事件点上查看编号与时刻，点击打开风浪事件地图。")
    try:
        catalog = load_global_event_catalog(index_bytes=(ROOT / INDEX).read_bytes())
    except (OSError, ValueError, TypeError, KeyError) as error:
        st.error(f"全球事件目录资料暂不可用。{error}")
        return

    if not catalog.cycles:
        st.info("当前还没有可用的全球预报版本。")
        return
    saved = st.session_state.get(_FILTERS, {})
    if isinstance(saved, dict) and "global_catalog_valid_time" in saved:
        first, last = saved["global_catalog_valid_time"]
        saved = {"start": _utc_key(first), "end": _utc_key(last),
                 "highlighted": saved.get("global_catalog_highlight", []),
                 "hidden": saved.get("global_catalog_hide", [])}
    selection = st.session_state.get(_COMPONENT)
    is_filter = (isinstance(selection, dict) and selection.get("type") == "catalog_filters"
                 and isinstance(selection.get("nonce"), str) and 0 < len(selection["nonce"]) <= 128)
    try:
        payload, by_key = _catalog_payload(catalog, saved, selection.get("filters") if is_filter else None)
    except (OSError, ValueError, TypeError, KeyError) as error:
        if is_filter:
            _globe(payload={"mode": "global_event_catalog", "ack": selection["nonce"],
                            "filter_error": "无法读取该时段的事件，请调整时间后重试。"},
                   key=_COMPONENT, default=None)
        else:
            st.error(f"全球事件目录资料暂不可用。{error}")
        return
    if is_filter:
        payload["ack"] = selection["nonce"]
    st.session_state[_FILTERS] = payload["filters"]
    _globe(payload=payload, key=_COMPONENT, default=None)
    if isinstance(selection, dict) and selection.get("type") == "catalog_event":
        key, nonce = selection.get("key"), selection.get("nonce")
        if (isinstance(key, str) and key in by_key and isinstance(nonce, (str, int))
                and (key, nonce) != st.session_state.get(_HANDLED)):
            marker = by_key[key]
            st.session_state[_HANDLED] = (key, nonce)
            on_event(marker.cycle_id, marker.run_id, marker.event_id, marker.valid_time)

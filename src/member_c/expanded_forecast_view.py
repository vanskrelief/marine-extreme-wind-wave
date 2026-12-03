"""Expanded IFS cycles within the regular forecast page."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
import json
from uuid import uuid4

import numpy as np
import streamlit as st
import xarray as xr

from src.member_c.forecast_labels import cycle_label, time_label, evidence_download
from src.member_c.association_view import MODES, render_evidence
from src.member_c.expanded_typhoon import association_snapshot, forecast_evidence, session_typhoon_index
from src.member_c.analysis_catalog import (
    ASSOCIATION_PENDING, NO_SUPPORT, PHYSICAL_ONLY, ZERO_EVENTS, published_times, resolve_window,
)
from src.member_c.forecast_map import collection, feature, forecast_map_key, render_forecast_map
from src.member_c.forecast_time_comparison import physical_value, point_rows, selected_box
from src.member_c.vis_map import (
    FIELDS, _reader, apply_pending_event_selection, build_payload, component_key, queue_event_selection, render_map,
)
from src.member_c.vis_reader import ROOT

PILOT = ROOT / "outputs/member_C_expanded_vis_preview_v1/preview_entry.json"
LIVE = ROOT / "outputs/member_B_expanded_forecasts/cycles.json"
CATALOG_BINDING = "_expanded_catalog_binding"
COMPARISON_SELECTION = "_expanded_comparison_selection"
DEFAULT_COMPARISON_POINT = (27.0, 125.0)


@dataclass(frozen=True)
class CycleEntry:
    cycle_id: str
    origin: str
    manifest_path: str
    manifest_sha256: str
    run_id: str

    @property
    def context_id(self):
        return "expanded-forecast-" + self.cycle_id

    @property
    def label(self):
        return f"{cycle_label(self.cycle_id)} · {self.origin}"

    def reader(self):
        data = _reader(self.manifest_path, self.manifest_sha256)
        if data.run_id != self.run_id:
            raise ValueError("扩域轮次与发布身份不一致")
        return data

    def metadata(self):
        context = self.reader().context_metadata(self.context_id)
        if context["mode"] != "forecast" or context["cycle_id"] != self.cycle_id:
            raise ValueError("扩域轮次与资料窗身份不一致")
        return context


def available():
    return bool(st.session_state.get(CATALOG_BINDING)) or LIVE.is_file() or PILOT.is_file()


def entries():
    result = {}
    if PILOT.is_file():
        entry = json.loads(PILOT.read_text(encoding="utf-8"))
        pilot = _reader(entry["manifest_path"], entry["manifest_sha256"])
        for row in pilot.contexts():
            cycle = row["cycle_id"]
            result[cycle] = cycle_entry(cycle, "固定演示归档", entry)
    if LIVE.is_file():
        for cycle, entry in json.loads(LIVE.read_text(encoding="utf-8"))["cycles"].items():
            result[cycle + "@automatic"] = cycle_entry(cycle, entry.get('origin', '自动核验发布'), entry)
    return dict(sorted(result.items()))


def cycle_entry(cycle, origin, ref):
    if datetime.strptime(cycle, "%Y%m%d%H").strftime("%Y%m%d%H") != cycle:
        raise ValueError("扩域轮次起报标识不合法")
    return CycleEntry(cycle, origin, ref["manifest_path"], ref["manifest_sha256"], ref["run_id"])


def session_entries(catalog_target=None):
    if CATALOG_BINDING not in st.session_state:
        st.session_state[CATALOG_BINDING] = entries()
    elif catalog_target is not None:
        # A catalog click explicitly opens the chosen release, even in a pinned map session.
        cycle_id, run_id = catalog_target
        key = cycle_id + "@automatic"
        pinned = st.session_state[CATALOG_BINDING]
        if key not in pinned or pinned[key].run_id != run_id:
            latest = entries().get(key)
            if latest is not None and latest.run_id == run_id:
                published_times(latest.metadata())
                st.session_state[CATALOG_BINDING] = {**pinned, key: latest}
    catalog_updates()
    return st.session_state[CATALOG_BINDING]


@st.fragment(run_every=15)
def catalog_updates():
    # 独立检查索引，后台新增轮次时不重跑地图和点位面板。
    pinned = st.session_state[CATALOG_BINDING]
    try:
        latest = entries()
    except (ValueError, OSError, KeyError, TypeError):
        st.warning("扩域发布索引暂不可读，继续使用当前会话版本。")
        return
    if latest != pinned and latest:
        st.info("发现新的扩域发布。当前回放、点位和下载仍使用已打开的版本。")
        if st.button("切换到新扩域发布", key="adopt_expanded_catalog"):
            try:
                for name, entry in latest.items():
                    if pinned.get(name) != entry:
                        published_times(entry.metadata())
            except (ValueError, OSError, KeyError, TypeError):
                st.warning("新扩域发布校验失败，继续使用当前版本。")
            else:
                st.session_state[CATALOG_BINDING] = latest
                st.rerun()


def render_expanded(view):
    cycles = session_entries()
    if not cycles:
        st.info("当前没有已发布的扩域预报。")
        return
    if view == "预报更新对比":
        render_comparison(cycles)
        return
    replay = view == "单轮预报回放"
    choice = selected_box("归档起报轮次" if replay else "预报起报时间（版本）",
                          list(reversed(cycles)), "expanded_cycle", format_func=lambda key: cycles[key].label)
    entry = cycles[choice]
    data, cid = entry.reader(), entry.context_id
    window = resolve_window(data, cid)
    context, times = window.context, window.times
    if context["cycle_id"] != entry.cycle_id or context["mode"] != "forecast":
        raise ValueError("扩域轮次与资料窗身份不一致")
    st.caption(f"ECMWF IFS · 有效时段 {time_label(times[0])} → {time_label(times[-1])} · 0.5° 原始格点")
    st.caption(f"{entry.origin} · {len(times)} 帧 · 资料版本 {data.run_id[:12]}")
    frame_key = component_key(data, cid) + "_frame"
    event_key = component_key(data, cid) + "_event"
    apply_pending_event_selection(data, cid, event_key, frame_key)
    index = st.session_state.get(frame_key, 0)
    coverage = context["coverage_by_time"]
    supported = sum(row["analysis_valid_cells"] > 0 for row in coverage)
    months = sorted({row["utc_month"] for row in coverage if row.get("baseline_id")})
    st.caption(f"{window.status} · {supported}/{len(times)} 帧有共同分析支持")
    if months:
        st.caption("本资料窗使用的 UTC 月 P95 · " + "、".join(f"{month} 月" for month in months))
    missing = sorted({row["utc_month"] for row in coverage if row["analysis_status"] == "missing_month_baseline"})
    if missing:
        st.info("下列 UTC 月份缺少扩域 P95，仍可查看风浪物理场 · " + "、".join(f"{month} 月" for month in missing))
    if any(row["analysis_status"] == "partial_threshold_coverage" for row in coverage):
        st.caption("部分格点缺少共同阈值，分析仅使用每帧的共同支持。")
    events = window.events
    association_ref = session_typhoon_index().get('forecast')
    evidence = forecast_evidence(window, association_ref)
    if window.status in (PHYSICAL_ONLY, NO_SUPPORT):
        st.info("本轮事件识别状态为资料不足")
    elif not events:
        st.info(ZERO_EVENTS)
    else:
        st.write(f"本轮已识别区域事件 {len(events)} 个")
        if not evidence:
            st.caption(ASSOCIATION_PENDING)
    names = {event: f"风浪事件 {i+1} · {time_label(row['source_events'][0]['start_utc'])}"
             for i, (event, row) in enumerate(events.items())}
    event_id = (st.selectbox("区域事件", [None, *events],
                             format_func=lambda e: names[e] if e else "全部当前轮廓",
                             key=event_key) if events else None)
    association = None
    if evidence:
        mode = st.radio('台风路径资料模式', list(MODES), format_func=MODES.get, horizontal=True,
                        key=component_key(data, cid) + '_expanded_association')
        value = evidence['modes'][mode]
        count = len(value['track_alignments'])
        st.caption(f'起报时点合格报文 {count} 份' + (' · 关联未知' if count == 0 else ''))
        association = association_snapshot(window, evidence, event_id, association_ref, mode=mode)
        with st.expander('台风路径与关联发布依据'):
            if association:
                render_evidence(association, component_key(data, cid) + '_expanded_association_download')
            evidence_download('下载本轮两种时点模式依据', evidence, f'{cid}_typhoon_evidence.json',
                              'expanded_cycle_typhoon_evidence')
    field = st.radio("地图变量", list(FIELDS), horizontal=True, key="expanded_forecast_field")
    render_map(data, cid, index, field, event_id=event_id, source_label=entry.origin, association=association,
               on_frame=lambda i: st.session_state.__setitem__(frame_key, i),
               on_event=lambda value, i: queue_event_selection(event_key, value, i))
    if event_id:
        st.caption(f"区域事件 ID {event_id}")
    with st.expander("数据与来源依据"):
        evidence_download("下载本轮来源与阈值覆盖", {**context, "catalog_origin": entry.origin,
                          "event_ids": list(events), "selected_event_id": event_id},
                          f"expanded_forecast_{entry.cycle_id}.json",
                          "expanded_forecast_context")


def _coverage(fields):
    if "domain_covered" in fields:
        return fields.domain_covered.values == 1
    return np.ones(fields.wind_valid.shape, dtype=bool)


def _default_comparison_point(old, new, covered):
    wind = ((old.wind_valid.values == 1) & (new.wind_valid.values == 1)
            & np.isfinite(old.u10_speed.values) & np.isfinite(new.u10_speed.values))
    wave = ((old.wave_valid.values == 1) & (new.wave_valid.values == 1)
            & np.isfinite(old.hs.values) & np.isfinite(new.hs.values))
    eligible = covered & wind & wave
    if not eligible.any():
        eligible = covered & (wind | wave)
    if not eligible.any():
        return None

    lat, lon = DEFAULT_COMPARISON_POINT
    latitudes, longitudes = old.latitude.values, old.longitude.values
    phi, lam = np.radians(latitudes)[:, None], np.radians(longitudes)[None, :]
    distance = (np.sin((phi - np.radians(lat)) / 2) ** 2
                + np.cos(phi) * np.cos(np.radians(lat)) * np.sin((lam - np.radians(lon)) / 2) ** 2)
    y, x = np.unravel_index(np.argmin(np.where(eligible, distance, np.inf)), eligible.shape)
    return float(latitudes[y]), float(longitudes[x])


def _clicked_comparison_point(fields, covered, latitude, longitude):
    if (type(latitude) not in (int, float) or type(longitude) not in (int, float)
            or not -90 <= latitude <= 90 or not -180 <= longitude <= 180 or not covered.size):
        return None
    latitudes, longitudes = fields.latitude.values, fields.longitude.values
    lat_distance = np.abs(latitudes - latitude)
    lon_distance = np.abs((longitudes - longitude + 180) % 360 - 180)
    y, x = lat_distance.argmin(), lon_distance.argmin()
    # A click can land outside the shared footprint or in an uncovered tile.
    if lat_distance[y] <= .25 and lon_distance[x] <= .25 and covered[y, x]:
        return float(latitudes[y]), float(longitudes[x])
    return None


def _sample_comparison_point(fields, point):
    if point is None:
        return None, None, False
    lat, lon = point
    if lat not in fields.latitude.values or lon not in fields.longitude.values:
        return None, None, False
    if "domain_covered" in fields and fields.domain_covered.sel(latitude=lat, longitude=lon).item() != 1:
        return None, None, False
    return physical_value(fields, "u10_speed", lat, lon), physical_value(fields, "hs", lat, lon), True


def render_comparison(entries):
    # 同一真实起报只进入一次比较；同轮同时有自动和演示发布时用自动版本。
    by_cycle = {entry.cycle_id: entry for entry in entries.values()}
    windows = {cycle: published_times(entry.metadata()) for cycle, entry in by_cycle.items()}
    counts = Counter(t for window in windows.values() for t in window)
    times = sorted((t for t, count in counts.items() if count > 1), reverse=True)
    if not times:
        st.info("当前没有两版扩域预报共同覆盖的时刻。")
        return
    time = selected_box("先选择想查看的预报时刻", times, "expanded_comparison_time", format_func=time_label)
    cycles = [cycle for cycle in sorted(by_cycle) if time in windows[cycle]]
    a, b = st.columns(2)
    with a:
        old = selected_box("选择上版预报的起报时间", cycles[:-1], "expanded_comparison_old", -1,
                           format_func=lambda cycle: by_cycle[cycle].label)
    with b:
        new = selected_box("选择新版预报的起报时间", cycles[cycles.index(old)+1:],
                           "expanded_comparison_new", -1, format_func=lambda cycle: by_cycle[cycle].label)
    frames = []
    for cycle in (old, new):
        entry = by_cycle[cycle]
        data, cid = entry.reader(), entry.context_id
        index = data.map_axes(cid)["valid_time"].index(time)
        frames.append((data, cid, index, data.frame(cid, index)))
    old_frame, new_frame = (item[3] for item in frames)
    old_fields, new_fields = (ds.assign_coords(longitude=ds.longitude % 360)
                              for ds in (old_frame["fields"], new_frame["fields"]))
    common_old, common_new = xr.align(old_fields, new_fields, join="inner", copy=False)
    covered = _coverage(common_old) & _coverage(common_new)
    field = st.radio("地图变量", list(FIELDS), horizontal=True, key="expanded_comparison_field")
    data, cid, index, _ = frames[1]
    payload = build_payload(data, cid, index, field)
    payload.update(comparison_mode=True, old_cycle_id=old, new_cycle_id=new, handoff_run_id=data.run_id,
                   comparison_footprint=old_frame["current_geometry"], case_label="扩域预报更新对比",
                   subtitle=f"{time_label(time)} · {cycle_label(old)} → {cycle_label(new)}",
                   legend_note=f"底色使用新版{field}。", view_bounds=payload["bounds"])
    payload.pop("interaction")
    payload["payload_identity"] += ":" + by_cycle[old].manifest_sha256
    selection = st.session_state.setdefault(COMPARISON_SELECTION, {})
    view = (old, new, time, field, by_cycle[old].manifest_sha256, by_cycle[new].manifest_sha256)
    if selection.get("view") != view:
        selection.update(view=view, view_id=uuid4().hex, request_id=None, message=None)
    request = st.session_state.get(forecast_map_key(payload))
    if (isinstance(request, dict) and request.get("action") == "select_comparison_point"
            and request.get("view_id") == selection["view_id"]
            and isinstance(request.get("request_id"), str) and 0 < len(request["request_id"]) <= 128
            and request["request_id"] != selection["request_id"]):
        selection["request_id"] = request["request_id"]
        clicked = _clicked_comparison_point(common_old, covered, request.get("latitude"), request.get("longitude"))
        selection["message"] = None if clicked is not None else "此处不在两版预报的共同格点覆盖内，请在地图上另选一处。"
        if clicked is not None:
            selection["point"] = clicked

    point = selection.get("point")
    if point is None:
        point = _default_comparison_point(common_old, common_new, covered)
    if point is not None:
        lat, lon = point
        display_lon = (lon + 180) % 360 - 180
        coordinates = f"{abs(lat):g}°{'S' if lat < 0 else 'N'}，{abs(display_lon):g}°{'W' if display_lon < 0 else 'E'}"
        payload["targets"] = collection([feature({"type": "Point", "coordinates": [display_lon, lat]},
                                                  label=f"对比格点 · {coordinates}")])
    payload["comparison_selection"] = {key: selection[key] for key in ("view_id", "request_id", "message")}
    st.caption("点击地图选择对比格点。两版均取同一有效时刻、同一原始格点的风浪值。")
    render_forecast_map(payload)
    if selection["message"]:
        st.info(selection["message"])
    if point is None:
        st.info("当前两版没有可用于默认点对比的共同风浪资料。")
    else:
        st.caption(f"对比格点 · {coordinates}")

    snapshots = []
    for cycle, fields, (reader, context_id, frame_index, _) in zip((old, new), (old_fields, new_fields), frames):
        wind, wave, covered_at_point = _sample_comparison_point(fields, point)
        snapshots.append({"cycle_id": cycle, "time": time, "lead_hours": reader.context(context_id)["lead_hours"][frame_index],
                          "wind": wind, "wave": wave, "covered": covered_at_point})
    if point is not None and not all(row["covered"] for row in snapshots):
        st.info("当前选点超出至少一版预报的格点覆盖，可在地图上另选一处。")
    st.dataframe(point_rows(*snapshots), hide_index=True, width="stretch")
    if any(not frame["fields"].analysis_valid.values.any() for frame in (old_frame, new_frame)):
        st.info("至少一版在所选时刻缺少共同分析支持，空白轮廓不能用于判断事件变化。")

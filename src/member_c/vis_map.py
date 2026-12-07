"""VIS-02 map payload and server-validated selection; scientific results stay in B."""
from __future__ import annotations
import base64
import gzip
import hashlib
import json
import math
from datetime import datetime
from io import BytesIO
from time import perf_counter
from pathlib import Path
import uuid
import numpy as np
import streamlit as st
import streamlit.components.v1 as components
from shapely import union_all
from shapely.geometry import mapping, shape
from src.member_b.vis_event_series import regional_rows
from src.member_c.vis_reader import DEFAULT_ENTRY, POINTER_SCHEMA, VisData, ROOT
from src.member_c.satellite_map import collection, feature, rectangle
from src.member_c.map_style import FIELDS, PALETTE, PEAK_COLORS
from src.member_c.vis_export import build_point_export, build_process_export, download_link

EXPANDED_BOUNDS = [100.0, 0.0, 180.0, 60.0]
_component=components.declare_component("vis_map",path=str(ROOT/"assets/map"))
CONTEXT_KEYS=("session_id","dataset_version","manifest_sha256","case_id","cycle_id","frame_index","valid_time")
VIEWPORT_DETAIL_LIMITS = {"max_cells": 12_000, "max_samples": 1_500_000}
NATIVE_COLOR_STEPS = 4094
NATIVE_OUTSIDE = 0xFFFE
NATIVE_MISSING = 0xFFFF
NATIVE_NO_ANALYSIS = 0x8000

def event_frame(rows, peaks, current):
    """Keep a member frame, otherwise open an actual peak/member frame."""
    active = {row["frame_index"] for row in rows if row["event_status"] == "active"}
    if current in active:
        return current
    for name in ("wave_peak", "wind_peak"):
        for occurrence in peaks.get(name, {}).get("occurrences", []):
            if occurrence["frame_index"] in active:
                return occurrence["frame_index"]
    return min(active) if active else current


def event_time_label(sources):
    """Display the published first/last samples without implying gap filling."""
    start = min(row["start_utc"] for row in sources)
    end = max(row["end_utc"] for row in sources)
    first, last = (datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (start, end))
    hours = (last - first).total_seconds() / 3600
    return f"{first:%m-%d %H:%M} → {last:%m-%d %H:%M} UTC · 跨度 {hours:g} h"


@st.cache_data(max_entries=32, show_spinner=False)
def event_navigation_catalog(path, sha, cid):
    """Use the complete published ordering, never the visible/filtered objects."""
    data = _reader(path, sha)
    events = {row["event_id"]: row for row in data.events(cid)}
    result = {}
    for number, (eid, summary) in enumerate(data.summary(cid)["events"].items(), 1):
        sources = events[eid]["source_events"]
        result[eid] = {
            "id": eid, "number": number, "short_label": f"风浪事件 {number}",
            "time_label": event_time_label(sources),
            "start_utc": min(row["start_utc"] for row in sources),
            "end_utc": max(row["end_utc"] for row in sources),
            "wind_peak_ms": summary["wind_peak"]["value"],
            "wave_peak_m": summary["wave_peak"]["value"],
        }
    return result


def queue_event_selection(event_key, event_id, index):
    """Defer widget changes until before the native selector is created again."""
    st.session_state[event_key + "_pending"] = (event_id, index)
    st.rerun()


def apply_pending_event_selection(data, cid, event_key, frame_key):
    pending = st.session_state.pop(event_key + "_pending", None)
    if pending is None:
        return
    event_id, index = pending
    events = data.summary(cid)["events"]
    if event_id not in events or type(index) is not int or not 0 <= index < len(data.map_axes(cid)["valid_time"]):
        return
    st.session_state[event_key] = event_id
    st.session_state[frame_key] = event_frame(data.event_process(cid, event_id)["rows"], events[event_id], index)


def component_key(data,context_id):
    display_version = ':native-overview-v1' if data.context(context_id)['spatial_domain'].get('longitude_wrap_center') is not None else ''
    return "vis_map_"+hashlib.sha256((data.run_id+":"+data.manifest_sha256+":"+context_id+display_version).encode()).hexdigest()[:24]

@st.cache_resource(max_entries=12)
def _reader(path,sha):
    return VisData(path,expected_manifest_sha256=sha)

def session_data():
    key = "vis_map_binding"
    binding = st.session_state.get(key)
    try:
        latest = json.loads((ROOT / DEFAULT_ENTRY).read_text(encoding="utf-8"))
        if latest["schema_version"] != POINTER_SCHEMA or latest["status"] != "verified":
            raise ValueError("VIS 发布指针未通过核验")
        candidate = (latest["manifest_path"], latest["manifest_sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        if binding is None:
            raise
        st.warning("过程资料发布指针暂不可读，继续使用当前版本。")
        return _reader(*binding)
    if binding is None or binding != candidate:
        if binding is not None:
            st.info("已有新的过程资料可用；当前回放仍保留原版本。")
            if not st.button("切换到新过程资料", key="vis_map_adopt_new"):
                return _reader(*binding)
        try:
            data = _reader(*candidate)
            if data.run_id != latest["run_id"]:
                raise ValueError("VIS 发布指针与清单身份不一致")
            data.contexts()
        except (OSError, ValueError, KeyError, TypeError):
            if binding is None:
                raise
            st.warning("新过程资料校验失败，继续使用当前版本。")
            return _reader(*binding)
        st.session_state[key] = candidate
        return data
    return _reader(*binding)

def interaction(data,cid,index,state):
    ctx=data.context(cid);axes=data.map_axes(cid)
    return dict(session_id=state.setdefault("session_id",uuid.uuid4().hex),
                dataset_version=data.run_id,manifest_sha256=data.manifest_sha256,
                case_id=ctx["case_id"],cycle_id=ctx["cycle_id"],frame_index=index,
                valid_time=axes["valid_time"][index],request_sequence=state.get("sequence",0))

def handle_selection(data,cid,current,request,state):
    if not isinstance(request,dict) or request.get("action")!="select_point":
        return None
    if type(request.get("frame_index")) is not int:return None
    if any(request.get(k)!=current[k] for k in CONTEXT_KEYS):return None
    rid=request.get("request_id")
    prefix=current["session_id"]+":"
    if not isinstance(rid,str) or not rid.startswith(prefix):return None
    suffix=rid[len(prefix):]
    if not suffix.isdigit() or len(suffix)>15:return None
    sequence=int(suffix)
    if sequence<=state.get("sequence",0):return None
    lon,lat=request.get("click_longitude"),request.get("click_latitude")
    if isinstance(lon,bool) or isinstance(lat,bool) or not isinstance(lon,(int,float)) or not isinstance(lat,(int,float)) or not math.isfinite(lon) or not math.isfinite(lat):return None
    selection=data.select_point(cid,lon,lat)
    for key in ("grid_latitude_index","grid_longitude_index"):
        supplied=request.get(key)
        if supplied is not None and (isinstance(supplied,bool) or not isinstance(supplied,int)):return None
        if supplied!=selection[key]:return None
    response={**current,**selection,"request_id":rid,
              "published_diagnostic_locator":None if selection["status"]!="selected" else
              {"context_id":cid,"point_key":f'{selection["grid_latitude_index"]}:{selection["grid_longitude_index"]}'}}
    state["sequence"]=sequence
    state["response"]=response
    if selection["status"]=="selected":
        state["selection"]=selection
        state["selection_time"]=current["valid_time"]
    return response

def wind_vectors(frame, axes, stride=1):
    """Display only the valid wind vectors in this published frame."""
    names = ("wind_valid", "u10", "v10", "u10_speed", "wind_to_deg", "wind_from_deg")
    valid, u, v, speed, to, origin = (frame[name].values for name in names)
    usable = (valid == 1) & (speed > 0)
    for values in (u, v, speed, to, origin):
        usable &= np.isfinite(values)
    usable &= (u != 0) | (v != 0)
    features = []
    for display_y, display_x in zip(*np.nonzero(usable[::stride, ::stride])):
        y, x = display_y * stride, display_x * stride
        spacing = 4 if display_y % 4 == display_x % 4 == 0 else 2 if display_y % 2 == display_x % 2 == 0 else 1
        features.append(feature(
            {"type": "Point", "coordinates": [axes["longitude"][x], axes["latitude"][y]]},
            speed=float(speed[y, x]), to_deg=float(to[y, x]),
            from_deg=float(origin[y, x]), spacing=spacing,
        ))
    return collection(features)


def native_color_samples(frame, field):
    """Pack display colors and masks, keeping uncovered cells transparent."""
    variable, valid, _, cap = FIELDS[field]
    values = frame[variable].values
    covered = frame["domain_covered"].values == 1 if "domain_covered" in frame else np.ones(values.shape, dtype=bool)
    usable = covered & (frame[valid].values == 1) & np.isfinite(values)
    encoded = np.full(values.shape, NATIVE_MISSING, dtype="<u2")
    encoded[~covered] = NATIVE_OUTSIDE
    colors = np.rint(np.clip(values[usable] / cap, 0, 1) * NATIVE_COLOR_STEPS).astype("<u2")
    colors[frame.analysis_valid.values[usable] != 1] |= NATIVE_NO_ANALYSIS
    encoded[usable] = colors
    return encoded


def compressed_wire(chunks):
    output = BytesIO()
    with gzip.GzipFile(fileobj=output, mode="wb", compresslevel=1, mtime=0) as stream:
        for chunk in chunks:
            stream.write(chunk)
    return base64.b64encode(output.getbuffer()).decode("ascii")


@st.cache_data(max_entries=48, show_spinner=False)
def map_frame_layers(path, sha, cid, index, field):
    data = _reader(path, sha)
    frame=data.frame(cid,index);ctx=data.context(cid);axes=data.map_axes(cid)
    ds=frame["fields"];variable,valid,unit,zmax=FIELDS[field]
    physical_only = ctx.get("diagnostic_scope") == "physical_only"
    bounds = ctx["spatial_domain"]["bounds"]
    wrap_center = ctx["spatial_domain"].get("longitude_wrap_center")
    stride = 4 if wrap_center is not None else 1
    half_step = .25 * stride
    cells=[];missing=[];unavailable=[]
    covered = ds.domain_covered.values if "domain_covered" in ds else None
    periodic = ctx["spatial_domain"].get("periodic_longitude")
    for y in range(0, len(axes["latitude"]), stride):
        lat = axes["latitude"][y]
        for x in range(0, len(axes["longitude"]), stride):
            lon = axes["longitude"][x]
            if covered is not None and not covered[y, x]:
                continue
            geom=rectangle(lon-half_step if periodic else max(bounds[0], lon-half_step), max(bounds[1], lat-half_step),
                           min(bounds[2], lon+half_step), min(bounds[3], lat+half_step))
            value=float(ds[variable].values[y,x])
            if ds[valid].values[y,x]==1 and np.isfinite(value):
                cells.append(feature(geom,value=value,lat=lat,lon=lon))
                if not physical_only and ds.analysis_valid.values[y,x]!=1:unavailable.append(feature(geom,label="物理量有效，气候共同分析不可用"))
            else:missing.append(feature(geom,label="所选物理量无有效资料"))
    result = dict(time=frame["valid_time_utc"], cells=collection(cells), missing=collection(missing),
                unavailable=collection(unavailable), wind_vectors=wind_vectors(ds, axes, stride),
                clipped_cell_count=int(np.count_nonzero((ds[valid].values == 1) & (ds[variable].values > zmax))),
                current=frame["current_track"], footprint=frame["current_geometry"])
    if stride > 1:
        result["native_overview_wire"] = compressed_wire((native_color_samples(ds, field).tobytes(),))
    return result


@st.cache_data(max_entries=24, show_spinner=False)
def window_track(path, sha, cid):
    return _reader(path, sha).map_evidence(cid)["track"]


def build_payload(data,cid,index,field,event_id=None,source_event_id=None,state=None):
    state=state if state is not None else {}
    path, sha = data.manifest_path, data.manifest_sha256
    ctx=data.context(cid);axes=data.map_axes(cid)
    _,_,unit,zmax=FIELDS[field]
    physical_only = ctx.get("diagnostic_scope") == "physical_only"
    bounds = ctx["spatial_domain"]["bounds"]
    wrap_center = ctx["spatial_domain"].get("longitude_wrap_center")
    stride = 4 if wrap_center is not None else 1
    layers = map_frame_layers(path, sha, cid, index, field)
    current_objects=layers["footprint"]["features"]
    if event_id is not None:current_objects=[f for f in current_objects if f["properties"]["event_id"]==event_id]
    layers["footprint"] = collection(current_objects)
    peaks=[]
    summary=data.summary(cid)["events"].get(event_id) if event_id else None
    if summary:
        for name,label in (("wind_peak","全事件风峰"),("wave_peak","全事件浪峰")):
            peak=summary[name]
            for occurrence in peak["occurrences"]:
                peaks.append(feature({"type":"Point","coordinates":[occurrence["longitude"],occurrence["latitude"]]},
                    label=label,color=PEAK_COLORS[name],peak_key=name,value=peak["value"],unit=peak["unit"],time_utc=occurrence["valid_time_utc"]))
    grid = {"latitude": axes["latitude"], "longitude": axes["longitude"], "bounds": bounds}
    coverage = ctx['spatial_domain'].get('coverage')
    if coverage:
        grid['coverage_tiles'] = coverage['tiles_nwse']
        if coverage.get('coverage_note'):
            grid['coverage_note'] = coverage['coverage_note']
        elif coverage.get('periodic_longitude'):
            grid['coverage_note'] = ('60°S–60°N 全部经度；南北 60°以外未覆盖'
                                     if coverage['covered_grid_cells'] == coverage['bounding_grid_cells'] else
                                     '0–60°N 全球经度；0–60°S 仅 20–280°E；南北 60°以外未覆盖')
    if wrap_center is not None:
        grid.update(longitude_wrap_center=wrap_center, display_stride=stride, native_overview=True,
                    periodic_longitude=bool(ctx["spatial_domain"].get("periodic_longitude")),
                    wind_display_stride=stride if ctx["spatial_domain"].get("periodic_longitude") else 1)
    display_note = "原始 0.5° 格点。"
    response=state.get("response")
    if response and any(response.get(k)!=interaction(data,cid,index,state)[k] for k in CONTEXT_KEYS):response=None
    selected=state.get("selection")
    # Selection itself is stable across frames; acknowledgement stays request-bound.
    selected_features=[] if selected is None else [feature({"type":"Point","coordinates":[selected["sample_coordinates"]["longitude"],selected["sample_coordinates"]["latitude"]]},label="实际取值格点")]
    selected_wind = None
    if selected is not None:
        y, x = (selected[key] for key in ("grid_latitude_index", "grid_longitude_index"))
        row = point_diagnostic(path, sha, cid, y, x)["rows"][index]
        if row["u10_speed"] is not None:
            selected_wind = {"speed": row["u10_speed"], "from_deg": row["wind_from_deg"]}
    return dict(**layers,mode=ctx["mode"],dataset_version=data.run_id,manifest_sha256=data.manifest_sha256,context_id=cid,
        cycle_id=ctx["cycle_id"],case=ctx["case_id"],case_label=ctx["case_id"],event=source_event_id or event_id,
        event_catalog=event_navigation_catalog(path,sha,cid),event_navigation_enabled=False,
        field=field,unit=unit,zmax=zmax,bounds=bounds,palette=PALETTE,
        subtitle=f'{layers["time"]} · 完整案例窗 · '+("固定归档预报" if ctx["mode"]=="forecast" else "历史资料"),
        legend_note=display_note + (" 本窗共同 P95 不可用。" if physical_only else ""),
        selected_wind=selected_wind,study=collection([feature(rectangle(*bounds))]),
        track=window_track(path,sha,cid),peaks=collection(peaks),centers=collection([]),
        targets=collection([]),selected_grid=collection(selected_features),
        interaction=interaction(data,cid,index,state),
        grid=grid, diagnostic_scope=ctx.get("diagnostic_scope"),
        view_bounds=bounds if ctx["spatial_domain"].get("periodic_longitude") else (bounds if wrap_center is not None else EXPANDED_BOUNDS) if ctx["mode"] == "history" else None,
        selection_response=response,status_note="点击任意位置选取原始格点；本地底图无需外网。",
        payload_identity=f'{component_key(data,cid)}:{index}:{field}:{event_id}')

@st.cache_data(max_entries=32, show_spinner=False)
def process_diagnostic(path, sha, cid, event_id):
    data = _reader(path, sha)
    context = data.context(cid)
    regional = regional_rows(data.regional(cid))
    summary = data.summary(cid)
    return {
        "times": [row["valid_time_utc"] for row in regional],
        "process": {
            "domain": summary["domain"],
            "event": summary["events"].get(event_id),
            "event_count": len(summary["events"]),
            "diagnostic_scope": context.get("diagnostic_scope"),
            "rows": [{k: v for k, v in row.items() if k not in ("wind_peak", "wave_peak")} for row in regional],
            "event_series": data.event_process(cid, event_id) if event_id is not None else None,
        },
        "wind_peak": [row["wind_peak"]["value"] for row in regional],
        "wave_peak": [row["wave_peak"]["value"] for row in regional],
    }


@st.cache_data(max_entries=64, show_spinner=False)
def process_downloads(path, sha, cid, event_id):
    data = _reader(path, sha)
    context = data.context(cid)
    stem = f'{cid}_{data.run_id[:12]}'
    region = process_diagnostic(path, sha, cid, None)
    downloads = {"region": download_link("下载资料覆盖区过程", stem + "_region.zip",
                                          build_process_export(context, region, None))}
    if event_id is not None:
        event = process_diagnostic(path, sha, cid, event_id)
        downloads["event"] = download_link("下载所选事件与区域过程", f'{stem}_{event_id[:12]}_process.zip',
                                           build_process_export(context, event, event_id))
    return downloads


@st.cache_data(max_entries=128, show_spinner=False)
def point_download(path, sha, cid, selection, selection_time):
    y, x = (selection[key] for key in ("grid_latitude_index", "grid_longitude_index"))
    point = point_diagnostic(path, sha, cid, y, x)
    name = f'{cid}_{y}-{x}_{point["version"][:12]}.zip'
    content = build_point_export(_reader(path, sha).context(cid), point, selection, selection_time)
    return download_link("下载所选点资料包", name, content)


@st.cache_data(max_entries=12, show_spinner=False)
def replay_fields_wire(path, sha, cid):
    data = _reader(path, sha)
    started = perf_counter()
    fields = data.replay_fields(cid)
    read_ms = (perf_counter() - started) * 1000
    stride = 4 if data.context(cid)["spatial_domain"].get("longitude_wrap_center") is not None else 1
    # Keep the display samples exact. Dense wind glyphs use single precision for
    # screen geometry; point values and diagnostics are read from the publication.
    sampled = fields.isel(latitude=slice(None, None, stride), longitude=slice(None, None, stride))
    wind_fields = sampled if data.context(cid)["spatial_domain"].get("periodic_longitude") else fields
    wind = wind_fields.u10_speed.where(wind_fields.wind_valid == 1).values
    direction = wind_fields.wind_to_deg.where((wind_fields.wind_valid == 1) & (wind_fields.u10_speed > 0)).values
    columns = (
        sampled.u10_speed.where(sampled.wind_valid == 1).values.astype('<f8'),
        sampled.hs.where(sampled.wave_valid == 1).values.astype('<f8'),
        wind.astype('<f4'), direction.astype('<f4'), sampled.analysis_valid.values.astype('u1'),
    )
    def chunks():
        yield from (column.tobytes() for column in columns)
        if stride > 1:
            if sum(column.nbytes for column in columns) % 2:
                yield b"\0"
            for index in range(fields.sizes["valid_time"]):
                frame = fields.isel(valid_time=index)
                for field in FIELDS:
                    yield native_color_samples(frame, field).tobytes()

    clipped = {field: np.count_nonzero((fields[valid].values == 1) & (fields[variable].values > cap),
                                      axis=(1, 2)).tolist()
               for field, (variable, valid, _, cap) in FIELDS.items()}
    encoded = compressed_wire(chunks())
    return {"wire": encoded, "clipped": clipped, "read_ms": read_ms,
            "build_ms": (perf_counter() - started) * 1000}


@st.cache_data(max_entries=8, show_spinner=False)
def viewport_detail_wire(path, sha, cid, rows, columns):
    fields = _reader(path, sha).viewport_fields(cid, rows, columns)
    speed = fields.u10_speed.where(fields.wind_valid == 1).values
    waves = fields.hs.where(fields.wave_valid == 1).values
    directions = fields.wind_to_deg.where((fields.wind_valid == 1) & (fields.u10_speed > 0)).values
    coverage = (fields.domain_covered.values.astype('u1') if 'domain_covered' in fields
                else np.ones(speed.shape[1:], dtype='u1'))
    buffers = (speed.astype('<f8'), waves.astype('<f8'), directions.astype('<f4'),
               fields.analysis_valid.values.astype('u1'), coverage)
    raw = b''.join(buffer.tobytes() for buffer in buffers)
    return base64.b64encode(gzip.compress(raw, compresslevel=1, mtime=0)).decode('ascii')


def _viewport_interval(interval, size):
    return (isinstance(interval, list) and len(interval) == 2
            and all(type(value) is int for value in interval)
            and 0 <= interval[0] < interval[1] <= size)


def handle_viewport_detail(data, cid, current, request):
    """Validate the sampled frame and return only data for a bounded window."""
    if any(key not in request or request[key] != current[key] for key in CONTEXT_KEYS):
        return None
    axes = data.map_axes(cid)
    window = request.get("detail_window")
    rows = window.get("rows") if isinstance(window, dict) else None
    columns = window.get("columns") if isinstance(window, dict) else None
    response = {"request_id": request["detail_request_id"], "window": None, "context": current,
                "frame_count": len(axes["valid_time"])}
    if (not _viewport_interval(rows, len(axes["latitude"]))
            or not isinstance(columns, list) or not 1 <= len(columns) <= 2
            or not all(_viewport_interval(interval, len(axes["longitude"])) for interval in columns)):
        return {**response, "error": "invalid-window"}
    response["window"] = {"rows": rows, "columns": columns}
    if len(columns) == 2 and max(columns[0][0], columns[1][0]) < min(columns[0][1], columns[1][1]):
        return {**response, "error": "overlapping-columns"}
    cells = (rows[1] - rows[0]) * sum(stop - start for start, stop in columns)
    if cells > VIEWPORT_DETAIL_LIMITS["max_cells"] or cells * response["frame_count"] > VIEWPORT_DETAIL_LIMITS["max_samples"]:
        return {**response, "error": "window-too-large"}
    try:
        response["wire"] = viewport_detail_wire(data.manifest_path, data.manifest_sha256, cid,
                                                tuple(rows), tuple(map(tuple, columns)))
    except (OSError, ValueError, KeyError):
        response["error"] = "detail-unavailable"
    return response


@st.cache_data(max_entries=32, show_spinner=False)
def replay_bundle(path, sha, cid, event_id):
    data = _reader(path, sha)
    evidence = data.map_evidence(cid)
    objects = {}
    tracks = {}
    for item in evidence["objects"]["features"]:
        props = item["properties"]
        if event_id is None or props["event_id"] == event_id:
            objects.setdefault(props["valid_time_utc"], []).append(item)
    for item in evidence["track"]["features"]:
        if item["geometry"]["type"] == "Point":
            tracks.setdefault(item["properties"]["valid_time_utc"], []).append(item)
    geometries = [shape(item["geometry"]) for items in objects.values() for item in items]
    cumulative = collection([feature(mapping(union_all(geometries)))]) if geometries else collection([])

    context = data.context(cid)
    return {
        **process_diagnostic(path, sha, cid, event_id),
        "init_time": context["init_time"],
        "lead_hours": context["lead_hours"],
        "objects": objects, "tracks": tracks,
        "cumulative": cumulative,
    }


@st.cache_data(max_entries=256, show_spinner=False)
def point_diagnostic(path, sha, cid, y, x):
    data = _reader(path, sha)
    point = data.point(cid, y, x)
    fields = ("valid_time_utc", "wind_valid", "wave_valid", "u10_speed", "hs",
              "wind_threshold_ms", "hs_threshold_m", "wind_from_deg",
              "analysis_valid", "compound_state", "regional_event_ids")
    rows = []
    for source in point["series"]:
        row = {name: source[name] for name in fields}
        if row["wind_valid"] != 1:
            row["u10_speed"] = row["wind_from_deg"] = None
        if row["wave_valid"] != 1:
            row["hs"] = None
        for name, valid in (("wind_threshold_ms", "wind_threshold_valid"), ("hs_threshold_m", "wave_threshold_valid")):
            if source[valid] != 1:
                row[name] = None
        if row["analysis_valid"] != 1 and not row["regional_event_ids"]:
            row["regional_event_ids"] = None
        rows.append(row)
    statistics = point["statistics"]
    if not statistics["n_analysis_valid"]:
        statistics["compound_count"] = None
    return {
        "rows": rows,
        "statistics": statistics,
        "version": data.run_id,
        "manifest_sha256": sha,
        "context_id": cid,
        "grid": [y, x],
    }


@st.fragment
def render_map(data,cid,index,field,event_id=None,source_event_id=None,on_frame=None,
               association=None, point_export=False, source_label=None,
               toolbar=None, on_control=None, on_point=None, instance=None, carry_point=None, on_event=None,
               *, compact_disclosures=False):
    key=component_key(data,cid) + (f"_home_{instance}" if instance is not None else "")
    state=st.session_state.setdefault(key+"_state",{})
    if carry_point is not None and "selection" not in state and "carry_status" not in state:
        selected = data.select_point(cid, *carry_point)
        state["carry_status"] = selected["status"]
        if selected["status"] == "selected":
            state["selection"] = selected
    # Streamlit applies component widget state before the script reruns. Consume it
    # before sending the next payload so the acknowledgement needs only one render.
    request=st.session_state.get(key)
    request_context=interaction(data,cid,index,state)
    requested_index=request.get("frame_index") if isinstance(request,dict) else None
    valid_replay_index=(on_frame is not None and type(requested_index) is int
                        and 0<=requested_index<len(data.map_axes(cid)["valid_time"]))
    if valid_replay_index:
        request_context=interaction(data,cid,requested_index,state)
    detail_request_id = request.get("detail_request_id") if isinstance(request, dict) else None
    if (valid_replay_index and request.get("action") == "load_viewport_detail"
            and isinstance(detail_request_id, str) and 0 < len(detail_request_id) <= 128
            and detail_request_id != state.get("viewport_detail_request_id")
            and data.context(cid)["spatial_domain"].get("longitude_wrap_center") is not None):
        detail = handle_viewport_detail(data, cid, request_context, request)
        if detail is not None:
            state["viewport_detail_request_id"] = detail_request_id
            payload = {"viewport_detail_only": True, "viewport_detail": detail}
            _component(payload=payload, key=key, default=None)
            return payload
    response=handle_selection(data,cid,request_context,request,state)
    if response is not None and on_point is not None and response["status"] == "selected":
        on_point(response["click_coordinates"])
    if response is not None and on_frame is not None:
        index=request_context["frame_index"]
        on_frame(index)
    if (valid_replay_index and request.get("action") in ("replay_seek", "map_control")
            and request.get("event")== (source_event_id or event_id)
            and (request["action"] == "replay_seek" or request.get("field")==field)
            and all(k in request and request[k]==request_context[k] for k in CONTEXT_KEYS)):
        sequence=request.get("sequence")
        if type(sequence) is int and state.get("sequence",0)<sequence:
            state["sequence"]=sequence
            if request["action"] == "replay_seek":
                index=requested_index
                on_frame(index)
            elif on_control is not None:
                on_control(request.get("control"), request.get("value"), requested_index)
            elif (on_event is not None and request.get("control") == "event"
                  and isinstance(request.get("value"), str)
                  and request.get("value") in data.summary(cid)["events"]):
                on_event(request["value"], requested_index)
    started = perf_counter()
    payload=build_payload(data,cid,index,field,event_id,source_event_id,state)
    payload["event_navigation_enabled"] = bool(on_control or on_event)
    frame_built = perf_counter()
    if compact_disclosures:
        payload["compact_disclosures"] = True
    if source_label:
        payload["subtitle"] = f"{payload['time']} · {source_label}"
    if toolbar is not None:
        payload["toolbar"] = toolbar
        for row in toolbar.get("events", []):
            if row.get("id") in payload["event_catalog"]:
                payload["event_catalog"][row["id"]].update(
                    {name: row[name] for name in ("number", "short_label", "time_label") if name in row})
        payload["view_bounds"] = payload["bounds"]
        payload["case_label"] = toolbar["title"]
        if state.get("carry_status") == "out_of_domain" and state.get("selection") is None:
            payload["carry_note"] = "上一个选点超出当前资料覆盖范围。"
    if association is not None:
        from src.member_c.association_view import map_layers, presentation
        payload.update(map_layers(association, payload['time']))
        shown = presentation(association)
        payload['status_note'] = shown['mode']+'：'+shown['conclusion']+' 路径为关联 v2 节点证据。'
        payload['payload_identity'] += ':'+association.get('association_run_id', 'unavailable')+':'+association['availability_mode']
    path, sha = data.manifest_path, data.manifest_sha256
    expanded = payload["grid"].get("longitude_wrap_center") is not None
    pack_started = perf_counter()
    fields = None
    if on_frame is not None:
        payload["replay"] = replay_bundle(path, sha, cid, event_id)
        if payload["grid"].get("display_stride", 1) > 1:
            payload["viewport_detail_limits"] = VIEWPORT_DETAIL_LIMITS
        wire_id = component_key(data,cid)
        payload["replay_fields_id"] = wire_id
        load_requested = (valid_replay_index and request.get("action") == "load_replay_fields"
                          and request.get("replay_fields_id") == wire_id
                          and type(request.get("request_id")) is int
                          and request["request_id"] != state.get("replay_loaded_request")
                          and all(request.get(k) == request_context[k] for k in CONTEXT_KEYS))
        has_wire = (isinstance(request, dict) and request.get("replay_fields_id") == wire_id
                    and request.get("session_id") == request_context["session_id"])
        current_control = (valid_replay_index and request.get("action") == "map_control"
                           and all(request.get(k) == request_context[k] for k in CONTEXT_KEYS))
        if load_requested or (not has_wire and (not expanded or current_control)):
            # Large windows send the first native frame before the playback bundle.
            fields = replay_fields_wire(path, sha, cid)
            if load_requested:
                state["replay_loaded_request"] = request["request_id"]
            payload["replay"]["clipped"] = fields["clipped"]
            payload["replay_fields_wire"] = fields["wire"]
    elif expanded:
        payload["diagnostic_process"] = process_diagnostic(path, sha, cid, event_id)
    pack_ended = perf_counter()
    if on_frame is not None or expanded:
        payload["process_downloads"] = process_downloads(path, sha, cid, event_id)
    selected = state.get("selection")
    if selected is not None and (on_frame is not None or point_export):
        payload["point_diagnostic"] = point_diagnostic(
            path, sha, cid, selected["grid_latitude_index"], selected["grid_longitude_index"])
        payload["point_selection"] = selected
        payload["point_download"] = point_download(path, sha, cid, selected, state.get("selection_time"))
    payload["timing"] = {"frame_payload_ms": (frame_built-started)*1000,
                         "replay_pack_ms": (pack_ended-pack_started)*1000,
                         "diagnostic_ms": (perf_counter()-pack_ended)*1000,
                         "wire_bytes": len(payload.get("replay_fields_wire", ""))}
    if fields is not None:
        payload["timing"].update(fields_cached_build_ms=fields["build_ms"], fields_cached_read_ms=fields["read_ms"])
    _component(payload=payload, key=key, default=None)
    if selected and not payload.get("point_diagnostic"):
        pos=state["selection"]["sample_coordinates"]
        click=state["selection"]["click_coordinates"]
        st.caption(f'点击坐标：{abs(click["latitude"]):.4f}°{"S" if click["latitude"] < 0 else "N"}，{click["longitude"]:.4f}°E；实际取值格点：{abs(pos["latitude"]):g}°{"S" if pos["latitude"] < 0 else "N"}，{pos["longitude"]:g}°E；与点击位置相距 {state["selection"]["selection_distance_km"]:.2f} km。')
        if on_frame is None:
            wind = payload["selected_wind"]
            if wind is None:
                st.caption("当前格点风向缺测。")
            elif wind["from_deg"] is None:
                st.caption("当前格点为静风，风向不适用。")
            else:
                st.caption(f'当前格点风速 {wind["speed"]:.2f} m/s · 气象来向 {wind["from_deg"]:.1f}°')
    return payload

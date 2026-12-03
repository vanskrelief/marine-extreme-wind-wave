"""Export the pinned point and process values used by the VIS map."""
import csv
from base64 import b64encode
from html import escape
from io import BytesIO, StringIO
import json
from zipfile import ZIP_DEFLATED, ZipFile

POINT_UNITS = {"u10_speed": "m/s", "wind_threshold_ms": "m/s", "hs": "m", "hs_threshold_m": "m",
               "wind_from_deg": "degrees", "latitude": "degrees_north", "longitude": "degrees_east",
               "lead_hours": "h", "valid_time_utc": "UTC"}


def download_link(label, name, content):
    return {"label": label, "name": name, "url": "data:application/zip;base64," + b64encode(content).decode("ascii")}


def _csv(rows):
    buffer = StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


def point_figure(context, point):
    """Standalone Chinese SVG with exact published samples and gaps."""
    rows, stats = point["rows"], point["statistics"]
    left, right = 72, 926

    def x(index):
        return left + (right - left) * index / max(1, len(rows) - 1)

    def label(x_pos, y_pos, value, size=14):
        return f'<text x="{x_pos}" y="{y_pos}" font-size="{size}">{escape(str(value))}</text>'

    mode = "归档预报" if context["mode"] == "forecast" else "历史资料"
    start, end = rows[0]["valid_time_utc"], rows[-1]["valid_time_utc"]
    header = f'{mode} · {context["case_id"]} · {stats["latitude"]:g}°N, {stats["longitude"]:g}°E'
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="960" height="580" viewBox="0 0 960 580">',
        '<rect width="960" height="580" fill="white"/>',
        '<g font-family="Microsoft YaHei,Noto Sans CJK SC,sans-serif" fill="#152b38">',
        label(36, 33, header, 21),
        label(36, 57, f'{start} 至 {end} · UTC'),
        label(36, 79, '实线 物理量　虚线 UTC 月 P95　圆点 窗口峰值　断线 缺测'),
    ]
    for top, physical, threshold, stat_key, title, color in (
        (110, "u10_speed", "wind_threshold_ms", "wind", "风速 (m/s)", "#a44a13"),
        (323, "hs", "hs_threshold_m", "wave", "有效波高 Hs (m)", "#167080"),
    ):
        bottom = top + 160
        limit = max((row[key] for row in rows for key in (physical, threshold) if row[key] is not None), default=1)
        limit = max(1, limit)

        def y(value):
            return bottom - 150 * value / limit

        parts.append(label(left, top - 12, title, 16))
        for value in (0, limit / 2, limit):
            py = y(value)
            parts.append(f'<line x1="{left}" x2="{right}" y1="{py:.2f}" y2="{py:.2f}" stroke="#d1dce0"/>')
            parts.append(label(23, py + 4, f'{value:.1f}', 12))
        for key in (physical, threshold):
            path = []
            connected = False
            for index, row in enumerate(rows):
                value = row[key]
                if value is None:
                    connected = False
                    continue
                if not connected:
                    parts.append(f'<circle cx="{x(index):.2f}" cy="{y(value):.2f}" r="1.6" fill="{color}"/>')
                path.append(f'{"L" if connected else "M"}{x(index):.2f},{y(value):.2f}')
                connected = True
            dash = ' stroke-dasharray="6 4"' if key == threshold else ''
            parts.append(f'<path d="{" ".join(path)}" fill="none" stroke="{color}" stroke-width="2"{dash}/>')
        for index in stats[stat_key]["peak_frame_indices"]:
            row = rows[index]
            tip = escape(f'{row["valid_time_utc"]} · {row[physical]}')
            parts.append(f'<circle cx="{x(index):.2f}" cy="{y(row[physical]):.2f}" r="4" fill="{color}"><title>{tip}</title></circle>')
    for index in sorted({(len(rows)-1)*i//4 for i in range(5)}):
        parts.append(label(min(x(index), right - 100), 505, rows[index]["valid_time_utc"][5:16].replace("T", " "), 12))
    if context["init_time"]:
        parts.append(label(36, 531, f'起报 {context["init_time"]} · 时效 +{context["lead_hours"][0]} 至 +{context["lead_hours"][-1]} h'))
    parts.append(label(36, 555, f'诊断版本 {point["version"]}', 12))
    parts.append('</g></svg>')
    return "\n".join(parts).encode("utf-8")


def build_point_export(context, point, selection, selection_time=None):
    stats = point["statistics"]
    series = []
    for i, row in enumerate(point["rows"]):
        ids = row["regional_event_ids"]
        series.append({
            "context_id": point["context_id"], "dataset_version": point["version"],
            "manifest_sha256": point["manifest_sha256"],
            "latitude_index": point["grid"][0], "longitude_index": point["grid"][1],
            "latitude": stats["latitude"], "longitude": stats["longitude"],
            "cycle_id": context["cycle_id"], "init_time_utc": context["init_time"],
            "lead_hours": context["lead_hours"][i] if context["lead_hours"] is not None else None,
            "frame_index": i, **row,
            "regional_event_ids": json.dumps(ids, ensure_ascii=False),
        })
    table = []
    for key, value in stats.items():
        if key in ("wind", "wave"):
            for metric, item in value.items():
                table.append({"group": key, "metric": metric, "value": json.dumps(item, ensure_ascii=False)})
        else:
            table.append({"group": "point", "metric": key, "value": json.dumps(value, ensure_ascii=False)})
    evidence = {
        "schema_version": "vis-point-export-1",
        "scope": "selected_original_grid_full_published_window",
        "context": context,
        "selection": selection,
        "selection_time_utc": selection_time,
        "units": POINT_UNITS,
        "statistics": stats,
        "compound_state_codes": ["资料不足", "均未超阈", "仅风超阈", "仅浪超阈", "同时超阈"],
        "missing_values": "空单元格表示缺测或不适用。区域事件归属 null 表示未知，[] 表示无归属。",
    }
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as package:
        package.writestr("point_series.csv", _csv(series))
        package.writestr("point_statistics.csv", _csv(table))
        package.writestr("point_series.svg", point_figure(context, point))
        package.writestr("provenance.json", json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False))
    return buffer.getvalue()


def build_process_export(context, diagnostic, event_id):
    process = diagnostic["process"]
    event_series = process["event_series"]
    rows = []
    leads = context["lead_hours"]
    for i, region in enumerate(process["rows"]):
        event = event_series["rows"][i] if event_series else {}
        row = {
            "frame_index": i, "valid_time_utc": region["valid_time_utc"],
            "lead_hours": leads[i] if leads is not None else None,
            "region_wind_peak_ms": diagnostic["wind_peak"][i],
            "region_wave_peak_m": diagnostic["wave_peak"][i],
            "region_analysis_area_km2": region["analysis_area_km2"],
            "region_analysis_coverage_fraction": region["analysis_coverage_fraction"],
            "region_joint_exceedance_area_km2": region["joint_exceedance_area_km2"],
            "region_joint_exceedance_fraction": region["joint_exceedance_fraction"],
            "region_formal_event_union_area_km2": region["formal_event_union_area_km2"],
            "region_active_event_family_count": region["active_event_family_count"],
        }
        rows.append({**row, **event, "event_id": event_id} if event_series else row)
    evidence = {
        "schema_version": "vis-event-process-export-1" if event_series else "vis-region-process-export-1",
        "scope": "selected_event_and_coverage_region" if event_series else "coverage_region",
        "context": context,
        "event_id": event_id,
        "event_series_source": event_series["source"] if event_series else None,
        "window_peaks": {"region": process["domain"], "selected_event": process["event"]},
        "units": {"area_km2": "km2", "wind_peak_ms": "m/s", "wave_peak_m": "m",
                  "region_wind_peak_ms": "m/s", "region_wave_peak_m": "m",
                  "region_analysis_area_km2": "km2", "region_joint_exceedance_area_km2": "km2",
                  "region_formal_event_union_area_km2": "km2", "region_analysis_coverage_fraction": "1",
                  "region_joint_exceedance_fraction": "1", "region_active_event_family_count": "count",
                  "lead_hours": "h", "valid_time_utc": "UTC"},
        "event_status": {"active": "本时刻有该事件成员", "no_event": "有共同分析支持，本时刻无该事件成员",
                         "insufficient_support": "无共同分析支持"},
        "scope_notes": {
            "region": "物理峰值按变量各自有效格点取值。共同超阈比例为共同超阈面积除以同期共同可分析面积。",
            "selected_event": "只使用该事件当前帧的成员格点。无事件成员时峰值留空，资料不足时面积也留空。",
        },
    }
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as package:
        package.writestr("process_series.csv", _csv(rows))
        package.writestr("provenance.json", json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False))
    return buffer.getvalue()

"""Resolve published analysis windows and their event identities for the UI."""
from dataclasses import dataclass

from src.member_c.vis_reader import VisData

AVAILABLE = "有可分析资料"
PARTIAL = "部分时段资料不足"
PHYSICAL_ONLY = "风浪场可用、阈值资料不足"
NO_SUPPORT = "风浪共同分析资料不足"
ZERO_EVENTS = "分析支持内无已识别事件"
ASSOCIATION_PENDING = "区域事件的台风关联待接入"


def coverage_status(coverage):
    supported = [row["analysis_valid_cells"] > 0 for row in coverage]
    if all(supported) and supported:
        return AVAILABLE
    if any(supported):
        return PARTIAL
    if any(row["joint_valid_cells"] > 0 for row in coverage):
        return PHYSICAL_ONLY
    return NO_SUPPORT


def published_times(context):
    times = tuple(row["valid_time_utc"] for row in context["coverage_by_time"])
    window = context["time_window"]
    if (not times or len(times) != window["sample_count"] or times[0] != window["start_utc"]
            or times[-1] != window["end_utc"] or tuple(sorted(set(times))) != times):
        raise ValueError("已发布阈值覆盖与资料窗时间轴不一致")
    return times


@dataclass(frozen=True)
class AnalysisWindow:
    reader: VisData
    context_id: str
    context: dict
    times: tuple[str, ...]
    events: dict
    status: str


def resolve_window(reader, context_id):
    context = reader.context(context_id)
    times = published_times(context)
    axes = reader.map_axes(context_id)
    if times != tuple(axes["valid_time"]):
        raise ValueError("资料窗时间轴与风浪格点时次不一致")
    lon, lat = axes["longitude"], axes["latitude"]
    if context["spatial_domain"]["center_bounds"] != [min(lon), min(lat), max(lon), max(lat)]:
        raise ValueError("资料窗的覆盖边界与实际格点不一致")
    events = {row["event_id"]: row for row in reader.events(context_id)}
    summary = reader.summary(context_id)["events"]
    if events.keys() != summary.keys():
        raise ValueError("目录事件与窗口峰值的已发布身份不一致")
    return AnalysisWindow(reader, context_id, context, times, {key: events[key] for key in summary},
                          coverage_status(context["coverage_by_time"]))


def history_window(reader, case):
    window = resolve_window(reader, "history-" + case["case_id"])
    if (window.context["source_run_id"] != case["run_id"]
            or window.context["source_files"]["source_run_manifest"]["sha256"] != case["run_manifest_sha256"]
            or window.context["declared_storm_id"] != case["coverage"]["storm_id"]
            or len(window.times) != case["coverage"]["actual_times"]
            or (window.times[0], window.times[-1]) !=
            (case["coverage"]["analysis_start_utc"], case["coverage"]["analysis_end_utc"])):
        raise ValueError("历史案例目录与回放资料窗版本不一致")
    return window


def history_event(window, catalog_id, source_event_id):
    if (window.context["event_identity_mapping"].get(source_event_id) != catalog_id
            or source_event_id not in window.events[catalog_id]["source_event_ids"]):
        raise ValueError("历史目录事件与当前资料窗的来源事件不一致")
    return window.events[catalog_id]

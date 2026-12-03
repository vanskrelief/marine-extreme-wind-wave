"""Display-only projections of the expanded regional event catalog."""

from __future__ import annotations


CASE_NAMES = {
    "BAVI202609": "巴威（2026）", "MUIFA202212": "梅花（2022）",
    "BEBINCA202413": "贝碧嘉（2024）", "GAEMI202403": "格美（2024）",
    "HINNAMNOR202211": "轩岚诺（2022）", "PULASAN202414": "普拉桑（2024）",
    "INFA202106": "烟花（2021）", "NANMADOL202214": "南玛都（2022）",
    "DOKSURI202305": "杜苏芮（2023）", "SHANSHAN202410": "珊珊（2024）",
}

FLAGS = {
    "left_time_censored": "左侧时间截断", "right_time_censored": "右侧时间截断",
    "spatial_boundary_touched": "触及空间边界", "typhoon_association_unknown": "台风关联未知",
    "provisional_track": "暂定路径", "track_fix_gaps": "路径时次缺定位",
    "holdout_development_overlap": "与开发事件重叠",
}


def event_flags(event: dict, cases: dict[str, dict], nonindependent_ids: set[str]) -> list[str]:
    flags = [key for key in ("left_time_censored", "right_time_censored", "spatial_boundary_touched") if event[key]]
    if event["association_status"] == "unknown":
        flags.append("typhoon_association_unknown")
    case = cases[event["canonical_case_id"]]
    if case["coverage"]["track_quality_status"] != "final":
        flags.append("provisional_track")
    if case["coverage"]["track_no_source_fix_times"]:
        flags.append("track_fix_gaps")
    if event["catalog_id"] in nonindependent_ids:
        flags.append("holdout_development_overlap")
    return flags


def filtered(events: list[dict], cases: dict[str, dict], nonindependent_ids: set[str], *,
             case_id=None, year=None, role=None, storm_id=None, quality=None):
    result = []
    for event in events:
        flags = event_flags(event, cases, nonindependent_ids)
        if case_id and case_id not in {m["case_id"] for m in event["source_members"]}:
            continue
        if year and int(event["start_utc"][:4]) != year:
            continue
        if role and event["role"] != role:
            continue
        if storm_id and storm_id not in event["storm_ids"]:
            continue
        if quality == "__none__" and flags:
            continue
        if quality and quality != "__none__" and quality not in flags:
            continue
        result.append(event)
    return result


def catalog_row(event: dict, flags: list[str]) -> dict:
    return {"目录 ID": event["catalog_id"],
            "案例": "、".join(CASE_NAMES.get(m["case_id"], m["case_id"]) for m in event["source_members"]),
            "用途": "留出" if event["role"] == "holdout" else "开发",
            "开始 UTC": event["start_utc"], "结束 UTC": event["end_utc"],
            "风峰 m/s": round(event["wind_peak"], 2), "浪峰 m": round(event["wave_peak"], 2),
            "最大瞬时面积 万km²": round(event["maximum_instant_area_km2"]/10000, 2),
            "台风关联": event["association_status"],
            "质量状态": "需复核" if flags else "未触发已记录标记",
            "质量标记": "、".join(FLAGS.get(flag, flag) for flag in flags) or "无"}

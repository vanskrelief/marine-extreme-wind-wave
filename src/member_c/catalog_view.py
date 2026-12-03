"""Member C's display projection and filters for the verified regional catalog."""
from __future__ import annotations

from collections.abc import Iterable


CASE_NAMES = {
    "BAVI202609": "巴威（2026）",
    "MUIFA202212": "梅花（2022）",
    "BEBINCA202413": "贝碧嘉（2024）",
}

QUALITY_FLAGS = {
    "invalid_boundary_touched": "邻接无效格点",
    "spatial_boundary_touched": "触及空间边界",
    "left_time_censored": "左侧时间截断",
    "right_time_censored": "右侧时间截断",
    "provisional_track": "暂定路径",
    "typhoon_association_unknown": "台风关联未知",
}

QUALITY_STATUS = {
    "review_flags_present": "需留意质量标记",
    "ok": "未标记",
}


def filter_events(
    events: Iterable[dict], *, case_id: str | None = None, year: int | None = None,
    storm_id: str | None = None, quality_flag: str | None = None,
) -> list[dict]:
    """Filter catalog families without changing their identity or source values."""
    selected = []
    for event in events:
        flags = event["quality"]["flags"]
        if case_id and case_id not in event["case_ids"]:
            continue
        if year is not None and int(event["start_utc"][:4]) != year:
            continue
        if storm_id and storm_id not in event["storm_ids"]:
            continue
        if quality_flag == "__none__" and flags:
            continue
        if quality_flag and quality_flag != "__none__" and quality_flag not in flags:
            continue
        selected.append(event)
    return sorted(selected, key=lambda event: (event["start_utc"], event["catalog_id"]))


def catalog_row(event: dict) -> dict:
    """Display only numbers and status supplied by B's verified catalog."""
    wind, wave = event["wind_peak"], event["wave_peak"]
    flags = event["quality"]["flags"]
    return {
        "目录 ID": event["catalog_id"],
        "案例": "、".join(CASE_NAMES.get(case, case) for case in event["case_ids"]),
        "台风编号": "、".join(event["storm_ids"]),
        "开始 UTC": event["start_utc"].replace("T", " ").replace("Z", ""),
        "结束 UTC": event["end_utc"].replace("T", " ").replace("Z", ""),
        "风峰 m/s": round(wind["value"], 2),
        "风峰当地同月分位 %": round(wind["empirical_percentile"], 2) if wind["query_status"] == "ok" else None,
        "浪峰 m": round(wave["value"], 2),
        "浪峰当地同月分位 %": round(wave["empirical_percentile"], 2) if wave["query_status"] == "ok" else None,
        "最大瞬时面积 万km²": round(event["maximum_instant_area_km2"] / 10_000, 2),
        "质量状态": QUALITY_STATUS.get(event["quality"]["status"], event["quality"]["status"]),
        "质量标记": "、".join(QUALITY_FLAGS.get(flag, flag) for flag in flags) or "无",
    }

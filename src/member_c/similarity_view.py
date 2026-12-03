"""Display-only projection of member B's frozen similarity results."""
from __future__ import annotations

from src.member_c.catalog_view import CASE_NAMES, QUALITY_FLAGS


FEATURES = (
    ("wind_peak_ms", "风峰", "m/s"),
    ("wave_peak_m", "浪峰", "m"),
    ("sampled_span_hours", "采样跨度", "h"),
    ("maximum_instant_area_km2", "最大瞬时面积", "km²"),
)

REASONS = {
    "self": "查询事件自身",
    "different_sea_area": "海域不同",
    "different_meteorological_season": "气象季节不同",
    "different_rule_version": "规则版本不同",
    "different_threshold_mode": "阈值模式不同",
    "quality_time_window_truncated": "事件时间窗口截断",
    "quality_track_not_final": "台风路径尚非最终版",
    "quality_typhoon_association_unconfirmed": "台风关联未确认",
}


def rank_rows(ranking: dict) -> list[dict]:
    return [
        {
            "名次": candidate["rank"],
            "候选目录 ID": candidate["catalog_id"],
            "案例": "、".join(CASE_NAMES.get(case_id, case_id) for case_id in candidate["case_ids"]),
            "排序距离": candidate["distance"],
            "质量提示": "、".join(QUALITY_FLAGS.get(flag, flag)
                              for flag in candidate["candidate_quality_caveats"]) or "无",
        }
        for candidate in ranking["ranked_candidates"]
    ]


def feature_rows(candidate: dict) -> list[dict]:
    comparison = candidate["feature_comparison"]
    return [
        {
            "特征": label,
            "单位": unit,
            "当前事件原值": comparison[key]["query_value"],
            "候选事件原值": comparison[key]["candidate_value"],
            "候选－当前": comparison[key]["candidate_minus_query"],
            "标准化差值": comparison[key]["normalized_difference"],
            "距离贡献": comparison[key]["weighted_squared_contribution"],
        }
        for key, label, unit in FEATURES
    ]


def excluded_rows(ranking: dict) -> list[dict]:
    return [
        {
            "目录 ID": candidate["catalog_id"],
            "来源事件": candidate["source_event_id"],
            "筛除原因": "、".join(REASONS.get(reason, reason) for reason in candidate["reasons"]),
            "原始原因码": "、".join(candidate["reasons"]),
        }
        for candidate in ranking["excluded_candidates"]
    ]


def coverage_rows(ranking: dict) -> list[dict]:
    return [
        {
            "案例": CASE_NAMES.get(window["case_id"], window["case_id"]),
            "开始 UTC": window["analysis_start_utc"],
            "结束 UTC": window["analysis_end_utc"],
            "实际/应有时次": f"{window['actual_times']}/{window['expected_times']}",
            "路径缺定位时次": window["track_no_source_fix_times"],
        }
        for window in ranking["catalog_coverage"]["case_windows"]
    ]

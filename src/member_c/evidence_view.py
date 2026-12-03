"""Read-only evidence tables for the verified stage-two handoff."""
from __future__ import annotations

from src.member_c.catalog_view import CASE_NAMES, QUALITY_FLAGS, QUALITY_STATUS


TRACK_STATUS = {"provisional": "暂定", "final": "最终版"}
ASSOCIATION_STATUS = {"associated": "满足时空关联判据", "unknown": "关联未知"}


def case_rows(stage2, case_evidence: dict[str, dict]) -> list[dict]:
    rows = []
    for coverage in stage2.coverage:
        case_id = coverage["case_id"]
        evidence = case_evidence[case_id]
        baseline = evidence["baseline"]
        month = int(coverage["analysis_start_utc"][5:7])
        if f"-m{month:02d}-" not in baseline["baseline_id"]:
            raise ValueError(f"案例窗口与基准月份不一致: {case_id}")
        rows.append({
            "案例": CASE_NAMES.get(case_id, case_id),
            "台风编号": coverage["storm_id"],
            "窗口开始 UTC": coverage["analysis_start_utc"],
            "窗口结束 UTC": coverage["analysis_end_utc"],
            "时次（实际/应有）": f"{coverage['actual_times']}/{coverage['expected_times']}",
            "基准月份": f"{month} 月",
            "基准期": f"{baseline['reference_start']}—{baseline['reference_end']}",
            "基准 ID": baseline["baseline_id"],
            "路径状态": TRACK_STATUS.get(coverage["track_quality_status"], coverage["track_quality_status"]),
            "路径源": f"{coverage['track_agency']} · {coverage['track_product']}",
            "有定位/缺定位时次": f"{coverage['track_exact_fix_times']}/{coverage['track_no_source_fix_times']}",
            "固定点事件": evidence["case"]["point_event_count"],
        })
    return rows


def version_rows(manifest: dict, case_evidence: dict[str, dict]) -> list[dict]:
    rows = [
        {"层级": "B→C 交付", "版本或模式": manifest["handoff_schema_version"]},
        {"层级": "事件目录", "版本或模式": manifest["catalog_schema_version"]},
        {"层级": "事件特征", "版本或模式": manifest["feature_schema_version"]},
        {"层级": "相似排序", "版本或模式": manifest["similarity_version"]},
    ]
    for case_id, evidence in case_evidence.items():
        run = evidence["run_manifest"]
        rows.extend([
            {"层级": f"{CASE_NAMES.get(case_id, case_id)} · 来源运行", "版本或模式": run["run_id"]},
            {"层级": f"{CASE_NAMES.get(case_id, case_id)} · schema/算法/规则", "版本或模式":
             f"{run['schema_version']} / {run['algorithm_version']} / {run['rule_version']}"},
            {"层级": f"{CASE_NAMES.get(case_id, case_id)} · 阈值模式", "版本或模式": run["threshold_mode"]},
        ])
    return rows


def quality_rows(events: tuple[dict, ...]) -> list[dict]:
    return [{
        "目录 ID": event["catalog_id"],
        "案例": CASE_NAMES.get(event["canonical_case_id"], event["canonical_case_id"]),
        "质量状态": QUALITY_STATUS.get(event["quality"]["status"], event["quality"]["status"]),
        "质量标记": "、".join(QUALITY_FLAGS.get(flag, flag) for flag in event["quality"]["flags"]) or "无",
        "关联状态": ASSOCIATION_STATUS.get(event["association_status"], event["association_status"]),
        "来源事件 ID": event["canonical_source_event_id"],
    } for event in events]


def handoff_file_rows(manifest: dict) -> list[dict]:
    """Only list references verified by load_stage2/verify_published."""
    rows = []
    for name, ref in manifest.items():
        if isinstance(ref, dict) and set(ref) >= {"path", "sha256"}:
            rows.append({"范围": "交付清单", "文件": name, "路径": ref["path"],
                         "SHA-256": ref["sha256"], "校验": "通过"})
    for case in manifest["cases"]:
        for name in ("run_manifest", "config", "peak_percentiles", "event_features", "event_features_csv"):
            ref = case[name]
            rows.append({"范围": CASE_NAMES.get(case["case_id"], case["case_id"]),
                         "文件": name, "路径": ref["path"], "SHA-256": ref["sha256"], "校验": "通过"})
    return rows


def source_file_rows(case_evidence: dict[str, dict]) -> list[dict]:
    return [{"范围": CASE_NAMES.get(case_id, case_id), "文件": row["file"],
             "路径": row["path"], "SHA-256": row["sha256"], "校验": row["status"]}
            for case_id, evidence in case_evidence.items()
            for row in evidence["source_file_checks"]]

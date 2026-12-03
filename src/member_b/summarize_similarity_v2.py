"""Audit and export development-only calibration and holdout similarity evidence."""

from __future__ import annotations

import csv
from io import StringIO
import json
from pathlib import Path

import numpy as np

from .calibrate_similarity_v2 import CATALOG, CONFIG, FEATURES, read
from .run_member_b import ROOT
from .run_similarity_v2 import ASSESSMENT, OUTPUT
from .threshold_modes import sha256


BASE = ROOT / "outputs/member_B_stage2_v2/similarity_v2"


def save_text(path: Path, content: str):
    if path.exists():
        if path.read_text(encoding="utf-8") != content:
            raise ValueError(f"Published summary differs: {path}")
    else:
        path.write_text(content, encoding="utf-8")


def csv_text(rows: list[dict]) -> str:
    if not rows:
        raise ValueError("Expected nonempty review rows")
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


def main():
    config, assessment, rankings, catalog = (read(path) for path in (CONFIG, ASSESSMENT, OUTPUT, CATALOG))
    if (rankings["calibration_sha256"] != sha256(CONFIG) or
            rankings["development_assessment_sha256"] != sha256(ASSESSMENT) or
            rankings["source_catalog_sha256"] != sha256(CATALOG) or
            config["similarity_cutoff"] is not None or len(rankings["results"]) != 16):
        raise ValueError("Ranking/calibration identities differ")
    development = {e["catalog_id"] for e in catalog["events"] if e["role"] == "development"}
    held = {e["catalog_id"] for e in catalog["events"] if e["role"] == "holdout"}
    if {r["query_catalog_id"] for r in rankings["results"]} != held:
        raise ValueError("Not all holdout events have results")
    summaries, ranked_rows, exclusion_rows = [], [], []
    for result in rankings["results"]:
        ranked = result["ranked_candidates"]
        excluded = result["excluded_candidates"]
        if (len(ranked)+len(excluded) != len(development) or
                {c["catalog_id"] for c in ranked+excluded} != development or
                bool(result["empty_reason"]) != (not ranked)):
            raise ValueError("Candidate partition or empty-result marker differs")
        if any(c["catalog_id"] in held for c in ranked):
            raise ValueError("Holdout event used as candidate")
        if any("cross_role_duplicate_of_query" in c["reasons"] for c in excluded) != (not result["independent_holdout_evidence"]):
            raise ValueError("Cross-role overlap status not reflected in exclusions")
        for item in ranked:
            parts = item["feature_comparison"]
            observed = sum(parts[name]["weighted_squared_contribution"] for name, _ in FEATURES)
            np.testing.assert_allclose(item["distance"]**2, observed, rtol=1e-12, atol=1e-12)
            for name, _ in FEATURES:
                p = parts[name]
                np.testing.assert_allclose(p["candidate_value"]-p["query_value"], p["candidate_minus_query"])
            ranked_rows.append({"query_catalog_id": result["query_catalog_id"], "query_case_ids": ";".join(result["query_case_ids"]),
                                "candidate_catalog_id": item["catalog_id"], "candidate_case_ids": ";".join(item["case_ids"]),
                                "rank": item["rank"], "distance": item["distance"],
                                **{f"{name}_query": parts[name]["query_value"] for name, _ in FEATURES},
                                **{f"{name}_candidate": parts[name]["candidate_value"] for name, _ in FEATURES},
                                **{f"{name}_candidate_minus_query": parts[name]["candidate_minus_query"] for name, _ in FEATURES}})
        for item in excluded:
            exclusion_rows.append({"query_catalog_id": result["query_catalog_id"],
                                   "candidate_catalog_id": item["catalog_id"],
                                   "candidate_case_ids": ";".join(item["case_ids"]),
                                   "reasons": ";".join(item["reasons"])})
        summaries.append({"query_catalog_id": result["query_catalog_id"],
                          "query_case_ids": ";".join(result["query_case_ids"]),
                          "season": result["query_season"],
                          "query_quality_reasons": ";".join(result["query_quality_reasons"]),
                          "independent_holdout_evidence": result["independent_holdout_evidence"],
                          "eligible_candidate_count": result["eligible_candidate_count"],
                          "excluded_candidate_count": result["excluded_candidate_count"],
                          "top_catalog_id": ranked[0]["catalog_id"] if ranked else "",
                          "top_distance": ranked[0]["distance"] if ranked else "",
                          "empty_reason": result["empty_reason"] or ""})
    save_text(BASE / "holdout_query_summary.csv", csv_text(summaries))
    save_text(BASE / "holdout_ranked_feature_differences.csv", csv_text(ranked_rows))
    save_text(BASE / "holdout_exclusions.csv", csv_text(exclusion_rows))
    by_case = {}
    for row in summaries:
        for case_id in row["query_case_ids"].split(";"):
            by_case.setdefault(case_id, []).append(row)
    lines = ["# 成员 B 相似案例检索 v2.0", "",
             "## 开发集决策", "",
             f"开发目录有 {assessment['development_event_count']} 条独立区域事件；其中 {assessment['eligible_scale_event_count']} 条来自 {assessment['eligible_scale_case_count']} 个台风，满足关联已确认、窗口未截断、路径最终资料的尺度估计条件。只用这 6 条事件计算四特征样本标准差（ddof=1）。", "",
             "| 特征 | 单位 | 开发集尺度 | 权重 |",
             "|---|---|---:|---:|"]
    for name, _ in FEATURES:
        p = config["features"][name]
        lines.append(f"| {name} | {p['unit']} | {p['scale']:.3f} | {p['weight']:.2f} |")
    lines += ["", f"开发集季节分布：{assessment['eligible_by_season']}。夏季 2 条均来自 GAEMI，缺少同季跨台风的开发案例。按其他台风留一复核时，部分尺度明显变化；当前也没有独立的相似／不相似人工标签。权重保持预先设定的四项等权，不根据留出数据调整；距离门限为空，不输出‘足够相似’判断或相似概率。", "",
              "开发集权重扰动仅作诊断：在可找到跨台风同季候选的查询中，四种试验权重的最近候选未变化；2 条夏季查询仍无跨台风候选。这不构成学习权重或设定距离门限的依据。", "",
              "## 留出案例检索", "",
              "候选池只包含开发组 20 条目录事件，其中 6 条满足候选质量要求。所有 16 条留出目录事件均被查询；查询自身的质量原因会显示，但不会被隐去。", "",
              "| 留出案例 | 查询事件 | 有候选 | 空结果 | 与开发重叠 | 最近候选距离范围 |",
              "|---|---:|---:|---:|---:|---:|"]
    for case_id in sorted(by_case):
        group = by_case[case_id]
        distances = [float(r["top_distance"]) for r in group if r["top_distance"] != ""]
        lines.append(f"| {case_id} | {len(group)} | {sum(bool(r['eligible_candidate_count']) for r in group)} | {sum(not r['eligible_candidate_count'] for r in group)} | {sum(not r['independent_holdout_evidence'] for r in group)} | {min(distances):.3f}–{max(distances):.3f} |")
    lines += ["", "本轮 16 条查询均有至少一个按规则可排序的开发候选，因此实际空结果数为 0；JSON 仍逐条保留 `empty_reason` 字段，若以后无候选可直接记录原因。每条候选的距离、四项原值、标准化值、带符号差值和筛除原因均在 JSON 与 CSV 中。", "",
              "南玛都 3 条事件与梅花开发窗口逐时格点重叠。这些查询标记为非独立留出证据，重叠的开发候选被筛除；不能把它们计入独立效果检验。多条 DOKSURI 查询的台风关联仍为 `unknown`，排序是特征接近程度，不是关联确认。", "",
              "结果仅可称‘最近的已收录案例’。本目录覆盖 10 个选定案例窗口，不是完整历史普查；距离不是概率。与 v1 相比，v2 的峰值经验分位未作为候选硬筛选条件，因为当前 v2 目录尚未发布全部事件的分位查询；四项排名特征均直接由已校验的 B 运行读取。", "",
              "## 文件", "",
              "- `config/member_b_similarity_v2.json`：只用开发集冻结的尺度、等权重和空门限。",
              "- `development_assessment.json`：开发样本、留一尺度和权重扰动诊断。",
              "- `holdout_rankings.json`：逐查询完整排序、排除原因、特征差值、目录覆盖。",
              "- `holdout_query_summary.csv`、`holdout_ranked_feature_differences.csv`、`holdout_exclusions.csv`：便于复核的表格。", ""]
    save_text(BASE / "README.md", "\n".join(lines))
    return {"query_count": len(summaries), "ranked_rows": len(ranked_rows), "exclusion_rows": len(exclusion_rows)}


if __name__ == "__main__":
    print(main())

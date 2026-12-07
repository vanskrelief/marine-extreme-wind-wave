"""Publish and verify the immutable stage-two B-to-C read-only contract."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from src.member_b.run_member_b import verify_run
from src.public_snapshot_checksums import matches_frozen_manifest_sha256

ROOT = Path(__file__).resolve().parents[2]
DEST = ROOT / "outputs/member_B_stage2/handoff_v1"
SCHEMA = "1.0"


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def checked(relative: str, expected: str | None = None) -> Path:
    path = (ROOT / relative).resolve()
    if not path.is_relative_to(ROOT) or not path.is_file():
        raise ValueError(f"交付文件不存在或路径越界: {relative}")
    if expected and not matches_frozen_manifest_sha256(path, expected, digest(path), root=ROOT):
        raise ValueError(f"交付文件哈希不一致: {relative}")
    return path


def artifact(relative: str, expected: str | None = None) -> dict:
    path = checked(relative, expected)
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": digest(path)}


def build_manifest() -> dict:
    plan_ref = artifact("config/member_b_stage2/run_plan.json")
    plan = read(checked(plan_ref["path"]))
    source_ref = artifact(plan["catalog"], plan["catalog_sha256"])
    peak_ref = artifact("outputs/member_B_stage2/peak_percentiles/summary.json")
    feature_ref = artifact("outputs/member_B_stage2/event_features/summary.json")
    peak = read(checked(peak_ref["path"]))
    features = read(checked(feature_ref["path"]))
    catalog_index_ref = artifact("outputs/member_B_stage2/event_catalog/v1_r02/index.json")
    catalog_index = read(checked(catalog_index_ref["path"]))
    catalog_ref = artifact(catalog_index["json"], catalog_index["json_sha256"])
    catalog_csv_ref = artifact(catalog_index["csv"], catalog_index["csv_sha256"])
    catalog = read(checked(catalog_ref["path"]))
    rank_index_ref = artifact("outputs/member_B_stage2/similarity/v1/index.json")
    rank_index = read(checked(rank_index_ref["path"]))
    ranking_ref = artifact(rank_index["result"], rank_index["result_sha256"])
    calibration_ref = artifact(rank_index["calibration"], rank_index["calibration_sha256"])
    ranking = read(checked(ranking_ref["path"]))
    calibration = read(checked(calibration_ref["path"]))
    if (peak["status"] != "complete" or features["status"] != "complete" or
            catalog["status"] != "complete" or ranking["status"] != "complete"):
        raise ValueError("上游结果未完成")
    if not (plan["catalog_sha256"] == peak["catalog_sha256"] ==
            features["catalog_sha256"] == catalog["source_catalog_sha256"]):
        raise ValueError("A交付目录版本不一致")
    if features["percentile_summary_sha256"] != peak_ref["sha256"] or catalog["source_feature_summary_sha256"] != feature_ref["sha256"]:
        raise ValueError("分位或特征依赖版本不一致")
    if not (rank_index["catalog_json_sha256"] == ranking["catalog_json_sha256"] ==
            calibration["catalog_json_sha256"] == catalog_ref["sha256"]):
        raise ValueError("排序使用的目录版本不一致")
    if ranking["calibration_sha256"] != calibration_ref["sha256"] or ranking["ranking_version"] != calibration["version"]:
        raise ValueError("排序尺度版本不一致")

    peak_cases = {x["case_id"]: x for x in peak["cases"]}
    feature_cases = {x["case_id"]: x for x in features["cases"]}
    p95_runs = [x for x in plan["runs"] if x["mode"] == "climatology_p95"]
    if len(p95_runs) != len(peak_cases) or len(p95_runs) != len(feature_cases):
        raise ValueError("三案例清单不完整")
    cases = []
    for spec in p95_runs:
        case_id = spec["case_id"]
        p, f = peak_cases[case_id], feature_cases[case_id]
        if p["source_run_id"] != f["source_run_id"] or p["status"] != "complete":
            raise ValueError(f"案例运行身份或分位状态不一致: {case_id}")
        run_dir = ROOT / "outputs/member_B_stage2" / case_id / "climatology_p95" / p["source_run_id"]
        run = verify_run(run_dir)
        p_ref = artifact(p["result"], p["result_sha256"])
        f_ref = artifact(f["json"], f["json_sha256"])
        f_csv = artifact(f["csv"], f["csv_sha256"])
        p_data, f_data = read(checked(p_ref["path"])), read(checked(f_ref["path"]))
        run_manifest = {"path": (run_dir / "manifest.json").relative_to(ROOT).as_posix(),
                        "sha256": p_data["source_manifest_sha256"]}
        if not run_manifest["sha256"]:
            raise ValueError(f"运行来源哈希缺失: {case_id}")
        checked(run_manifest["path"], run_manifest["sha256"])
        threshold = read(run_dir / "thresholds.json")["metadata"]
        if (run["run_id"] != p["source_run_id"] or run["schema_version"] != "0.3" or
                run["algorithm_version"] != "0.3.0" or run["rule_version"] != "0.1" or
                run["threshold_mode"] != "climatology_p95" or
                run["is_demo"] or threshold["baseline_id"] != spec["baseline_id"] or
                f_data["source_manifest_sha256"] != run_manifest["sha256"] or
                f_data["source_percentile_result_sha256"] != p_ref["sha256"]):
            raise ValueError(f"运行、基准或派生文件交叉校验失败: {case_id}")
        if p_data["event_count"] != f_data["event_count"] or p_data["event_count"] != p["event_count"]:
            raise ValueError(f"事件数不一致: {case_id}")
        cases.append({"case_id": case_id, "run_id": run["run_id"], "threshold_mode": run["threshold_mode"],
                      "baseline_id": spec["baseline_id"], "source_run_schema_version": run["schema_version"],
                      "algorithm_version": run["algorithm_version"], "rule_version": run["rule_version"],
                      "event_count": f["event_count"], "regional_event_count": f["regional_event_count"],
                      "point_event_count": f["point_event_count"], "run_directory": run_dir.relative_to(ROOT).as_posix(),
                      "run_manifest": run_manifest, "config": artifact(spec["config"]),
                      "peak_percentiles": p_ref, "event_features": f_ref, "event_features_csv": f_csv})
    case_ids = {x["case_id"] for x in cases}
    event_ids = [e["catalog_id"] for e in catalog["events"]]
    rank_ids = [r["query_catalog_id"] for r in ranking["results"]]
    if (len(event_ids) != len(set(event_ids)) or set(event_ids) != set(rank_ids) or
            len(rank_ids) != len(set(rank_ids)) or catalog["independent_event_count"] != len(event_ids) or
            ranking["query_count"] != len(event_ids) or catalog["source_case_count"] != len(case_ids) or
            any(not set(e["case_ids"]) <= case_ids for e in catalog["events"])):
        raise ValueError("目录去重身份或排序覆盖不一致")
    return {"status": "complete", "handoff_schema_version": SCHEMA,
            "source_run_schema_version": "0.3", "catalog_schema_version": catalog["catalog_schema_version"],
            "feature_schema_version": features["feature_schema_version"],
            "similarity_version": ranking["ranking_version"],
            "scope": catalog["catalog_scope"], "event_unit": catalog["event_unit"],
            "case_count": len(cases), "regional_event_count": len(event_ids),
            "point_event_count": sum(c["point_event_count"] for c in cases),
            "cases": cases, "source_delivery_catalog": source_ref, "run_plan": plan_ref,
            "percentile_summary": peak_ref, "feature_summary": feature_ref,
            "event_catalog_index": catalog_index_ref, "event_catalog": catalog_ref,
            "event_catalog_csv": catalog_csv_ref, "similarity_index": rank_index_ref,
            "similarity_results": ranking_ref, "similarity_calibration": calibration_ref}


def verify_published(index_path: Path = DEST / "index.json") -> dict:
    index = read(index_path)
    if index.get("status") != "complete" or index.get("handoff_schema_version") != SCHEMA:
        raise ValueError("交付入口版本或状态不正确")
    manifest_path = checked(index["manifest"]["path"], index["manifest"]["sha256"])
    manifest = read(manifest_path)
    expected = build_manifest()
    if manifest != expected:
        raise ValueError("交付清单与当前上游产物不一致")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if args.verify_only:
        manifest = verify_published()
    else:
        manifest = build_manifest()
        DEST.mkdir(parents=True, exist_ok=True)
        path = DEST / "manifest.json"
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        index = {"status": "complete", "handoff_schema_version": SCHEMA,
                 "manifest": artifact(path.relative_to(ROOT).as_posix())}
        (DEST / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "verified" if args.verify_only else "published",
                      "cases": manifest["case_count"], "events": manifest["regional_event_count"]}))


if __name__ == "__main__":
    main()

"""Member C's read-only entry to the three-case B stage-two delivery."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from src.member_b.publish_stage2_handoff import ROOT, DEST, checked, digest, read, verify_published
from src.member_c.page_reader import DashboardData, load_bundle
from src.member_c.share_paths import mapped_source_path


@dataclass(frozen=True)
class Stage2Data:
    manifest: dict
    events: tuple[dict, ...]
    rankings_by_catalog_id: dict[str, dict]
    cases_by_id: dict[str, dict]
    coverage: tuple[dict, ...]

    def event_by_catalog_id(self, catalog_id: str) -> dict:
        """Resolve the page key against the verified regional event catalog."""
        for event in self.events:
            if event["catalog_id"] == catalog_id:
                return event
        raise KeyError(f"目录事件不存在: {catalog_id}")

    def load_source_run(self, case_id: str) -> DashboardData:
        """Load a selected source run on demand with its original hash checks."""
        case = self.cases_by_id[case_id]
        evidence = self.inspect_case(case_id)
        failures = [row["file"] for row in evidence["source_file_checks"] if row["status"] != "通过"]
        if failures:
            raise ValueError(f"来源输入文件校验失败: {case_id}: {', '.join(failures)}")
        source = load_bundle(ROOT / case["run_directory"], verify=True)
        if source.run_id != case["run_id"]:
            raise ValueError(f"来源运行身份不一致: {case_id}")
        return source

    def inspect_case(self, case_id: str) -> dict:
        """Read verified metadata without loading a case's map or time-series data."""
        case = self.cases_by_id[case_id]
        run_manifest = read(checked(case["run_manifest"]["path"], case["run_manifest"]["sha256"]))
        threshold_path = f"{case['run_directory']}/thresholds.json"
        thresholds = read(checked(threshold_path, run_manifest["artifacts"]["thresholds.json"]))
        baseline = thresholds["metadata"]
        if (run_manifest["run_id"] != case["run_id"] or
                baseline["baseline_id"] != case["baseline_id"]):
            raise ValueError(f"案例版本或基准身份不一致: {case_id}")
        files = {
            "案例格点输入": run_manifest["sources"]["input"],
            "台风路径输入": run_manifest["sources"]["track_input"],
            "当地同月基准": {"path": run_manifest["baseline_path"],
                          "sha256": baseline["baseline_sha256"]},
        }
        return {"case": case, "run_manifest": run_manifest, "baseline": baseline,
                "source_file_checks": [source_file_check(label, ref) for label, ref in files.items()]}

    def load_event_source(self, catalog_id: str) -> tuple[dict, dict, DashboardData, dict]:
        """Load only the selected event's original map and time-series bundle."""
        event = self.event_by_catalog_id(catalog_id)
        ranking = self.rankings_by_catalog_id[catalog_id]
        case_id = event["canonical_case_id"]
        source = self.load_source_run(case_id)
        source_id = event["canonical_source_event_id"]
        matches = [row for row in source.events if row["event_id"] == source_id]
        if (len(matches) != 1 or source.run_id != event["canonical_source_run_id"] or
                ranking["query_catalog_id"] != catalog_id):
            raise ValueError(f"目录事件与来源运行或排序身份不一致: {catalog_id}")
        return event, ranking, source, matches[0]


def load_stage2(index_path: Path = DEST / "index.json") -> Stage2Data:
    """Verify all handoff hashes and cross-file identities before exposing data."""
    manifest = verify_published(index_path)
    catalog_ref, ranking_ref = manifest["event_catalog"], manifest["similarity_results"]
    catalog = read(checked(catalog_ref["path"], catalog_ref["sha256"]))
    ranking = read(checked(ranking_ref["path"], ranking_ref["sha256"]))
    return Stage2Data(
        manifest=manifest,
        events=tuple(catalog["events"]),
        rankings_by_catalog_id={r["query_catalog_id"]: r for r in ranking["results"]},
        cases_by_id={c["case_id"]: c for c in manifest["cases"]},
        coverage=tuple(catalog["case_coverage"]),
    )


def source_file_check(label: str, ref: dict) -> dict:
    """Compare the source file's current bytes with B's recorded SHA-256."""
    path = mapped_source_path(ref["path"])
    expected = ref["sha256"]
    if not path.is_relative_to(ROOT):
        status = "路径越界"
    elif not path.is_file():
        status = "文件缺失"
    else:
        status = "通过" if digest(path) == expected else "哈希不一致"
    return {"file": label, "path": str(path), "sha256": expected, "status": status}

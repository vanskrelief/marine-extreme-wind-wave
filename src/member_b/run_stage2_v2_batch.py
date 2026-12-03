"""Run frozen Member B v0.1 rules on the separate Stage 2 v2 case delivery."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from .run_member_b import ROOT, execute, validate_config, verify_run
from .threshold_modes import sha256


CATALOG = ROOT / "data/processed/era5/candidate_cases/stage2_v2/delivery_catalog_v2.json"
OLD_HANDOFF = ROOT / "outputs/member_B_stage2/handoff_v1/manifest.json"
CONFIG_ROOT = ROOT / "config/member_b_stage2_v2"
OUTPUT_ROOT = ROOT / "outputs/member_B_stage2_v2/runs"
PLAN = CONFIG_ROOT / "run_plan.json"


def save(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_plan() -> dict:
    delivery = json.loads(CATALOG.read_text(encoding="utf-8"))
    if delivery["status"] != "ready_verified" or len(delivery["cases"]) != 10:
        raise ValueError("A v2 delivery is incomplete")
    old = {case["case_id"]: case for case in json.loads(OLD_HANDOFF.read_text(encoding="utf-8"))["cases"]}
    template = json.loads((ROOT / "config/member_b_stage2/MUIFA202212_p95.json").read_text(encoding="utf-8"))
    cases = []
    for case in delivery["cases"]:
        for key, hash_key in (("case_cube", "case_cube_sha256"),
                              ("track_at_era5_times", "track_sha256"),
                              ("baseline_thresholds", "baseline_sha256"),
                              ("case_manifest", "case_manifest_sha256")):
            if sha256(ROOT / case[key]) != case[hash_key]:
                raise ValueError(f"A v2 file hash mismatch: {case['case_id']} {key}")
        if case["source_version"] == "v1_reused":
            prior = old[case["case_id"]]
            path = ROOT / prior["run_directory"]
            if verify_run(path)["run_id"] != prior["run_id"] or sha256(path / "manifest.json") != prior["run_manifest"]["sha256"]:
                raise ValueError("Old run changed")
            cases.append({"case_id": case["case_id"], "role": case["role"], "source_version": "v1_reused",
                          "run_directory": prior["run_directory"], "run_id": prior["run_id"],
                          "baseline_id": case["baseline_id"]})
            continue
        cfg = copy.deepcopy(template)
        cfg.update(case_id=case["case_id"], storm_id=case["storm_id"],
                   input=case["case_cube"], track_input=case["track_at_era5_times"],
                   source_status=f"A stage2-v2 ready_verified; JMA final source; role={case['role']}",
                   purpose="frozen-rule development" if case["role"] == "development" else "frozen-rule holdout evaluation; no tuning")
        validate_config(cfg)
        config_path = CONFIG_ROOT / f"{case['case_id']}_p95.json"
        if config_path.exists():
            if json.loads(config_path.read_text(encoding="utf-8")) != cfg:
                raise ValueError(f"Existing v2 config differs: {config_path}")
        else:
            save(config_path, cfg)
        cases.append({"case_id": case["case_id"], "role": case["role"], "source_version": "v2",
                      "config": config_path.relative_to(ROOT).as_posix(),
                      "config_sha256": sha256(config_path),
                      "baseline": case["baseline_thresholds"], "baseline_sha256": case["baseline_sha256"],
                      "baseline_id": case["baseline_id"],
                      "output_root": (OUTPUT_ROOT / case["case_id"] / "climatology_p95").relative_to(ROOT).as_posix()})
    plan = {"version": "stage2-v2-batch", "status": "frozen_rule_no_holdout_tuning",
            "delivery_catalog": CATALOG.relative_to(ROOT).as_posix(),
            "delivery_catalog_sha256": sha256(CATALOG),
            "rule_version": "0.1", "algorithm_version": "0.3.0",
            "old_handoff_sha256": sha256(OLD_HANDOFF), "cases": cases}
    if PLAN.exists():
        if json.loads(PLAN.read_text(encoding="utf-8")) != plan:
            raise ValueError("Existing v2 plan differs")
    else:
        save(PLAN, plan)
    return plan


def run() -> dict:
    plan = build_plan()
    for case in plan["cases"]:
        if case["source_version"] == "v1_reused":
            print(f"{case['case_id']}: reused {case['run_id']}", flush=True)
            continue
        result = execute(ROOT / case["config"], ROOT / case["output_root"], ROOT / case["baseline"])
        manifest = verify_run(result)
        case["run_directory"] = result.relative_to(ROOT).as_posix()
        case["run_id"] = manifest["run_id"]
        case["run_manifest_sha256"] = sha256(result / "manifest.json")
        print(f"{case['case_id']}: {manifest['run_id']}", flush=True)
    result = {"status": "complete", "version": "stage2-v2-batch",
              "run_plan_sha256": sha256(PLAN), "cases": plan["cases"]}
    out = ROOT / "outputs/member_B_stage2_v2/run_index.json"
    if out.exists():
        previous = json.loads(out.read_text(encoding="utf-8"))
        if previous != result:
            raise ValueError("Existing v2 run index differs")
    else:
        save(out, result)
    return result


if __name__ == "__main__":
    print(f"Completed {len(run()['cases'])} v2 case references")

"""Build Member B stage-two case configurations from A's delivery catalog."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

import pandas as pd
import xarray as xr

from .run_member_b import ROOT, validate_config
from .threshold_modes import sha256


CATALOG = ROOT / "data/processed/era5/candidate_cases/delivery_catalog.json"
RULES = ROOT / "config/event_rules_v0.1.json"
CONFIG_DIR = ROOT / "config/member_b_stage2"
PLAN = CONFIG_DIR / "run_plan.json"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def catalog_path(value: str) -> Path:
    """Only resolve catalog entries inside this project checkout."""
    path = (ROOT / value).resolve()
    if not path.is_relative_to(ROOT.resolve()) or not path.is_file():
        raise ValueError(f"交付目录路径无效: {value}")
    return path


def checked_file(case: dict, path_key: str, hash_key: str) -> Path:
    path = catalog_path(case[path_key])
    if sha256(path) != case[hash_key]:
        raise ValueError(f"交付目录哈希不匹配: {case['case_id']}/{path_key}")
    return path


def build() -> dict:
    catalog = read_json(CATALOG)
    if catalog.get("status") != "ready_verified":
        raise ValueError("成员A交付目录尚未就绪")
    cases = catalog.get("cases", [])
    if {c["case_id"] for c in cases} != {"BAVI202609", "MUIFA202212", "BEBINCA202413"}:
        raise ValueError("交付目录必须且只能包含本步骤的三个案例")
    if len(cases) != 3:
        raise ValueError("交付目录包含重复案例")
    template = read_json(RULES)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    plan = {"catalog": CATALOG.relative_to(ROOT).as_posix(),
            "catalog_sha256": sha256(CATALOG),
            "rules_template": RULES.relative_to(ROOT).as_posix(),
            "rules_template_sha256": sha256(RULES),
            "comparison_point": {"latitude": template["point_latitude"],
                                 "longitude": template["point_longitude"]},
            "runs": []}
    for case in cases:
        cube = checked_file(case, "case_cube", "case_cube_sha256")
        track = checked_file(case, "track_at_era5_times", "track_sha256")
        baseline = checked_file(case, "baseline_thresholds", "baseline_sha256")
        manifest_path = checked_file(case, "case_manifest", "case_manifest_sha256")
        manifest = read_json(manifest_path)
        if (manifest.get("case_id") != case["case_id"] or
                manifest.get("storm_id") != case["storm_id"] or
                manifest.get("data_status") != "ready_verified"):
            raise ValueError(f"案例清单与交付目录不一致: {case['case_id']}")
        with xr.open_dataset(cube, engine="h5netcdf") as ds:
            months = set(pd.DatetimeIndex(ds.valid_time.values).month.tolist())
            ds.sel(latitude=template["point_latitude"], longitude=template["point_longitude"])
        with xr.open_dataset(baseline, engine="h5netcdf") as ds:
            baseline_id = ds.attrs.get("baseline_id")
            baseline_months = set(ds.month.values.tolist())
            is_demo = ds.attrs.get("is_demo")
        if months != {case["month"]} or baseline_months != months:
            raise ValueError(f"案例与基准月份不匹配: {case['case_id']}")
        if baseline_id != case["baseline_id"] or is_demo != 0:
            raise ValueError(f"案例基准身份或真实性不匹配: {case['case_id']}")
        if (manifest["cube"]["cube_sha256"] != case["case_cube_sha256"] or
                manifest["track"]["track_at_era5_times_sha256"] != case["track_sha256"]):
            raise ValueError(f"案例清单原件哈希不匹配: {case['case_id']}")
        cfg = copy.deepcopy(template)
        cfg.update(case_id=case["case_id"], storm_id=case["storm_id"],
                   input=case["case_cube"], track_input=case["track_at_era5_times"],
                   threshold_mode="climatology_p95",
                   source_status=(f"A delivery_catalog ready_verified; {case['track_agency']} {case['track_product']}; "
                                  f"track_quality={case['track_quality_status']}"),
                   purpose="retrospective local monthly P95 compound wind-wave events")
        cfg.pop("wind_threshold_ms", None)
        cfg.pop("hs_threshold_m", None)
        cfg.pop("sensitivity_runs", None)
        validate_config(cfg)
        path = CONFIG_DIR / f"{case['case_id']}_p95.json"
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        plan["runs"].append({"case_id": case["case_id"], "mode": "climatology_p95",
                             "config": path.relative_to(ROOT).as_posix(),
                             "baseline": case["baseline_thresholds"],
                             "baseline_id": case["baseline_id"]})
        if case["case_id"] == "BAVI202609":
            absolute = copy.deepcopy(cfg)
            absolute["threshold_mode"] = "experimental_absolute"
            absolute["purpose"] = "matched-input experimental absolute-threshold comparison"
            absolute["wind_threshold_ms"] = template["wind_threshold_ms"]
            absolute["hs_threshold_m"] = template["hs_threshold_m"]
            validate_config(absolute)
            abs_path = CONFIG_DIR / "BAVI202609_absolute.json"
            abs_path.write_text(json.dumps(absolute, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            plan["runs"].append({"case_id": case["case_id"], "mode": "experimental_absolute",
                                 "config": abs_path.relative_to(ROOT).as_posix(), "baseline": None})
    PLAN.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    result = build()
    print(f"已准备 {len(result['runs'])} 个运行配置: {PLAN}")

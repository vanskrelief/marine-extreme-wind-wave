"""复核成员 A 的真实 7 月基准与成员 B 当前读取接口。

运行：python -m src.member_a.validate_b_handoff
仅做只读检查；报告写在基准发布目录外，不改变已发布的阈值和清单。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json

import numpy as np
import xarray as xr

from .build_july_climatology import ROOT, load_contract, output_paths
from .trial_download_climatology import sha256
from ..member_b.threshold_modes import read_thresholds


def main() -> None:
    contract = load_contract()
    _, published, baseline_id = output_paths(contract)
    threshold_path = published / "thresholds.nc"
    manifest = json.loads((published / "manifest.json").read_text(encoding="utf-8"))
    actual_hash = sha256(threshold_path)
    if actual_hash != manifest["thresholds_sha256"] or manifest["baseline_id"] != baseline_id:
        raise ValueError("阈值文件或基准 ID 与发布清单不一致")
    with (xr.open_dataset(threshold_path, engine="h5netcdf") as opened,
          xr.open_dataset(ROOT / contract["paths"]["case_grid_reference"], engine="h5netcdf") as case_opened):
        baseline = opened.load()
        case = case_opened.load()
    required_attrs = {
        "baseline_id": baseline_id,
        "reference_start": "2001-01-01", "reference_end": "2020-12-31",
        "seasonality": "calendar_month", "variable_statistic": "instantaneous",
        "wind_variable": "u10_speed", "wave_variable": "hs",
        "sample_interval_hours": 3, "quantile": .95, "is_demo": 0,
    }
    for key, expected in required_attrs.items():
        if baseline.attrs.get(key) != expected:
            raise ValueError(f"全局属性 {key} 与接口契约不一致")
    if not baseline.attrs.get("source"):
        raise ValueError("缺少数据来源属性")
    if baseline.month.dims != ("month",) or baseline.month.values.tolist() != [7]:
        raise ValueError("仅应提供唯一的 7 月坐标")
    coords = {}
    for axis in ("latitude", "longitude"):
        equal = np.array_equal(baseline[axis].values, case[axis].values)
        if not equal:
            raise ValueError(f"{axis} 与案例坐标值或顺序不完全一致")
        coords[axis] = {"count": int(baseline.sizes[axis]), "first": float(baseline[axis].values[0]),
                        "last": float(baseline[axis].values[-1]), "exact_match_case": True}
    required_vars = {"wind_threshold_ms": "m/s", "hs_threshold_m": "m"}
    for name, unit in required_vars.items():
        field = baseline[name]
        if field.dims != ("month", "latitude", "longitude") or field.attrs.get("units") != unit:
            raise ValueError(f"{name} 维度或单位与 B 接口不一致")
    if not np.all(np.isfinite(baseline.wind_threshold_ms.values)):
        raise ValueError("风 P95 存在缺测或非有限值")
    if np.any(case.joint_valid.values.astype(bool) &
              ~np.isfinite(baseline.hs_threshold_m.sel(month=7).values)[None, :, :]):
        raise ValueError("案例共同有效格点缺少波高 P95")
    cfg = {"threshold_mode": "climatology_p95", "time_step_hours": 3}
    thresholds, meta = read_thresholds(case, cfg, threshold_path)
    if meta["is_demo"] or meta["baseline_id"] != baseline_id or meta["baseline_sha256"] != actual_hash:
        raise ValueError("B 返回的来源信息与真实基准不一致")
    if any(thresholds[name].dims != case.u10_speed.dims for name in required_vars):
        raise ValueError("B 返回的阈值维度与案例不一致")
    report = {
        "status": "passed", "checked_utc": datetime.now(timezone.utc).isoformat(),
        "baseline_id": baseline_id, "threshold_path": threshold_path.relative_to(ROOT).as_posix(),
        "threshold_sha256": actual_hash, "case_grid": contract["paths"]["case_grid_reference"],
        "coordinates": coords, "month": [7], "variable_dimensions": list(baseline.wind_threshold_ms.dims),
        "variables": required_vars, "required_attributes": required_attrs,
        "source": baseline.attrs["source"],
        "b_returned_dimensions": dict(thresholds.sizes),
        "b_mode": meta["threshold_mode"], "b_is_demo": bool(meta["is_demo"]),
        "checks": ["manifest_hash", "exact_coordinate_values_and_order", "variable_units_and_dimensions",
                   "reference_and_sampling_attributes", "joint_valid_coverage", "b_read_thresholds"],
    }
    target = published.parent.parent / "b_interface_handoff_validation.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

"""Read-only check of published forecast cubes against the Stage 3 A→B contract."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import xarray as xr


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "data/forecast/ecmwf_ifs"
CONTRACT = ROOT / "config/member_a_stage3_forecast_input_contract_v1.json"
SOURCE_ID = "ecmwf_ifs_open_data_fc_oper_wave_0p25"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def inspect_cycle(folder: Path, spec: dict) -> dict:
    cycle = folder.name
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["cycle"] != cycle or manifest["status"] != "complete":
        raise ValueError("cycle identity or publication status invalid")
    leads = spec["cycle"]["lead_hours"]
    fields = set(spec["source"]["streams"]["oper"] + spec["source"]["streams"]["wave"])
    expected = {(param, lead) for param in fields for lead in leads}
    records = manifest["files"]
    if (manifest["required_lead_hours"] != leads or set(manifest["required_fields"]) != fields
            or len(records) != len(expected)
            or {(r["param"], r["step"]) for r in records} != expected):
        raise ValueError("source field inventory invalid")
    verification = manifest.get("verification")
    if verification is None:
        # Four early published cycles predate the per-cycle verification field.
        # Recheck their GRIB bytes and decoded values without editing the archive.
        from .archive_forecast import verify_cycle

        verification = verify_cycle(cycle, manifest)
        verification_level = "legacy_reverified_now"
    else:
        verification_level = "per_cycle_published_record"
    if verification.get("field_count") != len(expected):
        raise ValueError("source verification record incomplete")
    for record in records:
        source = ROOT / record["path"]
        if not source.is_file():
            raise ValueError(f"source field missing: {record['path']}")
    cube_path = folder / "forecast_cube.nc"
    if sha256(cube_path) != manifest["nc_sha256"]:
        raise ValueError("cube SHA-256 differs from manifest")
    with xr.open_dataset(cube_path, engine="h5netcdf") as opened:
        ds = opened.load()
    dims = tuple(spec["cube"]["dimension_order"])
    if any(ds.sizes.get(k) != n for k, n in zip(dims, (len(leads), 29, 29))):
        raise ValueError("cube shape invalid")
    if not np.array_equal(ds.lead_hours.values, leads):
        raise ValueError("lead axis invalid")
    lat = np.arange(34.0, 19.9, -0.5)
    lon = np.arange(118.0, 132.1, 0.5)
    if not np.array_equal(ds.latitude.values, lat) or not np.array_equal(ds.longitude.values, lon):
        raise ValueError("grid coordinates invalid")
    init = np.datetime64(datetime.strptime(cycle, "%Y%m%d%H"), "ns")
    if np.datetime64(ds.init_time.values, "ns") != init:
        raise ValueError("init_time differs from cycle")
    if not np.array_equal(ds.valid_time.values, init + np.asarray(leads).astype("timedelta64[h]")):
        raise ValueError("valid_time differs from init_time + lead_hours")
    if ds.attrs.get("timezone") != "UTC" or "ECMWF Open Data IFS deterministic fc" not in ds.attrs.get("source", ""):
        raise ValueError("source or time zone metadata invalid")
    for name, meta in spec["cube"]["fields"].items():
        if name not in ds or ds[name].dims != dims:
            raise ValueError(f"field missing or dimension mismatch: {name}")
        if "unit" in meta and ds[name].attrs.get("units") != meta["unit"]:
            raise ValueError(f"unit mismatch: {name}")
    u, v, hs = (ds[k].values for k in ("u10", "v10", "hs"))
    if any(np.isinf(x).any() for x in (u, v, hs)) or np.any(np.isfinite(hs) & (hs < 0)):
        raise ValueError("infinite source value or negative finite hs")
    np.testing.assert_allclose(ds.u10_speed.values, np.hypot(u, v), rtol=0, atol=0, equal_nan=True)
    wind, wave = np.isfinite(u) & np.isfinite(v), np.isfinite(hs)
    for name, expected_mask in (("wind_valid", wind), ("wave_valid", wave), ("joint_valid", wind & wave)):
        np.testing.assert_array_equal(ds[name].values, expected_mask.astype("uint8"))
    return {
        "source_id": SOURCE_ID,
        "cycle_id": cycle,
        "init_time": f"{cycle[:4]}-{cycle[4:6]}-{cycle[6:8]}T{cycle[8:]}:00:00Z",
        "valid_time_start": np.datetime_as_string(ds.valid_time.values[0], unit="s") + "Z",
        "valid_time_end": np.datetime_as_string(ds.valid_time.values[-1], unit="s") + "Z",
        "lead_hours": leads,
        "status": "complete",
        "cube_path": cube_path.relative_to(ROOT).as_posix(),
        "cube_sha256": manifest["nc_sha256"],
        "manifest_path": manifest_path.relative_to(ROOT).as_posix(),
        "manifest_sha256": sha256(manifest_path),
        "input_contract_version": spec["contract_version"],
        "verification_level": verification_level,
        "joint_valid_min": int(ds.joint_valid.sum(("latitude", "longitude")).min()),
        "joint_valid_max": int(ds.joint_valid.sum(("latitude", "longitude")).max()),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, help="optional JSON report path")
    args = parser.parse_args()
    spec = json.loads(CONTRACT.read_text(encoding="utf-8"))
    rows, errors = [], []
    for folder in sorted(p for p in BASE.iterdir() if p.is_dir() and p.name.isdigit()):
        try:
            rows.append(inspect_cycle(folder, spec))
        except Exception as exc:
            errors.append({"cycle_id": folder.name, "error": str(exc)})
    report = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "contract_version": spec["contract_version"],
        "contract_sha256": sha256(CONTRACT),
        "status": "passed" if rows and not errors else "failed",
        "complete_cycles_checked": len(rows),
        "legacy_cycles_reverified": [r["cycle_id"] for r in rows if r["verification_level"] == "legacy_reverified_now"],
        "errors": errors,
        "b_field_example": rows[-1] if rows else None,
        "verification_scope": "all local published manifests and NetCDF cubes; four legacy cycles were fully re-decoded, while newer cycles use their published per-cycle full-source verification records",
    }
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

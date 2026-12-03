"""Freeze/verify VIS-00 evidence without changing any production pointer.

The release is an audit snapshot plus hashed references, not a runnable share.
Existing release directories are never overwritten. New measurements require a
new release id. Verification uses pinned inputs even if production has advanced.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
AUDIT = ROOT / "outputs/vis_00_baseline"
DEFAULT_ID = "vis-00-20261102-v2"
DOCUMENTS = [
    "docs/VIS-v1.0_总体方案.md", "docs/VIS-v1.0_任务状态.md",
    "docs/VIS-00_基线冻结.md", "config/vis_v1_baseline_contract.json",
]
EVIDENCE = [
    "data_audit.json", "interface_audit.json", "interface_audit.md",
    "performance_audit.json", "performance_forecast_snapshot.json",
    "captured_forecast_active_source.json", "p4_runtime_check.json",
    "acceptance_fixtures.json", "acceptance_cases.json", "integrity_probe_receipt.json",
]
EXTRA_SOURCE = [
    "scripts/audit_vis_data_baseline.py", "scripts/measure_vis_baseline.py",
    "scripts/freeze_vis_baseline.py", "scripts/check_p4_baseline.py",
    "README.md", "requirements.txt", "requirements-development.txt",
    "requirements/legacy/requirements-forecast.lock.txt", "requirements/legacy/requirements-wind.lock.txt",
    ".streamlit/config.toml", "run_project.bat",
]


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def safe(root, value):
    path = (root / value).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Path outside allowed root: " + str(value))
    return path


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2,
                               allow_nan=False) + "\n", encoding="utf-8")


def release_path(release_id):
    if not re.fullmatch(r"vis-00-\d{8}-v[1-9]\d*", release_id):
        raise ValueError("Release id must match vis-00-YYYYMMDD-vN")
    return AUDIT / "releases" / release_id


def verify(release, runtime=False):
    """Release copies and scientific references are strict; worktree drift is reported."""
    manifest = read(release / "manifest.json")
    if (manifest.get("schema_version") != "vis-00-frozen-baseline-1.0.0"
            or manifest.get("status") != "complete"
            or manifest.get("release_id") != release.name):
        raise ValueError("Frozen release schema/status/identity mismatch")
    if digest(release / "manifest.json") != (release / "manifest.sha256").read_text().strip():
        raise ValueError("Frozen manifest hash mismatch")
    expected_files = {r["path"] for r in manifest["files"]} | {"manifest.json", "manifest.sha256"}
    actual_files = {p.relative_to(release).as_posix() for p in release.rglob("*") if p.is_file()}
    if expected_files != actual_files:
        raise ValueError("Frozen release file set mismatch")
    for row in manifest["files"]:
        path = safe(release, row["path"])
        if not path.is_file() or digest(path) != row["sha256"]:
            raise ValueError("Frozen file missing or changed: " + row["path"])
    drift = []
    for row in manifest["source_references"]:
        path = safe(ROOT, row["path"])
        matches = path.is_file() and digest(path) == row["sha256"]
        if row["policy"] == "pinned_scientific_dependency" and not matches:
            raise ValueError("Pinned scientific input missing or changed: " + row["path"])
        if row["policy"] == "captured_worktree_reference" and not matches:
            drift.append(row["path"])
    audit = read(release / "evidence/data_audit.json")
    if runtime:
        from src.member_b.stage3_handoff_reader import Handoff
        from src.member_c.forecast_reader import ForecastData
        from src.member_c.stage2_v2_reader import load_stage2_v2
        history = load_stage2_v2(safe(ROOT, audit["historical"]["entry_path"]))
        for case in history.cases:
            history.load_source_run(case["case_id"])
        contract = safe(ROOT, audit["forecast"]["contract_path"])
        ref = next(r for r in manifest["source_references"]
                   if r["path"] == audit["forecast"]["contract_path"])
        forecast = ForecastData(contract_path=contract, contract_sha256=ref["sha256"])
        if forecast.run_id != audit["forecast"]["run_id"]:
            raise ValueError("Pinned forecast identity mismatch")
        Handoff(safe(ROOT, audit["forecast"]["release_manifest_path"]))
    captured = read(release / "evidence/captured_forecast_active_source.json")
    try:
        current = read(ROOT / "config/forecast_active_source.json")
    except (OSError, ValueError):
        current = {}
    return {
        "status": "passed", "release_id": manifest["release_id"],
        "checked_utc": datetime.now(timezone.utc).isoformat(),
        "frozen_file_count": len(manifest["files"]),
        "source_reference_count": len(manifest["source_references"]),
        "runtime_transitive_verification": runtime,
        "forecast_run_id": audit["forecast"]["run_id"],
        "selected_forecast_cycle": audit["forecast"]["selected_cycle"],
        "live_forecast_contract_matches_capture":
            current.get("contract_sha256") == captured["contract_sha256"],
        "worktree_reference_drift": drift,
        "drift_policy": "Captured source/config copies remain frozen. New production releases do not change this baseline.",
    }


def freeze(release, release_id):
    if release.exists():
        raise FileExistsError("Release exists; use --verify or a new --release-id")
    data = read(AUDIT / "data_audit.json")
    interface = read(AUDIT / "interface_audit.json")
    performance = read(AUDIT / "performance_audit.json")
    runtime = read(AUDIT / "p4_runtime_check.json")
    capture = read(AUDIT / "captured_forecast_active_source.json")
    measured = read(AUDIT / "performance_forecast_snapshot.json")
    if read(AUDIT / "acceptance_cases.json").get("frozen_release_id") != release_id:
        raise ValueError("Acceptance case list must identify the new release id")
    if not all(r.get("status") == "passed" for r in (data, performance, runtime)):
        raise ValueError("A required audit did not pass")
    if not (capture["contract_sha256"] == measured["contract_sha256"]
            and capture["contract_path"] == data["forecast"]["contract_path"]
            and runtime["forecast_run_id"] == data["forecast"]["run_id"]):
        raise ValueError("Audit reports reference different forecast releases; rerun consistently")
    rows = {}
    for row in data["source_files"] + interface["sources"]:
        rel = row["path"]
        path = safe(ROOT, rel)
        if digest(path) != row["sha256"]:
            raise ValueError("Input changed since audit: " + rel)
        policy = ("captured_worktree_reference" if rel.startswith(("src/", "assets/", "config/"))
                  else "pinned_scientific_dependency")
        if rel in rows and rows[rel]["sha256"] != row["sha256"]:
            raise ValueError("Conflicting audit hashes: " + rel)
        rows[rel] = dict(row, policy=policy)
    for rel in DOCUMENTS + EXTRA_SOURCE:
        path = safe(ROOT, rel)
        rows[rel] = {"path": rel, "sha256": digest(path), "policy": "captured_worktree_reference",
                     "role": "VIS_00_specification_or_implementation_reference"}
    # Read all evidence before creating the new release.
    for name in EVIDENCE:
        if not (AUDIT / name).is_file():
            raise ValueError("Required evidence missing: " + name)
    release.mkdir(parents=True)
    (release / "evidence").mkdir()
    for name in EVIDENCE:
        shutil.copy2(AUDIT / name, release / "evidence" / name)
    for row in rows.values():
        if row["policy"] == "captured_worktree_reference":
            target = safe(release / "source_snapshot", row["path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(safe(ROOT, row["path"]), target)
    files = [{"path": p.relative_to(release).as_posix(), "sha256": digest(p),
              "bytes": p.stat().st_size}
             for p in sorted(release.rglob("*")) if p.is_file()]
    manifest = {
        "schema_version": "vis-00-frozen-baseline-1.0.0", "release_id": release_id,
        "status": "complete", "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "plan_thread_id": "01a19c75-54cb-7ab1-b670-1e2c75441ad8",
        "scope": "VIS-00 audit and specification; VIS-01 through VIS-08 not implemented",
        "not_a_runnable_share": True, "scientific_inputs": "Referenced by exact path and hash; not duplicated.",
        "history_cases": data["historical"]["case_count"],
        "forecast_run_id": data["forecast"]["run_id"],
        "selected_forecast_cycle": data["forecast"]["selected_cycle"],
        "files": files, "source_references": sorted(rows.values(), key=lambda r: r["path"]),
        "production_pointer_write_performed": False,
    }
    write(release / "manifest.json", manifest)
    (release / "manifest.sha256").write_text(digest(release / "manifest.json") + "\n", encoding="ascii")
    result = verify(release)
    write(AUDIT / "freeze_receipt.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-id", default=DEFAULT_ID)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--runtime", action="store_true",
                        help="Recheck pinned history bundles and entire forecast release")
    args = parser.parse_args()
    release = release_path(args.release_id)
    result = verify(release, args.runtime) if args.verify else freeze(release, args.release_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

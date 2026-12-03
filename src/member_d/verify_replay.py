"""Verify the pinned Stage 2 acceptance bundle before replaying the dashboard."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "outputs/member_D_stage2/acceptance_v1/index.json"


def sha256(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--deep", action="store_true", help="also load all ten C source bundles")
    args = parser.parse_args()
    index = json.loads(INDEX.read_text(encoding="utf-8"))
    if index["status"] != "pass" or index["difference_count"]:
        raise ValueError("D acceptance has unresolved differences")
    checked = 0
    for relative, expected in index["frozen_sha256"].items():
        path = (ROOT / relative).resolve()
        if not path.is_relative_to(ROOT) or not path.is_file() or sha256(path) != expected:
            raise ValueError(f"Frozen replay input changed: {relative}")
        checked += 1
    for filename, expected in index["audit_files"].items():
        path = INDEX.parent / filename
        if not path.is_file() or sha256(path) != expected:
            raise ValueError(f"D audit evidence changed: {filename}")
        checked += 1
    report = {"status": "pass", "sha256_checked_files": checked,
              "deep_source_runs": None}
    if args.deep:
        from src.member_c.stage2_v2_reader import load_stage2_v2

        bundle = load_stage2_v2()
        for case in bundle.cases:
            bundle.load_source_run(case["case_id"])
        report["deep_source_runs"] = len(bundle.cases)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

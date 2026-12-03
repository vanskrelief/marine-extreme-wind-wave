"""Freeze/verify the VIS-02 implementation and acceptance evidence."""
import argparse
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"outputs/vis_02_audit"
FILES=[
"assets/map/index.html","assets/map/vis_protocol.js",
"src/member_c/vis_map.py","src/member_c/vis_reader.py","src/member_c/history_page.py",
"src/member_c/forecast_map.py","src/member_c/satellite_map.py",
"tests/test_vis_map.py","tests/vis_map_lifecycle.cjs",
"scripts/check_vis_map.py","scripts/preview_vis_map.py","scripts/freeze_vis_map.py",
"docs/VIS-02_地图机制与点选协议.md","docs/VIS-v1.0_任务状态.md","README.md",
"outputs/vis_02_audit/checks.json","outputs/vis_02_audit/unit_tests.log",
"outputs/vis_02_audit/lifecycle.json","outputs/vis_02_audit/browser_evidence.json","outputs/vis_02_audit/map_browser.png"]
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def read(p):return json.loads(p.read_text(encoding="utf-8"))
def write(p,d):p.write_text(json.dumps(d,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
def safe(root,name):
    p=(root/name).resolve()
    if not p.is_relative_to(root.resolve()):raise ValueError("Path outside allowed root")
    return p
def verify(release):
    m=read(release/"manifest.json")
    if sha(release/"manifest.json")!=(release/"manifest.sha256").read_text().strip():raise ValueError("Manifest mismatch")
    if m["release_id"]!=release.name or m["status"]!="complete":raise ValueError("Release identity/status mismatch")
    actual={p.relative_to(release).as_posix() for p in release.rglob("*") if p.is_file()}
    assert actual==set(m["files"])|{"manifest.json","manifest.sha256"}
    for name,expected in m["files"].items():
        assert sha(safe(release,name))==expected,name
    ref=m["source_diagnostics"]
    assert sha(safe(ROOT,ref["manifest_path"]))==ref["manifest_sha256"]
    drift=[name for name,h in m["files"].items() if not (ROOT/name).is_file() or sha(ROOT/name)!=h]
    return {"status":"passed","release_id":m["release_id"],"file_count":len(m["files"]),
            "source_diagnostics":ref,"source_worktree_drift":drift}
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify",action="store_true")
    parser.add_argument("--release-id",default="vis-02-20261103-v1")
    args=parser.parse_args()
    if not re.fullmatch(r"vis-02-\d{8}-v[1-9]\d*",args.release_id):raise ValueError("Invalid release id")
    release=OUT/"releases"/args.release_id
    if args.verify:result=verify(release)
    else:
        if release.exists():raise FileExistsError("Use --verify or choose a new release-id")
        checks=read(OUT/"checks.json");browser=read(OUT/"browser_evidence.json")
        assert checks["status"]==browser["status"]=="passed"
        assert all(browser[k] for k in ["sameInstance","sameView","pointPreserved","offlineButton"])
        diag=checks["source_diagnostics"]
        ref={"run_id":diag["run_id"],"manifest_path":"outputs/member_B_vis_v1/releases/"+diag["run_id"]+"/manifest.json",
             "manifest_sha256":diag["manifest_sha256"]}
        assert sha(ROOT/ref["manifest_path"])==ref["manifest_sha256"]
        release.mkdir(parents=True)
        files={}
        for name in FILES:
            src=safe(ROOT,name);dst=safe(release,name);dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(src,dst);files[name]=sha(dst);assert sha(src)==files[name]
        m={"schema_version":"vis-02-implementation-release-1.0.0","status":"complete","release_id":args.release_id,
           "frozen_utc":datetime.now(timezone.utc).isoformat(),"source_diagnostics":ref,"files":files,
           "scope":"VIS-02 lifecycle/identity/selection protocol/offline map; no new scientific computation"}
        write(release/"manifest.json",m)
        (release/"manifest.sha256").write_text(sha(release/"manifest.json")+"\n",encoding="ascii")
        result=verify(release)
        write(OUT/"index.json",dict(result,manifest_path=(release/"manifest.json").relative_to(ROOT).as_posix(),
                                   manifest_sha256=sha(release/"manifest.json"),next_task="VIS-03"))
    print(json.dumps(result,ensure_ascii=False,indent=2))
if __name__=="__main__":main()

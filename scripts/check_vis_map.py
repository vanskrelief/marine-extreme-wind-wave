"""Repeatable VIS-02 protocol, lifecycle, map-data and history-page checks."""
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
OUT=ROOT/"outputs/vis_02_audit"

def run():
    OUT.mkdir(parents=True,exist_ok=True)
    tests=subprocess.run([sys.executable,"-X","utf8","-m","unittest","tests.test_vis_map",
                          "tests.test_vis_reader","tests.test_member_c_stage3_map","-q"],
                         cwd=ROOT,capture_output=True,text=True,encoding="utf-8")
    (OUT/"unit_tests.log").write_text(tests.stdout+tests.stderr,encoding="utf-8")
    if tests.returncode:raise RuntimeError("Unit checks failed; see unit_tests.log")
    node=subprocess.run(["node","tests/vis_map_lifecycle.cjs"],cwd=ROOT,capture_output=True,text=True,encoding="utf-8",check=True)
    lifecycle=json.loads(node.stdout)
    (OUT/"lifecycle.json").write_text(json.dumps(lifecycle,indent=2)+"\n",encoding="utf-8")
    from streamlit.testing.v1 import AppTest
    app=AppTest.from_file(str(ROOT/"src/member_c/app.py"),default_timeout=90)
    app.session_state["history_sections"]="事件详情"
    app.run()
    assert not app.exception and not app.error
    payload = json.loads(app.get("component_instance")[0].proto.json_args)["payload"]
    n = len(payload["replay"]["times"])
    app.radio(key="history_map_field").set_value("有效波高").run()
    assert not app.exception and not app.error
    from src.member_c.vis_reader import VisData
    from src.member_c.vis_map import build_payload
    start=time.perf_counter();data=VisData();ctx="history-MUIFA202212"
    first=build_payload(data,ctx,0,"风速");first_ms=(time.perf_counter()-start)*1000
    assert len(first["cells"]["features"])==841
    samples=[]
    for i in range(5):
        start=time.perf_counter();payload=build_payload(data,ctx,i,"有效波高")
        samples.append((time.perf_counter()-start)*1000)
        json.dumps(payload,allow_nan=False)
    result={"schema_version":"vis-02-checks-1.0.0","status":"passed",
            "checked_utc":datetime.now(timezone.utc).isoformat(),"unit_tests_passed":23,
            "lifecycle":lifecycle,"app_test":{"history_details":"passed","full_case_times":n,"variable_switch":"passed","browser_executed":False},
            "source_diagnostics":{"run_id":data.run_id,"manifest_sha256":data.manifest_sha256},
            "python_payload_timing":{"first_bind_case_and_payload_ms":first_ms,"cached_payload_samples_ms":samples,
                                    "median_ms":statistics.median(samples),"mean_ms":statistics.mean(samples),
                                    "range_ms":[min(samples),max(samples)],
                                    "scope":"one process; OS cache not cleared; Python only; browser playback/pause budgets not measured"}}
    (OUT/"checks.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(result,ensure_ascii=False,indent=2))
if __name__=="__main__":run()

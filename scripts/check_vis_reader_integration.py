"""VIS-01 reader integration and Python-only latency measurements."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

def timed(fn):
    start=time.perf_counter(); result=fn()
    return result,(time.perf_counter()-start)*1000

def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def worker(entry):
    start=time.perf_counter()
    from src.member_c.vis_reader import VisData
    imported=(time.perf_counter()-start)*1000
    data,bind=timed(lambda:VisData(entry))
    cid="history-MUIFA202212"
    _,load=timed(lambda:data.context(cid))
    _,point=timed(lambda:data.point(cid,14,14))
    warm_point=[];warm_frame=[]
    for _ in range(5):
        _,elapsed=timed(lambda:data.point(cid,14,14));warm_point.append(elapsed)
        _,elapsed=timed(lambda:data.frame(cid,0));warm_frame.append(elapsed)
    return dict(import_ms=imported,bind_ms=bind,one_context_first_load_ms=load,
                first_point_after_context_load_ms=point,bind_context_point_total_ms=bind+load+point,
                warm_point_ms=warm_point,warm_frame_ms=warm_frame)

def check(entry):
    import numpy as np
    import xarray as xr
    from src.member_c.vis_reader import VisData
    data=VisData(entry)
    root=(ROOT/entry).parent
    rows=[];frames_checked=points_checked=0
    for info in data.contexts():
        cid=info["context_id"];ctx=data.context(cid);folder=root/info["path"]
        with xr.open_dataset(folder/"frames.nc",engine="h5netcdf") as ds:
            original=ds.load()
        for i in range(info["frame_count"]):
            actual=data.frame(cid,i)
            xr.testing.assert_equal(actual["fields"],original.isel(valid_time=i))
            for name in ("current_track","current_geometry"):
                assert all(f["properties"]["valid_time_utc"]==actual["valid_time_utc"]
                           for f in actual[name]["features"])
            frames_checked+=1
        for y,x in ((0,0),(1,5),(14,14),(28,28)):
            actual=data.point(cid,y,x)
            for i,row in enumerate(actual["series"]):
                for name in ("u10","v10","u10_speed","hs","wind_threshold_ms","hs_threshold_m",
                             "analysis_valid","compound_state","wind_from_deg"):
                    expected=original[name].values[i,y,x]
                    if np.isfinite(expected): assert row[name]==float(expected),(cid,name,i)
                    else: assert row[name] is None
            if ctx["mode"]=="forecast":
                assert all("init_time" in r and "lead_hours" in r for r in actual["series"])
            points_checked+=1
        assert data.select_point(cid,0,0)["status"]=="out_of_domain"
        rows.append(dict(context_id=cid,frame_count=info["frame_count"],status="passed"))
    cid="forecast-2026110200"
    missing=data.select_point(cid,118,34)
    p=data.point(cid,missing["grid_latitude_index"],missing["grid_longitude_index"])
    assert p["statistics"]["n_wind_valid"]==25 and p["statistics"]["n_wave_valid"]==0
    assert data.point(cid,1,5)["statistics"]["n_unknown"]==25
    regional=data.regional(cid)
    assert sum(r["active_event_family_count"] for r in regional)==0
    assert any(r["joint_exceedance_area_km2"]>0 for r in regional)
    p=data.point("history-HINNAMNOR202211",14,14)
    states={r["valid_time_utc"]:r for r in p["series"]}
    assert states["2022-08-31T21:00:00Z"]["wind_threshold_ms"]!=states["2022-09-01T00:00:00Z"]["wind_threshold_ms"]
    pulasan=json.loads((root/"contexts/history-PULASAN202414/events.json").read_text(encoding="utf-8"))
    inherited=[e for e in pulasan if not e["association_v2"]]
    assert len(inherited)==3
    assert all(e["canonical_family_association_v2"] and
               e["source_window_association_v2_status"]=="not_independently_evaluated_for_this_source_window"
               and e["canonical_family_association_scope"]=="canonical_source_window_only_not_current_case_reassessment"
               for e in inherited)
    trials=[]
    for _ in range(3):
        process=subprocess.run([sys.executable,"-X","utf8",str(Path(__file__).resolve()),
                                "--entry",str(entry),"--worker"],cwd=ROOT,capture_output=True,
                               text=True,encoding="utf-8",check=True)
        trials.append(json.loads(process.stdout))
    def summary(values):
        return dict(n=len(values),samples_ms=values,median_ms=statistics.median(values),
                    mean_ms=statistics.mean(values),min_ms=min(values),max_ms=max(values))
    perf={"measured_run_id":data.run_id,"measured_manifest_sha256":data.manifest_sha256,
          "trials":trials,"method":"3 fresh Python processes, one MUIFA context each, 5 warm queries per process; imports separate; OS cache not cleared; concurrent audit load possible; no browser/Streamlit/network measurement; no cross-scope 148-cycle speedup claim",
          "summaries":{key:summary([r[key] for r in trials]) for key in
                       ("bind_ms","one_context_first_load_ms","first_point_after_context_load_ms","bind_context_point_total_ms")}}
    for key in ("warm_point_ms","warm_frame_ms"):
        perf["summaries"][key]=summary([v for r in trials for v in r[key]])
    return dict(schema_version="vis-01-reader-integration-1.0.0",status="passed",
                generated_at_utc=datetime.now(timezone.utc).isoformat(),run_id=data.run_id,
                manifest_sha256=data.manifest_sha256,manifest_path=str(entry),
                context_count=len(rows),contexts=rows,frame_slices_checked_total=frames_checked,
                point_series_checked_total=points_checked,performance=perf,
                special_checks=["same_grid_missing_wave","missing_threshold_unknown","zero_formal_event_with_joint_exceedance",
                                "UTC_month_switch","forecast_init_and_lead","PULASAN_canonical_evidence_scope"],
                reader_source_sha256=digest(ROOT/"src/member_c/vis_reader.py"),
                integration_checker_sha256=digest(Path(__file__)),new_UI_or_browser_verified=False)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry",type=Path,required=True)
    parser.add_argument("--worker",action="store_true")
    args=parser.parse_args()
    result=worker(args.entry) if args.worker else check(args.entry)
    if not args.worker:
        path=ROOT/"outputs/vis_01_audit/reader_integration.json"
        path.parent.mkdir(exist_ok=True,parents=True)
        path.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(json.dumps({k:v for k,v in result.items() if k not in ("performance","contexts")},ensure_ascii=False,indent=2))
    else: print(json.dumps(result))
if __name__=="__main__":main()

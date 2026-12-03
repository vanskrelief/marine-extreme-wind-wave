"""Audit real forecast/replay bindings without installing synthetic score fixtures."""
from datetime import datetime, timezone
from pathlib import Path

from src.member_b.stage3_handoff_reader import digest, read_json
from src.member_c.forecast_reader import load_forecast
from src.member_c.verification_reader import forecast_result, replay_result
from src.member_c.vis_reader import VisData
from src.member_d.spatial_boundary_evidence_v1 import json_bytes

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'outputs/p4_04b_audit/verification-integration-20261107-v1'


def main():
    coverage_path = ROOT/'outputs/p4_03a_audit/p4-03a-20261106-v1/coverage.json'
    coverage = read_json(coverage_path)
    data = load_forecast()
    rows = []
    for row in coverage['cycles']:
        if row['sample_role'] == 'vis_display_regression':
            continue
        cycle = row['cycle_id']
        source = data.verification_source(cycle)
        result = forecast_result(data, cycle)
        assert result['status'] in ('available','not_published'), result
        rows.append({'view':'ordinary_forecast','cycle_id':cycle,'source':source,
            'same_bytes_as_frozen_candidate':source['event_masks_sha256']==row['published_files']['event_masks.nc']['sha256'],
            'result_status':result['status'], 'verification_run_id':result.get('verification_run_id')})
    vis = VisData()
    for row in vis.contexts():
        if row['mode'] != 'forecast':
            continue
        context = vis.context(row['context_id'])
        result = replay_result(context)
        assert result['status'] in ('available','not_published'), result
        rows.append({'view':'replay','cycle_id':context['cycle_id'], 'source_run_id':context['source_run_id'],
                     'result_status':result['status'], 'verification_run_id':result.get('verification_run_id')})
    files = ['src/member_c/verification_reader.py','src/member_c/verification_view.py',
             'src/member_c/forecast_reader.py','src/member_c/forecast_page.py',
             'tests/test_p4_verification_reader.py','scripts/audit_p4_04b_verification_reader.py']
    result = {'status':'passed','checked_at_utc':datetime.now(timezone.utc).isoformat(),
              'scope':'real_source_bindings_and_current_formal_result_availability',
              'forecast_run_id':data.run_id,'vis_run_id':vis.run_id,
              'frozen_coverage_sha256':digest(coverage_path), 'checks':rows,
              'formal_metrics_pointer_present':(ROOT/'outputs/p4_03c_audit/latest.json').exists(),
              'synthetic_fixtures_installed':False,
              'positive_formal_data_browser_acceptance':'pending_real_formal_release',
              'code_refs':{name:digest(ROOT/name) for name in files}}
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/'verification.json').write_bytes(json_bytes(result))
    print(__import__('json').dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()

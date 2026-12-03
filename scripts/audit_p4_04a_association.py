"""P4-04A real-source report/map evidence audit; browser validation is separate."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import io
import json
import zipfile

from src.member_b.typhoon_link_reader import ROOT, HISTORY_INDEX, load_association
from src.member_b.stage3_handoff_reader import digest
from src.member_c.association_view import snapshot, map_layers, historical_snapshot
from src.member_c.briefing import build_brief, export_files, export_zip
from src.member_c.forecast_reader import load_forecast, pointer_value
from src.member_c.forecast_map import build_forecast_payload
from src.member_c.review_store import ReviewStore
from src.member_c.stage2_v2_reader import load_stage2_v2


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')


def audit():
    data = load_forecast()
    reader = load_association(forecast_run_id=data.run_id)
    reader.assert_sources(forecast_manifest_sha256=data.contract['source']['manifest_sha256'])
    now = datetime.now(timezone.utc)
    out = ROOT/'outputs/p4_04a_audit'/('association-'+now.strftime('%Y%m%dT%H%M%SZ')+'-'+data.run_id[:12])
    out.mkdir(parents=True, exist_ok=False)
    cases = [('strict_unknown', '2026110600', 'strict_operational', 'unknown'),
             ('same_event_strict', '2026092706', 'strict_operational', 'unknown'),
             ('retrospective_support', '2026092706', 'retrospective_issued_as_of', 'single_candidate_support')]
    results = []

    def verify(value):
        for envelope in value['evidence']:
            ref = envelope['source']
            path = reader.root/ref['entry_key']
            assert digest(path) == ref['sha256']
            assert pointer_value(json.loads(path.read_text(encoding='utf-8')), ref['json_pointer']) == envelope['value']

    with TemporaryDirectory() as temporary:
        store = ReviewStore(Path(temporary)/'unused.db')
        for name, cycle, mode, expected in cases:
            event = data.events(cycle)[0]
            value = snapshot(reader, event['event_version_id'], mode=mode)
            assert value['event']['association_status'] == expected
            verify(value)
            brief = build_brief(data, cycle, event['event_version_id'], store,
                                generated_at=now.isoformat(), include_demo_impacts=False, association=value)
            assert not any(e['source']['entry_key'].startswith(('point/', 'area/')) for e in brief['evidence'].values())
            files = export_files(brief)
            manifest = json.loads(files['manifest.json'])
            assert all(hashlib.sha256(files[k]).hexdigest() == v for k, v in manifest['files'].items())
            archive = export_zip(files)
            with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
                assert set(zipped.namelist()) == set(files)
                assert all(zipped.read(k) == v for k, v in files.items())
            assert json.loads(files['brief.json'])['association_v2'] == value
            assert b'<script>' not in files['brief.html']
            time = event['start_utc']
            payload = build_forecast_payload(data, cycle, time, event['event_version_id'], '风速', association=value)
            layers = map_layers(value, time)
            assert payload['track'] == layers['track']
            assert payload['current'] == layers['current']
            if expected == 'unknown':
                assert payload['track']['features'] == []
            else:
                assert value['event']['supported_storm_ids'] == ['202626']
                assert payload['track']['features']
            dest = out/name
            dest.mkdir()
            for key, content in files.items():
                (dest/key).write_bytes(content)
            (dest/'report.zip').write_bytes(archive)
            write(dest/'map_association.json', layers)
            results.append({'case': name, 'cycle_id': cycle, 'mode': mode,
                            'association_status': expected, 'event_id': event['event_version_id'],
                            'report_id': brief['brief_id'], 'source_envelopes_verified': len(value['evidence']),
                            'map_feature_count': len(layers['track']['features'])})
        assert not store.path.exists()
    assert data.events('2026110200') == []
    history = load_stage2_v2()
    reader.assert_sources(historical_index_sha256=digest(ROOT/HISTORY_INDEX))
    rows = reader.events(chain='historical')
    assert {row['event_id'] for row in rows} == {row['catalog_id'] for row in history.events}
    historical = []
    for status in ('single_candidate_support', 'unknown'):
        row = next(row for row in rows if row['association_status'] == status)
        value = historical_snapshot(history, row['event_id'])
        assert value['status'] == 'available'
        verify(value)
        write(out/('history-'+status+'.json'), value)
        historical.append({'event_id': row['event_id'], 'association_status': status,
                           'source_envelopes_verified': len(value['evidence'])})
    code = ['src/member_c/association_view.py', 'src/member_c/briefing.py', 'src/member_c/briefing_page.py',
            'src/member_c/report_presentation.py', 'src/member_c/forecast_page.py', 'src/member_c/forecast_map.py',
            'src/member_c/history_page.py', 'src/member_c/vis_map.py', 'assets/map/index.html',
            'scripts/audit_p4_04a_association.py']
    report = {'status': 'passed', 'scope': 'published_sources_exports_and_map_payloads',
              'checked_at_utc': now.isoformat(), 'forecast_run_id': data.run_id,
              'forecast_contract': data.contract['source'], 'association_run_id': reader.run_id,
              'association_manifest_sha256': digest(reader.root/'manifest.json'),
              'forecast_cases': results, 'zero_event_cycle': '2026110200', 'zero_event_count': 0,
              'historical_catalog_count': len(rows), 'historical_cases': historical,
              'browser_validation': 'pending_control_tool_could_not_verify_browser_url',
              'independent_scoring_enabled': False,
              'code_refs': [{'path': key, 'sha256': digest(ROOT/key)} for key in code]}
    write(out/'verification.json', report)
    write(out/'manifest.json', {'status': 'complete', 'scope': report['scope'],
          'files': {p.relative_to(out).as_posix(): digest(p) for p in sorted(out.rglob('*')) if p.is_file()}})
    print(json.dumps({'status': 'passed', 'output': str(out), 'forecast_run_id': data.run_id,
                      'historical_catalog_count': len(rows)}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    audit()

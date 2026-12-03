"""Verify browser-downloaded P4-04A report bytes against frozen source evidence."""
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import io
import json
import zipfile
import csv
import xml.etree.ElementTree as ET

from src.member_b.stage3_handoff_reader import digest, safe_path
from src.member_c.forecast_reader import ROOT, pointer_value

OUT = ROOT/'outputs/p4_04a_audit/browser-20261107-v1'


def verify(path, cycle, mode, expected):
    raw = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert set(archive.namelist()) == set(manifest['files']) | {'manifest.json'}
        for key, checksum in manifest['files'].items():
            assert hashlib.sha256(archive.read(key)).hexdigest() == checksum
        brief = json.loads(archive.read('brief.json'))
        assert brief['cycle_id'] == cycle
        association = brief['association_v2']
        assert association['availability_mode'] == mode
        assert association['event']['association_status'] == expected
        assert association['event']['event_id'] == brief['event_version_id']
        assert association['sources']['forecast_run_id'] == brief['handoff_run_id']
        assoc_manifest = safe_path(ROOT, association['manifest_path'])
        assert digest(assoc_manifest) == association['manifest_sha256']
        main = ROOT/'outputs/member_B_stage3/automatic_forecasts/releases'/brief['handoff_run_id']
        assert digest(main/'manifest.json') == association['sources']['forecast_manifest_sha256']
        seen = {}
        for envelope in brief['evidence'].values():
            source = envelope['source']
            origin = (safe_path(assoc_manifest.parent, source['entry_key']) if 'association_run_id' in source
                      else safe_path(main, source['bundle_path']))
            if origin not in seen:
                assert digest(origin) == source['sha256']
                seen[origin] = json.loads(origin.read_text(encoding='utf-8'))
            assert pointer_value(seen[origin], source['json_pointer']) == envelope['value']
        assert not any(e['source']['entry_key'].startswith(('point/', 'area/')) for e in brief['evidence'].values())
        assert b'<script>' not in archive.read('brief.html')
        html = archive.read('brief.html').decode('utf-8')
        assert ('事后按发布时间回看' if mode == 'retrospective_issued_as_of' else '严格业务模式') in html
        if expected == 'single_candidate_support':
            assert association['event']['supported_storm_ids'] == ['202626']
            assert '202626' in html
        name = 'retrospective' if mode == 'retrospective_issued_as_of' else 'strict'
        (OUT/(name+'_report.zip')).write_bytes(raw)
        (OUT/(name+'_brief.json')).write_bytes(archive.read('brief.json'))
    return {'cycle_id': cycle, 'event_version_id': brief['event_version_id'], 'mode': mode,
            'association_status': expected, 'report_id': brief['brief_id'],
            'forecast_run_id': brief['handoff_run_id'], 'association_run_id': association['association_run_id'],
            'download_path': str(path), 'download_sha256': hashlib.sha256(raw).hexdigest(),
            'source_envelopes_verified': len(brief['evidence']), 'source_files_verified': len(seen)}


def verify_zero_point(path):
    from src.member_c.vis_reader import VisData
    with zipfile.ZipFile(path) as archive:
        assert set(archive.namelist()) == {'point_series.csv', 'point_statistics.csv', 'point_series.svg', 'provenance.json'}
        rows = list(csv.DictReader(io.StringIO(archive.read('point_series.csv').decode('utf-8-sig'))))
        provenance = json.loads(archive.read('provenance.json'))
        assert len(rows) == 25
        first = rows[0]
        manifest = ROOT/'outputs/member_B_vis_v1/releases'/first['dataset_version']/'manifest.json'
        data = VisData(manifest, expected_manifest_sha256=first['manifest_sha256'])
        cid = first['context_id']
        assert cid == 'forecast-2026110200'
        y, x = int(first['latitude_index']), int(first['longitude_index'])
        point = data.point(cid, y, x)
        assert provenance['context'] == data.context(cid)
        assert provenance['statistics'] == point['statistics']
        assert data.summary(cid)['events'] == {}
        for i, (row, original) in enumerate(zip(rows, point['series'])):
            assert row['valid_time_utc'] == original['valid_time_utc']
            assert int(row['frame_index']) == i and int(row['lead_hours']) == i*3
            assert row['cycle_id'] == '2026110200'
            assert json.loads(row['regional_event_ids']) == original['regional_event_ids']
            for key in ('u10_speed', 'hs', 'wind_threshold_ms', 'hs_threshold_m', 'wind_from_deg',
                        'wind_valid', 'wave_valid', 'analysis_valid', 'compound_state'):
                expected = original[key]
                if expected is None:
                    assert row[key] == ''
                else:
                    assert float(row[key]) == expected
        stats = list(csv.DictReader(io.StringIO(archive.read('point_statistics.csv').decode('utf-8-sig'))))
        for row in stats:
            expected = (point['statistics'][row['group']][row['metric']] if row['group'] in ('wind', 'wave')
                        else point['statistics'][row['metric']])
            assert json.loads(row['value']) == expected
        ET.fromstring(archive.read('point_series.svg'))
        dom = (OUT/'zero_point.dom.txt').read_text(encoding='utf-8')
        assert '2026-11-02T03:00:00Z' in dom
        assert f"风速 {point['series'][1]['u10_speed']:.2f} m/s" in dom
        assert f"Hs {point['series'][1]['hs']:.2f} m" in dom
    (OUT/'zero_point.zip').write_bytes(path.read_bytes())
    return {'status': 'passed', 'cycle_id': '2026110200', 'series_rows_verified': len(rows),
            'latitude': point['sample_coordinates']['latitude'], 'longitude': point['sample_coordinates']['longitude'],
            'current_valid_time': point['series'][1]['valid_time_utc'],
            'current_wind_speed': point['series'][1]['u10_speed'], 'current_hs': point['series'][1]['hs'],
            'manifest_sha256': first['manifest_sha256'], 'dataset_version': first['dataset_version'],
            'download_path': str(path), 'download_sha256': digest(path)}


def main():
    downloads = Path.home()/'Downloads'
    results = [verify(downloads/'分析报告与依据_2026110600.zip', '2026110600', 'strict_operational', 'unknown'),
               verify(downloads/'分析报告与依据_2026092706.zip', '2026092706',
                      'retrospective_issued_as_of', 'single_candidate_support')]
    zero = (OUT/'zero_event_report.dom.txt').read_text(encoding='utf-8')
    assert '2026-11-02 00:00 UTC' in zero and '所选版本没有已识别的风浪事件' in zero
    assert '下载中文报告' not in zero and '下载报告与完整资料包' not in zero
    strict = (OUT/'same_event_strict.dom.txt').read_text(encoding='utf-8')
    assert '2026-09-27 06:00 UTC' in strict and '严格业务模式：资料不足，关联未知。' in strict
    retro = (OUT/'retrospective_report.dom.txt').read_text(encoding='utf-8')
    assert '事后按发布时间回看：支持一个已提供的候选台风：202626。' in retro
    zero_point = verify_zero_point(downloads/'forecast-2026110200_20-16_6d18aeb9db9b.zip')
    forecast = (OUT/'forecast_retrospective_map.dom.txt').read_text(encoding='utf-8')
    assert '2026-09-27 06:00 UTC' in forecast and '台风路径与定位' in forecast
    assert '事后按发布时间回看：支持一个已提供的候选台风：202626。' in forecast
    history = (OUT/'history_map.dom.txt').read_text(encoding='utf-8')
    assert '2021-07-23T15:00:00Z · 70 / 136' in history
    assert '蓝色为有界插值定位' in history and '路径仅表示该来源案例的精确定位' not in history
    evidence = (OUT/'history_evidence.dom.txt').read_text(encoding='utf-8')
    assert '历史最佳路径证据（事后资料）' in evidence
    result = {'status': 'passed', 'scope': 'P4-04A_browser_acceptance',
              'checked_at_utc': datetime.now(timezone.utc).isoformat(), 'reports': results,
              'same_event_mode_switch': 'passed', 'zero_event_stale_report_removed': True,
              'zero_event_point_export': zero_point,
              'forecast_map_and_mode_labels': 'passed', 'historical_map_replay_and_evidence_labels': 'passed',
              'implementation': {'path': Path(__file__).resolve().relative_to(ROOT).as_posix(),
                                 'sha256': digest(Path(__file__))}}
    (OUT/'download_verification.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n',encoding='utf-8')
    (OUT/'manifest.json').write_text(json.dumps({'status': 'complete', 'scope': result['scope'],
        'files': {p.name: digest(p) for p in sorted(OUT.iterdir()) if p.is_file() and p.name != 'manifest.json'}},
        ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()

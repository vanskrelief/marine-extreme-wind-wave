"""Verify the frozen P4-05 candidate from its extracted project directory."""
import hashlib
import io
import json
from pathlib import Path
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.check_p4_03_continuous import check
from src.member_b.stage3_handoff_reader import digest, read_json, safe_path
from src.member_c.association_view import replay_snapshot
from src.member_c.briefing import export_files, export_zip
from src.member_c.forecast_reader import load_forecast
from src.member_c.verification_reader import replay_result
from src.member_c.vis_reader import VisData
from streamlit.testing.v1 import AppTest


def main():
    package = read_json(ROOT/'PACKAGE_INFO.json')
    assert package['delivery_status'] in ('acceptance_candidate', 'frozen_demo_snapshot')
    verified = check(safe_path(ROOT, package['verification_manifest']))
    assert verified['run_id'] == package['verification_run_id']
    assert verified['manifest_sha256'] == package['verification_manifest_sha256']
    assert {row['cycle_id'] for row in verified['comparisons']} == set(package['verified_cycles'])

    admission_path = safe_path(ROOT, package['window_admission_manifest'])
    admission = read_json(admission_path.parent/'metric_admission.json')

    replay = VisData()
    association_examples = []
    verified_replays = []
    for row in replay.contexts():
        if row['mode'] != 'forecast':
            continue
        context = replay.context(row['context_id'])
        ref = context.get('p4_04b', {}).get('association_release')
        if not ref or not context['event_identity_mapping']:
            continue
        evidence = replay_snapshot(context, next(iter(context['event_identity_mapping'])),
                                   'retrospective_issued_as_of')
        assert evidence['status'] == 'available', evidence
        assert evidence['association_run_id'] == ref['run_id']
        association_examples.append(context['cycle_id'])
        proof = context['p4_04b']['verification']
        if proof['status'] == 'available_at_publication':
            for item in proof['evidence'].values():
                assert digest(safe_path(ROOT, item['path'])) == item['sha256']
            result = replay_result(context)
            assert result['status'] == 'available' and result['verification_run_id'] == verified['run_id']
            verified_replays.append(context['cycle_id'])
    assert verified_replays == package['verified_replay_cycles'] and verified_replays

    cycle = verified_replays[0]
    app = AppTest.from_string('from src.member_c.forecast_page import render\nrender()', default_timeout=120)
    app.session_state['forecast_view'] = '单轮预报回放'
    app.session_state['forecast_area'] = '原研究区'
    app.session_state['vis_forecast_cycle'] = 'forecast-'+cycle
    app.run()
    assert not app.exception and not app.error
    assert any(button.label == '下载本轮回验指标与来源' for button in app.get('download_button'))
    app.session_state['forecast_cycle'] = cycle
    app.radio(key='forecast_view').set_value('单轮预报').run()
    assert not app.exception and not app.error
    assert any(button.label == '下载本轮回验指标与来源' for button in app.get('download_button'))
    forecast = load_forecast()

    def open_report(cycle_id):
        app.session_state['forecast_cycle'] = cycle_id
        app.session_state['forecast_selected_time'] = forecast.valid_times(cycle_id)[0]
        app.run()
        event = forecast.events(cycle_id)[0]['event_version_id']
        app.button(key='forecast_report_' + event).click().run()
        assert not app.exception and not app.error
        report = app.session_state['brief_snapshot']
        assert report['event_version_id'] == event
        return report

    brief = open_report(cycle)
    assert brief['cycle_id'] == cycle
    assert brief['handoff_run_id'] == package['forecast_run_id']
    association = brief['association_v2']
    assert association['status'] == 'available' and association['association_run_id'] == package['association_run_id']
    score = brief['continuous_verification']
    assert score['status'] == 'available' and score['verification_run_id'] == verified['run_id']
    assert len(score['rows']) == 58 and score['independent_process_count'] == 0
    report_downloads = {'下载中文报告（HTML）', '下载中文报告（Markdown）', '下载原始技术依据（JSON）', '下载报告与完整资料包（ZIP）'}
    assert report_downloads <= {button.label for button in app.get('download_button')}
    with ZipFile(io.BytesIO(export_zip(export_files(brief)))) as archive:
        assert archive.testzip() is None
        manifest = json.loads(archive.read('manifest.json'))
        for name, checksum in manifest['files'].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == checksum
        assert json.loads(archive.read('brief.json')) == brief
        assert '台风关联依据' in archive.read('brief.html').decode('utf-8')
    assert open_report('2026092706')['continuous_verification']['status'] == 'not_published'
    app.session_state['forecast_cycle'] = '2026110200'
    app.session_state['forecast_selected_time'] = forecast.valid_times('2026110200')[0]
    app.run()
    assert not app.exception and not app.error
    assert not any(button.label == '生成分析报告' for button in app.button)
    assert report_downloads.isdisjoint(button.label for button in app.get('download_button'))
    print(json.dumps({'status': 'passed', 'verification_run_id': verified['run_id'],
                      'comparisons': verified['comparisons'], 'report_cycle': cycle,
                      'report_archive_files': len(manifest['files']) + 1,
                      'replay_association_cycles': association_examples,
                      'verified_replay_cycles': verified_replays,
                      'window_admission_present': bool(admission)}, ensure_ascii=False))


if __name__ == '__main__':
    main()

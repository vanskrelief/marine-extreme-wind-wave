"""Bind observed browser replay acceptance to the validated diagnostic release."""
from pathlib import Path
from datetime import datetime, timezone
import json

from src.member_b.stage3_handoff_reader import digest, read_json

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'outputs/p4_04b_audit/browser-20261107-v1'


def main():
    def snapshot(name):
        return (OUT/(name+'.dom.txt')).read_text(encoding='utf-8')
    old = snapshot('old_session_locked')
    assert '已有新的过程资料可用' in old and '诊断版本 6d18aeb9db9b' in old
    strict = snapshot('replay_strict')
    assert '诊断版本 3a20dd72bbcf' in strict and '2026-09-27 06:00 UTC' in strict
    assert '严格业务模式：资料不足，关联未知。' in strict
    retro = snapshot('replay_retrospective')
    assert '事后按发布时间回看：支持一个已提供的候选台风：202626。' in retro
    assert 'checkbox "台风路径与定位" [checked]' in retro
    step = snapshot('replay_frame_3h')
    assert '2026-09-27T09:00:00Z · +3 h · 2 / 25' in step
    switched = snapshot('replay_strict_after_switch')
    assert '严格业务模式：资料不足，关联未知。' in switched
    assert '2026-09-27T09:00:00Z · +3 h · 2 / 25' in switched
    assert 'checkbox "台风路径与定位"' not in switched
    back = snapshot('replay_retrospective_3h')
    assert 'checkbox "台风路径与定位" [checked]' in back
    assert '2026-09-27T09:00:00Z · +3 h · 2 / 25' in back
    recent = snapshot('recent_replay')
    assert '起报 2026-11-06 00:00 UTC' in recent
    assert 'combobox "正式区域事件" [active]: 风浪事件 2' in recent
    assert 'radio "严格业务模式" [checked]' in recent
    for text in (strict, retro, recent):
        assert '该轮暂无回验结果。' in text
    release = ROOT/'outputs/member_B_vis_v1/releases/3a20dd72bbcfc5c681adfdedbf1d843c4069441919b204fd64887a761e94698f/manifest.json'
    receipt = ROOT/'outputs/p4_04b_audit/validations'/release.parent.name/'verification.json'
    manifest = read_json(release)
    verification = read_json(receipt)
    assert verification['status'] == 'passed' and verification['manifest_sha256'] == digest(release)
    result = {'status': 'passed', 'scope': 'p4-04b-representative-replay-browser-acceptance',
              'checked_at_utc': datetime.now(timezone.utc).isoformat(), 'run_id': manifest['run_id'],
              'manifest_sha256': digest(release), 'context_count': len(manifest['contexts']),
              'frame_count': sum(row['frame_count'] for row in manifest['contexts'].values()),
              'scientific_validation_sha256': digest(receipt),
              'checks': ['old_session_locked', 'explicit_adoption', 'formal_event_selection',
                         'mode_replaces_track', 'mode_preserves_frame', 'recent_second_event', 'no_unpublished_scores'],
              'code_refs': [{'path': key, 'sha256': digest(ROOT/key)} for key in
                            ['src/member_c/forecast_page.py', 'src/member_c/vis_map.py',
                             'src/member_c/association_view.py', 'scripts/audit_p4_04b_browser.py']]}
    (OUT/'verification.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n',encoding='utf-8')
    (OUT/'manifest.json').write_text(json.dumps({'status': 'complete', 'files': {
        path.name: digest(path) for path in sorted(OUT.iterdir()) if path.is_file() and path.name != 'manifest.json'}},
        ensure_ascii=False, indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()

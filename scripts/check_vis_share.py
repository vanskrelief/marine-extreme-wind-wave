"""Verify replay inputs, page binding and sample exports inside the unpacked project."""
import csv
import io
import json
from pathlib import Path
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from streamlit.testing.v1 import AppTest
from src.member_c.stage2_v2_reader import load_stage2_v2
from src.member_c.vis_export import build_point_export
from src.member_c.vis_map import point_diagnostic
from src.member_c.vis_reader import VisData


def main():
    data = VisData()
    history = load_stage2_v2()
    pointer = json.loads((ROOT/'outputs/member_B_vis_v1/latest.json').read_text(encoding='utf-8'))
    contexts = data.contexts()
    frames = 0
    for row in contexts:
        cid = row['context_id']
        ctx = data.context(cid)
        times = data.map_axes(cid)['valid_time']
        assert [r['valid_time_utc'] for r in data.regional(cid)] == times
        if ctx['mode'] == 'history':
            assert ctx['source_run_id'] == history.load_source_run(ctx['case_id']).run_id
        point = point_diagnostic(pointer['manifest_path'], data.manifest_sha256, cid, 0, 0)
        stats = point['statistics']
        selection = data.select_point(cid, stats['longitude'], stats['latitude'])
        with ZipFile(io.BytesIO(build_point_export(ctx, point, selection))) as archive:
            assert archive.testzip() is None
            evidence = json.loads(archive.read('provenance.json'))
            assert evidence['context']['manifest_sha256'] == data.manifest_sha256
            series = list(csv.DictReader(io.StringIO(archive.read('point_series.csv').decode('utf-8-sig'))))
            assert [r['valid_time_utc'] for r in series] == times
        frames += len(times)

    app = AppTest.from_file(str(ROOT/'src/member_c/app.py'), default_timeout=120)
    app.session_state['analysis_section'] = '历史分析'
    app.run()
    assert not app.exception and not app.error and len(app.dataframe[0].value) == len(history.events)
    app = AppTest.from_string('from src.member_c.forecast_page import _replay\n_replay()', default_timeout=120).run()
    assert not app.exception and not app.error
    cid = app.selectbox(key='vis_forecast_cycle').value
    component = app.get('component_instance')[0]
    payload = json.loads(component.proto.json_args)['payload']
    assert payload['manifest_sha256'] == data.manifest_sha256
    assert payload['context_id'] == cid
    replay = payload['replay']
    assert replay['lead_hours'] == data.context(cid)['lead_hours']
    print(json.dumps(dict(contexts=len(contexts), frames=frames, history_events=len(history.events),
                          forecast_replay_context=cid, exports_checked=len(contexts),
                          manifest_sha256=data.manifest_sha256), ensure_ascii=False))


if __name__ == '__main__':
    main()

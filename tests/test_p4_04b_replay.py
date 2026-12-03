"""Real published replay UI: mode switching must replace map evidence in-place."""
import json
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from src.member_c.vis_reader import VisData


class ReplayExtensionTests(unittest.TestCase):
    def test_replay_evidence_uses_frozen_source_and_rejects_forged_source(self):
        from src.member_c.association_view import replay_snapshot
        data = VisData()
        context = data.context('forecast-2026092706')
        source = next(iter(context['event_identity_mapping']))
        with patch('src.member_c.association_view.load_association', side_effect=ValueError('active moved')):
            value = replay_snapshot(context, source, 'retrospective_issued_as_of')
            self.assertEqual(value['status'], 'available')
            self.assertEqual(value['sources']['forecast_run_id'], context['source_run_id'])
        context['source_run_id'] = 'forged'
        self.assertEqual(replay_snapshot(context, source)['status'], 'unavailable')

    def test_new_cycles_event_identity_and_mode_isolation(self):
        data = VisData()
        self.assertTrue({'forecast-2026092706', 'forecast-2026110600', 'forecast-2026110200'} <=
                        {c['context_id'] for c in data.contexts()})
        app = AppTest.from_string('from src.member_c.forecast_page import _replay\n_replay()',
                                  default_timeout=60).run()
        self.assertFalse(app.exception)
        app.selectbox(key='vis_forecast_cycle').set_value('forecast-2026092706').run()
        event = next(w for w in app.selectbox if w.label == '正式区域事件')
        family = next(iter(data.summary('forecast-2026092706')['events']))
        event.set_value(family).run()
        self.assertFalse(app.exception)

        def payload():
            return json.loads(app.get('component_instance')[0].proto.json_args)['payload']

        strict = payload()
        self.assertEqual(strict['track']['features'], [])
        mode = next(w for w in app.radio if w.label == '台风路径资料模式')
        mode.set_value('retrospective_issued_as_of').run()
        self.assertFalse(app.exception)
        retro = payload()
        self.assertTrue(retro['track']['features'])
        self.assertNotEqual(strict['payload_identity'], retro['payload_identity'])
        self.assertIn('事后按发布时间回看', retro['status_note'])
        mode = next(w for w in app.radio if w.label == '台风路径资料模式')
        mode.set_value('strict_operational').run()
        self.assertEqual(payload()['track']['features'], [])
        app.selectbox(key='vis_forecast_cycle').set_value('forecast-2026110200').run()
        self.assertFalse(app.exception)
        self.assertFalse(any(w.label == '正式区域事件' for w in app.selectbox))
        self.assertTrue(any('暂无回验结果' in item.value for item in app.info))


if __name__ == '__main__':
    unittest.main()

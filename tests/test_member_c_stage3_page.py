"""双时间轴的真实 Streamlit 控件交互回归。"""
import unittest
from pathlib import Path
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from src.member_c.forecast_reader import ForecastReadError, load_forecast


class ForecastPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.forecast = load_forecast(legacy=True)

    def page(self):
        reader = patch('src.member_c.forecast_page.load_forecast', return_value=self.forecast)
        reader.start()
        self.addCleanup(reader.stop)
        app = AppTest.from_string('from src.member_c.forecast_page import render\nrender()', default_timeout=60)
        app.session_state['forecast_area'] = '原研究区'
        app.run()
        self.assertFalse(app.exception)
        return app

    def test_default_latest_and_source(self):
        app = self.page()
        self.assertEqual(app.selectbox(key='forecast_cycle').value, '2026092700')
        self.assertTrue(any('事后四轮' in r.value for r in app.info))
        self.assertTrue(any('本地资料就绪' in r.value for r in app.markdown))
        self.assertTrue(any('预报时效' == m.label and m.value == '0 h' for m in app.metric))

    def test_four_cycles_preserve_common_time(self):
        app = self.page()
        for cycle, lead in [('2026092606','18 h'),('2026092612','12 h'),('2026092618','6 h'),('2026092700','0 h')]:
            app.selectbox(key='forecast_cycle').set_value(cycle).run()
            self.assertFalse(app.exception)
            self.assertEqual(app.selectbox(key='forecast_time_widget').value,'2026-09-27T00:00:00Z')
            self.assertTrue(any(m.label=='预报时效' and m.value==lead for m in app.metric))

    def test_invalid_time_retained_until_explicit_selection(self):
        app = self.page()
        app.selectbox(key='forecast_cycle').set_value('2026092606').run()
        app.selectbox(key='forecast_time_widget').set_value('2026-09-26T06:00:00Z').run()
        app.selectbox(key='forecast_cycle').set_value('2026092700').run()
        self.assertEqual(app.selectbox(key='forecast_time_widget').value,'2026-09-26T06:00:00Z')
        self.assertTrue(any('没有自动换时间' in w.value for w in app.warning))
        self.assertEqual(len(app.metric),0)
        app.selectbox(key='forecast_time_widget').set_value('2026-09-27T03:00:00Z').run()
        self.assertTrue(any(m.label=='预报时效' and m.value=='3 h' for m in app.metric))

    def test_time_changes_do_not_change_cycle(self):
        app=self.page()
        app.selectbox(key='forecast_time_widget').set_value('2026-09-30T00:00:00Z').run()
        self.assertEqual(app.selectbox(key='forecast_cycle').value,'2026092700')
        self.assertTrue(any(m.label=='预报时效' and m.value=='72 h' for m in app.metric))
        self.assertTrue(any('无该事件轮廓' in r.value for r in app.markdown))

    def test_quality_and_association_update(self):
        app=self.page()
        app.selectbox(key='forecast_cycle').set_value('2026092606').run()
        self.assertTrue(any('台风关联' in r.value for r in app.caption))
        self.assertTrue(any('共同气候阈值' in r.value for r in app.caption))
        app.selectbox(key='forecast_cycle').set_value('2026092700').run()
        self.assertTrue(any('台风关联' in r.value for r in app.caption))

    def test_retired_forecast_entry_opens_map(self):
        root = Path(__file__).resolve().parents[1]
        app = AppTest.from_file(str(root / 'src/member_c/app.py'), default_timeout=60)
        app.session_state['analysis_section'] = '预报事件'
        with patch('src.member_c.map_home.render') as map_view:
            app.run()
        self.assertFalse(app.exception)
        sidebar = app.radio(key='analysis_section')
        self.assertNotIn('预报事件', sidebar.options)
        self.assertEqual(sidebar.value, '风浪事件地图')
        map_view.assert_called_once_with(forecast_selection=None)

    def test_reader_failure_is_visible(self):
        app=self.page()
        with patch('src.member_c.forecast_page.load_forecast',side_effect=ForecastReadError('integrity_error','test')):
            app.run()
        self.assertFalse(app.exception)
        self.assertTrue(any('预报数据暂时无法读取' in e.value for e in app.error))
        self.assertEqual(len(app.metric),0)


if __name__=='__main__':
    unittest.main()

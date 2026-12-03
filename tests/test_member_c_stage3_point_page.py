from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from src.member_c.forecast_reader import load_forecast, ForecastData
from src.member_c.target_page import point_figure, window_figure, summary_rows, state_label


class PointDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.result = load_forecast().target_results('point')

    def test_fixed_curves_and_null_gap(self):
        r = deepcopy(self.result)
        s = next(s for s in r['samples'] if s['valid_time_utc'] == r['windows'][0]['window_start'])
        s['wind_ms'] = None
        fig = point_figure(r['samples'], r['windows'], r['parameters'])
        self.assertIsNone(fig.data[0].y[0])
        self.assertFalse(fig.data[0].connectgaps)
        self.assertEqual(len(fig.data), 8)
        for trace in fig.data:
            self.assertEqual(len(trace.x), 19)
            self.assertEqual(trace.x[0], r['windows'][0]['window_start'])
            self.assertEqual(trace.x[-1], r['windows'][0]['window_end'])

    def test_summary_reads_published_duration(self):
        w = deepcopy(self.result['windows'])
        w[0]['hours_by_state']['triggered'] = 123.456
        self.assertEqual(summary_rows(w)[0]['按演示规则触发限制（h）'], 123.456)

    def test_unknown_and_terminal_not_extended(self):
        w = deepcopy(self.result['windows'])
        w[0]['windows'][0]['state'] = 'insufficient_information'
        fig = window_figure(w)
        self.assertEqual(fig.data[0].name, '信息不足')
        self.assertEqual(fig.data[0].line.color, '#8c8c8c')
        self.assertEqual(fig.data[0].x[-1], w[0]['window_end'])
        full = load_forecast().target_results('point', scope='full_forecast_horizon')
        self.assertTrue(all(w['estimated_duration_hours'] == 72 for w in full['windows']))
        self.assertEqual(state_label('unrecognized'), '信息不足')


class PointPageTests(unittest.TestCase):
    def app(self):
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'src/member_c/app.py'), default_timeout=30)
        app.session_state['analysis_section'] = '目标影响'
        return app.run()

    def test_default_and_cycle_time_pair_switches(self):
        app = self.app()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertEqual(len(app.get('plotly_chart')), 2)
        self.assertEqual(app.dataframe[0].value.iloc[0]['未触发所配置限制（h）'], 54)
        for cycle in ['2026092606', '2026092612', '2026092618', '2026092700']:
            app.selectbox(key='point_cycle').set_value(cycle).run()
            self.assertFalse(app.exception)
        app.selectbox(key='point_time').set_value('2026-09-29T06:00:00Z').run()
        app.selectbox(key='point_pair').set_value(0).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)

    def test_full_horizon_and_return_to_other_pages(self):
        app = self.app()
        app.radio(key='point_scope').set_value('各轮完整预报窗口').run()
        self.assertFalse(app.exception)
        self.assertEqual(app.dataframe[0].value.iloc[0]['未触发所配置限制（h）'], 72)
        self.assertTrue(any('覆盖时段不同' in x.value for x in app.warning))
        app.radio(key='analysis_section').set_value('预报事件').run()
        self.assertFalse(app.exception)
        self.assertEqual(app.radio(key='forecast_view').value, '单轮预报')

    def test_missing_sample_and_noncomparable_revision(self):
        original = ForecastData.target_results
        def fixture(obj, *args, **kwargs):
            r = original(obj, *args, **kwargs)
            for s in r['samples']:
                s.update(state='insufficient_information', wind_ms=None, hs_m=None, missing_variables=['wind', 'wave'])
            for v in r['window_revisions']: v['status'] = 'not_comparable'
            return r
        with patch.object(ForecastData, 'target_results', fixture):
            app = self.app()
            self.assertFalse(app.exception)
            self.assertTrue(any('未展示修订数值' in x.value for x in app.warning))
            self.assertTrue(any('当前状态：信息不足' in x.value for x in app.markdown))

if __name__ == '__main__': unittest.main()

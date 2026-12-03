from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from src.member_c.forecast_reader import load_forecast, ForecastData
from src.member_c.area_page import area_figure, cell_figure, metric_rows

class AreaDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.data=load_forecast(); cls.r=cls.data.target_results('area')

    def test_published_ratios_not_recomputed(self):
        r=deepcopy(self.r)
        for s in r['samples']: s['coverage_fraction']=.123; s['exceedance_fraction']=None
        f=area_figure(r['samples'],r['windows'])
        self.assertEqual(len(f.data),8)
        self.assertEqual(len(f.data[0].x),19)
        self.assertIsNone(f.data[0].y[0])
        self.assertEqual(f.data[1].y[0],.123)
        self.assertFalse(f.data[0].connectgaps)
        self.assertIn('信息不足',[x['发布值'] for x in metric_rows(r['samples'][0])])

    def test_cells_preserve_unknown_and_outline(self):
        cells=self.data.area_cells('2026092700','2026-09-27T00:00:00Z')
        self.assertEqual(len(cells),12)
        cells[0]['state']='insufficient_information'
        f=cell_figure(cells,self.r['target'])
        self.assertEqual(f.data[0].fillcolor,'#8c8c8c')
        self.assertEqual(list(f.data[-1].x),[x[0] for x in self.r['target']['geometry']['coordinates'][0]])

class AreaPageTests(unittest.TestCase):
    def app(self):
        a=AppTest.from_file(str(Path(__file__).resolve().parents[1]/'src/member_c/app.py'),default_timeout=30)
        a.session_state['analysis_section']='目标影响';a.session_state['target_kind']='演示作业区'
        return a.run()

    def test_actual_durations_and_controls(self):
        a=self.app();self.assertFalse(a.exception);self.assertFalse(a.error)
        self.assertEqual(a.dataframe[0].value['按演示规则触发限制（h）'].tolist(),[54,51,54,54])
        self.assertEqual(len(a.get('plotly_chart')),3)
        for c in ['2026092606','2026092612','2026092618','2026092700']:
            a.selectbox(key='area_cycle').set_value(c).run();self.assertFalse(a.exception)
        a.selectbox(key='area_time').set_value('2026-09-29T06:00:00Z').run()
        for i in range(3):
            a.selectbox(key='area_pair').set_value(i).run();self.assertFalse(a.exception)
        self.assertFalse(a.error)

    def test_scope_and_point_return(self):
        a=self.app();a.radio(key='area_scope').set_value('各轮完整预报窗口').run()
        self.assertFalse(a.exception);self.assertTrue(any('覆盖时段不同' in x.value for x in a.warning))
        a.radio(key='target_kind').set_value('演示点').run()
        self.assertFalse(a.exception);self.assertFalse(a.error)
        self.assertEqual(len(a.get('plotly_chart')),2)

    def test_incomplete_coverage_and_noncomparable(self):
        original=ForecastData.target_results
        def fixture(obj,*args,**kwargs):
            r=original(obj,*args,**kwargs)
            for s in r['samples']:
                s.update(state='insufficient_information',geometry_status='outside_grid',coverage_fraction=0,exceedance_fraction=None)
            for v in r['window_revisions']: v['status']='not_comparable'
            return r
        with patch.object(ForecastData,'target_results',fixture):
            a=self.app();self.assertFalse(a.exception)
            self.assertTrue(any('区域信息不足' in x.value for x in a.warning))
            self.assertTrue(any('未展示修订数值' in x.value for x in a.warning))

if __name__=='__main__':unittest.main()

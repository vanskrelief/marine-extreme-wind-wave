from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from src.member_c.forecast_reader import load_forecast, ForecastReadError
from src.member_c.forecast_evolution import revision_rows,trend_figure,comparison_payload


class EvolutionDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.data=load_forecast(legacy=True)

    def test_revision_values_are_published_not_recalculated(self):
        r=deepcopy(self.data.adjacent_revisions()[-1])
        r['revision']['deltas']['hs']['peak_change']=123.456
        rows=revision_rows(r)
        self.assertEqual(rows[2]['修订（新−旧）'],'+123.456 m')
        self.assertIn('+6.000 h',rows[3]['修订（新−旧）'])

    def test_null_is_not_zero(self):
        r=deepcopy(self.data.adjacent_revisions()[0])
        r['revision']['deltas']['hs']['peak_change']=None
        self.assertEqual(revision_rows(r)[2]['修订（新−旧）'],'信息不足')

    def test_fixed_trend_uses_same_window(self):
        r=self.data.fixed_trends()[0];fig=trend_figure(r)
        self.assertEqual(list(fig.data[1].y),[c['peaks']['hs']['value'] for c in r['cycles']])
        self.assertEqual(fig.layout.meta['window']['sampled_span_hours'],54)
        self.assertEqual(fig.layout.xaxis.type,'category')
        self.assertFalse(fig.data[0].connectgaps)

    def test_overlay_preserves_geometries_and_pair_identity(self):
        ids=[]
        for r in self.data.adjacent_revisions():
            t='2026-09-27T00:00:00Z';p=comparison_payload(self.data,r,t)
            self.assertEqual(p['comparison_footprint'],self.data.geometry(r['old']['cycle_id'],t,r['old']['event_version_id']))
            self.assertEqual(p['footprint'],self.data.geometry(r['new']['cycle_id'],t,r['new']['event_version_id']))
            self.assertEqual(p['zmax'],7.5);ids.append(p['payload_identity'])
            self.assertEqual(p['peaks']['features'],[])
        self.assertEqual(len(set(ids)),3)

    def test_non_common_time_rejected(self):
        with self.assertRaises(ForecastReadError):comparison_payload(self.data,self.data.adjacent_revisions()[0],'2026-09-26T06:00:00Z')


class EvolutionPageTests(unittest.TestCase):
    def page(self):
        app=AppTest.from_file(str(Path(__file__).resolve().parents[1]/'src/member_c/app.py'),default_timeout=60).run()
        app.radio(key='analysis_section').set_value('预报事件').run()
        app.radio(key='forecast_view').set_value('跨轮演变').run()
        self.assertFalse(app.exception)
        return app

    def test_default_latest_pair_and_three_pairs(self):
        app=self.page()
        self.assertEqual(app.selectbox(key='evolution_pair').value,2)
        self.assertIn('-1.214',str(app.dataframe[1].value))
        for i in [0,1,2]:
            app.selectbox(key='evolution_pair').set_value(i).run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.dataframe[1].value),5)
            self.assertTrue(any('不是概率' in m.value for m in app.markdown))

    def test_fixed_mode_stability_and_back(self):
        app=self.page()
        app.radio(key='evolution_mode').set_value('固定四轮共同窗口').run()
        self.assertFalse(app.exception)
        self.assertTrue(any('54 h' in m.value for m in app.markdown))
        self.assertTrue(any('尚未稳定' in m.value for m in app.markdown))
        self.assertTrue(any('稳定性信息不足' in m.value for m in app.markdown))
        app.radio(key='forecast_view').set_value('单轮预报').run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key='forecast_cycle').value,'2026092700')

    def test_time_selector_is_common_window(self):
        app=self.page()
        app.selectbox(key='evolution_pair').set_value(0).run()
        app.selectbox(key='evolution_time_0').set_value('2026-09-29T06:00:00Z').run()
        self.assertFalse(app.exception)
        self.assertTrue(any('不是新增/移除分类差分' in c.value for c in app.caption))

    def test_unavailable_comparison_blocks_numeric_summary(self):
        rows=deepcopy(load_forecast().adjacent_revisions())
        for row in rows:
            row['window']['status']='information_insufficient'
            row['window']['reasons']=['fixture_missing_support']
        with patch('src.member_c.forecast_reader.ForecastData.adjacent_revisions',return_value=rows):
            app=self.page()
        self.assertTrue(any('窗口不可比较' in w.value for w in app.warning))
        self.assertEqual(len(app.metric),0)
        self.assertEqual(len(app.dataframe),1)


if __name__=='__main__':unittest.main()

"""Reports must retain real validated scores, coverage and exact source identities."""
import copy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from src.member_b.stage3_handoff_reader import read_json
from src.member_c.briefing import build_brief,export_files
from src.member_c.forecast_reader import load_forecast,pointer_value
from src.member_c.report_presentation import report_model
from src.member_c.review_store import ReviewStore
from src.member_c.verification_reader import forecast_result


class VerificationReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=Path(__file__).resolve().parents[1]
        if not (cls.root/'outputs/p4_03c_audit/latest.json').exists():
            raise unittest.SkipTest('Real formal verification release required')
        cls.data=load_forecast()
        cls.value=forecast_result(cls.data,'2026092606')
        if cls.value['status']!='available':
            raise unittest.SkipTest('This source does not contain the scored cycle')

    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store=ReviewStore(Path(temporary.name)/'reviews.db')

    def build(self,value=None,cycle='2026092606'):
        event=self.data.events(cycle)[0]['event_version_id']
        return build_brief(self.data,cycle,event,self.store,generated_at='2026-11-07T18:00:00Z',
            include_demo_impacts=False,verification=self.value if value is None else value)

    def test_actual_source_pointer_and_values_survive_exports(self):
        brief=self.build()
        self.assertEqual(brief['continuous_verification'],self.value)
        groups=[g for g in brief['sections'] if g['title']=='同期再分析回验（整轮原域）']
        envelope=brief['evidence'][groups[0]['items'][0]['evidence_id']]
        source=envelope['source']
        self.assertEqual(envelope['value'],pointer_value(read_json(self.root/source['path']),source['json_pointer']))
        files=export_files(brief)
        self.assertEqual(json.loads(files['brief.json'])['continuous_verification']['rows'],self.value['rows'])
        for name in ('brief.md','brief.html'):
            text=files[name].decode('utf-8')
            self.assertIn('同期再分析回验（整轮原域）',text)
            self.assertIn('完整 0–72 h',text)
            self.assertIn('6,728 / 6,728',text)
            self.assertIn('5,528 / 6,728',text)
            self.assertIn('独立可计分过程为 0',text)
        manifest=json.loads(files['manifest.json'])
        for name,checksum in manifest['files'].items():
            self.assertEqual(hashlib.sha256(files[name]).hexdigest(),checksum)
        self.assertFalse(self.store.path.exists())

    def test_unscored_cycle_does_not_inherit_nearby_results(self):
        value=forecast_result(self.data,'2026092706')
        self.assertEqual(value['status'],'not_published')
        brief=self.build(value,cycle='2026092706')
        model=report_model(brief)
        self.assertEqual(model['verification']['rows'],[])
        self.assertIn('暂无回验结果',model['verification']['note'])
        self.assertFalse(any('verification_run_id' in e['source'] for e in brief['evidence'].values()))

    def test_forged_metrics_cross_cycle_or_source_rejected(self):
        for kind in ('metric','cycle','source'):
            value=copy.deepcopy(self.value)
            if kind=='metric':value['rows'][0]['bias']+=1
            elif kind=='cycle':value['cycle_id']='2026092612'
            else:value['binding']['selected_forecast']['run_id']='wrong'
            with self.assertRaisesRegex(ValueError,'snapshot differs'):
                self.build(value)

    def test_app_replaces_cached_report_on_verification_availability_change(self):
        with (patch('src.member_c.forecast_reader.load_forecast',return_value=self.data),
              patch('src.member_c.briefing_page.ReviewStore',return_value=self.store)):
            event = self.data.events('2026092606')[0]['event_version_id']
            app = AppTest.from_string(f'''
from src.member_c.briefing_page import render_pinned_forecast_report
from src.member_c.forecast_reader import load_forecast
render_pinned_forecast_report(load_forecast(), '2026092606', {event!r}, 'strict_operational')
''', default_timeout=60)
            app.run()
            self.assertFalse(app.exception)
            original=app.session_state['brief_snapshot']
            self.assertEqual(original['continuous_verification']['status'],'available')
            unavailable={'status':'unavailable','cycle_id':'2026092606','diagnostic':'simulated failed validation'}
            with (patch('src.member_c.briefing_page.forecast_result',return_value=unavailable),
                  patch('src.member_c.verification_reader.forecast_result',return_value=unavailable)):
                app.run()
                self.assertFalse(app.exception)
                updated=app.session_state['brief_snapshot']
                self.assertNotEqual(updated['brief_id'],original['brief_id'])
                self.assertEqual(updated['continuous_verification']['status'],'unavailable')
                self.assertEqual(report_model(updated)['verification']['rows'],[])
                self.assertFalse(any('verification_run_id' in e['source'] for e in updated['evidence'].values()))
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state['brief_snapshot']['continuous_verification']['status'],'available')


if __name__=='__main__':
    unittest.main()

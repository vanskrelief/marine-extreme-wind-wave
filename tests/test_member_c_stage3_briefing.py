from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import json,hashlib,io,zipfile
from streamlit.testing.v1 import AppTest
from src.member_c.forecast_reader import load_forecast
from src.member_c.review_store import ReviewStore,subjects
from src.member_c.briefing import CORE_TEMPLATE_VERSION, build_brief,export_files,export_zip,markdown

class BriefTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.data=load_forecast()
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.store=ReviewStore(Path(self.tmp.name)/'reviews.db')
    def build(self,cycle='2026092700'):
        return build_brief(self.data,cycle,self.data.events(cycle)[0]['event_version_id'],self.store,generated_at='2026-10-03T00:00:00Z')
    def test_every_field_resolves_exactly(self):
        b=self.build()
        for e in b['evidence'].values():
            s=e['source'];self.assertEqual(e,self.data.value(s['entry_key'],s['json_pointer'],units=s['units']))
        for group in b['sections']:
            for item in group['items']:self.assertEqual(item['value'],b['evidence'][item['evidence_id']]['value'])
        self.assertFalse(self.store.path.exists())
        self.assertTrue(all(r['status']=='未审核' for r in b['human_review_snapshot']))
    def test_repeatable_and_exports(self):
        b=self.build();self.assertEqual(b,self.build());files=export_files(b)
        m=json.loads(files['manifest.json'])
        for name,h in m['files'].items():self.assertEqual(hashlib.sha256(files[name]).hexdigest(),h)
        with zipfile.ZipFile(io.BytesIO(export_zip(files))) as z:
            self.assertEqual(set(z.namelist()),set(files))
            self.assertEqual(json.loads(z.read('brief.json')),b)
    def test_null_and_first_cycle_no_comparison(self):
        b=self.build('2026092606');text=markdown(b)
        self.assertIn('没有已发布的前版对照',text)
        self.assertTrue(any(entry['value'] is None for entry in b['evidence'].values()))
        self.assertNotIn('风峰变化（新−旧）',text)
    def test_review_scope_and_html_escape(self):
        options=subjects(self.data, roots={('events/cycles/2026092700/events.json','/0'),
                                           ('events/cycles/2026092606/events.json','/0')})
        current=next(x['subject'] for x in options if x['subject']['subject_id']==self.data.events('2026092700')[0]['event_version_id'])
        other=options[0]['subject']
        self.store.append(other,'test','approved','other version')
        b=self.build();self.assertTrue(all(r['status']=='未审核' for r in b['human_review_snapshot']))
        self.store.append(current,'test','needs_revision','<script>alert(1)</script>')
        b=self.build();self.assertEqual(sum(r['latest_record'] is not None for r in b['human_review_snapshot']),1)
        self.assertNotIn(b'<script>',export_files(b)['brief.html'])
        self.assertIn(b'<script>alert(1)</script>',export_files(b)['brief.json'])
    def test_invalid_event_fails(self):
        with self.assertRaises(ValueError):build_brief(self.data,'2026092700','wrong',self.store)
    def test_page_generate_switch_and_refresh(self):
        with (patch('src.member_c.briefing_page.ReviewStore', return_value=self.store),
              patch('src.member_c.forecast_reader.load_forecast', return_value=self.data)):
            a = AppTest.from_string('''
import streamlit as st
from src.member_c.briefing_page import render_pinned_forecast_report
from src.member_c.forecast_reader import load_forecast
render_pinned_forecast_report(load_forecast(), *st.session_state['selection'])
''', default_timeout=30)

            def select(cycle, mode='strict_operational', event=None):
                if event is None:
                    event = self.data.events(cycle)[0]['event_version_id']
                a.session_state['selection'] = (cycle, event, mode)
                a.run()
                self.assertFalse(a.exception)

            select('2026092700')
            a.button(key='build_brief').click().run();self.assertFalse(a.exception);self.assertFalse(a.error)
            self.assertEqual(len(a.get('download_button')),4)
            select('2026092606')
            self.assertEqual(len(a.get('download_button')),4)
            core=a.session_state['brief_snapshot']
            self.assertEqual(core['cycle_id'],'2026092606')
            self.assertEqual(core['template_version'],CORE_TEMPLATE_VERSION)
            self.assertFalse(a.selectbox)
            self.assertFalse(a.radio)
            self.assertEqual(core['event_version_id'],self.data.events('2026092606')[0]['event_version_id'])
            self.assertFalse(any(s['source']['entry_key'].startswith(('point/','area/')) for s in core['evidence'].values()))
            a.button(key='build_brief').click().run();self.assertFalse(a.exception);self.assertFalse(a.error)
            select('2026092706')
            self.assertEqual(a.session_state['brief_snapshot']['association_v2']['event']['association_status'],'unknown')
            select('2026092706', 'retrospective_issued_as_of')
            retro=a.session_state['brief_snapshot']
            self.assertEqual(retro['association_v2']['event']['supported_storm_ids'],['202626'])
            select('2026092706')
            strict=a.session_state['brief_snapshot']
            self.assertEqual(strict['association_v2']['event']['association_status'],'unknown')
            self.assertNotEqual(strict['brief_id'],retro['brief_id'])
            select('2026110200', event=core['event_version_id'])
            self.assertTrue(a.error)
            self.assertEqual(len(a.get('download_button')),0)
            self.assertNotIn('brief_snapshot',a.session_state)
            self.assertFalse(self.store.path.exists())

if __name__=='__main__':unittest.main()

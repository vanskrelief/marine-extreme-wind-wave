"""Check that the pinned report carries review snapshots into its export."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
import json,io,zipfile,hashlib
from streamlit.testing.v1 import AppTest
from src.member_c.forecast_reader import load_forecast
from src.member_c.review_store import ReviewStore,subjects
from src.member_c.briefing import export_files,export_zip

class EndToEndTests(unittest.TestCase):
    def test_pinned_review_snapshot_withdraw_and_export(self):
        with TemporaryDirectory() as temp:
            store=ReviewStore(Path(temp)/'reviews.db')
            data = load_forecast()
            event = data.events('2026092700')[0]['event_version_id']
            options = subjects(data, roots={('events/cycles/2026092700/events.json', '/0')})
            subject = next(option['subject'] for option in options if option['subject']['subject_id'] == event)
            store.append(subject, '自动化临时测试', 'needs_revision', '测试报告读取人工记录')
            with (patch('src.member_c.briefing_page.ReviewStore', return_value=store),
                  patch('src.member_c.forecast_reader.load_forecast', return_value=data)):
                app = AppTest.from_string('''
import streamlit as st
from src.member_c.briefing_page import render_pinned_forecast_report
from src.member_c.forecast_reader import load_forecast
render_pinned_forecast_report(load_forecast(), *st.session_state['selection'], 'strict_operational')
''', default_timeout=40)
                app.session_state['selection'] = ('2026092700', event)
                app.run()
                self.assertFalse(app.exception);self.assertFalse(app.error)
                brief=app.session_state['brief_snapshot']
                review=next(r for r in brief['human_review_snapshot'] if r['subject']==subject)
                self.assertEqual(review['status'],'需修订／复核')
                files=export_files(brief)
                with zipfile.ZipFile(io.BytesIO(export_zip(files))) as z:
                    manifest=json.loads(z.read('manifest.json'))
                    for name,h in manifest['files'].items():self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(),h)
                    self.assertEqual(json.loads(z.read('brief.json'))['human_review_snapshot'],brief['human_review_snapshot'])
                head=store.records(subject)[-1]['review_id']
                store.append(subject,'自动化临时测试','withdrawn','测试撤回',head)
                self.assertEqual(review['status'],'需修订／复核')
                app.button(key='build_brief').click().run()
                fresh=app.session_state['brief_snapshot']
                self.assertTrue(any(r['status']=='已撤回，待重新审核' for r in fresh['human_review_snapshot']))
                app.session_state['selection'] = ('2026092606', data.events('2026092606')[0]['event_version_id'])
                app.run()
                self.assertEqual(len(app.get('download_button')),4)
                self.assertTrue(all(r['status']=='未审核' for r in app.session_state['brief_snapshot']['human_review_snapshot']))
                self.assertFalse(app.exception);self.assertFalse(app.error)

if __name__=='__main__':unittest.main()

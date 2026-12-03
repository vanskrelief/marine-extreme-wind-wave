from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from src.member_c.forecast_reader import load_forecast
from src.member_c.review_store import ReviewStore, ReviewError, subjects, subject_key

class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.options=subjects(load_forecast())
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=ReviewStore(Path(self.tmp.name)/'review.db');self.subject=deepcopy(self.options[0]['subject'])
    def test_no_implicit_writes_and_required_fields(self):
        self.assertEqual(self.store.records(),[]);self.assertFalse(self.store.path.exists())
        for reviewer,decision,comment in [('', 'approved','a'),('x','invalid','a'),('x','approved','')]:
            with self.assertRaises(ReviewError):self.store.append(self.subject,reviewer,decision,comment)
        self.assertFalse(self.store.path.exists())
    def test_append_supersede_withdraw_and_restart(self):
        first=self.store.append(self.subject,'测试审核员','approved','测试意见')
        second=self.store.append(self.subject,'测试审核员','withdrawn','撤回测试',first['review_id'])
        rows=ReviewStore(self.store.path).records(self.subject)
        self.assertEqual(len(rows),2);self.assertEqual(rows[0],first)
        self.assertEqual(second['supersedes_review_id'],first['review_id'])
        self.assertTrue(first['reviewed_at'].endswith('Z'))
    def test_version_and_cycle_isolation(self):
        self.store.append(self.subject,'test','approved','test')
        for field in ['handoff_run_id','section_run_id','subject_id']:
            other=deepcopy(self.subject);other[field]+='new'
            self.assertEqual(self.store.records(other),[])
        self.assertEqual(self.store.records(self.options[1]['subject']),[])
        self.assertEqual(len({subject_key(x['subject']) for x in self.options}),len(self.options))
    def test_conflict_and_idempotent_retry(self):
        r=self.store.append(self.subject,'test','approved','test',submission_id='once')
        self.assertEqual(self.store.append(self.subject,'test','approved','test',submission_id='once'),r)
        with self.assertRaises(ReviewError):self.store.append(self.subject,'test','approved','changed',submission_id='once')
        with self.assertRaises(ReviewError):self.store.append(self.subject,'test','rejected','stale')
        self.assertEqual(len(self.store.records()),1)
    def test_sql_update_delete_blocked(self):
        self.store.append(self.subject,'test','approved','test')
        with closing(sqlite3.connect(self.store.path)) as db:
            for sql in ["DELETE FROM reviews", "UPDATE reviews SET payload='{}'"]:
                with self.assertRaises(sqlite3.IntegrityError):db.execute(sql)
    def test_concurrent_only_one_head(self):
        first=self.store.append(self.subject,'test','approved','initial')
        def submit(n):
            try:return self.store.append(self.subject,'test','needs_revision',str(n),first['review_id'])
            except ReviewError:return None
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(submit,[1,2]))
        self.assertEqual(sum(r is not None for r in results),1)
        self.assertEqual(len(self.store.records()),2)
    def test_page_submit_and_subject_isolation(self):
        with patch('src.member_c.review_page.ReviewStore',return_value=self.store):
            a=AppTest.from_file(str(Path(__file__).resolve().parents[1]/'src/member_c/app.py'),default_timeout=30)
            a.session_state['analysis_section']='人工审核';a.run()
            self.assertFalse(a.exception);self.assertFalse(a.error);self.assertFalse(self.store.path.exists())
            a.text_input[0].set_value('测试审核员');a.text_area[0].set_value('仅测试临时库')
            a.button[0].click().run()
            self.assertEqual(self.store.records(),[])
            a.checkbox[0].check();a.button[0].click().run()
            self.assertFalse(a.exception);self.assertEqual(len(self.store.records()),1)
            # 模拟成功提交后再次填写/点击同一内容，不产生第二条记录。
            a.text_input[0].set_value('测试审核员');a.text_area[0].set_value('仅测试临时库')
            a.checkbox[0].check();a.button[0].click().run()
            self.assertEqual(len(self.store.records()),1)
            self.assertTrue(any('已经保存' in x.value for x in a.error))
            a.selectbox(key='review_subject').set_value(subject_key(self.options[1]['subject'])).run()
            self.assertTrue(any('当前人工状态：未审核' in x.value for x in a.markdown))
            self.assertFalse(a.error)

if __name__=='__main__':unittest.main()

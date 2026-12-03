"""浏览器导入导出的纯数据约束；测试记录不写入真人意见或浏览器。"""
from pathlib import Path
from html.parser import HTMLParser
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SelectOptionsTests(unittest.TestCase):
    def test_required_split_and_human_decision_choices_exist_as_actual_options(self):
        class Parser(HTMLParser):
            def __init__(self):
                super().__init__(); self.current = None; self.options = {}
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == 'select':
                    self.current = attrs.get('id'); self.options[self.current] = []
                if tag == 'option' and self.current:
                    self.options[self.current].append(attrs.get('value'))
            def handle_endtag(self, tag):
                if tag == 'select':
                    self.current = None
        parser = Parser(); parser.feed((ROOT / 'src/member_d/p4_review_workbench.html').read_text(encoding='utf-8'))
        self.assertEqual(parser.options['split'], ['', 'holdout_candidate', 'development', 'development_diagnostic'])
        self.assertEqual(parser.options['decision'], ['', 'accept_observed_window', 'needs_revision', 'insufficient_data'])
        self.assertEqual(parser.options['review_state'], ['', 'needs_revision', 'insufficient_data', 'accept_observed_window'])


@unittest.skipUnless(shutil.which('node'), 'Node is optional for development UI validation')
class HumanImportConflictTests(unittest.TestCase):
    def run_js(self, body):
        source = (ROOT / 'src/member_d/p4_review_workbench.html').read_text(encoding='utf-8')
        functions = source[source.index('function validRow'):source.index('for(const t of T)')]
        fixture = """
          const labels=new Map(), taskMap=new Map([['fixture',{task_id:'fixture',task_fingerprint:'frozen'}]]);
          const F={timing:'',footprint:'',typhoon_support:'',event_type:''};
          const r={task_id:'fixture',task_fingerprint:'frozen',actor_type:'human',reviewer:'synthetic_fixture',
            decision:'accept_observed_window',reference_scope:'observed_window',reviewed_at_utc:'2020-01-01T00:00:00Z',
            field_decisions:{timing:'accept',footprint:'accept',typhoon_support:'accept',event_type:'accept'}};
          const assert=require('node:assert/strict');
        """
        result = subprocess.run([shutil.which('node'), '-e', fixture + functions + body], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_duplicate_rows_and_conflicting_reviewers_are_rejected_without_partial_import(self):
        self.run_js("assert.throws(()=>loadRows([r,r]),/重复/);assert.equal(labels.size,0);loadRows([r]);"
                    "assert.throws(()=>loadRows([{...r,reviewer:'other_synthetic_fixture'}]),/冲突/);"
                    "assert.equal(labels.get('fixture').reviewer,'synthetic_fixture');")

    def test_stale_fingerprint_and_incomplete_four_field_acceptance_are_rejected(self):
        self.run_js("assert.throws(()=>loadRows([{...r,task_fingerprint:'stale'}]),/不匹配/);"
                    "assert.throws(()=>loadRows([{...r,field_decisions:{timing:'accept'}}]),/四项/);assert.equal(labels.size,0);")

    def test_valid_explicit_row_is_preserved_without_granting_a_scoring_field(self):
        self.run_js("loadRows([r]);assert.deepEqual(labels.get('fixture'),r);"
                    "assert.equal(labels.get('fixture').eligible_independent_scoring,undefined);")


if __name__ == '__main__':
    unittest.main()

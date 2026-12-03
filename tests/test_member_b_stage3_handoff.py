"""C 端标准库读取、拒绝损坏和迁移读取；不运行前端。"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from src.member_b.stage3_handoff_reader import Handoff,SCHEMA,digest,canonical_id,safe_path
from src.member_b import publish_stage3_handoff as run


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.release=self.root/'releases'/'test';self.release.mkdir(parents=True)
        self.identity={'fixture':'reader'};self.rid=canonical_id(self.identity)
        self.write('artifacts/point/samples.json',[{'evidence_id':'one','value':2}])
        h=digest(self.release/'artifacts/point/samples.json')
        self.write('artifacts/point/manifest.json',{'status':'complete','files':{'samples.json':h}})
        smh=digest(self.release/'artifacts/point/manifest.json')
        self.index={'schema_version':SCHEMA,'run_id':self.rid,'entries':{'point/samples.json':{'path':'artifacts/point/samples.json','sha256':h}},
                    'sections':{'point':{'root':'artifacts/point','manifest':{'path':'artifacts/point/manifest.json','sha256':smh}}},
                    'source_map':{'outputs/original/samples.json':{'path':'artifacts/point/samples.json','sha256':h}}}
        self.write('index.json',self.index)
        for name in ('provenance.json','delivery_summary.json'):self.write(name,{})
        for name in ('README.md','reader.py'):(self.release/name).write_text('fixture')
        self.seal()

    def write(self,name,value):
        path=self.release/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value),encoding='utf-8')

    def seal(self):
        self.write('manifest.json',{'status':'complete','schema_version':SCHEMA,'run_id':self.rid,'identity':self.identity,
                   'files':{p.relative_to(self.release).as_posix():digest(p) for p in self.release.rglob('*') if p.is_file() and p!=self.release/'manifest.json'}})
        (self.root/'latest.json').write_text(json.dumps({'status':'complete','run_id':self.rid,'manifest_path':'releases/test/manifest.json','manifest_sha256':digest(self.release/'manifest.json')}))

    def test_valid_read_and_relative_evidence(self):
        b=Handoff(self.root/'latest.json');self.assertEqual(b.entry('point/samples.json')[0]['value'],2)
        e=b.evidence({'path':'samples.json','field_or_json_pointer':'/0','evidence_id':'one'},'artifacts/point/samples.json')
        self.assertEqual(e['value']['value'],2)

    def test_source_map_relocation(self):
        b=Handoff(self.root/'latest.json')
        self.assertEqual(b.resolve({'path':'outputs/original/samples.json'},'index.json')['status'],'bundled')

    def test_external_reference_explicit(self):
        b=Handoff(self.root/'latest.json')
        self.assertEqual(b.resolve({'path':'data/original.grib','sha256':'abc'},'index.json')['status'],'external_archive_required')

    def test_tampered_file_rejected(self):
        self.write('artifacts/point/samples.json',[])
        with self.assertRaises(ValueError):Handoff(self.root/'latest.json')

    def test_missing_file_rejected(self):
        (self.release/'README.md').unlink()
        with self.assertRaises(ValueError):Handoff(self.root/'latest.json')

    def test_unlisted_file_rejected(self):
        (self.release/'extra.txt').write_text('extra')
        with self.assertRaises(ValueError):Handoff(self.root/'latest.json')

    def test_wrong_pointer_digest_rejected(self):
        p=self.root/'latest.json';d=json.loads(p.read_text());d['manifest_sha256']='0'*64;p.write_text(json.dumps(d))
        with self.assertRaises(ValueError):Handoff(p)

    def test_mixed_index_identity_rejected(self):
        self.index['run_id']='other';self.write('index.json',self.index);self.seal()
        with self.assertRaises(ValueError):Handoff(self.root/'latest.json')

    def test_index_hash_mismatch_rejected(self):
        self.index['entries']['point/samples.json']['sha256']='bad';self.write('index.json',self.index);self.seal()
        with self.assertRaises(ValueError):Handoff(self.root/'latest.json')

    def test_mixed_section_rejected(self):
        self.write('artifacts/point/samples.json',[]);self.seal()
        self.index['entries']['point/samples.json']['sha256']=digest(self.release/'artifacts/point/samples.json')
        self.index['source_map']['outputs/original/samples.json']['sha256']=digest(self.release/'artifacts/point/samples.json')
        self.write('index.json',self.index);self.seal()
        with self.assertRaises(ValueError):Handoff(self.root/'latest.json')

    def test_path_escape_rejected(self):
        for name in ('../outside','C:/outside','/outside','a\\b'):
            with self.assertRaises(ValueError):safe_path(self.release,name)

    def test_wrong_evidence_id_rejected(self):
        b=Handoff(self.root/'latest.json')
        with self.assertRaises(ValueError):b.evidence({'path':'samples.json','field_or_json_pointer':'/0','evidence_id':'wrong'},'artifacts/point/samples.json')

    def test_recheck_hash_after_open(self):
        b=Handoff(self.root/'latest.json');self.write('artifacts/point/samples.json',[])
        with self.assertRaises(ValueError):b.entry('point/samples.json')

    def test_failed_publish_preserves_pointer(self):
        before=(self.root/'latest.json').read_bytes()
        with patch.object(run,'load_inputs',return_value=(None,None,{'copies':{}})),patch.object(run,'metadata',side_effect=ValueError('fail')):
            with self.assertRaises(ValueError):run.publish(self.root)
        self.assertEqual((self.root/'latest.json').read_bytes(),before)


class ActualHandoffTests(unittest.TestCase):
    def test_portable_standard_library_reader_and_reference_integrity(self):
        with tempfile.TemporaryDirectory() as d:
            folder,summary=run.publish(Path(d)/'published')
            self.assertEqual(summary['event_version_count'],4);self.assertEqual(summary['family_count'],1)
            self.assertGreater(summary['json_pointer_refs_verified'],1000)
            moved=Path(d)/'portable';shutil.copytree(folder,moved)
            # -S 禁用 site-packages，证明只读入口不要求项目数值环境。
            result=subprocess.run([sys.executable,'-S',str(moved/'reader.py'),str(moved/'manifest.json')],cwd=d,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            b=Handoff(moved/'manifest.json')
            self.assertEqual(len(b.entry('area/area_samples.json')),100)
            self.assertEqual(len(b.entry('point/point_samples.json')),100)


if __name__=='__main__':unittest.main()

"""Check actual browser downloads against the exact archived verification release."""
from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import json
from pathlib import Path
import zipfile

from src.member_b.stage3_handoff_reader import canonical_id,digest,read_json,safe_path

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'outputs/p4_04b_audit/browser-verification-20261108-v1'


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows=[]
        self.row=None
        self.cell=None
    def handle_starttag(self,tag,attrs):
        if tag=='tr': self.row=[]
        if tag in ('td','th'): self.cell=''
    def handle_data(self,data):
        if self.cell is not None: self.cell+=data
    def handle_endtag(self,tag):
        if tag in ('td','th') and self.cell is not None:
            self.row.append(self.cell)
            self.cell=None
        if tag=='tr' and self.row is not None:
            self.rows.append(self.row)
            self.row=None


def checked(ref):
    path=safe_path(ROOT,ref['path'])
    assert digest(path)==ref['sha256'], ref['path']
    return path


def check(directory=OUT):
    directory=Path(directory)
    value=read_json(directory/'forecast_verification.json')
    assert value['status']=='available' and value['cycle_id']=='2026092606'
    manifest=read_json(checked(value['evidence']['manifest']))
    assert manifest['status']=='complete' and canonical_id(manifest['identity'])==value['verification_run_id']==manifest['run_id']
    assert manifest['identity']['mode']=='complete_cycle_reanalysis_verification'
    for name,checksum in manifest['files'].items():
        path=safe_path(checked(value['evidence']['manifest']).parent,name)
        assert digest(path)==checksum
    receipt=read_json(checked(value['evidence']['validation']))
    assert receipt['status']=='passed' and receipt['manifest_sha256']==value['evidence']['manifest']['sha256']
    source=value['evidence']['metrics']
    metrics=read_json(checked(source))
    cycle_index=int(source['json_pointer'].split('/')[-1])
    record=metrics['cycles'][cycle_index]
    assert record=={key:value[key] for key in ('cycle_id','sample_role','rows')}
    assert len(value['rows'])==58
    selected=value['binding']['selected_forecast']
    assert selected['event_masks_sha256']==manifest['identity']['forecast_files'][value['cycle_id']]['sha256']
    brief=read_json(directory/'report_2026092606.json')
    assert brief['cycle_id']=='2026092606' and brief['template_version']=='1.5.0'
    assert brief['handoff_run_id']==selected['run_id']
    assert brief['continuous_verification']==value
    matching=[e for e in brief['evidence'].values() if e['source'].get('verification_run_id')==value['verification_run_id']]
    assert len(matching)==1 and matching[0]['value']==record
    unscored=read_json(directory/'report_2026092706.json')
    assert unscored['cycle_id']=='2026092706' and unscored['continuous_verification']['status']=='not_published'
    assert not any('verification_run_id' in e['source'] for e in unscored['evidence'].values())
    with zipfile.ZipFile(directory/'report_2026092606.zip') as archive:
        exported={name:archive.read(name) for name in archive.namelist()}
    assert len(exported)==5
    export_manifest=json.loads(exported['manifest.json'])
    assert export_manifest['brief_id']==brief['brief_id']
    assert export_manifest['handoff_run_id']==brief['handoff_run_id']
    for name,checksum in export_manifest['files'].items():
        assert hashlib.sha256(exported[name]).hexdigest()==checksum
    assert json.loads(exported['brief.json'])==brief
    assert exported['brief.html']==(directory/'report_2026092606.html').read_bytes()
    page=exported['brief.html'].decode('utf-8')
    parser=Tables()
    parser.feed(page)
    expected=[]
    for row in record['rows']:
        if row['scope']!='band': continue
        # The first real release is single ERA5T. No mixed-version averaging is accepted here.
        assert set(row['reference_time_counts'])=={'ERA5T'}
        expected.append([('风速' if row['field']=='wind_speed' else '有效波高')+' ('+row['units']+')',
            row['lead_group'],'ERA5T',*[format(row[key],'.4f') for key in ('bias','mae','rmse')],
            f"{row['n_pairs']:,} / {row['n_expected_grid_times']:,}",
            f"{100*row['coverage_fraction']:.2f}%",f"{100*row['area_coverage_fraction']:.2f}%"])
    assert len(expected)==8 and all(row in parser.rows for row in expected)
    assert '完整 0–72 h' in page and '独立可计分过程为 0' in page
    assert '不能作为现场观测真值' in page
    for name,needle in [('forecast_scored.dom.txt','下载本轮回验指标与来源'),
                        ('forecast_unscored.dom.txt','该轮暂无回验结果。'),
                        ('report_scored.dom.txt','完整 0–72 h'),
                        ('report_unscored.dom.txt','该轮暂无回验结果。'),
                        ('report_zero.dom.txt','所选版本没有已识别的风浪事件')]:
        assert needle in (directory/name).read_text(encoding='utf-8')
    assert '下载本轮回验指标与来源' not in (directory/'forecast_unscored.dom.txt').read_text(encoding='utf-8')
    zero=(directory/'report_zero.dom.txt').read_text(encoding='utf-8')
    assert '下载中文报告' not in zero and '下载原始技术依据' not in zero
    code=['src/member_c/verification_reader.py','src/member_c/verification_presentation.py',
          'src/member_c/verification_view.py','src/member_c/forecast_reader.py','src/member_c/forecast_page.py',
          'src/member_c/briefing.py','src/member_c/briefing_page.py','src/member_c/report_presentation.py',
          'scripts/check_p4_04b_verification_exports.py','tests/test_p4_verification_report.py']
    return {'status':'passed','checked_at_utc':datetime.now(timezone.utc).isoformat(),
            'scope':'real_formal_verification_browser_display_and_actual_downloads',
            'verification_run_id':value['verification_run_id'],'forecast_run_id':brief['handoff_run_id'],
            'verification_manifest':value['evidence']['manifest'],'validation':value['evidence']['validation'],
            'browser_cycle':'2026092606','downloaded_metric_rows_verified':58,'html_metric_rows_verified':8,
            'zip_files_verified':5,'unscored_cycle_isolated':True,'zero_event_clears_report_downloads':True,
            'event_scores_generated':False,'independent_process_count':0,
            'code_refs':{name:digest(ROOT/name) for name in code}}


if __name__=='__main__':
    result=check()
    (OUT/'verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (OUT/'manifest.json').write_text(json.dumps({'status':'complete','files':{
        p.name:digest(p) for p in sorted(OUT.iterdir()) if p.is_file() and p.name!='manifest.json'}},
        ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))

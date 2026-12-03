"""从最终 ZIP 独立解压，并使用新建环境验证实际交付物。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

ROOT=Path(__file__).resolve().parents[1]
WORK=ROOT/'deliverables/team_share_20261012'
ZIP=ROOT/'deliverables/极端风浪_项目分享_20261012.zip'
revision = '--target-removal-20261014' in sys.argv
EXTRACT=WORK/('validation_extract_独立目录_20261014' if revision else 'validation_extract_独立目录')
PYTHON=WORK/'validation_env/Scripts/python.exe'

if EXTRACT.exists():
    raise ValueError('验证解压目录已存在，防止与旧文件混合。')
EXTRACT.mkdir()
with zipfile.ZipFile(ZIP) as archive:
    for name in archive.namelist():
        path=(EXTRACT/name).resolve()
        if not path.is_relative_to(EXTRACT.resolve()) or '\\' in name:
            raise ValueError('unsafe ZIP entry: '+name)
    archive.extractall(EXTRACT)
project=EXTRACT/'wind_wave_project'
env=os.environ.copy()
env['PYTHONPATH']=''
env['PYTHONUTF8']='1'
checks=[('target_entry_removed_runtime_20261014.log' if revision else 'extracted_runtime_check.log',
         ['scripts/check_share.py','--runtime']),
        ('target_entry_removed_pages_20261014.log' if revision else 'extracted_page_smoke.log',
         ['scripts/smoke_share.py'])]
results=[]
for filename,args in checks:
    path=WORK/filename
    with path.open('w',encoding='utf-8') as output:
        completed=subprocess.run([str(PYTHON),*args],cwd=project,env=env,
                                 stdout=output,stderr=subprocess.STDOUT,timeout=600)
    results.append({'check':args,'returncode':completed.returncode,'log':filename})
    print(filename,'exit code:',completed.returncode,flush=True)
    if completed.returncode:
        print(path.read_text(encoding='utf-8')[-5000:],flush=True)
        raise SystemExit(completed.returncode)
    print(path.read_text(encoding='utf-8')[-900:],flush=True)
info=json.loads((project/'PACKAGE_INFO.json').read_text(encoding='utf-8'))
receipt=json.loads((WORK/'package_receipt.json').read_text(encoding='utf-8'))
receipt.update({'validation_status':'passed','validation_environment':'fresh isolated Python 3.12.14 venv',
                'independent_extraction':str(project),'validation_checks':results,
                'pythonpath':'empty; package source resolved from extracted directory',
                'history_cases':info['history_case_count'],'history_events':info['historical_event_count']})
if revision:
    receipt.update({'frontend_revision':info['frontend_revision'],
                    'frontend_entries':info['frontend_entries']})
(WORK/'package_receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print('Final ZIP independent extraction and three entrances passed.' if revision else
      'Final ZIP independent extraction and four entrances passed.',flush=True)

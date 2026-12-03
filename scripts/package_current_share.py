"""打包当前界面及已验证成果，生成独立可迁移的分享快照。"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CURRENT = ROOT/'deliverables/team_share_20261010/wind_wave_project'
WORK = ROOT/'deliverables/team_share_20261012'
DEST = WORK/'wind_wave_project'
ZIP = ROOT/'deliverables/极端风浪_项目分享_20261012.zip'

# C 页面在当前运行副本中持续修订，不能用开发根目录的旧 C 代码覆盖。
sys.path.insert(0, str(CURRENT))
from src.member_c.forecast_reader import load_forecast
from src.member_c.stage2_v2_reader import load_stage2_v2
from src.member_b.stage3_handoff_reader import Handoff, digest, safe_path


def write(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')


def copy_file(source, relative):
    target = safe_path(DEST, relative)
    target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(source,target)


def copy_tree(source, relative, allowed=None):
    for file in sorted(source.rglob('*')):
        if not file.is_file() or '__pycache__' in file.parts or file.is_symlink():
            continue
        if allowed is not None and file.suffix.lower() not in allowed:
            continue
        name = (Path(relative)/file.relative_to(source)).as_posix()
        copy_file(file,name)


def create_snapshot():
    if DEST.exists():
        raise ValueError('新分享目录已经存在，请检查本次打包进度后继续，避免覆盖。')
    data, history = load_forecast(), load_stage2_v2()
    original = Handoff(CURRENT/'outputs/member_B_stage3/handoff/latest.json')
    DEST.mkdir(parents=True)
    copy_tree(CURRENT/'src','src',{'.py','.html','.js','.css'})
    for member in ('member_a','member_b','member_d'):
        copy_tree(ROOT/'src'/member,'src/'+member,{'.py'})
    copy_tree(CURRENT/'config','config',{'.json','.geojson','.yaml','.yml'})
    copy_tree(CURRENT/'assets/map','assets/map',{'.js','.css','.html','.json','.geojson','.mvt','.svg','.png','.txt'})
    for name in ('.streamlit/config.toml','requirements.txt','run_project.bat','share_path_map.json',
                 'scripts/check_share.py','scripts/smoke_share.py'):
        copy_file(CURRENT/name,name)
    (DEST/'requirements-development.txt').write_text(
        '-r requirements.txt\nscipy==1.18.1\nmatplotlib==3.11.2\nrequests==2.34.2\n'
        'cdsapi==0.7.7\nnetCDF4==1.7.4\neccodes==2.48.0\n',encoding='utf-8')

    # 历史案例源文件及全套产物有逐项哈希关系，保留被引用的元数据原字节。
    copy_file(CURRENT/'outputs/member_C_stage2_v2/handoff_v2_r02/index.json',
              'outputs/member_C_stage2_v2/handoff_v2_r02/index.json')
    for ref in history.index['references'].values():
        copy_file(safe_path(CURRENT,ref['path']),ref['path'])
    for case in history.cases:
        copy_tree(safe_path(CURRENT,case['run_directory']),case['run_directory'])
    for relative in json.loads((CURRENT/'share_path_map.json').read_text(encoding='utf-8')).values():
        copy_file(safe_path(CURRENT,relative),relative)
    for case in history.delivery['cases']:
        for key in ('case_cube','track_at_era5_times','baseline_thresholds','case_manifest'):
            copy_file(safe_path(CURRENT,case[key]),case[key])
    baselines=json.loads((CURRENT/'config/member_b_recent_forecasts_v1.json').read_text(encoding='utf-8'))['baselines']
    for ref in baselines:
        path=safe_path(CURRENT,ref['path'])
        if digest(path)!=ref['sha256']:
            raise ValueError('baseline differs: '+ref['path'])
        copy_file(path,ref['path'])

    # 仅收录当前预报发布包与原始四版基础包，其他中间发布版本不进入 ZIP。
    for bundle in (data._bundle,original):
        relative=bundle.root.relative_to(CURRENT).as_posix()
        copy_tree(bundle.root,relative)
        Handoff(DEST/relative/'manifest.json')
    copy_file(CURRENT/'outputs/member_B_stage3/handoff/latest.json','outputs/member_B_stage3/handoff/latest.json')
    contract=deepcopy(data.contract)
    contract['scope']='shared_verified_forecast_snapshot'
    contract['implementation_stage']='verified_portable_share'
    contract['source']['entry']=(data._bundle.root/'manifest.json').relative_to(CURRENT).as_posix()
    rows=data.cycles()
    first,last=rows[0]['cycle_id'],rows[-1]['cycle_id']
    summary=data._bundle.json('delivery_summary.json')
    last_label=summary['last_init_utc'].replace('T',' ')[:16]+' UTC'
    contract['display']['banner']=f'项目分享快照 · {len(rows)} 个起报版本 · 最新起报 {last_label} · 演示目标与规则'
    contract['display']['latest_label']='分享快照中的最新预报'
    contract['source']['on_version_change']='verify_and_publish_a_new_share_snapshot'
    contract_path=DEST/'config/member_c_shared_snapshot_v1.json'
    write(contract_path,contract)
    write(DEST/'config/forecast_active_source.json',{
        'contract_path':contract_path.relative_to(DEST).as_posix(),'contract_sha256':digest(contract_path),
        'status':'verified','update_mode':'shared_snapshot','adoption':'verified immutable published results'})
    page=DEST/'src/member_c/forecast_page.py'
    text=page.read_text(encoding='utf-8')
    old="    else:\n        st.caption(f\"所选回放集的最新轮：{time_label(contexts[cycles[-1]]['input_record']['init_time_utc'])}；不代表当前实时最新预报。\")"
    new="    elif data.contract['scope'] == 'shared_verified_forecast_snapshot':\n        st.caption(f\"分享快照中的最新起报：{time_label(contexts[cycles[-1]]['input_record']['init_time_utc'])}。本副本读取包内已验证成果；本机更新后台需另行部署。\")\n"+old
    if old not in text:
        raise ValueError('forecast snapshot caption location changed')
    page.write_text(text.replace(old,new),encoding='utf-8')

    report_cycle=next(r['cycle_id'] for r in reversed(rows) if data.events(r['cycle_id']))
    def label(cid):
        return datetime.strptime(cid,'%Y%m%d%H').strftime('%Y-%m-%d %H:%M UTC')
    facts={
        'HISTORY_CASES':len(history.cases),'HISTORY_EVENTS':len(history.events),'FORECAST_CYCLES':len(rows),
        'FIRST_INIT':label(first),'LAST_INIT':label(last),
        'LAST_VALID':summary['last_valid_time_utc'].replace('T',' ')[:16]+' UTC',
        'FORECAST_EVENTS':summary['event_version_count'],'FORECAST_FAMILIES':summary['family_count'],
        'REPORT_CYCLE':label(report_cycle)}
    guide=(ROOT/'scripts/templates/current_share_readme.md').read_text(encoding='utf-8')
    for key,value in facts.items():
        guide=guide.replace('@'+key+'@',str(value))
    if '@' in guide:
        raise ValueError('unresolved guide placeholders')
    (DEST/'README.md').write_text(guide,encoding='utf-8')
    write(DEST/'PACKAGE_INFO.json',{
        'version':'team-share-20261012','packaged_utc':datetime.now(timezone.utc).isoformat(),
        'mode':'portable_verified_snapshot','history_case_count':len(history.cases),
        'historical_event_count':len(history.events),'forecast_cycle_count':len(rows),
        'first_init_utc':summary['first_init_utc'],'last_init_utc':summary['last_init_utc'],
        'last_valid_time_utc':summary['last_valid_time_utc'],'forecast_run_id':data.run_id,
        'forecast_manifest_sha256':digest(data._bundle.root/'manifest.json'),
        'guidance':'README.md','excluded':['member step documents','revision notes','virtual environments',
            'personal credentials','human review database','raw long-term climate samples','obsolete forecast releases'],
        'automatic_update':'author backend deployed separately; not auto-installed by extraction'})
    # 阻止无关 Markdown、缓存、数据库或凭据混入。
    for file in DEST.rglob('*'):
        if not file.is_file():continue
        rel=file.relative_to(DEST)
        if '__pycache__' in rel.parts or file.suffix in ('.pyc','.sqlite3','.log') or file.name in ('.env','.cdsapirc'):
            raise ValueError('unwanted file: '+str(rel))
        if file.suffix=='.md' and rel.as_posix()!='README.md' and rel.parts[0]!='outputs':
            raise ValueError('process document: '+str(rel))
    files={p.relative_to(DEST).as_posix():digest(p) for p in sorted(DEST.rglob('*')) if p.is_file()}
    write(DEST/'share_manifest.json',{'schema_version':'wind-wave-team-share-v1',
        'revision':'portable-current-project-20261012','mutable_exclusions':['.venv','outputs/member_C_stage3/human_reviews'],
        'files':files})
    receipt={'project':str(DEST),'files':len(files)+1,'forecast_cycles':len(rows),
             'forecast_run_id':data.run_id,'latest_init_utc':summary['last_init_utc'],
             'longest_relative_path':max(files,key=len),'maximum_relative_path_length':max(map(len,files))}
    write(WORK/'package_receipt.json',receipt)
    print(json.dumps(receipt,ensure_ascii=False),flush=True)


def archive():
    manifest=json.loads((DEST/'share_manifest.json').read_text(encoding='utf-8'))
    for name,checksum in manifest['files'].items():
        if digest(safe_path(DEST,name))!=checksum:
            raise ValueError('changed before archiving: '+name)
    pending=ZIP.with_name(ZIP.stem+'.pending.zip')
    with zipfile.ZipFile(pending,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
        for name in sorted([*manifest['files'],'share_manifest.json']):
            archive.write(DEST/name,'wind_wave_project/'+name)
    with zipfile.ZipFile(pending) as archive:
        broken=archive.testzip()
        if broken:raise ValueError('ZIP corruption: '+broken)
        expected={'wind_wave_project/'+name for name in [*manifest['files'],'share_manifest.json']}
        if set(archive.namelist())!=expected:raise ValueError('ZIP inventory mismatch')
    pending.replace(ZIP)
    receipt=json.loads((WORK/'package_receipt.json').read_text(encoding='utf-8'))
    receipt.update({'zip':str(ZIP),'zip_bytes':ZIP.stat().st_size,'zip_sha256':digest(ZIP),'zip_crc':'passed'})
    write(WORK/'package_receipt.json',receipt)
    print(json.dumps(receipt,ensure_ascii=False),flush=True)


if __name__=='__main__':
    if '--zip' in sys.argv:archive()
    else:create_snapshot()

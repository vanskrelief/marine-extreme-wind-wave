"""构建组内运行分享包；原始交付与源码不改写，迁移适配仅写入副本。"""
from pathlib import Path
import hashlib,json,shutil,sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from src.member_c.stage2_v2_reader import load_stage2_v2
from src.member_c.forecast_reader import load_forecast

DEST=ROOT/'deliverables/team_share_20261010/wind_wave_project'

def copy_file(relative):
    source=ROOT/relative;target=DEST/relative
    if not source.is_file():raise FileNotFoundError(source)
    target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,target)

def copy_tree(relative,extensions=None):
    for file in (ROOT/relative).rglob('*'):
        if file.is_file() and '__pycache__' not in file.parts and (extensions is None or file.suffix in extensions):
            copy_file(file.relative_to(ROOT))

def build():
    if DEST.exists():raise ValueError('分享目录已存在，请采用新日期／版本，避免覆盖已验证包。')
    DEST.mkdir(parents=True)
    copy_tree('src',{'.py'})
    copy_tree('config',{'.json','.geojson','.yaml','.yml'})
    copy_tree('assets/map')
    # 原生解码/下载等可选源代码保留；演示不要求重跑其数据生成流程。
    copy_tree('scripts',{'.ps1'})
    history=load_stage2_v2()
    copy_file('outputs/member_C_stage2_v2/handoff_v2_r02/index.json')
    for ref in history.index['references'].values():copy_file(ref['path'])
    path_map={}
    for case in history.cases:
        folder=Path(case['run_directory']);copy_tree(folder)
        manifest=json.loads((ROOT/folder/'manifest.json').read_text(encoding='utf-8'))
        for ref in manifest['sources'].values():
            if isinstance(ref,dict) and ref.get('path'):
                original=Path(ref['path']);relative=original.relative_to(ROOT)
                copy_file(relative);path_map[ref['path']]=relative.as_posix()
    for case in history.delivery['cases']:
        for key in ('case_cube','track_at_era5_times','baseline_thresholds','case_manifest'):copy_file(case[key])
    forecast=load_forecast()
    copy_file('outputs/member_B_stage3/handoff/latest.json')
    copy_tree(forecast._bundle.root.relative_to(ROOT))
    (DEST/'share_path_map.json').write_text(json.dumps(path_map,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    # 迁移时不更改哈希保护的 JSON；在历史数据实际打开的位置重定位。
    (DEST/'src/member_c/share_paths.py').write_text("""from pathlib import Path
import json
ROOT=Path(__file__).resolve().parents[2]

def resolve_source_path(value):
    mappings=json.loads((ROOT/'share_path_map.json').read_text(encoding='utf-8'))
    if value not in mappings:
        raise ValueError('分享包中未登记来源路径：'+str(value))
    path=(ROOT/mappings[value]).resolve()
    if not path.is_relative_to(ROOT) or not path.is_file():
        raise ValueError('分享包来源文件缺失或越界：'+str(value))
    return path
""",encoding='utf-8')
    p=DEST/'src/member_c/page_reader.py';text=p.read_text(encoding='utf-8')
    text=text.replace('import pandas as pd','import pandas as pd\nfrom src.member_c.share_paths import resolve_source_path')
    text=text.replace('Path(track_source.get("path", "")) if track_source.get("path") else None','resolve_source_path(track_source["path"]) if track_source.get("path") else None');p.write_text(text,encoding='utf-8')
    p=DEST/'src/member_c/map_layers.py';text=p.read_text(encoding='utf-8').replace('import numpy as np','from src.member_c.share_paths import resolve_source_path\nimport numpy as np')
    text=text.replace('Path(ref["path"]).resolve()','resolve_source_path(ref["path"])');p.write_text(text,encoding='utf-8')
    print(json.dumps({'destination':str(DEST),'relocated_source_refs':len(path_map),'history_cases':len(history.cases),'forecast_cycles':len(forecast.cycles()),'files':sum(p.is_file() for p in DEST.rglob('*'))},ensure_ascii=False))

if __name__=='__main__':build()

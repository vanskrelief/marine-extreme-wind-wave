"""冻结 B→C 数值成果及只读接口；不修改既有发布。"""
import argparse
import json
from pathlib import Path
import shutil
import uuid

from .forecast_adapter import ROOT, SCHEMA_DOCUMENT, checked_path, read_json, require, resolve_reference_path
from .run_stage3_area_activity import load_inputs as area_inputs,verify_release as verify_area
from .run_stage3_four_cycles import content_id
from .prepare_stage3_forecasts import write_json
from .threshold_modes import sha256
from .stage3_handoff_reader import Handoff,SCHEMA,safe_path

CONFIG='config/member_b_stage3_handoff_v1.json'
GUIDE='docs/成员B第三阶段最终交付_B到C接入说明.md'
OUTPUT=ROOT/'outputs/member_B_stage3/handoff'


def collect_refs(value,refs,base=ROOT):
    if isinstance(value,dict):
        candidates=[]
        if isinstance(value.get('path'),str) and isinstance(value.get('sha256'),str):candidates.append((value['path'],value['sha256']))
        for key,path in value.items():
            if key.endswith('_path') and isinstance(path,str) and key[:-5]+'_sha256' in value:candidates.append((path,value[key[:-5]+'_sha256']))
        for path,h in candidates:
            if path != SCHEMA_DOCUMENT and not (ROOT/path).is_file():path=(base/path).resolve().relative_to(ROOT).as_posix()
            require(path not in refs or refs[path]==h,'来源哈希冲突: '+path);refs[path]=h
        for item in value.values():collect_refs(item,refs,base)
    elif isinstance(value,list):
        for item in value:collect_refs(item,refs,base)


def load_inputs():
    p=read_json(ROOT/CONFIG);require(p['version']==SCHEMA,'交付版本不符')
    loaded=area_inputs();verify_area(checked_path(p['sections']['area']).parent,loaded)
    copies={};refs={};sections={}
    for section,ref in p['sections'].items():
        manifest=checked_path(ref);m=read_json(manifest);require(m['status']=='complete','源发布未完成')
        section_root='artifacts/'+section
        sections[section]={'root':section_root,'source_manifest_ref':ref,'manifest':{'path':section_root+'/manifest.json','sha256':ref['sha256']}}
        for name,h in {**m['files'],'manifest.json':ref['sha256']}.items():
            source=safe_path(manifest.parent,name);require(sha256(source)==h,'源文件不符: '+name)
            original=source.relative_to(ROOT).as_posix();copies[section_root+'/'+name]={'path':original,'sha256':h}
            if source.suffix=='.json':collect_refs(read_json(source),refs,source.parent)
    collect_refs(p,refs)
    refs[SCHEMA_DOCUMENT]=sha256(resolve_reference_path(SCHEMA_DOCUMENT))
    for path,h in sorted(refs.items()):
        checked_path({'path':path,'sha256':h})
        if path.startswith('config/') or path==SCHEMA_DOCUMENT:copies['contracts/'+path]={'path':path,'sha256':h}
    for dest,source in [('README.md',GUIDE),('reader.py','src/member_b/stage3_handoff_reader.py')]:copies[dest]={'path':source,'sha256':sha256(ROOT/source)}
    identity={'schema_version':SCHEMA,'config_ref':{'path':CONFIG,'sha256':sha256(ROOT/CONFIG)},'copies':copies,
              'publisher_ref':{'path':'src/member_b/publish_stage3_handoff.py','sha256':sha256(ROOT/'src/member_b/publish_stage3_handoff.py')},
              'provenance_refs':[{'path':path,'sha256':h} for path,h in sorted(refs.items())]}
    return p,sections,identity


def metadata(loaded):
    p,sections,identity=loaded;rid=content_id(identity);copies=identity['copies']
    source_map={r['path']:{'path':dest,'sha256':r['sha256']} for dest,r in copies.items()}
    entries={dest.removeprefix('artifacts/'):{'path':dest,'sha256':ref['sha256']} for dest,ref in copies.items() if dest.startswith('artifacts/')}
    index={'schema_version':SCHEMA,'run_id':rid,'sections':sections,'entries':entries,'source_map':source_map,
           'consumer_policy':p['consumer_policy'],'raw_archive_policy':p['raw_archive_policy']}
    provenance=[{**ref,'availability':'bundled' if ref['path'] in source_map else 'external_archive_required',
                 'bundle_path':source_map.get(ref['path'],{}).get('path')} for ref in identity['provenance_refs']]
    def source(section,name):return read_json(ROOT/copies['artifacts/'+section+'/'+name]['path'])
    catalog=source('events','cycle_catalog.json');mapping=source('matching','family_mapping.json')
    events=[e for c in catalog for e in source('events','cycles/'+c['cycle_id']+'/events.json')]
    ids={e['event_version_id'] for e in events}
    require(len(ids)==len(events) and {m['event_version_id'] for m in mapping['members']}==ids,'事件家族引用不完整')
    for section,table in [('point','point_samples.json'),('area','area_cells.json')]:
        for row in source(section,table):require(row['event_version_id'] is None or row['event_version_id'] in ids,'活动背景引用未知事件')
    summary={'schema_version':SCHEMA,'run_id':rid,'cycle_ids':[c['cycle_id'] for c in catalog],'event_version_count':len(events),
             'family_count':len(mapping['families']),'matching':source('matching','summary.json'),
             'revisions':source('revisions','summary.json'),'point':source('point','summary.json'),'area':source('area','summary.json'),
             'operational_replay_demonstrated':False,'human_review':'not_performed','scientific_calibration':'not_performed',
             'source_result_bytes_preserved':True,'consumer_recomputation_required':False}
    return {'index.json':index,'provenance.json':provenance,'delivery_summary.json':summary}


def verify_release(folder,loaded=None):
    loaded=loaded or load_inputs();bundle=Handoff(Path(folder)/'manifest.json');identity=loaded[-1]
    require(bundle.manifest['identity']==identity,'交付源身份变化')
    for dest,ref in identity['copies'].items():
        checked_path(ref);require(bundle.manifest['files'][dest]==ref['sha256'],'副本不一致')
    expected=metadata(loaded)
    for name,value in expected.items():require(bundle.json(name)==value,'交付元数据回算不一致')
    # 核验跨文件 JSON Pointer，旧项目路径引用可经 source_map 重定位。
    resolved=0;documents={};resolutions={}
    def walk(value,owner):
        nonlocal resolved
        if isinstance(value,dict):
            if isinstance(value.get('path'),str) and isinstance(value.get('field_or_json_pointer'),str) and value['field_or_json_pointer'].startswith('/'):
                key=(owner,value['path'],value.get('sha256'))
                if key not in resolutions:resolutions[key]=bundle.resolve(value,owner)
                result=resolutions[key]
                require(result['status']=='bundled',f'结果证据未随包提供: {owner} {value}')
                name=result['bundle_path']
                if name not in documents:documents[name]=bundle.json(name)
                node=documents[name]
                for part in value['field_or_json_pointer'][1:].split('/'):
                    part=part.replace('~1','/').replace('~0','~');node=node[int(part)] if isinstance(node,list) else node[part]
                require(not value.get('evidence_id') or node.get('evidence_id')==value['evidence_id'],'证据身份不符')
                resolved+=1
            for v in value.values():walk(v,owner)
        elif isinstance(value,list):
            for v in value:walk(v,owner)
    for key,ref in bundle.index['entries'].items():
        if key.endswith('.json'):walk(bundle.json(ref['path']),ref['path'])
    return {'status':'passed','run_id':bundle.manifest['run_id'],'file_count':len(bundle.files),'json_pointer_refs_verified':resolved,
            'event_version_count':expected['delivery_summary.json']['event_version_count'],'family_count':expected['delivery_summary.json']['family_count']}


def publish(output=OUTPUT):
    loaded=load_inputs();identity=loaded[-1];rid=content_id(identity);output=Path(output).resolve();release=output/'releases'/rid
    if release.exists():summary=verify_release(release,loaded)
    else:
        pending=output/f'.pending-{rid}-{uuid.uuid4().hex}';pending.mkdir(parents=True)
        try:
            for dest,ref in identity['copies'].items():
                path=safe_path(pending,dest);path.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(checked_path(ref),path)
            for name,value in metadata(loaded).items():write_json(pending/name,value)
            write_json(pending/'manifest.json',{'status':'complete','schema_version':SCHEMA,'run_id':rid,'identity':identity,
                       'files':{f.relative_to(pending).as_posix():sha256(f) for f in sorted(pending.rglob('*')) if f.is_file()}})
            summary=verify_release(pending,loaded);release.parent.mkdir(parents=True,exist_ok=True)
            require(pending.resolve().is_relative_to(output) and release.resolve().is_relative_to(output),'发布路径越界');pending.rename(release)
        except Exception as exc:
            write_json(pending/'failure.json',{'status':'failed','error':str(exc)});raise
    temp=output/f'.latest-{uuid.uuid4().hex}.json'
    write_json(temp,{'status':'complete','schema_version':SCHEMA,'run_id':rid,'manifest_path':f'releases/{rid}/manifest.json','manifest_sha256':sha256(release/'manifest.json')})
    temp.replace(output/'latest.json');return release,summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--verify-only',type=Path);args=parser.parse_args()
    if args.verify_only:print(json.dumps(verify_release(args.verify_only)))
    else:
        folder,result=publish();print(json.dumps({'release':str(folder),'validation':result}))

"""为当前 B→C 回放增量发布任意两版的共同窗口分析，不改写原发布包。"""
from itertools import combinations
from pathlib import Path
import json
import uuid
import numpy as np
import xarray as xr

from .stage3_handoff_reader import Handoff, digest, canonical_id, read_json
from .forecast_revisions import align_window, snapshot, revision
from .forecast_events import cell_areas
from .run_stage3_revisions import independent_check

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT/'outputs/member_B_stage3/pair_comparisons'
SCHEMA = 'forecast-pair-comparisons-v1'


def write(path, value):
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')


def calculate():
    entry = ROOT/'outputs/member_B_stage3/handoff/latest.json'
    bundle = Handoff(entry)
    policy = bundle.entry('revisions/parameters.json')
    families = bundle.entry('matching/family_mapping.json')
    cycles = [r['cycle_id'] for r in bundle.entry('events/cycle_catalog.json')]
    datasets, events = {}, {}
    for cycle in cycles:
        key = f'events/cycles/{cycle}/event_masks.nc'
        with xr.open_dataset(bundle.path(bundle.index['entries'][key]['path']),engine='h5netcdf') as ds:
            datasets[cycle] = ds.load()
        events.update({e['event_version_id']:e for e in bundle.entry(f'events/cycles/{cycle}/events.json')})
    records = []
    for family in families['families']:
        members = sorted([m for m in families['members'] if m['forecast_family_id']==family['forecast_family_id']],key=lambda m:m['cycle_id'])
        for old, new in combinations(members,2):
            if old['cycle_id']==new['cycle_id']:
                continue
            aligned, support, window = align_window([datasets[m['cycle_id']] for m in (old,new)],policy)
            stats, masks = [], []
            for ds, member in zip(aligned,(old,new)):
                event = events[member['event_version_id']]
                stat, mask = snapshot(ds,event,support,policy)
                independent_check(ds,event,support,stat,mask)
                stats.append(stat); masks.append(mask)
            area,_,_ = cell_areas(aligned[0])
            change = revision(*stats,*masks,area,window['status']=='comparable')
            # 独立核对差值与范围重合；不把非相邻版本伪装成相邻更新。
            if change['deltas']:
                for var in ('u10_speed','hs'):
                    assert change['deltas'][var]['peak_change']==stats[1]['peaks'][var]['value']-stats[0]['peaks'][var]['value']
                union = sum(float(area[y,x]) for t,y,x in np.argwhere(masks[0]|masks[1]))
                intersection = sum(float(area[y,x]) for t,y,x in np.argwhere(masks[0]&masks[1]))
                np.testing.assert_allclose(change['spacetime_iou'],intersection/union,rtol=1e-12)
            records.append(dict(forecast_family_id=family['forecast_family_id'],old=stats[0],new=stats[1],window=window,revision=change))
    adjacent = bundle.entry('revisions/adjacent_revisions.json')
    for old_record in adjacent:
        record = next(r for r in records if r['forecast_family_id']==old_record['forecast_family_id'] and
                      r['old']['event_version_id']==old_record['old']['event_version_id'] and r['new']['event_version_id']==old_record['new']['event_version_id'])
        assert record['window']==old_record['window'] and record['revision']==old_record['revision']
        for side in ('old','new'):
            assert record[side]=={k:v for k,v in old_record[side].items() if k!='evidence'}
    sources = ('publish_forecast_pair_comparisons.py','forecast_revisions.py','forecast_events.py','forecast_candidates.py','run_stage3_revisions.py')
    identity = dict(schema=SCHEMA,source_handoff_run_id=bundle.manifest['run_id'],
                    source_manifest_sha256=digest(bundle.root/'manifest.json'),
                    source_entry_sha256=digest(entry),
                    algorithm_version='forecast-revisions-1.0.0',cycles=cycles,
                    code_refs={f'src/member_b/{n}':digest(ROOT/'src/member_b'/n) for n in sources})
    validation = dict(status='passed',pair_count=len(records),adjacent_regression_count=len(adjacent),
                      checks=['independent cellwise peaks, areas and all tied maxima','independent spacetime overlap',
                              'same absolute times and common analysis support','all original adjacent results exactly preserved'])
    return identity,records,validation


def publish():
    identity,records,validation = calculate()
    rid = canonical_id(identity)
    release = OUTPUT/'releases'/rid
    if not release.exists():
        stage = OUTPUT/f'.pending-{uuid.uuid4().hex}'
        stage.mkdir(parents=True)
        write(stage/'comparisons.json',records)
        write(stage/'validation.json',validation)
        write(stage/'manifest.json',dict(status='complete',schema_version=SCHEMA,run_id=rid,identity=identity,
              files={n:digest(stage/n) for n in ('comparisons.json','validation.json')}))
        release.parent.mkdir(parents=True,exist_ok=True)
        stage.rename(release)
    manifest = read_json(release/'manifest.json')
    assert manifest['identity']==identity
    assert read_json(release/'comparisons.json')==records
    assert read_json(release/'validation.json')==validation
    assert all(digest(release/n)==h for n,h in manifest['files'].items())
    pointer = OUTPUT/'.latest.json.tmp'
    write(pointer,dict(status='complete',schema_version=SCHEMA,run_id=rid,
                       manifest_path=f'releases/{rid}/manifest.json',manifest_sha256=digest(release/'manifest.json')))
    pointer.replace(OUTPUT/'latest.json')
    print(json.dumps(validation,ensure_ascii=False))


if __name__=='__main__':
    publish()

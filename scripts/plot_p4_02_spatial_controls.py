"""把已独立审计的三组空间对照画为并集图和采样时段；不重新识别事件。"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.colors import ListedColormap
from matplotlib.font_manager import FontProperties
from matplotlib.patches import Rectangle
import numpy as np
import xarray as xr

from scripts.audit_p4_02_spatial_controls import ROOT, canonical_id, check_ref, digest, inside, read_json, ref


def write_once(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != content:
            raise ValueError('immutable figure artifact differs: '+str(path))
    else:
        with path.open('xb') as stream:
            stream.write(content)


def make_figures(manifest_path, audit_path, *, root=ROOT,
                 output_root='outputs/p4_02_audit/spatial_control_figures'):
    root = Path(root).resolve()
    manifest_path, audit_path = inside(root, manifest_path), inside(root, audit_path)
    manifest, audit = read_json(manifest_path), read_json(audit_path)
    if audit.get('status') != 'passed' or audit['manifest_ref'] != ref(root, manifest_path):
        raise ValueError('a passed independent audit of this exact controlled release is required')
    audit_identity = dict(audit)
    if audit_identity.pop('audit_run_id', None) != canonical_id(audit_identity):
        raise ValueError('independent audit identity changed')
    if audit['report_ref'] != ref(root, manifest_path.parent/'report.json'):
        raise ValueError('independent audit belongs to a different report')
    for source in audit['archived_implementation_refs']:
        check_ref(root, source)
    for name, checksum in manifest['files'].items():
        if digest(inside(manifest_path.parent, name)) != checksum:
            raise ValueError('controlled payload changed: '+name)
    report = read_json(manifest_path.parent/'report.json')
    if len(report['case_results']) != 2:
        raise ValueError('both controlled cases are required')
    source_refs = [ref(root, manifest_path), ref(root, manifest_path.parent/'report.json'), ref(root, audit_path)]
    implementation_ref = ref(root, Path(__file__).resolve())
    identity = {'schema_version': 'p4-spatial-control-figures-v1.0',
                'source_refs': source_refs, 'implementation_ref': implementation_ref,
                'scope': 'published_grid_union_and_sampled_spans_only_no_new_detection'}
    run_id = canonical_id(identity)
    folder = inside(root, output_root)/run_id
    folder.mkdir(parents=True, exist_ok=True)
    font_path = Path('C:/Windows/Fonts/msyh.ttc')
    if font_path.exists():
        from matplotlib import font_manager
        font_manager.fontManager.addfont(str(font_path))
        plt.rcParams['font.family'] = FontProperties(fname=str(font_path)).get_name()
    plt.rcParams.update({'font.size': 10, 'axes.unicode_minus': False})
    findings = []
    for case in report['case_results']:
        arms, masks = case['arms'], {}
        for name in ('A', 'B', 'C'):
            arm_manifest_path = check_ref(root, arms[name]['manifest_ref'])
            arm_manifest = read_json(arm_manifest_path)
            mask_path = arm_manifest_path.parent/'region/event_masks.nc'
            if digest(mask_path) != arm_manifest['artifacts']['region/event_masks.nc']:
                raise ValueError('arm mask changed: '+name)
            with xr.open_dataset(mask_path, engine='h5netcdf') as opened:
                masks[name] = opened[['event_number']].load()
        a, b, c = (masks[name] for name in ('A', 'B', 'C'))
        if not np.array_equal(a.event_number.values > 0, b.event_number.values > 0):
            raise ValueError('A/B published membership differs; this figure layout must be revised')
        bu = (b.event_number.values > 0).any(axis=0)
        cu = (c.event_number.values > 0).any(axis=0)
        b_full = np.zeros_like(cu)
        y = c.indexes['latitude'].get_indexer(b.latitude.values)
        x = c.indexes['longitude'].get_indexer(b.longitude.values)
        if (x < 0).any() or (y < 0).any():
            raise ValueError('B grid is not an exact C subset')
        b_full[np.ix_(y, x)] = bu
        if (b_full & ~cu).any():
            raise ValueError('an original union cell was lost')
        difference = np.zeros(cu.shape, dtype=np.int8)
        difference[b_full & cu] = 1
        difference[~b_full & cu] = 2
        fig = plt.figure(figsize=(16, 11.5), layout='constrained')
        grid = fig.add_gridspec(2, 3, height_ratios=[1.1, 1.2])
        titles = ['A / B 原域已发布事件并集\n两组入选格点时次相同',
                  'C 扩域已发布事件并集', 'B→C 并集格点变化\n蓝：原入选保留；橙：C 新纳入']
        for i, (data, values) in enumerate(((b, bu.astype(int)), (c, cu.astype(int)), (c, difference))):
            ax = fig.add_subplot(grid[0, i])
            colors = ['#ffffff', '#3275a8', '#e99c35'] if i == 2 else ['#ffffff', '#3275a8']
            ax.pcolormesh(data.longitude, data.latitude, values, shading='nearest',
                          cmap=ListedColormap(colors), vmin=0, vmax=2 if i == 2 else 1)
            ax.add_patch(Rectangle((117.75, 19.75), 14.5, 14.5, fill=False,
                                   edgecolor='#17212b', linestyle='--', linewidth=1.5))
            ax.set(xlim=(115.75, 134.25), ylim=(17.75, 36.25), aspect='equal',
                   xlabel='经度 °E', ylabel='纬度 °N', title=titles[i])
            ax.grid(alpha=.18)
        timeline = fig.add_subplot(grid[1, :])
        labels, locations, row = [], [], 0
        for name, color in (('B', '#3275a8'), ('C', '#e99c35')):
            for event in arms[name]['events']:
                start = mdates.date2num(datetime.fromisoformat(event['start_utc'].replace('Z', '+00:00')))
                end = mdates.date2num(datetime.fromisoformat(event['end_utc'].replace('Z', '+00:00')))
                timeline.barh(row, end-start, left=start, color=color, height=.58)
                timeline.scatter([start, end], [row, row], color=color, s=12)
                flags = [label for key, label in (('left_time_censored', '左截断'),
                         ('right_time_censored', '右截断'), ('spatial_boundary_touched', '触空间边界')) if event[key]]
                label = f"{name} / {event['event_id'].rsplit('-', 1)[-1]}   {event['sampled_span_hours']:g} h"
                labels.append(label+'   '+('、'.join(flags) if flags else '未触本窗边界'))
                locations.append(row)
                row += 1
            row += .5
        timeline.set_yticks(locations, labels)
        timeline.invert_yaxis()
        timeline.xaxis.set_major_formatter(mdates.DateFormatter('%m-%d\n%H:%M'))
        timeline.set(xlabel='UTC；条形表示首末采样时次之差，不代表完整生命周期',
                     title='原域 B 与扩域 C 的采样时段（事件编号只在各运行内有效）')
        timeline.grid(axis='x', alpha=.2)
        title = f"{case['case_id']}：来源刷新与扩域分开比较 · A/B/C = "+'/'.join(str(arms[n]['event_record_count']) for n in ('A','B','C'))
        fig.suptitle(title, fontsize=16)
        fig.supxlabel('地图为跨时次并集，并非同时超阈。白色仅表示未显示事件；虚线框为原格点覆盖。新增入选不等于新发生或识别更准确。', fontsize=10)
        path = folder/(case['case_id']+'.png')
        import io
        content = io.BytesIO()
        fig.savefig(content, format='png', dpi=145, metadata={'Software':'P4-02 spatial control figures'})
        plt.close(fig)
        write_once(path, content.getvalue())
        findings.append({'case_id': case['case_id'], 'figure_ref': ref(root, path),
                         'old_union_cell_count': int(bu.sum()), 'C_union_cell_count': int(cu.sum()),
                         'newly_included_union_cell_count': int((~b_full & cu).sum()),
                         'full_lifetime_verified': False})
    write_once(folder/'implementation'/implementation_ref['path'], Path(__file__).read_bytes())
    document = {**identity, 'run_id': run_id, 'status': 'complete_figures', 'case_results': findings,
                'human_reference_transferred': False, 'independent_scoring_enabled': False}
    write_once(folder/'figures.json', (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2)+'\n').encode('utf-8'))
    files = {p.relative_to(folder).as_posix(): digest(p) for p in folder.rglob('*') if p.is_file() and p.name != 'manifest.json'}
    write_once(folder/'manifest.json', (json.dumps({'identity':identity,'run_id':run_id,'status':'complete',
               'files':files}, ensure_ascii=False, sort_keys=True, indent=2)+'\n').encode('utf-8'))
    return {'manifest_ref': ref(root, folder/'manifest.json'), 'figures':findings}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--audit', required=True)
    args=parser.parse_args()
    print(json.dumps(make_figures(args.manifest,args.audit),ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()

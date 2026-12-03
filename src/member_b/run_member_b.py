"""成员B统一入口：阈值、区域/单点、GeoJSON、图件及不可覆盖的运行归档。"""
from pathlib import Path
import argparse
import copy
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import platform
import re
import uuid
import numpy as np
import pandas as pd
import xarray as xr
from .threshold_modes import read_thresholds, sha256

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = Path(__file__).resolve().parents[2]
SCHEMA_VERSION = '0.3'
ALGORITHM_VERSION = '0.3.0'
CODE_FILES = ['run_member_b.py', 'threshold_modes.py', 'event_geojson.py', 'identify_events.py',
              'prepare_point_series.py', 'detect_point_events.py', 'plot_point_events.py']


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def validate_config(cfg):
    """拒绝未实现的规则开关，不能让配置声称OR而代码继续按AND运行。"""
    fixed = {'version':'0.1', 'grid_degrees':.5, 'time_step_hours':3, 'comparison':'>=',
             'core_logic':'joint_valid AND wind_exceedance AND wave_exceedance', 'spatial_connectivity':4,
             'duration_definition':'last_timestamp minus first_timestamp; do not add one time step'}
    for key, value in fixed.items():
        if cfg.get(key) != value:
            raise ValueError(f'当前冻结实现要求{key}={value!r}')
    tr = cfg['tracking']
    fixed_tracking = {'consecutive_times_only':True, 'maximum_missing_steps':0,
                      'overlap_metric':'area_intersection / min(area_previous, area_next)',
                      'split_merge_policy':'retain all qualifying directed edges; weakly connected family with explicit branches',
                      'fallback_logic':'all three conditions required when primary overlap rule fails'}
    for key, value in fixed_tracking.items():
        if tr.get(key) != value:
            raise ValueError(f'当前实现不支持tracking.{key}={tr.get(key)!r}')
    association = cfg['typhoon_association']
    if association['missing_track_policy'] != 'unknown; do not extrapolate':
        raise ValueError('不得改变路径缺失策略')
    for value in [cfg['minimum_component_cells'], cfg['minimum_consecutive_nodes_on_directed_path'],
                  association['minimum_consecutive_associated_nodes_on_directed_path']]:
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError('节点数与格点数参数必须是正整数')
    for value in [cfg['minimum_sampled_span_hours'], tr['maximum_centroid_distance_km_when_overlapping'],
                  tr['fallback_centroid_distance_km'], tr['fallback_minimum_cell_center_distance_km'], association['radius_km']]:
        if not np.isfinite(value) or value <= 0:
            raise ValueError('跨度与距离参数必须为正有限数')
    for value in [tr['minimum_overlap'], tr['fallback_minimum_area_ratio'], association['minimum_component_area_fraction_in_radius']]:
        if not np.isfinite(value) or not 0 < value <= 1:
            raise ValueError('比例参数必须属于(0,1]')
    if not re.fullmatch(r'[A-Za-z0-9_-]+', cfg['case_id']):
        raise ValueError('case_id仅允许英文字母、数字、下划线与连字符')
    if not str(cfg['storm_id']).strip() or not cfg['source_status'].strip():
        raise ValueError('必须记录storm_id和source_status')


def validate_cube(ds):
    dims = ('valid_time', 'latitude', 'longitude')
    for key in ('u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid'):
        if key not in ds or ds[key].dims != dims:
            raise ValueError(f'{key}维度须为{dims}')
    for key, accepted in [('u10_speed', ('m/s', 'm s**-1')), ('hs', ('m',))]:
        if ds[key].attrs.get('units') not in accepted:
            raise ValueError(f'{key}单位不受支持')
    times = pd.DatetimeIndex(ds.valid_time.values)
    if len(times) == 0 or times.hasnans or not times.is_unique or not times.is_monotonic_increasing:
        raise ValueError('时间必须非空、唯一递增且有效')
    if not np.all(np.diff(times.values) == np.timedelta64(3, 'h')):
        raise ValueError('区域入口要求完整3小时时间轴，缺失时次须显式保留无效帧')
    for key in ('latitude', 'longitude'):
        values = ds[key].values
        if len(values) < 2 or not np.isfinite(values).all() or len(np.unique(values)) != len(values):
            raise ValueError(f'{key}必须有至少两个唯一有限坐标')
        diff = np.diff(values)
        if not (np.all(diff > 0) or np.all(diff < 0)) or not np.allclose(np.abs(diff), .5):
            raise ValueError('仅支持规则0.5度网格')
    if not np.all(np.diff(ds.longitude.values) > 0):
        raise ValueError('longitude必须递增')
    if np.max(np.abs(ds.longitude.values)) > 179.75 or np.max(np.abs(ds.latitude.values)) > 89.75:
        raise ValueError('当前足迹实现不支持跨日期变更线或极点格网')
    for key in ('wind_valid', 'wave_valid', 'joint_valid'):
        if not np.isin(ds[key], [0, 1]).all():
            raise ValueError(f'{key}只能为0或1')
    wind = ds.wind_valid.values.astype(bool)
    wave = ds.wave_valid.values.astype(bool)
    if not np.array_equal(wind & wave, ds.joint_valid.values.astype(bool)):
        raise ValueError('joint_valid与单变量有效性矛盾')
    for key, mask in [('u10_speed', wind), ('hs', wave)]:
        if not np.isfinite(ds[key].values[mask]).all() or np.any(ds[key].values[mask] < 0):
            raise ValueError(f'{key}有效格点含无效或负数')


def point_outputs(ds, thresholds, cfg, context, folder):
    from .prepare_point_series import classify
    from .detect_point_events import segments
    folder.mkdir()
    sel = dict(latitude=cfg['point_latitude'], longitude=cfg['point_longitude'])
    p, th = ds.sel(**sel), thresholds.sel(**sel)
    t = pd.DatetimeIndex(p.valid_time.values).tz_localize('UTC')
    w, h = p.u10_speed.values, p.hs.values
    wt, ht = th.wind_threshold_ms.values, th.hs_threshold_m.values
    state, wvalid, hvalid = classify(w, h, p.wind_valid.values, p.wave_valid.values, wt, ht)
    def exceed(values, valid, limits):
        return pd.array([bool(v >= lim) if ok and np.isfinite(lim) else pd.NA
                         for v, ok, lim in zip(values, valid, limits)], dtype='boolean')
    frame = pd.DataFrame(dict(time_utc=t.strftime('%Y-%m-%dT%H:%M:%SZ'),
        time_beijing=t.tz_convert('Asia/Shanghai').map(lambda x:x.isoformat()),
        latitude=cfg['point_latitude'], longitude=cfg['point_longitude'], wind_speed_ms=w, hs_m=h,
        wind_threshold_ms=wt, hs_threshold_m=ht, wind_valid=wvalid, wave_valid=hvalid,
        joint_valid=wvalid & hvalid, wind_exceed=exceed(w, wvalid, wt), wave_exceed=exceed(h, hvalid, ht),
        compound_exceed=pd.array([s == 'compound' if s != 'insufficient_data' else pd.NA for s in state], dtype='boolean'), state=state))
    for key, value in context.items(): frame[key] = value
    source = folder/'point_series.csv'
    frame.to_csv(source, index=False, encoding='utf-8-sig')
    # 分段读取刚写出的序列；不会误用另一个运行目录的单点缓存。
    frame = pd.read_csv(source)
    kept, rejected = segments(t, state, cfg['minimum_consecutive_nodes_on_directed_path'], cfg['minimum_sampled_span_hours'])
    events, ids = [], [''] * len(frame)
    for i, (a, b) in enumerate(kept, 1):
        block = frame.iloc[a:b+1]
        eid = f"{cfg['case_id']}-P{cfg['point_latitude']:g}N{cfg['point_longitude']:g}E-{i:03d}"
        event = dict(context, event_id=eid, event_type='fixed_point_compound',
            latitude=cfg['point_latitude'], longitude=cfg['point_longitude'],
            start_utc=t[a].isoformat().replace('+00:00','Z'), end_utc=t[b].isoformat().replace('+00:00','Z'),
            start_beijing=t[a].tz_convert('Asia/Shanghai').isoformat(), end_beijing=t[b].tz_convert('Asia/Shanghai').isoformat(),
            sample_count=b-a+1, sampled_span_hours=(t[b]-t[a]).total_seconds()/3600,
            left_time_censored=a == 0, right_time_censored=b == len(t)-1,
            preceding_state=None if a == 0 else str(state[a-1]), following_state=None if b == len(t)-1 else str(state[b+1]),
            duration_definition='last qualifying sample minus first qualifying sample; not a continuous observation duration',
            source_sha256=sha256(source), threshold_reference='../thresholds.json')
        if context['threshold_mode'] == 'experimental_absolute':
            event.update(wind_threshold_ms=cfg['wind_threshold_ms'], hs_threshold_m=cfg['hs_threshold_m'])
        else:
            event['threshold_values_reference'] = 'point_series.csv'
        for col, key, units in [('wind_speed_ms','wind_peak','m/s'), ('hs_m','wave_peak','m')]:
            peak = float(block[col].max())
            event[key] = dict(value=peak, units=units, times_utc=block.loc[block[col] == peak, 'time_utc'].tolist())
            np.testing.assert_allclose(peak, (w if col == 'wind_speed_ms' else h)[a:b+1].max(), rtol=1e-6)
        events.append(event)
        ids[a:b+1] = [eid] * (b-a+1)
    write_json(folder/'point_events.json', events)
    frame['point_event_id'] = ids
    frame.to_csv(folder/'point_series_with_events.csv', index=False, encoding='utf-8-sig')
    write_json(folder/'validation.json', dict(context, checks='passed', event_count=len(events),
               samples=len(frame), discarded_short_segments=[list(x) for x in rejected], source_sha256=sha256(source)))
    return events


def verify_run(folder):
    """完整目录才能读取；任何输出被改写都会显式报错。"""
    folder = Path(folder)
    manifest = json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('status') != 'complete':
        raise ValueError('运行目录尚未完成')
    expected = 'b-' + hashlib.sha256(canonical(manifest['identity'])).hexdigest()[:24]
    if manifest['run_id'] != expected or manifest['identity']['schema_version'] != manifest['schema_version']:
        raise ValueError('运行身份与manifest不一致')
    actual_names = {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file() and p.name != 'manifest.json'}
    if actual_names != set(manifest['artifacts']):
        raise ValueError('运行文件清单不一致')
    for name, digest in manifest['artifacts'].items():
        p = (folder/name).resolve()
        if not p.is_relative_to(folder.resolve()) or sha256(p) != digest:
            raise ValueError(f'结果校验失败: {name}')
    # 哈希保护文件完整性；再显式检查跨文件版本，给页面读取提供清楚的失败原因。
    keys = ('run_id','schema_version','algorithm_version','rule_version','threshold_mode','is_demo')
    def check(obj, source):
        if any(obj.get(k) != manifest[k] for k in keys):
            raise ValueError(f'跨文件运行版本不一致: {source}')
    for name in ('region/events.json','point/point_events.json'):
        for event in json.loads((folder/name).read_text(encoding='utf-8')):check(event,name)
    for name in ('thresholds.json','validation.json','region/validation.json','point/validation.json'):
        check(json.loads((folder/name).read_text(encoding='utf-8')),name)
    for name in ('config.json','region/rules.json'):
        check(json.loads((folder/name).read_text(encoding='utf-8'))['_run'],name)
    geo = json.loads((folder/'region/objects.geojson').read_text(encoding='utf-8'))
    check(geo,'objects.geojson')
    for feature in geo['features']:check(feature['properties'],'objects.geojson feature')
    for name in ('region/nodes.csv','region/edges.csv','region/review_queue.csv','region/event_timeseries.csv',
                 'point/point_series.csv','point/point_series_with_events.csv'):
        table = pd.read_csv(folder/name,dtype={k:str for k in keys if k != 'is_demo'})
        for k in keys:
            if k not in table or not table[k].eq(manifest[k]).all():
                raise ValueError(f'跨文件版本字段不一致: {name}/{k}')
    for name in ('thresholds.nc','region/event_masks.nc'):
        with xr.open_dataset(folder/name,engine='h5netcdf') as ds:check(ds.attrs,name)
    return manifest


def execute(config_path=ROOT/'config/event_rules_v0.1.json', output_root=ROOT/'outputs/member_B_runs',
            baseline_path=None, mode=None, allow_demo=False, overrides=None):
    cfg = json.loads(Path(config_path).read_text(encoding='utf-8'))
    if overrides: cfg.update(overrides)
    if mode: cfg['threshold_mode'] = mode
    validate_config(cfg)
    paths = {k: (ROOT/cfg[k]).resolve() for k in ('input','track_input')}
    source_hashes = {k:sha256(p) for k,p in paths.items()}
    with xr.open_dataset(paths['input'], engine='h5netcdf') as opened: ds = opened.load()
    validate_cube(ds)
    ds.sel(latitude=cfg['point_latitude'], longitude=cfg['point_longitude'])  # 精确坐标，不静默取邻点
    track = pd.read_csv(paths['track_input'], dtype={'storm_id':str})
    for key in ('valid_time_utc','latitude','longitude','storm_id'):
        if key not in track: raise ValueError(f'路径缺少{key}')
    track.index = pd.to_datetime(track.valid_time_utc, utc=True).dt.tz_localize(None)
    if track.index.hasnans or not track.index.is_unique:
        raise ValueError('路径时间无效或重复')
    if not track.storm_id.dropna().eq(str(cfg['storm_id'])).all():
        raise ValueError('当前入口仅支持配置中的单台风路径')
    for key, limit in [('latitude',90),('longitude',180)]:
        a = track[key].to_numpy(dtype=float)
        if np.isinf(a).any() or np.any(np.abs(a[np.isfinite(a)]) > limit):
            raise ValueError(f'路径{key}超出范围')
    thresholds, threshold_meta = read_thresholds(ds, cfg, baseline_path, allow_demo)
    cfg['threshold_mode'] = threshold_meta['threshold_mode']
    if cfg['threshold_mode'] == 'climatology_p95':
        # P95模式不保留看似生效的绝对阈值，避免误读配置快照。
        cfg.pop('wind_threshold_ms',None); cfg.pop('hs_threshold_m',None)
    code_hashes = {name:sha256(SCRIPT_DIR/name) for name in CODE_FILES}
    runtime = {name:importlib.metadata.version(name) for name in ('numpy','pandas','xarray','h5netcdf','h5py','shapely','matplotlib')}
    runtime['python'] = platform.python_version()
    runtime['system'] = platform.system()
    import shapely
    runtime['geos'] = shapely.geos_version_string
    font = Path('C:/Windows/Fonts/msyh.ttc')
    runtime['plot_font_sha256'] = sha256(font) if font.exists() else 'matplotlib-default'
    effective = copy.deepcopy(cfg)
    effective.pop('sensitivity_runs',None)
    for key in paths: effective[key] = source_hashes[key]
    identity = dict(schema_version=SCHEMA_VERSION, algorithm_version=ALGORITHM_VERSION,
                    configuration=effective, thresholds=threshold_meta, code_sha256=code_hashes, runtime=runtime)
    run_id = 'b-' + hashlib.sha256(canonical(identity)).hexdigest()[:24]
    context = dict(run_id=run_id, schema_version=SCHEMA_VERSION, algorithm_version=ALGORITHM_VERSION,
                   rule_version=cfg['version'], threshold_mode=cfg['threshold_mode'], is_demo=threshold_meta['is_demo'])
    output_root = Path(output_root).resolve(); final = output_root/run_id
    output_root.mkdir(parents=True, exist_ok=True)
    def publish_latest():
        # 原子替换指针；读者只会看到上一完整版本或下一完整版本。
        tmp = output_root/f'.latest-{uuid.uuid4().hex}.json'
        write_json(tmp, dict(context, directory=run_id, status='complete'))
        tmp.replace(output_root/'latest.json')
    if final.exists():
        previous = verify_run(final)
        if previous['identity'] != identity:
            raise ValueError('run_id发生身份冲突')
        publish_latest()
        return final
    stage = output_root/f'.pending-{run_id}-{uuid.uuid4().hex}'
    stage.mkdir()
    try:
        write_json(stage/'config.json', dict(cfg, _run=context))
        write_json(stage/'thresholds.json', dict(context, metadata=threshold_meta))
        thresholds.attrs.update({k:int(v) if isinstance(v,bool) else v for k,v in context.items()})
        thresholds.to_netcdf(stage/'thresholds.nc', engine='h5netcdf')
        from .identify_events import run
        _, summary, _ = run(ds, track, cfg, stage/'region', thresholds, context)
        points = point_outputs(ds, thresholds, cfg, context, stage/'point')
        from .plot_point_events import plot_versioned
        plot_versioned(stage/'point', context, cfg)
        if any(sha256(paths[k]) != digest for k,digest in source_hashes.items()):
            raise ValueError('输入在运行期间发生变化')
        if baseline_path and sha256(baseline_path) != threshold_meta.get('baseline_sha256'):
            raise ValueError('基准在运行期间发生变化')
        if any(sha256(SCRIPT_DIR/k) != digest for k,digest in code_hashes.items()):
            raise ValueError('代码在运行期间发生变化')
        write_json(stage/'validation.json', dict(context, checks='passed', region_event_count=summary['event_count'],
                   object_count=summary['nodes'], review_item_count=summary['review_items'],
                   point_event_count=len(points), source_unchanged=True,
                   independent_team_acceptance=False))
        artifacts = {p.relative_to(stage).as_posix():sha256(p) for p in sorted(stage.rglob('*')) if p.is_file()}
        write_json(stage/'manifest.json', dict(context, status='complete', identity=identity,
                   created_at_utc=datetime.now(timezone.utc).isoformat(), sources={k:dict(path=str(p),sha256=source_hashes[k]) for k,p in paths.items()},
                   baseline_path=str(Path(baseline_path).resolve()) if baseline_path else None, artifacts=artifacts))
        verify_run(stage)
        # 同一run_id若被另一进程先完成，只接受完整且同一身份的归档。
        try:
            stage.rename(final)
        except FileExistsError:
            if verify_run(final)['identity'] != identity: raise
        publish_latest()
        return final
    except Exception as exc:
        if stage.exists(): write_json(stage/'failure.json', dict(context, status='failed', error=str(exc)))
        raise


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT/'config/event_rules_v0.1.json')
    parser.add_argument('--output-root', type=Path, default=ROOT/'outputs/member_B_runs')
    parser.add_argument('--threshold-mode', choices=['experimental_absolute','climatology_p95'])
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--allow-demo-baseline', action='store_true')
    parser.add_argument('--verify-only', type=Path, metavar='RUN_DIRECTORY')
    args = parser.parse_args()
    try:
        if args.verify_only:
            result = verify_run(args.verify_only)
            print(f"验证通过: {result['run_id']}")
        else:
            print(execute(args.config, args.output_root, args.baseline, args.threshold_mode, args.allow_demo_baseline))
    except (ValueError, KeyError, OSError) as exc:
        parser.exit(2, f'成员B运行失败: {exc}\n')


if __name__ == '__main__':
    cli()

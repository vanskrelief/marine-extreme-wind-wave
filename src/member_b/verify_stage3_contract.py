"""第三阶段第1步：只读核对冻结输入；不调用事件识别或修改 A 的文件。"""
from pathlib import Path
import argparse
import csv
import hashlib
import json
import sys
from datetime import datetime, timezone

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))

from src.member_b.forecast_adapter import resolve_reference_path

CONTRACT = 'config/member_b_stage3_contract_v1.json'


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def verify():
    c = read_json(ROOT / CONTRACT)
    checked = {}

    def check(reference):
        path = resolve_reference_path(reference['path'], ROOT)
        actual = digest(path)
        require(actual == reference['sha256'], f'哈希不符: {reference["path"]}')
        checked[reference['path']] = actual
        return path

    check(c['schema_reference'])
    package_path = check(c['input_package'])
    m = read_json(package_path)
    require(m['status'] == 'complete', 'A 发布包不完整')
    for name, metadata in m['files'].items():
        p = package_path.parent / name
        check({'path': p.relative_to(ROOT).as_posix(), 'sha256': metadata['sha256']})
        require(p.stat().st_size == metadata['size_bytes'], f'文件长度变化: {name}')
    for reference in m['source_references'] + c['locked_references'] + c['baseline_references']:
        check(reference)

    # 核心追踪规则必须与已发布的旧规则相同；仅预报可分析掩膜另行约定。
    old = read_json(ROOT / 'config/event_rules_v0.1.json')
    for key in ('comparison', 'spatial_connectivity', 'minimum_component_cells', 'tracking',
                'minimum_consecutive_nodes_on_directed_path', 'minimum_sampled_span_hours',
                'duration_definition', 'typhoon_association'):
        require(c['event_rule'][key] == old[key], f'继承规则发生变化: {key}')

    rows = read_json(package_path.parent / 'four_cycles.json')
    require([r['cycle_id'] for r in rows] == c['selected_cycle_ids'], '四轮身份不一致')
    with (package_path.parent / 'baseline_coverage.csv').open(encoding='utf-8-sig', newline='') as f:
        coverage_rows = list(csv.DictReader(f))
    coverage = {(r['cycle_id'], int(r['lead_hours'])): r for r in coverage_rows}
    require(len(coverage_rows) == len(coverage) == 100, '覆盖表重复或缺少时次')
    baseline_path = check(c['baseline_references'][0])
    summaries, time_sets = [], []
    with xr.open_dataset(baseline_path, engine='h5netcdf') as base:
        require(base.attrs['is_demo'] == 0, '禁止人工基准')
        require(float(base.attrs['quantile']) == .95, '基准不是P95')
        for r in rows:
            require(r['status'] == 'complete', '循环不完整')
            check({'path': r['manifest_path'], 'sha256': r['manifest_sha256']})
            cube_path = check({'path': r['cube_path'], 'sha256': r['cube_sha256']})
            with xr.open_dataset(cube_path, engine='h5netcdf') as ds:
                require(dict(ds.sizes) == {'lead_hours': 25, 'latitude': 29, 'longitude': 29}, '维度不符')
                require(np.array_equal(ds.lead_hours, c['adapter']['lead_hours']), '时效不符')
                require(np.array_equal(ds.latitude, np.arange(34, 19.9, -.5)), '纬度不符')
                require(np.array_equal(ds.longitude, np.arange(118, 132.1, .5)), '经度不符')
                init = np.datetime64(r['init_time_utc'].removesuffix('Z'), 'ns')
                require(ds.init_time.values == init, '起报时间不符')
                expected_times = init + ds.lead_hours.values.astype('timedelta64[h]')
                require(np.array_equal(ds.valid_time, expected_times), '有效时间方程不成立')
                require(str(expected_times[0])[:19] + 'Z' == r['valid_time_start_utc'], '开始时间不符')
                require(str(expected_times[-1])[:19] + 'Z' == r['valid_time_end_utc'], '结束时间不符')
                for name in ('u10', 'v10', 'u10_speed', 'hs'):
                    require(ds[name].dims == ('lead_hours', 'latitude', 'longitude'), '字段维序不符')
                    require(ds[name].attrs['units'] == ('m' if name == 'hs' else 'm s**-1'), '单位不符')
                    require(not np.isinf(ds[name]).any(), '不允许无穷值')
                require(not (ds.hs.values[np.isfinite(ds.hs.values)] < 0).any(), '负浪高')
                wind = np.isfinite(ds.u10.values) & np.isfinite(ds.v10.values)
                wave = np.isfinite(ds.hs.values)
                joint = wind & wave
                for key, mask in [('wind_valid', wind), ('wave_valid', wave), ('joint_valid', joint)]:
                    require(np.array_equal(ds[key], mask.astype('uint8')), f'{key}不符')
                require(np.allclose(ds.u10_speed, np.hypot(ds.u10, ds.v10), equal_nan=True), '风速公式不符')
                # 基准可重排坐标，不插值；重排后仍必须逐坐标精确相等。
                aligned = base.sel(latitude=ds.latitude, longitude=ds.longitude)
                require(np.array_equal(aligned.latitude, ds.latitude) and np.array_equal(aligned.longitude, ds.longitude), '基准网格不符')
                missing_counts = []
                for i, time in enumerate(expected_times):
                    month = int(str(time)[5:7])
                    b = aligned.sel(month=month)
                    wt, ht = b.wind_threshold_ms.values, b.hs_threshold_m.values
                    w_ok, h_ok = np.isfinite(wt) & (wt > 0), np.isfinite(ht) & (ht > 0)
                    usable = joint[i] & w_ok & h_ok
                    missing = int((joint[i] & ~usable).sum())
                    record = coverage[(r['cycle_id'], int(ds.lead_hours.values[i]))]
                    require(int(record['utc_month']) == month, '覆盖表月份不符')
                    require(record['valid_time_utc'] == str(time)[:19] + 'Z', '覆盖表时刻不符')
                    require(record['baseline_id'] == base.attrs['baseline_id'], '基准身份不符')
                    for key, value in [('joint_valid_cells', int(joint[i].sum())), ('joint_threshold_usable_cells', int(usable.sum())), ('joint_threshold_missing_cells', missing)]:
                        require(int(record[key]) == value, f'覆盖表{key}与原值不符')
                    missing_counts.append(missing)
                time_sets.append(set(str(t)[:19] + 'Z' for t in expected_times))
                summaries.append({'cycle_id': r['cycle_id'], 'samples': 25, 'joint_valid_cells_per_time': sorted(set(joint.sum(axis=(1, 2)).tolist())), 'missing_threshold_cells_per_time': sorted(set(missing_counts)), 'usable_cells_per_time': sorted(set(int(coverage[(r['cycle_id'], lead)]['joint_threshold_usable_cells']) for lead in c['adapter']['lead_hours']))})
    common = sorted(set.intersection(*time_sets))
    require(len(common) == c['comparison']['four_cycle_sample_count'], '共同窗口时次数不符')
    require([common[0], common[-1]] == c['comparison']['four_cycle_window'], '共同窗口不符')
    # 再核验来源，拒绝读入期间发生变化的输入。
    for path, sha in checked.items():
        require(digest(resolve_reference_path(path, ROOT)) == sha, f'核对过程中来源发生变化: {path}')
    return {'status': 'passed', 'checked_at_utc': datetime.now(timezone.utc).isoformat(),
            'contract': {'path': CONTRACT, 'sha256': digest(ROOT / CONTRACT)},
            'verifier_sha256': digest(Path(__file__)), 'a_delivery_files': len(m['files']),
            'a_source_references': len(m['source_references']), 'unique_checked_files': len(checked),
            'coverage_records': len(coverage), 'cycles': summaries, 'common_valid_times_utc': common,
            'verification_scope': 'SHA256 of A package and all sources; four NetCDF coordinates, values, masks, monthly threshold coverage; inherited rule equality',
            'not_performed': ['GRIB re-decoding', 'event identification', 'cross-cycle matching', 'scientific acceptance'],
            'source_hashes': checked}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', help='可选：另存核对报告；省略则只向终端输出')
    args = parser.parse_args()
    report = verify()
    if args.output:
        destination = (ROOT / args.output).resolve()
        output_root = ROOT / 'outputs/member_B_stage3'
        require(destination.is_relative_to(output_root), '报告仅可写入 outputs/member_B_stage3')
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items() if k != 'source_hashes'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

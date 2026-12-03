"""独立、离线复核边界修订；只读输入，仅 --audit 指定的新文件可写。

不调用边界构建器、事件识别器或下载器；从归档 cube/mask 独立重算指标。
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
CATALOG = 'outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json'
FLAGS = ('left_time_censored', 'right_time_censored', 'spatial_boundary_touched')
NUMERIC = ('sampled_span_hours', 'wind_peak', 'wave_peak', 'maximum_instant_area_km2', 'union_area_km2')
SPATIAL_CASE_IDS = ('MUIFA202212', 'BEBINCA202413')


def validate_spatial_cases(summary, catalog):
    """完整空间报告必须包含冻结的两个开发代表，不能靠缺行获得通过。"""
    if summary.get('status') != 'completed_two_development_spatial_representatives':
        raise ValueError('spatial summary is not a completed two-representative diagnostic')
    cases = summary.get('case_results')
    if not isinstance(cases, list):
        raise ValueError('spatial case_results must be a list')
    names = [case['case_id'] for case in cases]
    if len(names) != len(set(names)):
        raise ValueError('duplicate spatial case')
    if set(names) != set(SPATIAL_CASE_IDS):
        raise ValueError('spatial summary must contain both frozen representative cases')
    if 'expected_case_ids' in summary and set(summary['expected_case_ids']) != set(SPATIAL_CASE_IDS):
        raise ValueError('declared spatial case scope differs from frozen representatives')
    source = {case['case_id']: case for case in catalog['cases']}
    for case in cases:
        if case.get('status') is not None and not str(case['status']).startswith('completed'):
            raise ValueError('spatial representative case is not complete')
        if case.get('role') != 'development' or source[case['case_id']].get('role') != 'development':
            raise ValueError('spatial representatives must remain development cases')
    if summary['baseline'].get('thresholds_published') is not True:
        raise ValueError('spatial report lacks a published verified expanded baseline')


def validate_spatial_run_scope(case, old, new):
    """核对固定旧时间窗、目标域，以及全部原触边事件的完整覆盖。"""
    impacts = case.get('event_impacts')
    if not isinstance(impacts, list):
        raise ValueError('spatial event_impacts must be a list')
    names = [row['source_event_id'] for row in impacts]
    if len(names) != len(set(names)):
        raise ValueError('duplicate spatial source event impact')
    expected = {name for name, event in old['events'].items() if event['spatial_boundary_touched']}
    if set(names) != expected:
        raise ValueError('spatial event impacts do not cover all and only original boundary events')
    if not np.array_equal(new['cube'].valid_time.values, old['cube'].valid_time.values):
        raise ValueError('spatial new run changed the fixed original time window')
    lat, lon = np.arange(36., 17.75, -.5), np.arange(116., 134.25, .5)
    if (not np.array_equal(new['cube'].latitude.values, lat) or
            not np.array_equal(new['cube'].longitude.values, lon)):
        raise ValueError('spatial new run is not the exact target 37x37 grid')
    return {'expected_source_boundary_event_ids': sorted(expected),
            'reported_source_boundary_event_count': len(names), 'all_expected_impacts_present_once': True,
            'original_time_window_exact': True, 'target_grid_exact': True, 'target_grid_shape': [37, 37],
            'target_area_north_west_south_east': [36., 116., 18., 134.]}


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def inside(root, value):
    path = (Path(root)/value).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError('source path escapes audit root: '+str(value))
    return path


def ref(root, path):
    path = inside(root, path)
    return {'path': path.relative_to(root).as_posix(), 'sha256': digest(path)}


def check_ref(root, source):
    path = inside(root, source['path'])
    if digest(path) != source['sha256']:
        raise ValueError('source sha mismatch: '+source['path'])
    return path


def load_nc(path):
    with xr.open_dataset(path, engine='h5netcdf') as opened:
        return opened.load()


def exact(left, right, what):
    if left.shape != right.shape or not np.array_equal(left, right, equal_nan=True):
        raise ValueError('exact original-domain comparison failed: '+what)


def load_run(root, folder, expected_manifest_sha=None):
    folder = inside(root, folder)
    path = folder/'manifest.json'
    if expected_manifest_sha and digest(path) != expected_manifest_sha:
        raise ValueError('source manifest sha mismatch: '+str(folder))
    m = read_json(path)
    if m.get('status') != 'complete' or m['run_id'] != 'b-'+hashlib.sha256(canonical(m['identity'])).hexdigest()[:24]:
        raise ValueError('source run identity/status invalid')
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file() and p.name != 'manifest.json'}
    if actual != set(m['artifacts']):
        raise ValueError('source artifact inventory differs')
    for name, expected in m['artifacts'].items():
        if digest(inside(folder, name)) != expected:
            raise ValueError('source artifact sha mismatch: '+name)
    for source in m['sources'].values():
        if digest(inside(root, source['path'])) != source['sha256']:
            raise ValueError('source input/track sha mismatch')
    config = read_json(folder/'config.json')
    cube_path = inside(root, config['input'])
    if digest(cube_path) != m['sources']['input']['sha256']:
        raise ValueError('config input differs from frozen manifest input')
    cube, mask, threshold = (load_nc(cube_path), load_nc(folder/'region/event_masks.nc'), load_nc(folder/'thresholds.nc'))
    for data in (mask, threshold):
        for coord in ('valid_time', 'latitude', 'longitude'):
            if not np.array_equal(data[coord].values, cube[coord].values):
                raise ValueError('run coordinate alignment differs: '+coord)
    exact(mask.joint_valid.values, cube.joint_valid.values, 'mask/cube joint_valid')
    if not np.all(np.diff(cube.valid_time.values) == np.timedelta64(3, 'h')):
        raise ValueError('run times are not consecutive 3h')
    if not np.all(np.abs(np.diff(cube.latitude.values)) == .5) or not np.all(np.diff(cube.longitude.values) == .5):
        raise ValueError('run grid is not exact half-degree')
    return {'folder': folder, 'manifest': m, 'cube': cube, 'mask': mask, 'threshold': threshold,
            'events': {e['event_id']: e for e in read_json(folder/'region/events.json')}}


def event_mask(run, event_id):
    mapping = json.loads(run['mask'].attrs['event_number_mapping'])
    numbers = [int(k) for k, v in mapping.items() if v == event_id]
    if len(numbers) != 1:
        raise ValueError('event mapping absent or ambiguous: '+event_id)
    return run['mask'].event_number.values == numbers[0]


def event_metrics(run, event_id):
    cube = run['cube']
    mask = event_mask(run, event_id)
    where = np.flatnonzero(mask.any(axis=(1, 2)))
    if not len(where):
        raise ValueError('mapped event has no cell-times')
    lat = cube.latitude.values
    area = 6371.0088**2*np.deg2rad(.5)*(np.sin(np.deg2rad(lat+.25))-np.sin(np.deg2rad(lat-.25)))
    area = np.broadcast_to(area[:, None], mask.shape[1:])
    core = ((cube.joint_valid.values == 1) & (cube.u10_speed.values >= run['threshold'].wind_threshold_ms.values)
            & (cube.hs.values >= run['threshold'].hs_threshold_m.values))
    if not core[mask].all():
        raise ValueError('event contains invalid or non-joint-exceeding cells')
    utc = lambda ti: pd.Timestamp(cube.valid_time.values[ti]).isoformat()+'Z'
    return {'start_utc': utc(where[0]), 'end_utc': utc(where[-1]),
            'sampled_span_hours': float((cube.valid_time.values[where[-1]]-cube.valid_time.values[where[0]])/np.timedelta64(1, 'h')),
            'wind_peak': float(cube.u10_speed.values[mask].max()), 'wave_peak': float(cube.hs.values[mask].max()),
            'maximum_instant_area_km2': float((mask*area).sum(axis=(1, 2)).max()),
            'union_area_km2': float(area[mask.any(axis=0)].sum()),
            'left_time_censored': bool(where[0] == 0), 'right_time_censored': bool(where[-1] == mask.shape[0]-1),
            'spatial_boundary_touched': bool(mask[:, (0, -1), :].any() or mask[:, :, (0, -1)].any())}


def compare_metrics(reported, actual, label):
    for key, value in reported.items():
        if key not in actual:
            continue
        if key in NUMERIC:
            np.testing.assert_allclose(value, actual[key], rtol=1e-12, atol=1e-8, err_msg=label+'/'+key)
        elif key.endswith('_utc'):
            if pd.Timestamp(value) != pd.Timestamp(actual[key]):
                raise ValueError('reported UTC metric differs: '+label+'/'+key)
        elif value != actual[key]:
            raise ValueError('reported metric differs: '+label+'/'+key)


def monthly_threshold_audit(root, run):
    m = run['manifest']
    path = inside(root, m['baseline_path'])
    if digest(path) != m['identity']['thresholds']['baseline_sha256']:
        raise ValueError('run baseline sha differs from manifest identity')
    baseline = load_nc(path)
    if baseline.attrs.get('seasonality') != 'calendar_month' or float(baseline.attrs['quantile']) != .95:
        raise ValueError('run baseline is not calendar-month P95')
    if baseline.attrs['reference_start'] != '2001-01-01' or baseline.attrs['reference_end'] != '2020-12-31':
        raise ValueError('unexpected baseline reference years')
    source_refs = json.loads(baseline.attrs['source_month_refs_json']) if 'source_month_refs_json' in baseline.attrs else [ref(root, path)]
    sources = [(source, load_nc(check_ref(root, source))) for source in source_refs]
    months = sorted(set(pd.DatetimeIndex(run['cube'].valid_time.values).month.tolist()))
    results = []
    for month in months:
        available = [(source, data) for source, data in sources if month in data.month.values]
        if not available:
            raise ValueError('combined baseline lacks traceable source month '+str(month))
        indices = np.flatnonzero(run['cube'].valid_time.dt.month.values == month)
        for name in ('wind_threshold_ms', 'hs_threshold_m'):
            frozen = baseline[name].sel(month=month, latitude=run['cube'].latitude, longitude=run['cube'].longitude).values
            for _, data in available:
                original = data[name].sel(month=month, latitude=run['cube'].latitude, longitude=run['cube'].longitude).values
                exact(frozen, original, 'combined baseline month/source '+name)
            expected = np.broadcast_to(frozen, (len(indices), *frozen.shape))
            exact(run['threshold'][name].values[indices], expected, 'calendar-month selection '+name)
        results.append({'month': month, 'time_count': len(indices), 'source_refs': [source for source, _ in available],
                        'both_P95_fields_exact': True})
    return {'baseline_ref': ref(root, path), 'month_results': results}


def original_domain_audit(old, new):
    selection = {key: old['cube'][key] for key in ('valid_time', 'latitude', 'longitude')}
    crop = new['cube'].sel(**selection)
    threshold_crop = new['threshold'].sel(**selection)
    for name in ('u10', 'v10', 'u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid'):
        exact(old['cube'][name].values, crop[name].values, name)
    for name in ('wind_threshold_ms', 'hs_threshold_m'):
        exact(old['threshold'][name].values, threshold_crop[name].values, name)
    def core(cube, threshold):
        return ((cube.joint_valid.values == 1) & (cube.u10_speed.values >= threshold.wind_threshold_ms.values)
                & (cube.hs.values >= threshold.hs_threshold_m.values))
    exact(core(old['cube'], old['threshold']), core(crop, threshold_crop), 'joint core')
    return {'physical_fields_exact': True, 'all_valid_masks_exact': True, 'both_P95_fields_exact': True,
            'joint_core_exact': True, 'comparison_tolerance': 0}


def audit_impact(old, new, impact, issues):
    source_id = impact['source_event_id']
    before = event_metrics(old, source_id)
    compare_metrics(old['events'][source_id], before, 'old event artifact')
    compare_metrics(impact['before'], before, 'reported before')
    old_mask = event_mask(old, source_id)
    new_crop = new['mask'].sel(valid_time=old['mask'].valid_time, latitude=old['mask'].latitude,
                               longitude=old['mask'].longitude).event_number.values
    mapping = json.loads(new['mask'].attrs['event_number_mapping'])
    labels, counts = np.unique(new_crop[old_mask], return_counts=True)
    matched = [mapping[str(int(value))] for value in labels if value > 0]
    if matched != impact['matched_extended_event_ids']:
        raise ValueError('reported matched family IDs differ')
    retained = int((new_crop[old_mask] > 0).sum())
    count = int(old_mask.sum())
    fraction = retained/count if count else None
    for key, value in {'original_footprint_cell_times': count, 'retained_original_cell_times': retained,
                       'original_footprint_retention_fraction': fraction}.items():
        if impact[key] != value:
            raise ValueError('reported retention differs: '+key)
        if 'shared_mask_containment' in impact and impact['shared_mask_containment'][key] != value:
            raise ValueError('nested retention differs: '+key)
    if fraction != 1:
        raise ValueError('original event cell-times not fully retained')
    after = [event_metrics(new, name) for name in matched]
    if len(after) != len(impact['after']):
        raise ValueError('reported after count differs')
    for name, record, expected in zip(matched, impact['after'], after):
        compare_metrics(new['events'][name], expected, 'new event artifact')
        compare_metrics(record, expected, 'reported after')
    flags = sorted({key for event in after for key in FLAGS if event[key]})
    still = any(event['left_time_censored'] or event['right_time_censored'] for event in after)
    if impact.get('still_time_censored') != still or impact.get('remaining_flags') != flags:
        issues.append(source_id+': time censor/remaining_flags metadata missing or inconsistent')
    if 'still_spatial_boundary_touched' in impact and impact['still_spatial_boundary_touched'] != ('spatial_boundary_touched' in flags):
        issues.append(source_id+': remaining spatial flag differs')
    if 'metric_deltas' in impact:
        if len(impact['metric_deltas']) != len(after):
            raise ValueError('metric delta count differs')
        for reported, expected in zip(impact['metric_deltas'], after):
            delta = {key: expected[key]-before[key] for key in NUMERIC}
            delta.update(start_change_hours=(pd.Timestamp(expected['start_utc'])-pd.Timestamp(before['start_utc'])).total_seconds()/3600,
                         end_change_hours=(pd.Timestamp(expected['end_utc'])-pd.Timestamp(before['end_utc'])).total_seconds()/3600)
            for key, value in delta.items():
                np.testing.assert_allclose(reported[key], value, rtol=1e-12, atol=1e-8, err_msg='metric delta '+key)
    return {'source_event_id': source_id, 'before_recomputed': before, 'after_recomputed': after,
            'matched_extended_event_ids': matched, 'original_cell_times': count, 'retained_cell_times': retained,
            'retention_fraction': fraction, 'remaining_flags': flags, 'still_time_censored': still,
            'matched_cell_times': {mapping[str(int(value))]: int(n) for value, n in zip(labels, counts) if value > 0}}


def audit_summary(summary_path, *, root=ROOT):
    root = Path(root).resolve()
    path = inside(root, summary_path)
    summary = read_json(path)
    spatial = 'baseline' in summary and 'input_inventory' not in summary
    issues, cases = [], []
    catalog_ref = summary.get('old_catalog_ref', ref(root, CATALOG))
    catalog = read_json(check_ref(root, catalog_ref))
    catalog_cases = {row['case_id']: row for row in catalog['cases']}
    if spatial:
        validate_spatial_cases(summary, catalog)
    for case in summary['case_results']:
        if case.get('status') == 'blocked_missing_inputs':
            cases.append({'case_id': case['case_id'], 'status': 'blocked_not_claimed_verified'})
            continue
        original = catalog_cases[case['case_id']]
        old = load_run(root, original['run_directory'], original['run_manifest_sha256'])
        new = load_run(root, case['run_directory'], case.get('new_manifest_ref', {}).get('sha256'))
        spatial_scope = validate_spatial_run_scope(case, old, new) if spatial else None
        for source in case.get('source_refs', []):
            check_ref(root, source)
        for name in ('old_manifest_ref', 'new_manifest_ref'):
            if name in case:
                check_ref(root, case[name])
        overlap = original_domain_audit(old, new)
        months = monthly_threshold_audit(root, new)
        impacts = [audit_impact(old, new, row, issues) for row in case['event_impacts']]
        for impact, reported in zip(impacts, case['event_impacts']):
            for source in reported.get('new_source_event_refs', []):
                if source['run_directory'] != case['run_directory'] or source['manifest_sha256'] != digest(new['folder']/'manifest.json'):
                    raise ValueError('new event reference differs from audited run')
            source = reported.get('old_source_event_ref')
            if source and (source['run_directory'] != original['run_directory'] or source['manifest_sha256'] != original['run_manifest_sha256']):
                raise ValueError('old event reference differs from frozen catalog run')
        if spatial:
            count = sum(row['still_time_censored'] for row in impacts)
            prior = sum(row['before_recomputed']['left_time_censored'] or row['before_recomputed']['right_time_censored'] for row in impacts)
            if case.get('still_time_censored_event_count') != count or case.get('original_time_censored_event_count') != prior:
                issues.append(case['case_id']+': spatial case time-censor counts missing or inconsistent')
            if case.get('full_lifetime_verified') is not False or case.get('temporal_censoring_reported') is not True:
                issues.append(case['case_id']+': spatial case must retain temporal limitations')
        cases.append({'case_id': case['case_id'], 'status': 'independent_numeric_checks_passed',
                      'old_run_manifest_ref': ref(root, old['folder']/'manifest.json'),
                      'new_run_manifest_ref': ref(root, new['folder']/'manifest.json'),
                      'original_domain_checks': overlap, 'monthly_P95_checks': months, 'event_impacts': impacts,
                      **({'spatial_scope_checks': spatial_scope} if spatial else {})})
    if not spatial:
        inventory = summary['input_inventory']
        requirements = inventory['time_extensions']
        if inventory['temporal_case_count'] != len(requirements) or inventory['temporal_boundary_event_count'] != sum(len(x['events']) for x in requirements):
            issues.append('selected revision inventory counts differ from requirements (legacy global counts must be separately named)')
        done = sum(c.get('status') == 'completed_fixed_rule_diagnostic' for c in summary['case_results'])
        blocked = sum(c.get('status') == 'blocked_missing_inputs' for c in summary['case_results'])
        if summary['completed_case_count'] != done or summary['blocked_case_count'] != blocked:
            issues.append('selected revision completion counts differ')
        if {c['case_id'] for c in summary['case_results']} != {c['case_id'] for c in requirements}:
            issues.append('case results do not match selected requirements')
        if 'original_catalog_temporal_case_count' in inventory:
            affected = [e for e in catalog['events'] if e['left_time_censored'] or e['right_time_censored']]
            if inventory['original_catalog_temporal_case_count'] != len({e['canonical_case_id'] for e in affected}) or inventory['original_catalog_temporal_boundary_event_count'] != len(affected):
                issues.append('original catalog temporal counts differ')
    else:
        for source in summary['baseline'].get('sample_refs', []):
            check_ref(root, source)
        for name in ('threshold_ref', 'old_baseline_ref'):
            check_ref(root, summary['baseline'][name])
        count = sum(i['still_time_censored'] for c in cases for i in c.get('event_impacts', []))
        prior = sum(i['before_recomputed']['left_time_censored'] or i['before_recomputed']['right_time_censored'] for c in cases for i in c.get('event_impacts', []))
        if summary.get('still_time_censored_event_count') != count or summary.get('original_time_censored_event_count') != prior:
            issues.append('spatial total time-censor counts missing or inconsistent')
        if summary.get('full_lifetime_verified') is not False or summary.get('temporal_censoring_reported') is not True:
            issues.append('spatial summary must retain temporal limitations')
    if summary.get('implementation_archive_ref'):
        check_ref(root, summary['implementation_archive_ref'])
    report = {'schema_version': 'p4-independent-boundary-audit-v1.0', 'actor_type': 'program_independent_recalculation',
              'status': 'passed' if not issues else 'failed_metadata_consistency', 'summary_ref': ref(root, path),
              'auditor_ref': ref(ROOT, Path(__file__)), 'catalog_ref': catalog_ref,
              'mode': 'spatial_fixed_window' if spatial else 'temporal_extension', 'cases': cases,
              'issues': issues, 'downloads_called': False, 'source_files_modified': False,
              'active_pointer_modified': False, 'human_reference_or_scoring_granted': False}
    report['audit_run_id'] = hashlib.sha256(canonical(report)).hexdigest()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--summary', required=True, type=Path)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--audit', type=Path, help='唯一可写的新审计 JSON；已存在不同内容时拒绝覆盖')
    args = parser.parse_args()
    try:
        result = audit_summary(args.summary, root=args.root)
    except (ValueError, OSError, KeyError, AssertionError, TypeError) as exc:
        result = {'schema_version': 'p4-independent-boundary-audit-v1.0', 'status': 'failed',
                  'error': str(exc), 'source_files_modified': False, 'downloads_called': False}
    payload = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n'
    if args.audit:
        target = args.audit.resolve()
        if target.exists() and target.read_text(encoding='utf-8') != payload:
            raise FileExistsError('immutable audit already exists with different content: '+str(target))
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text(payload, encoding='utf-8')
    print(payload)
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())

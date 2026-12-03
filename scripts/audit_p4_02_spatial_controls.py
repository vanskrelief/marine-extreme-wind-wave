"""独立离线审计P4-02 A/B/C空间对照；不调用builder、识别器或下载器。

用 --manifest 或 --report 指定完整发布；仅 --audit 指定的新审计及其源码归档可写。
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import uuid
import warnings

import numpy as np
import pandas as pd

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.audit_p4_02_boundary_revision import (
    ROOT, CATALOG, canonical, check_ref, compare_metrics, digest, event_mask,
    event_metrics, inside, load_nc, load_run, monthly_threshold_audit, read_json, ref,
)

SCHEMA = 'p4-spatial-controlled-diagnostic-v1.0'
DATASET = 'reanalysis-era5-single-levels'
CASES = ('MUIFA202212', 'BEBINCA202413')
CASE_YEARS = {'MUIFA202212': 2022, 'BEBINCA202413': 2024}
CATALOG_SHA256 = '22e747d8cd8b7554236636d237e7ac195a7f41866a8c470cfedf9d7f1e8a5faa'
PROTOCOL_SHA256 = '5754f0a889ac18a5f61150274412e151028ae7b7ea0ee78442433afd11b820a3'
LAT = np.arange(36., 17.75, -.5)
LON = np.arange(116., 134.25, .5)
OLD_LAT = np.arange(34., 19.75, -.5)
OLD_LON = np.arange(118., 132.25, .5)
PHYSICAL = ('u10', 'v10', 'u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid')
IMPLEMENTATION = ('src/member_b/spatial_controlled_diagnostic_v1.py',
    'src/member_b/boundary_diagnostics_v1.py', 'src/member_a/download_p4_02_boundary.py',
    'src/member_a/download_p4_02_spatial_batch.py', 'src/member_d/p4_spatial_source_comparison_v1.py',
    'src/member_b/stage3_handoff_reader.py', 'src/member_b/run_member_b.py', 'src/member_b/threshold_modes.py',
    'src/member_b/identify_events.py', 'src/member_b/event_geojson.py', 'src/member_b/prepare_point_series.py',
    'src/member_b/detect_point_events.py', 'src/member_b/plot_point_events.py')
METRICS = ('start_utc', 'end_utc', 'sampled_span_hours', 'wind_peak', 'wave_peak',
           'maximum_instant_area_km2', 'union_area_km2', 'left_time_censored',
           'right_time_censored', 'spatial_boundary_touched')


def need(value, message):
    if not value:
        raise ValueError(message)


def exact(a, b, name):
    a, b = np.asarray(a), np.asarray(b)
    need(a.shape == b.shape and a.dtype == b.dtype and
         np.array_equal(a, b, equal_nan=a.dtype.kind in 'fcMm'),
         'exact dtype/value/NaN comparison failed: '+name)


def canonical_id(value):
    import hashlib
    return hashlib.sha256(canonical(value)).hexdigest()


def request_hash(value):
    return canonical_id({'dataset': DATASET, 'request': value})


def sources(value):
    result = {}
    def visit(item):
        if isinstance(item, dict):
            if isinstance(item.get('path'), str) and isinstance(item.get('sha256'), str):
                row = {'path': item['path'], 'sha256': item['sha256']}
                need(row['path'] not in result or result[row['path']] == row, 'mixed source versions')
                result[row['path']] = row
            for child in item.values():
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)
    visit(value)
    return result


def unique_rows(rows, key, expected, label):
    need(isinstance(rows, list), label+' is not a list')
    names = [row[key] for row in rows]
    need(len(names) == len(set(names)), 'duplicate '+label)
    need(set(names) == set(expected), 'missing or extra '+label)
    return {row[key]: row for row in rows}


def month_times(year):
    return pd.date_range(f'{year}-09-01', periods=240, freq='3h')


def expected_raw_path(year, kind):
    family = 'reference' if year <= 2020 else 'cases'
    return f'data/raw/era5/p4_02_boundary/spatial_buffer/{family}/{year}/09/{kind}/era5_{year}09_{kind}.nc'


def raw_qc(data, payload, kind, step, label):
    expected = pd.DatetimeIndex(sorted(pd.Timestamp(f'{y}-{m}-{d}T{t}:00')
        for y in payload['year'] for m in payload['month'] for d in payload['day'] for t in payload['time']))
    need(pd.DatetimeIndex(data.valid_time.values).equals(expected), label+' UTC times differ')
    north, west, south, east = payload['area']
    need(np.array_equal(data.latitude.values, np.arange(north, south-step/2, -step)) and
         np.array_equal(data.longitude.values, np.arange(west, east+step/2, step)), label+' native grid differs')
    names = ('u10', 'v10') if kind == 'wind' else ('swh',)
    for name in names:
        need(name in data and data[name].dims == ('valid_time', 'latitude', 'longitude'), label+' variables/dimensions differ')
        need(data[name].attrs.get('units') in (('m/s', 'm s**-1', 'm s-1') if kind == 'wind' else ('m',)), label+' units differ')
        need(not np.isinf(data[name].values).any(), label+' contains infinite values')
    if kind == 'wave':
        need(not np.any(np.isfinite(data.swh.values) & (data.swh.values < 0)), label+' contains negative wave heights')


def audit_raw_sources(root, readiness, bound_refs):
    records = readiness['records']
    expected = {(year, kind): expected_raw_path(year, kind)
                for year in (*range(2001, 2021), 2022, 2024) for kind in ('wind', 'wave')}
    need(len(records) == 44 and len({r['path'] for r in records}) == 44, 'requires 44 unique raw records')
    need(len({(pd.Timestamp(r['times_utc'][0]).year, r['kind']) for r in records}) == 44,
         'duplicate raw year/kind identity')
    by_key = {(pd.Timestamp(r['times_utc'][0]).year, r['kind']): r for r in records}
    need(set(by_key) == set(expected), 'raw record year/kind coverage is incomplete')
    proof = audit_raw_records(root, records, bound_refs)
    return by_key, {'record_count': 44, 'reference_pairs': 20, 'case_pairs': 2, 'records': proof,
                    'native_time_grid_request_proof_verified': True, 'parent_chains_and_subsets_verified': True}


def audit_raw_records(root, records, bound_refs):
    """仅核所给来源，可用于真实已到文件兼容检查；不代表44文件就绪。"""
    by_key = {(pd.Timestamp(r['times_utc'][0]).year, r['kind']): r for r in records}
    need(len(by_key) == len(records) > 0, 'empty or duplicate raw records')
    for source in sources(records).values():
        need(bound_refs.get(source['path']) == source, 'raw/derived source omitted from release identity: '+source['path'])
        check_ref(root, source)
    parents, proof = {}, []
    for (year, kind), record in sorted(by_key.items()):
        need(record['path'] == expected_raw_path(year, kind) and record.get('verified_boundary_source') is True and
             record.get('verification_status') == 'passed', 'raw logical path/verified evidence differs')
        need(record['times_utc'] == [pd.Timestamp(t).isoformat()+'Z' for t in month_times(year)], 'raw recorded full month differs')
        path = check_ref(root, record)
        request = read_json(check_ref(root, record['request_ref']))
        payload = request['request']
        step = .25 if kind == 'wind' else .5
        need(request.get('dataset') == DATASET and request.get('target') == record['path'] and request['kind'] == kind and
             request['native_grid_degrees'] == step and request['request_sha256'] == request_hash(payload) == record['request_sha256'],
             'raw annual request identity differs')
        need(payload['year'] == [str(year)] and payload['month'] == ['09'] and
             payload['day'] == [f'{day:02d}' for day in range(1, 31)] and
             payload['time'] == [f'{hour:02d}:00' for hour in range(0, 24, 3)] and
             payload['area'] == [36., 116., 18., 134.] and 'grid' not in payload and
             payload['variable'] == (['10m_u_component_of_wind', '10m_v_component_of_wind'] if kind == 'wind' else
                                     ['significant_height_of_combined_wind_waves_and_swell']), 'raw annual request scope differs')
        data = load_nc(path)
        raw_qc(data, payload, kind, step, record['path'])
        status = read_json(inside(root, record['verification_metadata_path']))
        need(status.get('status') == 'verified' and status.get('sha256') == record['sha256'] and
             status.get('request_sha256') == record['request_sha256'], 'current raw status/hash/request differs')
        if record.get('source_origin') == 'derived_exact_time_subset':
            need(status.get('source_origin') == 'derived_exact_time_subset' and not status.get('request_id') and
                 status.get('derivation_ref') == record['derivation_ref'], 'derived year impersonates a direct annual job')
            d = read_json(check_ref(root, record['derivation_ref']))
            need(d['year'] == year and d['logical_request_ref'] == record['request_ref'] and
                 d['child_file_ref'] == {'path': record['path'], 'sha256': record['sha256']}, 'derived child identity differs')
            pref = d['parent_manifest_ref']
            if pref['path'] not in parents:
                pm = read_json(check_ref(root, pref)); pi = pm['identity']
                need(pm['status'] == 'complete' and pm['run_id'] == canonical_id(pi), 'invalid parent manifest identity')
                group = read_json(check_ref(root, pi['request_ref']))
                plan = read_json(check_ref(root, pi['plan_ref']))
                need(plan['run_id'] == canonical_id(plan['identity']) and group in plan['identity']['groups'] and
                     pi['implementation_ref'] == plan['identity']['implementation_ref'], 'parent plan/request/code chain differs')
                check_ref(root, pi['implementation_ref']); check_ref(root, plan['identity']['inventory_ref'])
                need(group['dataset'] == DATASET and group['kind'] == kind and
                     group['request_sha256'] == request_hash(group['request']), 'parent request identity differs')
                years = list(range(2002, 2021)) if kind == 'wind' else list(range(2001, 2021))
                need(group['request']['year'] == [str(y) for y in years], 'parent reference year set differs')
                uuid.UUID(pi['request_id'])
                receipt = pi['remote_evidence']
                need(receipt == {'request_id': pi['request_id'], 'processID': DATASET,
                     'request_sha256': group['request_sha256'], 'status': 'successful'}, 'parent job receipt differs')
                parent = load_nc(check_ref(root, pi['file_ref']))
                raw_qc(parent, group['request'], kind, step, 'mother')
                parents[pref['path']] = (pm, group, parent)
            pm, group, parent = parents[pref['path']]; pi = pm['identity']
            need(group['kind'] == kind and pi['file_ref']['path'] == group['target'], 'mother kind/target differs')
            need(d['parent_job_id'] == status.get('parent_job_id') == record['parent_job_id'] == pi['request_id'] and
                 d['parent_file_ref'] == pi['file_ref'] and d['parent_request_ref'] == pi['request_ref'] and
                 d['implementation_ref'] == pi['implementation_ref'] and status.get('batch_assignment_ref') == pi['plan_ref'],
                 'parent chain/job differs between annual proof records')
            need({**payload, 'year': group['request']['year']} == group['request'] and
                 {'year': year, 'target': record['path'], 'request_sha256': record['request_sha256']} in group['logical_sources'],
                 'annual payload is not assigned to the claimed mother')
            selected = parent.sel(valid_time=month_times(year))
            need(set(data.data_vars) == set(selected.data_vars), 'derived variables differ from mother')
            for name in (*data.coords, *data.data_vars):
                exact(data[name].values, selected[name].values, 'strict decoded mother subset/'+name)
            proof.append({'year': year, 'kind': kind, 'source_origin': 'derived_exact_time_subset',
                          'parent_job_id': pi['request_id'], 'strict_decoded_subset_verified': True})
        else:
            uuid.UUID(status['request_id'])
            need(not status.get('parent_job_id') and not status.get('derivation_ref'), 'direct source mixes parent provenance')
            proof.append({'year': year, 'kind': kind, 'source_origin': 'direct_cds_job', 'request_id': status['request_id']})
    return proof


def mapping_recalculation(before, after):
    crop = after.sel(valid_time=before.valid_time, latitude=before.latitude, longitude=before.longitude)
    a, b = before.event_number.values, crop.event_number.values
    left = {int(k): v for k, v in json.loads(before.attrs['event_number_mapping']).items()}
    right = {int(k): v for k, v in json.loads(after.attrs['event_number_mapping']).items()}
    for values, mapping, label in ((a, left, 'before'), (after.event_number.values, right, 'after')):
        need(np.issubdtype(values.dtype, np.integer) and (values >= 0).all(), 'invalid event mask labels')
        need(set(np.unique(values[values > 0])) == set(mapping) and len(set(mapping.values())) == len(mapping),
             label+' mapping has empty/duplicate/unmapped families')
    rows, pairs, used = [], [], set()
    for n, name in sorted(left.items()):
        selected = a == n; count = int(selected.sum())
        matches = sorted(int(v) for v in np.unique(b[selected]) if v > 0)
        for target in matches:
            pairs.append({'before_event_id': name, 'after_event_id': right[target],
                          'shared_cell_times': int((selected & (b == target)).sum())})
            used.add(right[target])
        retained = int((selected & (b > 0)).sum())
        rows.append({'before_event_id': name, 'before_cell_times': count,
                     'matched_after_event_ids': [right[v] for v in matches],
                     'retained_before_cell_times': retained, 'lost_before_cell_times': count-retained,
                     'retained_fraction': retained/count})
    return {'rows': rows, 'pairs': pairs, 'summary': {
        'before_event_record_count': len(left), 'after_unique_family_count': len(right),
        'matched_unique_after_family_count': len(used), 'mapping_pair_count': len(pairs),
        'unmatched_before_event_ids': [r['before_event_id'] for r in rows if not r['matched_after_event_ids']],
        'after_event_ids_without_before_overlap': sorted(set(right.values())-used),
        'split_before_event_ids': [r['before_event_id'] for r in rows if len(r['matched_after_event_ids']) > 1],
        'merged_after_event_ids': sorted(name for name in used if len({p['before_event_id'] for p in pairs if p['after_event_id'] == name}) > 1),
        'source_record_count_is_not_unique_new_family_count': True}}


def metrics_checked(reported, actual, label):
    need(set(METRICS).issubset(reported), 'missing event metrics: '+label)
    compare_metrics({name: reported[name] for name in METRICS}, actual, label)


def field_summary(a, b, selected=None):
    a, b = np.asarray(a), np.asarray(b)
    need(a.shape == b.shape, 'comparison field shape differs')
    selected = np.zeros(a.shape, dtype=bool) if selected is None else selected
    changed = ~((a == b) | (np.isnan(a) & np.isnan(b)))
    finite = np.isfinite(a) & np.isfinite(b)
    return {'old_dtype': str(a.dtype), 'new_dtype': str(b.dtype), 'dtype_identical': a.dtype == b.dtype,
        'shape': list(a.shape), 'sample_count': int(a.size), 'values_exactly_identical_equal_nan': not bool(changed.any()),
        'exact_guard_passed': a.dtype == b.dtype and not bool(changed.any()), 'different_value_count': int(changed.sum()),
        'finite_different_value_count': int((changed & finite).sum()),
        'nan_position_difference_count': int((np.isnan(a) ^ np.isnan(b)).sum()),
        'finite_validity_difference_count': int((np.isfinite(a) ^ np.isfinite(b)).sum()),
        'maximum_absolute_finite_difference': float(np.abs(a[finite].astype(float)-b[finite].astype(float)).max()) if finite.any() else None,
        'different_values_inside_original_published_event_mask': int((changed & selected).sum()), 'tolerance_relaxed': False}


def compare_field_report(reported, a, b, label, selected=None):
    expected = field_summary(a, b, selected)
    need(all(reported.get(field) == value for field, value in expected.items()), label+' field comparison differs')
    return expected


def validate_scope(report, catalog):
    cases = unique_rows(report['case_results'], 'case_id', CASES, 'controlled cases')
    original = {c['case_id']: c for c in catalog['cases']}
    for name, row in cases.items():
        need(row.get('role') == original[name].get('role') == 'development', 'controlled case is not development')
        need(set(row['arms']) == {'A', 'B', 'C'}, 'missing or extra controlled arms')
        need(row.get('full_lifetime_verified') is False and row.get('human_reference_transferred') is False and
             row.get('independently_scorable_process_count') == 0 and row.get('existing_human_reference_applies_only_to_A') is True,
             'controlled case grants unsupported reference/lifetime/scoring scope')
    return cases, original


def load_arm(root, folder, case_id, name, row, original):
    path = check_ref(root, row['manifest_ref'])
    if name == 'A':
        need(path == inside(root, original['run_directory'])/'manifest.json' and
             row['manifest_ref']['sha256'] == original['run_manifest_sha256'], 'A is not frozen catalog source')
    else:
        need(path.is_relative_to(folder/case_id/name), 'B/C arm points outside its controlled release')
    run = load_run(root, path.parent, row['manifest_ref']['sha256'])
    run['config'] = read_json(path.parent/'config.json')
    need(row['source_run_id'] == run['manifest']['run_id'], 'reported arm run identity differs')
    expected_ids = set(run['events'])
    need(set(json.loads(run['mask'].attrs['event_number_mapping']).values()) == expected_ids, 'mask/event artifact inventory differs')
    need(len(read_json(path.parent/'region/events.json')) == len(expected_ids), 'duplicate event artifact ID')
    events = unique_rows(row['events'], 'event_id', expected_ids, 'arm event records')
    need(row['event_record_count'] == row['unique_family_count'] == len(expected_ids), 'arm family count differs')
    actual = {}
    for event_id in expected_ids:
        actual[event_id] = event_metrics(run, event_id)
        metrics_checked(run['events'][event_id], actual[event_id], 'event artifact/'+event_id)
        metrics_checked(events[event_id], actual[event_id], 'reported arm/'+event_id)
    return run, actual


def contrast_audit(before, after, actual_before, actual_after, reported, label):
    need(reported['contrast'] == label and reported['before_run_id'] == before['manifest']['run_id'] and
         reported['after_run_id'] == after['manifest']['run_id'] and reported['event_identities_are_run_qualified'] is True,
         'contrast run-qualified identities differ')
    need(reported['scope'] == ('source_refresh_only' if label == 'A_to_B' else 'spatial_buffer_only_new_sources_held_fixed'),
         'A/B source refresh and B/C spatial effects are mixed')
    calculated = mapping_recalculation(before['mask'], after['mask'])
    mapping = reported['event_mapping']
    need(mapping.get('matching_method') == 'same_UTC_grid_cell_time_intersection_not_event_number_suffix',
         label+' mapping method differs')
    need(mapping['summary'] == calculated['summary'], label+' mapping counts/unmatched/split/merge differ')
    reported_pairs = {(p['before_event_id'], p['after_event_id']): p['shared_cell_times'] for p in mapping['pairs']}
    expected_pairs = {(p['before_event_id'], p['after_event_id']): p['shared_cell_times'] for p in calculated['pairs']}
    need(len(reported_pairs) == len(mapping['pairs']) and reported_pairs == expected_pairs, label+' mapping pairs differ')
    rows = unique_rows(mapping['rows'], 'before_event_id', actual_before, label+' mapping rows')
    new_rows = unique_rows(reported['new_events_without_before_overlap'], 'source_event_id',
                          calculated['summary']['after_event_ids_without_before_overlap'], label+' new unmatched families')
    for key, row in new_rows.items():
        metrics_checked(row, actual_after[key], label+'/new unmatched '+key)
    for expected in calculated['rows']:
        row = rows[expected['before_event_id']]
        need(all(row[key] == value for key, value in expected.items()), label+' mapping row cell-time counts differ')
        metrics_checked(row['before_metrics'], actual_before[expected['before_event_id']], label+'/before')
        after_rows = unique_rows(row['after_metrics'], 'source_event_id', expected['matched_after_event_ids'], label+' mapped after metrics')
        for key, value in after_rows.items():
            metrics_checked(value, actual_after[key], label+'/after')
        selected_mask = event_mask(before, expected['before_event_id'])
        crop_coords = {axis: before['cube'][axis] for axis in ('valid_time', 'latitude', 'longitude')}
        after_cube = after['cube'].sel(**crop_coords)
        peaks = {key: fixed_mask_peaks(before['cube'][field].values, after_cube[field].values,
                                      selected_mask, before['cube'])
                 for key, field in (('wind_peak_ms', 'u10_speed'), ('wave_peak_m', 'hs'))}
        need(row['fixed_before_mask_peaks'] == peaks, label+' immutable old mask peak/coordinate differs')
    selected = before['mask'].event_number.values > 0
    crop = {axis: before['cube'][axis] for axis in ('valid_time', 'latitude', 'longitude')}
    b = after['cube'].sel(**crop); bt = after['threshold'].sel(**crop)
    for group, fields, left, right in (
        ('physical_comparison', PHYSICAL, before['cube'], b),
        ('threshold_comparison', ('wind_threshold_ms', 'hs_threshold_m'), before['threshold'], bt)):
        need(set(reported[group]) == set(fields), label+' comparison fields incomplete')
        for key in fields:
            a, c = left[key].values, right[key].values
            compare_field_report(reported[group][key], a, c, label+'/'+key, selected)
    def core(cube, threshold):
        return ((cube.joint_valid.values == 1) & (cube.u10_speed.values >= threshold.wind_threshold_ms.values)
                & (cube.hs.values >= threshold.hs_threshold_m.values))
    old, new = core(before['cube'], before['threshold']), core(b, bt)
    flips = {'flip_count': int((old != new).sum()), 'flip_count_inside_before_published_event_mask': int(((old != new) & selected).sum()),
             'false_to_true_count': int((~old & new).sum()), 'true_to_false_count': int((old & ~new).sum())}
    need(reported['joint_core_comparison'] == flips, label+' core comparison differs')
    return {'mapping': calculated, 'joint_core_comparison': flips, 'all_reported_arm_and_mapping_metrics_verified': True}


def fixed_mask_peaks(old, new, mask, cube):
    def peak(values):
        selected = np.flatnonzero((mask & np.isfinite(values)).reshape(-1))
        if not len(selected):
            return {'value': None, 'finite_masked_samples': 0, 'first_maximum_coordinate': None}
        flat = values.reshape(-1)
        pos = selected[np.argmax(flat[selected])]
        t, y, x = np.unravel_index(pos, values.shape)
        return {'value': float(flat[pos]), 'finite_masked_samples': len(selected),
                'first_maximum_coordinate': {'time_utc': pd.Timestamp(cube.valid_time.values[t]).isoformat()+'Z',
                    'latitude': float(cube.latitude.values[y]), 'longitude': float(cube.longitude.values[x])}}
    before, after = peak(old), peak(new)
    comparable = before['value'] is not None and after['value'] is not None
    return {'scope': 'immutable_original_published_event_cell_times_only', 'original_mask_cell_time_count': int(mask.sum()),
            'old': before, 'new_source_on_old_mask': after,
            'peak_value_identical': before['value'] == after['value'] if comparable else None,
            'peak_value_delta': after['value']-before['value'] if comparable else None,
            'new_event_identification_performed': False, 'spatial_impact_inferred': False}


def audit_bc_exact(b, c, controls, monthly_fields):
    selection = {axis: b['cube'][axis] for axis in ('valid_time', 'latitude', 'longitude')}
    cropped, thresholds = c['cube'].sel(**selection), c['threshold'].sel(**selection)
    for name in PHYSICAL:
        exact(b['cube'][name].values, cropped[name].values, 'B/C physical/'+name)
    for name in ('wind_threshold_ms', 'hs_threshold_m'):
        exact(b['threshold'][name].values, thresholds[name].values, 'B/C P95/'+name)
    exact(b['mask'].joint_valid.values, c['mask'].joint_valid.sel(**selection).values, 'B/C published valid mask')
    for cube, threshold in ((b['cube'], b['threshold']), (cropped, thresholds)):
        need(all(np.array_equal(cube[axis].values, threshold[axis].values) for axis in selection), 'B/C coordinates differ')
    for group, fields in (('physical', PHYSICAL), ('monthly_reference', tuple(monthly_fields)),
                          ('published_validity_masks', ('joint_valid',))):
        need(controls[group] == {'status': 'passed_exact_values_dtype_missingness', 'fields': list(fields), 'tolerance': 0},
             'B/C reported exact control fields/status differ: '+group)
    need(controls['joint_core'] == {'status': 'passed_exact', 'flip_count': 0, 'event_number_identity_required': False},
         'B/C controls claim changed tolerance/core or event suffix identity')
    return {'physical_fields': list(PHYSICAL), 'P95_and_validity_exact': True, 'tolerance': 0}


def recompute_reference(root, folder, records, reference_data):
    winds, waves = [], []
    for year in range(2001, 2021):
        sample = load_nc(folder/'reference/samples'/f'{year}09.nc')
        need(pd.DatetimeIndex(sample.valid_time.values).equals(month_times(year)) and
             np.array_equal(sample.latitude.values, LAT) and np.array_equal(sample.longitude.values, LON),
             'reference sample year/time/grid differs')
        wind = load_nc(check_ref(root, records[year, 'wind']))
        wave = load_nc(check_ref(root, records[year, 'wave']))
        u, v = (wind[name].sel(latitude=LAT, longitude=LON).values for name in ('u10', 'v10'))
        hs = wave.swh.sel(latitude=LAT, longitude=LON).values
        valid_w, valid_h = np.isfinite(u) & np.isfinite(v), np.isfinite(hs)
        expected = {'u10': u, 'v10': v, 'u10_speed': np.where(valid_w, np.hypot(u, v), np.nan), 'hs': hs,
                    'wind_valid': valid_w.astype('uint8'), 'wave_valid': valid_h.astype('uint8'),
                    'joint_valid': (valid_w & valid_h).astype('uint8')}
        need(set(sample.data_vars) == set(PHYSICAL), 'reference standardized fields differ')
        for name, values in expected.items():
            exact(sample[name].values, values, 'raw-to-standardized sample/'+name)
        winds.append(sample.u10_speed.values); waves.append(sample.hs.values)
    expected_fields = {}
    def stats(arrays, prefix):
        yearly = np.stack(arrays); pooled = yearly.reshape(4800, len(LAT), len(LON))
        count = np.isfinite(pooled).sum(axis=0).astype('int32')
        years = np.isfinite(yearly).any(axis=1).sum(axis=0).astype('uint8')
        expected_fields[prefix+'_sample_count'] = count
        expected_fields[prefix+'_valid_year_count'] = years
        expected_fields[prefix+'_missing_fraction'] = 1-count/4800
        if prefix != 'joint':
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', RuntimeWarning)
                for q, name in ((.95, prefix+'_threshold_ms' if prefix == 'wind' else 'hs_threshold_m'),
                                (.99, prefix+'_p99_ms' if prefix == 'wind' else 'hs_p99_m')):
                    # 冻结算法先在源dtype上算linear分位，再存入float64；不能先升格源样本。
                    expected_fields[name] = np.asarray(np.nanquantile(pooled, q, axis=0, method='linear'), dtype=np.float64)
            expected_fields[prefix+'_quality_status'] = np.where(count == 0, 0, np.where(count == 4800, 2, 1)).astype('uint8')
    stats(winds, 'wind'); stats(waves, 'hs')
    stats([np.where(np.isfinite(w) & np.isfinite(h), 1., np.nan) for w, h in zip(winds, waves)], 'joint')
    need(set(reference_data.data_vars) == set(expected_fields), 'C reference field inventory differs')
    for name, values in expected_fields.items():
        exact(reference_data[name].values, values[None], '20-year linear P95/P99/reference counts/'+name)
    need(reference_data.attrs['expected_samples_per_grid'] == 4800 and
         reference_data.attrs['reference_start'] == '2001-01-01' and reference_data.attrs['reference_end'] == '2020-12-31' and
         reference_data.attrs['quantile_method'] == 'linear', 'C reference statistical metadata differs')
    return {'reference_year_count': 20, 'expected_samples_per_grid': 4800, 'grid_shape': [37, 37],
            'all_P95_P99_counts_missingness_quality_fields_exactly_recomputed': True}


def audit_release(manifest_path, *, root=ROOT):
    root = Path(root).resolve(); path = inside(root, manifest_path); folder = path.parent
    manifest = read_json(path); identity = manifest['identity']
    need(manifest['schema_version'] == SCHEMA and manifest['status'] == 'complete' and
         manifest['run_id'] == canonical_id(identity), 'not a complete controlled release')
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()}
    need(actual == set(manifest['files']) | {'manifest.json'}, 'controlled release file inventory differs')
    for name, checksum in manifest['files'].items():
        member = inside(folder, name)
        need(not member.is_symlink() and digest(member) == checksum, 'controlled payload sha differs: '+name)
    bound = sources(identity['source_refs'])
    for source in bound.values():
        check_ref(root, source)
    need(bound.get(CATALOG) == {'path': CATALOG, 'sha256': CATALOG_SHA256}, 'release omitted frozen catalog anchor')
    catalog = read_json(check_ref(root, bound[CATALOG]))
    report = read_json(folder/'report.json'); readiness = read_json(folder/'readiness.json')
    need(report['schema_version'] == SCHEMA and report['status'] == 'complete_controlled_diagnostic' and
         report['run_id'] == manifest['run_id'], 'controlled report identity differs')
    need(identity['readiness_identity'] == canonical_id(readiness) and readiness['status'] == 'ready_for_controlled_execution' and
         readiness['required_file_count'] == readiness['available_file_count'] == 44 and not readiness['missing'],
         'release lacks complete 44-source readiness')
    need(sources(readiness['source_refs']) == bound, 'readiness and execution sources differ')
    protocol = read_json(check_ref(root, identity['protocol_ref']))
    choice = read_json(check_ref(root, identity['user_choice_ref']))
    need(identity['protocol_ref']['sha256'] == PROTOCOL_SHA256 and
         report['protocol_ref'] == identity['protocol_ref'] == readiness['protocol_ref'] and
         identity['policy'] == protocol == readiness['design'] == report['comparison_design'] and
         protocol['case_ids'] == list(CASES) and protocol['reference_years'] == [2001, 2020] and
         protocol['reference_calendar_month'] == 9 and protocol['reference_samples_per_year'] == 240 and
         protocol['sample_interval_hours'] == 3 and protocol['analysis_grid_degrees'] == .5 and
         protocol['buffer_domain_north_west_south_east'] == [36, 116, 18, 134] and
         protocol['user_choice_ref'] == identity['user_choice_ref'] == report['user_choice_ref'], 'frozen three-arm protocol differs')
    need(choice.get('actor_type') == 'human' and choice.get('source') == 'explicit_user_reply_in_current_chat' and
         choice.get('original_catalog_and_human_reference_preserved') is True, 'explicit user choice is not bound')
    unique_rows(identity['implementation'], 'path', IMPLEMENTATION, 'controlled implementation inventory')
    need(identity['implementation'] == readiness['implementation'], 'readiness/manifest implementation versions differ')
    for source in identity['implementation']:
        need(manifest['files'].get('implementation/'+source['path']) == source['sha256'], 'controlled implementation archive differs')
    cases, original = validate_scope(report, catalog)
    ready_original = unique_rows(readiness['original_cases'], 'case_id', CASES, 'readiness original cases')
    need(all(ready_original[name]['case'] == original[name] for name in CASES), 'readiness A differs from frozen catalog')
    records, raw_proof = audit_raw_sources(root, readiness, bound)
    baseline_path = check_ref(root, report['baseline_C_ref'])
    need(baseline_path == folder/'reference/C_thresholds.nc', 'C baseline is not the controlled release reference')
    baseline = load_nc(baseline_path)
    need(np.array_equal(baseline.month.values, [9]) and np.array_equal(baseline.latitude.values, LAT) and
         np.array_equal(baseline.longitude.values, LON), 'C monthly reference grid differs')
    reference_proof = recompute_reference(root, folder, records, baseline)
    results, strict_results = [], []
    for case_id, case in cases.items():
        runs, metrics = {}, {}
        for name in ('A', 'B', 'C'):
            runs[name], metrics[name] = load_arm(root, folder, case_id, name, case['arms'][name], original[case_id])
            lat, lon = (LAT, LON) if name == 'C' else (OLD_LAT, OLD_LON)
            need(np.array_equal(runs[name]['cube'].latitude.values, lat) and
                 np.array_equal(runs[name]['cube'].longitude.values, lon), name+' arm grid/domain differs')
            need(pd.DatetimeIndex(runs[name]['cube'].valid_time.values).month.unique().tolist() == [9], 'arm leaves frozen calendar September')
        a, b, c = (runs[name] for name in ('A', 'B', 'C'))
        raw_wind = load_nc(check_ref(root, records[CASE_YEARS[case_id], 'wind']))
        raw_wave = load_nc(check_ref(root, records[CASE_YEARS[case_id], 'wave']))
        selection = {axis: c['cube'][axis] for axis in ('valid_time', 'latitude', 'longitude')}
        u, v = (raw_wind[name].sel(**selection).values for name in ('u10', 'v10'))
        hs = raw_wave.swh.sel(**selection).values
        wind_valid, wave_valid = np.isfinite(u) & np.isfinite(v), np.isfinite(hs)
        raw_fields = {'u10': u, 'v10': v, 'u10_speed': np.where(wind_valid, np.hypot(u, v), np.nan), 'hs': hs,
                      'wind_valid': wind_valid.astype('uint8'), 'wave_valid': wave_valid.astype('uint8'),
                      'joint_valid': (wind_valid & wave_valid).astype('uint8')}
        for name, values in raw_fields.items():
            exact(c['cube'][name].values, values, case_id+'/C exact raw standardized/'+name)
        for name in ('B', 'C'):
            need(np.array_equal(runs[name]['cube'].valid_time.values, a['cube'].valid_time.values), 'arm changed fixed original time window')
            left = {k: v for k, v in a['config'].items() if k not in ('input', '_run')}
            right = {k: v for k, v in runs[name]['config'].items() if k not in ('input', '_run')}
            need(left == right and a['manifest']['identity']['code_sha256'] == runs[name]['manifest']['identity']['code_sha256'],
                 'controlled detection configuration/code differs from A')
        need(case['fixed_original_time_window_utc'] == [pd.Timestamp(a['cube'].valid_time.values[i]).isoformat()+'Z' for i in (0, -1)],
             'reported fixed original time window differs')
        audit_bc_exact(b, c, case['B_C_old_domain_controls'], baseline.data_vars)
        for arm in ('B', 'C'):
            m = runs[arm]['manifest']; monthly = load_nc(inside(root, m['baseline_path']))
            need(digest(inside(root, m['baseline_path'])) == m['identity']['thresholds']['baseline_sha256'], 'arm baseline sha differs')
            for name in baseline.data_vars:
                expected = baseline[name].sel(latitude=runs[arm]['cube'].latitude, longitude=runs[arm]['cube'].longitude).values
                exact(monthly[name].values, expected, arm+'/C monthly P95/P99/statistics crop/'+name)
            monthly_threshold_audit(root, runs[arm])
        original_baseline = load_nc(inside(root, a['manifest']['baseline_path']))
        need(digest(inside(root, a['manifest']['baseline_path'])) == a['manifest']['identity']['thresholds']['baseline_sha256'],
             'A frozen monthly baseline sha differs')
        fresh_baseline = load_nc(inside(root, b['manifest']['baseline_path']))
        original_baseline = original_baseline.sel(month=fresh_baseline.month, latitude=OLD_LAT, longitude=OLD_LON)
        refresh = case['A_to_B_monthly_reference_refresh_comparison']
        need(set(refresh) == set(original_baseline.data_vars), 'A/B monthly refresh report fields differ')
        monthly_exact = []
        for name in original_baseline.data_vars:
            summary = compare_field_report(refresh[name], original_baseline[name].values,
                fresh_baseline[name].values, case_id+'/A/B monthly refresh/'+name)
            monthly_exact.append(summary['exact_guard_passed'])
        ab = contrast_audit(a, b, metrics['A'], metrics['B'], case['A_to_B'], 'A_to_B')
        bc = contrast_audit(b, c, metrics['B'], metrics['C'], case['B_to_C'], 'B_to_C')
        need(bc['joint_core_comparison']['flip_count'] == 0, 'B/C exact cropped joint core differs')
        strict_results.append(all(field['exact_guard_passed'] for field in case['A_to_B']['physical_comparison'].values()))
        need(case['old_strict_old_domain_guard_passed'] == (strict_results[-1] and all(monthly_exact)),
             'reported original strict guard outcome differs')
        results.append({'case_id': case_id, 'role': 'development',
            'arm_event_count': {name: len(metrics[name]) for name in ('A', 'B', 'C')},
            'all_arm_event_metrics_recomputed': metrics, 'B_C_exact_dtype_values_NaN_validity_P95_P99_core': True,
            'fixed_original_time_window_verified': True, 'A_to_B': ab, 'B_to_C': bc,
            'full_lifetime_verified': False, 'human_reference_transferred': False})
    need(report['A_B_original_physical_exact_guard_results'] == strict_results, 'A/B strict physical summary differs')
    for name in ('all_31_spatial_events_verified', 'full_lifetime_verified', 'independent_scoring_enabled',
                 'human_reference_transferred', 'old_catalog_or_masks_modified', 'old_strict_builder_replaced', 'old_strict_guard_success_claimed'):
        need(report.get(name) is False, 'controlled report grants unsupported scope: '+name)
    for source in bound.values():
        check_ref(root, source)  # 包括母文件；复算期间改变必须在返回前被发现。
    implementation = [ref(ROOT, Path(__file__)), ref(ROOT, ROOT/'scripts/audit_p4_02_boundary_revision.py')]
    result = {'schema_version': 'p4-independent-spatial-controls-audit-v1.0', 'status': 'passed',
        'actor_type': 'program_independent_recalculation', 'manifest_ref': ref(root, path),
        'report_ref': ref(root, folder/'report.json'), 'readiness_ref': ref(root, folder/'readiness.json'),
        'implementation_refs': implementation, 'raw_source_proof': raw_proof, 'new_reference_recalculation': reference_proof,
        'case_results': results, 'downloads_called': False, 'builder_or_detector_called': False,
        'active_pointer_modified': False, 'human_reference_or_scoring_granted': False}
    result['audit_run_id'] = canonical_id(result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--manifest', type=Path)
    source.add_argument('--report', type=Path)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--audit', type=Path)
    args = parser.parse_args()
    try:
        result = audit_release(args.manifest or args.report.with_name('manifest.json'), root=args.root)
    except (ValueError, OSError, KeyError, TypeError, AssertionError) as exc:
        result = {'schema_version': 'p4-independent-spatial-controls-audit-v1.0', 'status': 'failed',
                  'error': str(exc), 'downloads_called': False, 'builder_or_detector_called': False}
    if args.audit:
        result = publish_audit(result, args.audit, root=args.root)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if result['status'] == 'passed' else 1


def publish_audit(result, target, *, root=ROOT):
    """显式保存审计及两份源码；只写outputs新路径，既有内容不可改变。"""
    root = Path(root).resolve()
    target = inside(root, target)
    need(target.is_relative_to(root/'outputs'), 'audit output must remain inside outputs')
    value = json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))
    need(value.get('schema_version') == 'p4-independent-spatial-controls-audit-v1.0' and
         value.get('status') in ('passed', 'failed'), 'not an independent spatial controls audit')
    archives = []
    def immutable(path, content):
        if path.exists():
            need(path.read_bytes() == content, 'immutable independent audit/archive differs: '+str(path))
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as stream:
            stream.write(content)
    if value['status'] == 'passed':
        old_id = value.pop('audit_run_id', None)
        need(old_id == canonical_id(value), 'independent audit identity differs before publishing')
        expected_paths = {'scripts/audit_p4_02_spatial_controls.py', 'scripts/audit_p4_02_boundary_revision.py'}
        refs = unique_rows(value['implementation_refs'], 'path', expected_paths, 'independent audit implementations')
        # 在任何写入前验证全部源文件；不能归档审核后改过的实现。
        content_by_path = {name: check_ref(ROOT, source).read_bytes() for name, source in refs.items()}
        for name in sorted(content_by_path):
            output = target.parent/(target.stem+'_implementation')/Path(name).name
            archives.append((output, content_by_path[name]))
        value['archived_implementation_refs'] = [
            {'path': output.relative_to(root).as_posix(), 'sha256': refs['scripts/'+output.name]['sha256']}
            for output, _ in archives]
    value.pop('audit_run_id', None)
    value['audit_run_id'] = canonical_id(value)
    content = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode('utf-8')
    # 已有目标冲突时不先创建部分源码归档。
    need(not target.exists() or target.read_bytes() == content, 'immutable independent audit differs')
    for output, payload in archives:
        need(not output.exists() or output.read_bytes() == payload, 'immutable auditor archive differs')
    for output, payload in archives:
        immutable(output, payload)
    immutable(target, content)
    return value


if __name__ == '__main__':
    raise SystemExit(main())

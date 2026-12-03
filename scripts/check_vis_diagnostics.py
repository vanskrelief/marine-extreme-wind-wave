"""Independently verify VIS-01 numerical artifacts against arrays and pinned source files."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import sys

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
AXES = ('valid_time', 'latitude', 'longitude')
STATE_NAMES = ['insufficient_data', 'neither', 'wind_only', 'wave_only', 'compound']
BASELINE_MANIFEST_SHA256 = 'dfe1a87fcc812b00a4cefa460e9c8711ccc3b54fc2e6742fd4194f188679ce6c'


def utc(value):
    return np.datetime_as_string(np.datetime64(value, 'ns'), unit='s') + 'Z'


def same_number(actual, expected, label):
    if expected is None:
        assert actual is None, f'{label}: expected null, got {actual}'
    else:
        assert actual is not None and np.isfinite(actual), f'{label}: invalid number {actual}'
        assert np.isclose(actual, expected, rtol=1e-10, atol=1e-10), f'{label}: {actual} != {expected}'


def reference_arrays(ds):
    """NumPy reference; deliberately imports no VIS scientific implementation."""
    arrays = {k: np.asarray(ds[k].transpose(*AXES).values, dtype=np.float64)
              for k in ('u10', 'v10', 'u10_speed', 'hs', 'wind_threshold_ms', 'hs_threshold_m')}
    flag = lambda name: (np.asarray(ds[name].transpose(*AXES).values) == 1
                         if name in ds else np.ones_like(arrays['hs'], dtype=bool))
    w = (np.isfinite(arrays['u10']) & np.isfinite(arrays['v10']) &
         np.isfinite(arrays['u10_speed']) & flag('wind_valid'))
    h = np.isfinite(arrays['hs']) & (arrays['hs'] >= 0) & flag('wave_valid')
    wt = (np.isfinite(arrays['wind_threshold_ms']) & (arrays['wind_threshold_ms'] > 0) &
          flag('wind_threshold_valid'))
    ht = (np.isfinite(arrays['hs_threshold_m']) & (arrays['hs_threshold_m'] > 0) &
          flag('wave_threshold_valid'))
    wa = w & wt & flag('wind_analysis_valid')
    ha = h & ht & flag('wave_analysis_valid')
    analysis = wa & ha & flag('analysis_valid')
    we = arrays['u10_speed'] >= arrays['wind_threshold_ms']
    he = arrays['hs'] >= arrays['hs_threshold_m']
    states = np.zeros(w.shape, dtype=np.uint8)
    states[analysis] = 1
    states[analysis & we & ~he] = 2
    states[analysis & ~we & he] = 3
    states[analysis & we & he] = 4
    with np.errstate(invalid='ignore'):
        to = np.mod(np.degrees(np.arctan2(arrays['u10'], arrays['v10'])), 360)
        from_ = np.mod(to + 180, 360)
    to[~w | (arrays['u10_speed'] == 0)] = np.nan
    from_[~w | (arrays['u10_speed'] == 0)] = np.nan
    arrays.update(wind_valid=w, wave_valid=h, joint_valid=w & h,
                  wind_threshold_valid=wt, wave_threshold_valid=ht, threshold_valid=wt & ht,
                  wind_analysis_valid=wa, wave_analysis_valid=ha, analysis_valid=analysis,
                  wind_to_deg=to, wind_from_deg=from_, compound_state=states)
    return arrays


def runs_reference(times, states):
    """Enumerate maximal contiguous compound runs using timestamp differences."""
    runs, current = [], []
    for i in range(len(times)):
        if states[i] != 4:
            if current:
                runs.append(current)
                current = []
            continue
        if current and times[i] - times[current[-1]] != np.timedelta64(3, 'h'):
            runs.append(current)
            current = []
        current.append(i)
    if current:
        runs.append(current)
    qualified, rejected = [], []
    for nodes in runs:
        start, end = nodes[0], nodes[-1]
        span = float((times[end] - times[start]) / np.timedelta64(1, 'h'))
        row = {'start_index': start, 'end_index': end, 'n': len(nodes), 'span_hours': span,
               'start_utc': utc(times[start]), 'end_utc': utc(times[end])}
        (qualified if len(nodes) >= 3 and span >= 6 else rejected).append(row)
    return qualified, rejected


def check_peak(peak, values, valid, ds, label, time_index=None):
    selected = np.asarray(valid, bool) & np.isfinite(values)
    expected = float(np.max(values[selected])) if np.any(selected) else None
    same_number(peak['value'], expected, label + '.value')
    expected_indices = np.argwhere(selected & (values == expected)) if expected is not None else []
    wanted = []
    for index in expected_indices:
        if time_index is None:
            t, y, x = map(int, index)
        else:
            y, x = map(int, index)
            t = time_index
        wanted.append((t, y, x))
    actual = []
    for row in peak['occurrences']:
        t, y, x = row['frame_index'], row['latitude_index'], row['longitude_index']
        assert row['valid_time_utc'] == utc(ds.valid_time.values[t]), label + '.time'
        same_number(row['latitude'], float(ds.latitude.values[y]), label + '.latitude')
        same_number(row['longitude'], float(ds.longitude.values[x]), label + '.longitude')
        actual.append((t, y, x))
    assert sorted(actual) == sorted(wanted), f'{label}: incomplete or duplicate peak ties'


def validate_diagnostics(ds, event_masks, result, *, cell_area_km2=None):
    """Check every grid point, frame, event and all tied peak occurrences independently."""
    expected = reference_arrays(ds)
    frames, membership = result['frames'], result['membership']
    times = np.asarray(ds.valid_time.values, dtype='datetime64[ns]')
    nt, ny, nx = expected['wind_valid'].shape
    for axis in AXES:
        np.testing.assert_array_equal(frames[axis].values, ds[axis].values)
    for name in expected:
        if name not in frames:
            raise AssertionError('Missing frame variable: ' + name)
        actual = frames[name].transpose(*AXES).values
        if name in ('wind_to_deg', 'wind_from_deg'):
            # Source history components are float32. 1e-4 degrees bounds their
            # atan2 roundoff without weakening exact physical/threshold checks.
            np.testing.assert_allclose(actual, expected[name], rtol=0, atol=1e-4, equal_nan=True)
        else:
            np.testing.assert_array_equal(actual, expected[name], err_msg=name)
    np.testing.assert_array_equal(frames.frame_index.values, np.arange(nt))
    months = times.astype('datetime64[M]').astype(np.int64) % 12 + 1
    np.testing.assert_array_equal(frames.utc_month.values, months)
    area = np.asarray(frames.cell_area_km2.values, dtype=float)
    assert area.shape == (ny, nx) and np.all(np.isfinite(area) & (area > 0))
    if cell_area_km2 is not None:
        np.testing.assert_array_equal(area, cell_area_km2)
    assert membership.attrs['status'] == 'available'
    assert set(map(str, membership.event.values)) == set(event_masks)
    assert membership.member.dims == ('event',) + AXES
    for event_id, mask in event_masks.items():
        np.testing.assert_array_equal(membership.member.sel(event=event_id).values, mask)

    points = result['points']
    assert set(points) == {f'{y}:{x}' for y in range(ny) for x in range(nx)}
    total_segments = 0
    for y in range(ny):
        for x in range(nx):
            key = f'{y}:{x}'
            row = points[key]
            assert row['latitude_index'] == y and row['longitude_index'] == x, key
            same_number(row['latitude'], float(ds.latitude.values[y]), key + '.latitude')
            same_number(row['longitude'], float(ds.longitude.values[x]), key + '.longitude')
            assert row['n_total'] == nt, key
            for var in ('wind', 'wave', 'joint', 'analysis'):
                count = int(np.count_nonzero(expected[var + '_valid'][:, y, x]))
                assert row['n_' + var + '_valid'] == count, key + '.' + var + '_count'
            assert row['n_unknown'] == nt - row['n_analysis_valid'], key
            for kind, variable in (('wind', 'u10_speed'), ('wave', 'hs')):
                valid = expected[kind + '_valid'][:, y, x]
                full = expected[variable][:, y, x]
                values = full[valid]
                stats = row[kind]
                assert stats['n_valid'] == len(values), key
                for metric, fn in (('maximum', np.max), ('mean', np.mean),
                                   ('median', np.median), ('std_ddof0', np.std)):
                    value = float(fn(values)) if len(values) else None
                    same_number(stats[metric], value, key + '.' + kind + '.' + metric)
                peak_indices = (np.flatnonzero(valid & (full == values.max())).tolist()
                                if len(values) else [])
                assert stats['peak_frame_indices'] == peak_indices, key + '.' + kind + '.ties'
            state = expected['compound_state'][:, y, x]
            count = int(np.count_nonzero(state == 4))
            assert row['compound_count'] == count, key
            fraction = count / row['n_analysis_valid'] if row['n_analysis_valid'] else None
            same_number(row['compound_fraction'], fraction, key + '.compound_fraction')
            qualified, rejected = runs_reference(times, state)
            for field, wanted in (('segments', qualified), ('rejected_short_runs', rejected)):
                actual = [{k: r[k] for k in wanted[0]} for r in row[field]] if wanted else row[field]
                assert actual == wanted, key + '.' + field
            total_segments += len(qualified)

    summary = result['summary']
    assert summary['domain']['scope'] == 'domain_window'
    for kind, variable in (('wind', 'u10_speed'), ('wave', 'hs')):
        check_peak(summary['domain'][kind + '_peak'], expected[variable], expected[kind + '_valid'],
                   ds, 'domain.' + kind)
    assert set(summary['events']) == set(event_masks)
    for event_id, mask in event_masks.items():
        row = summary['events'][event_id]
        assert row['scope'] == 'event_mask_window'
        for kind, variable in (('wind', 'u10_speed'), ('wave', 'hs')):
            check_peak(row[kind + '_peak'], expected[variable], expected[kind + '_valid'] & mask,
                       ds, event_id + '.' + kind)

    rows = result['regional_series']
    assert len(rows) == nt
    union = np.zeros((nt, ny, nx), dtype=bool)
    for mask in event_masks.values():
        union |= mask
    represented_area = float(area.sum())
    for t, row in enumerate(rows):
        assert row['frame_index'] == t and row['valid_time_utc'] == utc(times[t])
        valid = expected['analysis_valid'][t]
        analysis_area = float(area[valid].sum())
        exceed_area = float(area[expected['compound_state'][t] == 4].sum())
        metrics = {'represented_area_km2': represented_area, 'analysis_area_km2': analysis_area,
                   'analysis_coverage_fraction': analysis_area / represented_area,
                   'joint_exceedance_area_km2': exceed_area,
                   'joint_exceedance_fraction': exceed_area / analysis_area if analysis_area else None,
                   'formal_event_union_area_km2': float(area[union[t]].sum()),
                   'active_event_family_count': sum(bool(np.any(mask[t])) for mask in event_masks.values())}
        for kind in ('wind', 'wave'):
            metrics[kind + '_valid_area_km2'] = float(area[expected[kind + '_valid'][t]].sum())
            metrics['n_' + kind + '_valid'] = int(expected[kind + '_valid'][t].sum())
        metrics['n_analysis_valid'] = int(valid.sum())
        for name, value in metrics.items():
            same_number(row[name], value, f'region[{t}].{name}')
        for kind, variable in (('wind', 'u10_speed'), ('wave', 'hs')):
            check_peak(row[kind + '_peak'], expected[variable][t], expected[kind + '_valid'][t],
                       ds, f'region[{t}].{kind}', time_index=t)
    json.dumps({k: result[k] for k in ('points', 'regional_series', 'summary')}, allow_nan=False)
    direction_error = max((float(np.nanmax(np.abs(frames[name].values - expected[name])))
                           if np.isfinite(expected[name]).any() else 0)
                          for name in ('wind_to_deg', 'wind_from_deg'))
    return {'grid_points_checked': ny * nx, 'grid_time_samples_checked': nt * ny * nx,
            'frame_count': nt, 'event_count': len(event_masks), 'point_segments': total_segments,
            'direction_max_abs_error_degrees': direction_error, 'direction_absolute_tolerance_degrees': 1e-4,
            'instantaneous_joint_exceedance_samples': int((expected['compound_state'] == 4).sum()),
            'joint_valid_missing_threshold_samples': int((expected['joint_valid'] & ~expected['threshold_valid']).sum())}


def check_release(entry, expected_manifest_sha256=None, root=ROOT):
    from src.member_c.vis_reader import VisData
    root = Path(root).resolve()
    data = VisData(entry=entry, expected_manifest_sha256=expected_manifest_sha256, root=root)
    manifest = data._manifest
    release_root = data._manifest_path.parent
    expected_files = set(manifest['files']) | {'manifest.json'}
    actual_files = {p.relative_to(release_root).as_posix() for p in release_root.rglob('*') if p.is_file()}
    assert actual_files == expected_files, 'VIS release file set differs from manifest'
    for relative, expected_hash in manifest['files'].items():
        raw = (release_root / relative).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == expected_hash, 'Output SHA-256 mismatch: ' + relative

    frozen_root = root / 'outputs/vis_00_baseline/releases/vis-00-20261102-v2'
    frozen_manifest_raw = (frozen_root / 'manifest.json').read_bytes()
    assert hashlib.sha256(frozen_manifest_raw).hexdigest() == BASELINE_MANIFEST_SHA256
    assert manifest['identity']['baseline_manifest_sha256'] == BASELINE_MANIFEST_SHA256
    frozen_manifest = json.loads(frozen_manifest_raw)
    frozen_files = frozen_manifest['files']
    if isinstance(frozen_files, list):
        frozen_files = {row['path']: row['sha256'] for row in frozen_files}
    frozen_raw = (frozen_root / 'evidence/data_audit.json').read_bytes()
    assert hashlib.sha256(frozen_raw).hexdigest() == frozen_files['evidence/data_audit.json']
    frozen_audit = json.loads(frozen_raw)
    pinned_sources = {r['path']: r['sha256'] for r in frozen_audit['source_files']}
    # Verify all declared release inputs, including original artifacts not
    # required for point reductions, before checking direct context sources.
    source_hashes, worktree_drift = {}, []
    implementation = {ref['path']: ref['sha256'] for ref in manifest['identity']['implementation']}
    for relative, expected_hash in implementation.items():
        snapshot_relative = 'implementation/' + relative
        assert manifest['files'][snapshot_relative] == expected_hash, 'Implementation snapshot not bound by manifest'
        assert hashlib.sha256((release_root / snapshot_relative).read_bytes()).hexdigest() == expected_hash
    for ref in manifest['identity']['sources']:
        path = (root / ref['path']).resolve()
        assert path.is_relative_to(root)
        if ref['path'] in implementation:
            assert ref['sha256'] == implementation[ref['path']]
            live_hash = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            if live_hash != ref['sha256']:
                worktree_drift.append({'path': ref['path'], 'snapshot_sha256': ref['sha256'],
                                       'live_sha256': live_hash, 'status': 'live_code_changed_snapshot_verified'})
            source_hashes[ref['path']] = ref['sha256']
            continue
        with path.open('rb') as stream:
            actual_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
        assert actual_hash == ref['sha256'], 'Declared input hash differs: ' + ref['path']
        if ref['path'] in pinned_sources:
            assert ref['sha256'] == pinned_sources[ref['path']], 'Input differs from VIS-00: ' + ref['path']
        source_hashes[ref['path']] = actual_hash
    history_entry = frozen_audit['historical']['entry_path']
    index_raw = (root / history_entry).read_bytes()
    assert hashlib.sha256(index_raw).hexdigest() == pinned_sources[history_entry]
    catalog_ref = json.loads(index_raw)['references']['catalog']
    catalog_raw = (root / catalog_ref['path']).read_bytes()
    assert hashlib.sha256(catalog_raw).hexdigest() == catalog_ref['sha256']
    catalog_map = {(member['case_id'], member['source_event_id']): event['catalog_id']
                   for event in json.loads(catalog_raw)['events'] for member in event['source_members']}
    expected_contexts = {'history-' + c['case_id'] for c in frozen_audit['historical']['cases']}
    expected_contexts.add('forecast-' + frozen_audit['forecast']['selected_cycle'])
    contexts = data.contexts()
    assert {c['context_id'] for c in contexts} == expected_contexts, 'VIS-01 frozen context coverage differs'
    checked = []
    for info in contexts:
        context_id = info['context_id']
        context = data.context(context_id)
        bundle = data._load(context_id)
        frames, membership = bundle['frames'], bundle['membership']
        source = load_reference_sources(context, root, source_hashes, pinned_sources, catalog_map)
        ds, masks = source['ds'], source['masks']
        result = {'frames': frames, 'membership': membership,
                  'points': bundle['json']['point_statistics.json'],
                  'regional_series': bundle['json']['regional_series.json'],
                  'summary': bundle['json']['summary.json']}
        area = independent_area(ds)
        receipt = validate_diagnostics(ds, masks, result, cell_area_km2=area)
        assert frames.sizes['valid_time'] == info['frame_count']
        assert [frames.sizes['latitude'], frames.sizes['longitude']] == info['grid_shape']
        assert context['time_window']['start_utc'] == utc(ds.valid_time.values[0])
        assert context['time_window']['end_utc'] == utc(ds.valid_time.values[-1])
        assert context['time_window']['sample_count'] == ds.sizes['valid_time']
        assert {r['event_id'] for r in bundle['json']['events.json']} == set(masks)
        normalized_events = {row['event_id']: row for row in bundle['json']['events.json']}
        for canonical, source_rows in source['event_groups'].items():
            actual_rows = normalized_events[canonical]['source_events']
            normalize = lambda rows: sorted(json.dumps(row, sort_keys=True, ensure_ascii=False) for row in rows)
            assert normalize(actual_rows) == normalize(source_rows), context_id + ': source event evidence differs'
        assert context['source_run_id'] == source['run_id'], context_id + ': source run differs'
        assert str(context['rule_version']) == str(source['rule_version']), context_id + ': rule differs'
        for name in ('u10', 'v10', 'u10_speed', 'hs'):
            assert frames[name].attrs['units'] == ds[name].attrs['units'], context_id + ': units differ'
            assert frames[name].dtype == ds[name].dtype, context_id + ': stored precision differs'
        if context['mode'] == 'forecast':
            init = np.datetime64(frozen_audit['forecast']['input_record']['init_time_utc'].removesuffix('Z'), 'ns')
            assert context['init_time'] == utc(init)
            assert 'init_time' in frames and np.asarray(frames.init_time.values).reshape(-1)[0] == init
            expected_leads = (frames.valid_time.values.astype('datetime64[ns]') - init) / np.timedelta64(1, 'h')
            np.testing.assert_array_equal(frames.lead_hours.values, expected_leads)
            assert receipt['event_count'] == 0
            assert receipt['instantaneous_joint_exceedance_samples'] == 11
            assert receipt['joint_valid_missing_threshold_samples'] == 75
            assert set(np.count_nonzero(reference_arrays(ds)['analysis_valid'], axis=(1, 2))) == {691}
        if context['case_id'] == 'HINNAMNOR202211':
            assert set(frames.utc_month.values.tolist()) == {8, 9}
        checked.append({'context_id': context_id, 'status': 'passed', 'point_count': receipt['grid_points_checked'],
                        **receipt, 'checks': ['source_hashes', 'exact_source_grid_time_and_physical_values',
                                            'UTC_month_baseline_selection', 'independent_all_point_statistics_and_segments',
                                            'independent_directions_and_validity', 'published_canonical_event_membership',
                                            'independent_domain_event_and_frame_peaks_with_all_ties',
                                            'independent_area_coverage_denominators']})
    # Recheck the selected manifest after all source and numerical validation.
    data._guard()
    return {'schema_version': 'vis-diagnostics-independent-validation-1.0.0', 'status': 'passed',
            'checked_utc': datetime.now(timezone.utc).isoformat(), 'run_id': data.run_id,
            'checker_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'manifest_sha256': data.manifest_sha256, 'context_count': len(checked),
            'output_files_checked': len(manifest['files']), 'source_files_checked': len(source_hashes),
            'implementation_snapshots_checked': len(implementation), 'worktree_drift': worktree_drift,
            'point_count': sum(c['point_count'] for c in checked),
            'grid_time_samples_checked': sum(c['grid_time_samples_checked'] for c in checked),
            'independent_area_radius_km': 6371.0088,
            'contexts': checked,
            'reference_method': 'Independent NumPy reductions and explicit timestamp runs; source cubes and UTC-month baseline files read by exact hash; original published event-number masks regrouped by canonical identity. Does not call build_diagnostics.',
            'browser_interaction_validated': False}


def independent_area(ds):
    """Independent spherical strips; source-published areas take precedence."""
    if 'cell_area_km2' in ds:
        return np.asarray(ds.cell_area_km2.values, dtype=float)
    lat, lon = np.asarray(ds.latitude.values, float), np.asarray(ds.longitude.values, float)
    dy = abs(lat[1] - lat[0]) if len(lat) > 1 else .5
    dx = abs(lon[1] - lon[0]) if len(lon) > 1 else .5
    lo = np.clip(lat - dy / 2, -90, 90)
    hi = np.clip(lat + dy / 2, -90, 90)
    # Existing regional event publications use the IUGG mean radius 6371.0088
    # km; the frozen click-to-cell distance separately uses 6371 km.
    strip = 6371.0088 ** 2 * np.deg2rad(dx) * (np.sin(np.deg2rad(hi)) - np.sin(np.deg2rad(lo)))
    return np.broadcast_to(strip[:, None], (len(lat), len(lon))).copy()


def load_reference_sources(context, root, source_hashes, pinned_sources=None, catalog_map=None):
    """Read pinned source bytes, never use the publisher's adaptation functions."""
    refs = context['source_files']
    datasets, documents = {}, {}
    for name, ref in refs.items():
        relative = Path(ref['path'])
        assert not relative.is_absolute() and '..' not in relative.parts
        path = (root / relative).resolve()
        assert path.is_relative_to(root)
        raw = path.read_bytes()
        actual_hash = hashlib.sha256(raw).hexdigest()
        assert actual_hash == ref['sha256'], 'Source SHA-256 mismatch: ' + ref['path']
        if pinned_sources is not None and ref['path'] in pinned_sources:
            assert actual_hash == pinned_sources[ref['path']], 'Source differs from VIS-00: ' + ref['path']
        source_hashes[ref['path']] = actual_hash
        if path.suffix == '.nc':
            with xr.open_dataset(io.BytesIO(raw), engine='h5netcdf') as opened:
                datasets[name] = opened.load().copy(deep=True)
        elif path.suffix in ('.json', '.geojson'):
            documents[name] = json.loads(raw.decode('utf-8'))
    physical = datasets['physical_cube']
    if 'lead_hours' in physical.dims and physical.valid_time.dims == ('lead_hours',):
        physical = physical.swap_dims({'lead_hours': 'valid_time'})
    original_masks = datasets['published_event_masks']
    ds = physical.copy(deep=True)
    for axis in AXES:
        np.testing.assert_array_equal(physical[axis], original_masks[axis])
    # Forecast masks retain the already-published monthly thresholds and support
    # flags. Historical runs publish their per-frame thresholds separately.
    thresholds = datasets.get('published_thresholds', original_masks)
    for name in ('wind_threshold_ms', 'hs_threshold_m'):
        for axis in AXES:
            np.testing.assert_array_equal(physical[axis], thresholds[axis])
        ds[name] = thresholds[name].copy(deep=True)
    for name in ('analysis_valid', 'wind_threshold_valid', 'wave_threshold_valid',
                 'wind_analysis_valid', 'wave_analysis_valid'):
        if name in original_masks:
            ds[name] = original_masks[name].copy(deep=True)
    if 'cell_area_km2' in original_masks:
        ds['cell_area_km2'] = original_masks.cell_area_km2.copy(deep=True)

    months = ds.valid_time.values.astype('datetime64[M]').astype(np.int64) % 12 + 1
    for month in np.unique(months):
        baseline = datasets.get('baseline_' + str(int(month)))
        assert baseline is not None and int(month) in baseline.month.values, f'Pinned baseline missing for month {month}'
        baseline = baseline.sel(month=int(month))
        # Coordinate selection is exact and preserves the original axis order.
        baseline = baseline.sel(latitude=ds.latitude, longitude=ds.longitude)
        for axis in ('latitude', 'longitude'):
            np.testing.assert_array_equal(baseline[axis], ds[axis])
        for variable in ('wind_threshold_ms', 'hs_threshold_m'):
            expected = np.broadcast_to(baseline[variable].values, ds[variable].values[months == month].shape)
            np.testing.assert_array_equal(ds[variable].values[months == month], expected,
                                          err_msg=f'{context["context_id"]}: UTC month {month} {variable}')
    identity = context['event_identity_mapping']
    raw_mapping = original_masks.attrs.get('event_number_mapping', '{}')
    mapping = json.loads(raw_mapping) if isinstance(raw_mapping, str) else raw_mapping
    assert set(identity) == set(mapping.values()), 'Source event identity coverage differs'
    masks = {}
    for number, source_event_id in mapping.items():
        event_id = identity[source_event_id]
        mask = np.asarray(original_masks.event_number.values == int(number), bool)
        if event_id in masks:
            masks[event_id] |= mask
        else:
            masks[event_id] = mask
    source_manifest = documents['source_run_manifest']
    run_id = source_manifest['run_id']
    rule_version = original_masks.attrs['rule_version']
    raw_events = documents['source_events']
    if context['mode'] == 'history':
        assert catalog_map is not None
        wanted_identity = {row['event_id']: catalog_map[(context['case_id'], row['event_id'])]
                           for row in raw_events}
    else:
        members = documents['source_family_mapping']['members']
        by_version = {row['event_version_id']: row['forecast_family_id'] for row in members
                      if row['cycle_id'] == context['cycle_id']}
        wanted_identity = {row['event_version_id']: by_version[row['event_version_id']] for row in raw_events}
        # This complete source handoff manifest transitively binds the family
        # map, which was not separately listed by the VIS-00 sampling audit.
        release_root = (root / refs['source_run_manifest']['path']).parent
        family_relative = (root / refs['source_family_mapping']['path']).relative_to(release_root).as_posix()
        assert source_manifest['files'][family_relative] == refs['source_family_mapping']['sha256']
    assert identity == wanted_identity, 'Canonical identity does not match original catalog/family mapping'
    event_groups = {}
    for row in raw_events:
        source_id = row.get('event_version_id', row.get('event_id'))
        event_groups.setdefault(identity[source_id], []).append(row)
    if context['mode'] == 'forecast':
        # Raw archive physical fields and published forecast fields must agree,
        # before accepting any derived diagnostic output.
        for variable in ('u10', 'v10', 'u10_speed', 'hs', 'wind_valid', 'wave_valid'):
            np.testing.assert_array_equal(physical[variable], original_masks[variable])
    return {'ds': ds, 'masks': masks, 'run_id': run_id, 'rule_version': rule_version,
            'event_groups': event_groups}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--entry', type=Path)
    parser.add_argument('--expected-manifest-sha256')
    parser.add_argument('--receipt', type=Path, default=ROOT / 'outputs/vis_01_audit/validation.json')
    args = parser.parse_args()
    result = check_release(args.entry, args.expected_manifest_sha256)
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

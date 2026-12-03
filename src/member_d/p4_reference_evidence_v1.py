"""P4-02 人工核对用真实科学图与开发诊断；不生成任何人工参考标签。"""
from __future__ import annotations

from copy import deepcopy
import io
import json
from pathlib import Path
import re

import matplotlib
matplotlib.use('Agg')
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import xarray as xr

from src.member_b.stage3_handoff_reader import digest, read_json, safe_path


SCHEMA = 'p4-reference-scientific-evidence-v1.0'
CONTROL_WAVE = 'WAVE-20220923-24-CANDIDATE'
CONTROL_WIND = 'POINT-WIND-ONLY-27N125E'


def _utc(value):
    stamp = pd.Timestamp(value)
    return (stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')).isoformat().replace('+00:00', 'Z')


def _ref(root, path):
    return {'path': path.relative_to(root).as_posix(), 'sha256': digest(path)}


def _check(root, name, checksum):
    path = safe_path(root, name)
    if not path.is_file() or digest(path) != checksum:
        raise ValueError('Scientific evidence source missing or changed: ' + name)
    return path


def _bundle(root, folder, manifest_sha256=None):
    folder = Path(folder)
    manifest_path = folder / 'manifest.json'
    if manifest_sha256 is not None and digest(manifest_path) != manifest_sha256:
        raise ValueError('Scientific evidence run manifest changed')
    manifest = read_json(manifest_path)
    if manifest.get('status') != 'complete':
        raise ValueError('Scientific evidence run incomplete')
    selected = ('config.json', 'thresholds.nc', 'region/event_masks.nc',
                'region/events.json', 'region/event_timeseries.csv')
    paths = {name: _check(folder, name, manifest['artifacts'][name]) for name in selected}
    config = read_json(paths['config.json'])
    cube_path = _check(root, config['input'], manifest['sources']['input']['sha256'])
    refs = [_ref(root, path) for path in [manifest_path, cube_path, *paths.values()]]
    datasets = {}
    for key, path in (('cube', cube_path), ('masks', paths['region/event_masks.nc']), ('thresholds', paths['thresholds.nc'])):
        with xr.open_dataset(path, engine='h5netcdf') as opened:
            datasets[key] = opened.load()
    cube, masks = datasets['cube'], datasets['masks']
    for coordinate in ('valid_time', 'latitude', 'longitude'):
        if not np.array_equal(cube[coordinate].values, masks[coordinate].values):
            raise ValueError('Original cube and event mask coordinates differ')
    return {**datasets, 'config': config, 'events': read_json(paths['region/events.json']),
            'series': pd.read_csv(paths['region/event_timeseries.csv']), 'source_refs': refs,
            'run_id': manifest['run_id']}


def _area(ds):
    lat, _ = np.meshgrid(ds.latitude.values, ds.longitude.values, indexing='ij')
    return 6371.0088 ** 2 * np.deg2rad(.5) * (np.sin(np.deg2rad(lat + .25)) - np.sin(np.deg2rad(lat - .25)))


def _filename(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', value):
        raise ValueError('Unsafe scientific figure identifier')
    return value + '.png'


def _save(fig, root, name):
    path = safe_path(root, 'figures/' + _filename(name))
    path.parent.mkdir(parents=True, exist_ok=True)
    content = io.BytesIO()
    fig.savefig(content, format='png', dpi=130, bbox_inches='tight',
                metadata={'Software': 'P4-reference-scientific-evidence-v1'})
    plt.close(fig)
    payload = content.getvalue()
    if path.exists() and path.read_bytes() != payload:
        raise ValueError('Immutable scientific figure already differs: ' + path.name)
    path.write_bytes(payload)
    return path.relative_to(root).as_posix()


def _map(ax, ds, union, title):
    shown = np.ma.masked_where(~union, np.ones(union.shape))
    ax.pcolormesh(ds.longitude.values, ds.latitude.values, shown, cmap='Blues', vmin=0, vmax=1.4,
                  shading='nearest', alpha=.9)
    ax.set_xlim(float(ds.longitude.min()) - .25, float(ds.longitude.max()) + .25)
    ax.set_ylim(float(ds.latitude.min()) - .25, float(ds.latitude.max()) + .25)
    ax.set_xlabel('Longitude (deg E)')
    ax.set_ylabel('Latitude (deg N)')
    ax.set_title(title, fontsize=10)
    ax.grid(alpha=.2)
    ax.set_aspect(1 / max(np.cos(np.deg2rad(float(ds.latitude.mean()))), .2))


def _curve(ax, times, values, ylabel, *, color='#1f77b4', threshold=None):
    ax.plot(times, values, '.-', color=color, linewidth=1.4, markersize=3)
    if threshold is not None:
        ax.plot(times, threshold, '--', color='#b45309', linewidth=1, label='Frozen local P95')
        ax.legend(fontsize=7, loc='best')
    locator = mdates.AutoDateLocator(minticks=3, maxticks=5, interval_multiples=False)
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
    ax.set_ylabel(ylabel)
    ax.grid(alpha=.25)


def _candidate_tracks(ax, links):
    """仅绘P4-01已给定定位点；缺时次断线，不再插值或向窗外延伸。"""
    shown = []
    original_x, original_y = ax.get_xlim(), ax.get_ylim()
    nearby = []
    for link in links:
        if link.get('method') == 'bounded_interpolation':
            for node in link.get('node_evidence', []):
                point = node.get('point')
                if (node.get('track_known') and point and original_x[0] - 8 <= point['longitude'] <= original_x[1] + 8
                        and original_y[0] - 8 <= point['latitude'] <= original_y[1] + 8):
                    nearby.append(point)
    if nearby:
        ax.set_xlim(min(original_x[0], min(p['longitude'] for p in nearby) - .5),
                    max(original_x[1], max(p['longitude'] for p in nearby) + .5))
        ax.set_ylim(min(original_y[0], min(p['latitude'] for p in nearby) - .5),
                    max(original_y[1], max(p['latitude'] for p in nearby) + .5))
    for index, link in enumerate(sorted(links, key=lambda row: row['storm_id'])):
        if link.get('method') != 'bounded_interpolation':
            continue
        points = {}
        for node in link.get('node_evidence', []):
            point = node.get('point')
            if node.get('track_known') and point is not None:
                points[node['time_utc']] = point
        ordered = sorted(points.items())
        if not ordered:
            continue
        color = plt.get_cmap('tab10')(index % 10)
        xlim, ylim = ax.get_xlim(), ax.get_ylim()
        outside = sum(not (xlim[0] <= p['longitude'] <= xlim[1] and ylim[0] <= p['latitude'] <= ylim[1]) for _, p in ordered)
        ax.scatter([p['longitude'] for _, p in ordered], [p['latitude'] for _, p in ordered],
                   s=11, color=color, alpha=.8,
                   label=link['storm_id'] + ' ' + link['association_status'] + (f' ({outside} off-view)' if outside else ''))
        for (t1, a), (t2, b) in zip(ordered, ordered[1:]):
            if pd.Timestamp(t2) - pd.Timestamp(t1) == pd.Timedelta(hours=3):
                ax.plot([a['longitude'], b['longitude']], [a['latitude'], b['latitude']], color=color, linewidth=.8)
        shown.append({'storm_id': link['storm_id'], 'known_event_time_count': len(ordered),
                      'off_view_known_time_count': outside,
                      'method': 'P4_01_bounded_interpolation_no_additional_positions',
                      'missing_times_connected': False})
    if shown:
        ax.legend(loc='best', fontsize=6, framealpha=.85)
    return shown


def _event_figure(output, event, bundle, association, group, candidate_links=()):
    source_id = event['canonical_source_event_id']
    ds, masks = bundle['cube'], bundle['masks']
    mapping = json.loads(masks.attrs['event_number_mapping'])
    labels = [int(label) for label, value in mapping.items() if value == source_id]
    if len(labels) != 1:
        raise ValueError('Figure source event lacks a unique original mask')
    mask = masks.event_number.values == labels[0]
    indexes = np.flatnonzero(mask.any(axis=(1, 2)))
    if not len(indexes):
        raise ValueError('Figure source event has no observed cells')
    times = ds.valid_time.values[indexes]
    wind = [float(ds.u10_speed.values[t][mask[t]].max()) for t in indexes]
    wave = [float(ds.hs.values[t][mask[t]].max()) for t in indexes]
    area = (mask * _area(ds)).sum(axis=(1, 2))[indexes]
    source_series = bundle['series'][bundle['series'].event_id == source_id].sort_values('time_utc')
    if [_utc(value) for value in times] != source_series.time_utc.tolist():
        raise ValueError('Original event curve times disagree with the mask')
    for measured, field in ((wind, 'wind_peak'), (wave, 'wave_peak'), (area, 'area_km2')):
        np.testing.assert_allclose(measured, source_series[field].values, rtol=1e-10, atol=1e-8)
    flags = [key for key in ('left_time_censored', 'right_time_censored', 'spatial_boundary_touched') if event.get(key)]
    fig = plt.figure(figsize=(11, 6.5))
    grid = fig.add_gridspec(3, 2, width_ratios=[1.1, 1.5], hspace=.32, wspace=.3)
    map_ax = fig.add_subplot(grid[:, 0])
    _map(map_ax, ds, mask.any(axis=0), 'Original mask union + supplied JMA centres')
    from matplotlib.patches import Rectangle
    map_ax.add_patch(Rectangle((float(ds.longitude.min()), float(ds.latitude.min())),
        float(ds.longitude.max() - ds.longitude.min()), float(ds.latitude.max() - ds.latitude.min()),
        fill=False, linestyle='--', linewidth=.8, edgecolor='#687d86'))
    track_records = _candidate_tracks(map_ax, candidate_links)
    _curve(fig.add_subplot(grid[0, 1]), times, wind, 'Masked wind max (m/s)')
    _curve(fig.add_subplot(grid[1, 1]), times, wave, 'Masked Hs max (m)', color='#087f8c')
    _curve(fig.add_subplot(grid[2, 1]), times, area, 'Mask area (km2)', color='#6d28d9')
    supported = ', '.join(association.get('supported_storm_ids', [])) or 'unknown / no supported candidate'
    fig.suptitle(event['catalog_id'] + '\n' + _utc(times[0]) + ' to ' + _utc(times[-1]) + ' | UTC observed window', fontsize=10)
    fig.text(.02, .015, 'Boundary flags: ' + (', '.join(flags) or 'none flagged in source window') + '\n' +
             'P4-01 support: ' + supported + ' | dependency split: ' + group.get('split_role', 'unassigned') +
             '\nMask/curves are program evidence; no human reference or causal attribution.' +
             '\nTrack centres: known event times only; gaps not joined. Dashed box: source domain; outside has no wind/wave data.', fontsize=8)
    fig.subplots_adjust(bottom=.18, top=.88)
    figure = _save(fig, output, event['catalog_id'])
    curves = [{'time_utc': _utc(time), 'wind_peak_ms': w, 'wave_peak_m': h, 'area_km2': float(a)}
              for time, w, h, a in zip(times, wind, wave, area)]
    return figure, {'source_event_id': source_id, 'source_run_id': bundle['run_id'],
                    'observed_window_utc': [_utc(times[0]), _utc(times[-1])], 'boundary_flags': flags,
                    'masked_cell_time_count': int(mask.sum()), 'union_cell_count': int(mask.any(axis=0).sum()),
                    'curves': curves, 'curve_mask_roundtrip': 'passed', 'candidate_track_overlays': track_records}


def _wave_control(root, output, summary):
    if summary is None:
        raise ValueError('The completed NANMADOL temporal diagnostic is required for the wave candidate control')
    candidates = [row for row in summary['case_results'] if row['case_id'] == 'NANMADOL202214' and
                  row['status'] == 'completed_fixed_rule_diagnostic']
    if len(candidates) != 1:
        raise ValueError('No unique completed NANMADOL diagnostic is available')
    record = candidates[0]
    expected = next(ref['sha256'] for ref in record['source_refs'] if ref['path'] == record['run_directory'] + '/manifest.json')
    bundle = _bundle(root, safe_path(root, record['run_directory']), expected)
    ds = bundle['cube'].sel(valid_time=slice('2022-09-23T03', '2022-09-24T12'))
    required = pd.date_range('2022-09-23T03', '2022-09-24T12', freq='3h').values
    if not np.array_equal(ds.valid_time.values, required):
        raise ValueError('Wave candidate control window has missing actual source times')
    th = bundle['thresholds'].sel(valid_time=ds.valid_time)
    wave = (ds.wave_valid.values == 1) & np.isfinite(th.hs_threshold_m.values) & (ds.hs.values >= th.hs_threshold_m.values)
    wind = (ds.wind_valid.values == 1) & np.isfinite(th.wind_threshold_ms.values) & (ds.u10_speed.values >= th.wind_threshold_ms.values)
    compound = wave & wind & (ds.joint_valid.values == 1)
    area = _area(ds)
    wave_area, compound_area = (wave * area).sum(axis=(1, 2)), (compound * area).sum(axis=(1, 2))
    max_wind = np.nanmax(np.where(ds.wind_valid.values == 1, ds.u10_speed.values, np.nan), axis=(1, 2))
    max_wave = np.nanmax(np.where(ds.wave_valid.values == 1, ds.hs.values, np.nan), axis=(1, 2))
    times = ds.valid_time.values
    fig = plt.figure(figsize=(11, 6.2))
    grid = fig.add_gridspec(3, 2, width_ratios=[1.1, 1.5], hspace=.3, wspace=.3)
    _map(fig.add_subplot(grid[:, 0]), ds, wave.any(axis=0), 'Wave >= P95 union (candidate diagnostic)')
    _curve(fig.add_subplot(grid[0, 1]), times, max_wind, 'Domain wind max (m/s)')
    _curve(fig.add_subplot(grid[1, 1]), times, max_wave, 'Domain Hs max (m)', color='#087f8c')
    ax = fig.add_subplot(grid[2, 1])
    _curve(ax, times, wave_area, 'Exceedance area (km2)', color='#087f8c')
    ax.plot(times, compound_area, '--', color='#6d28d9', label='Compound area')
    ax.legend(fontsize=7)
    fig.suptitle('Development diagnostic: 2022-09-23/24 wave candidate\n' + _utc(times[0]) + ' to ' + _utc(times[-1]) + ' | UTC observed window', fontsize=10)
    spatial = bool(wave[:, [0, -1], :].any() or wave[:, :, [0, -1]].any())
    fig.text(.02, .02, 'Candidate only: no non-typhoon or causal claim. Wind/wave maxima may occur at different cells.\n' +
             'Spatial boundary touched: ' + str(spatial) + ' | Development diagnostic; independent test scoring prohibited.', fontsize=8)
    fig.subplots_adjust(bottom=.15, top=.88)
    figure = _save(fig, output, CONTROL_WAVE)
    control = {'control_id': CONTROL_WAVE, 'type': 'non_typhoon_large_wave_candidate',
        'window_utc': [_utc(times[0]), _utc(times[-1])], 'source_case_id': 'NANMADOL202214_extended_diagnostic',
        'status': 'candidate_observed_not_causally_attributed', 'role': 'development_diagnostic',
        'definition': 'Fixed requested wave-candidate window; forcing and event identity require human reference.',
        'spatial_boundary_touched': spatial, 'eligible_independent_scoring': False,
        'wave_exceedance_cell_times': int(wave.sum()), 'compound_cell_times': int(compound.sum()),
        'maximum_observed_wave_m': float(max_wave.max()),
        'series': [{'time_utc': _utc(time), 'domain_wind_max_ms': float(w), 'domain_wave_max_m': float(h),
                    'wave_exceedance_area_km2': float(a), 'compound_area_km2': float(c)}
                   for time, w, h, a, c in zip(times, max_wind, max_wave, wave_area, compound_area)]}
    return control, figure, bundle['source_refs']


def _wind_control(output, bundles, cases):
    selected = None
    for case in sorted((case for case in cases if case['role'] == 'development'), key=lambda row: row['case_id']):
        bundle = bundles[case['case_id']]
        ds, th = bundle['cube'], bundle['thresholds']
        if 27.0 not in ds.latitude.values or 125.0 not in ds.longitude.values:
            continue
        point, threshold = ds.sel(latitude=27., longitude=125.), th.sel(latitude=27., longitude=125.)
        if not np.array_equal(point.valid_time.values, threshold.valid_time.values):
            raise ValueError('Point-control threshold times differ from actual values')
        selected_times = ((point.joint_valid.values == 1) & np.isfinite(threshold.wind_threshold_ms.values) &
            np.isfinite(threshold.hs_threshold_m.values) & (point.u10_speed.values >= threshold.wind_threshold_ms.values) &
            (point.hs.values < threshold.hs_threshold_m.values))
        index = 0
        while index < len(selected_times):
            end = index + 1
            if selected_times[index]:
                while end < len(selected_times) and selected_times[end] and point.valid_time.values[end] - point.valid_time.values[end-1] == np.timedelta64(3, 'h'):
                    end += 1
                if end - index >= 3:
                    selected = (case, bundle, point.isel(valid_time=slice(index, end)), threshold.isel(valid_time=slice(index, end)))
                    break
            index = end
        if selected is not None:
            break
    if selected is None:
        raise ValueError('No >=3 consecutive development point samples meet wind>=P95 and wave<P95 at 27N125E')
    case, bundle, point, threshold = selected
    times = point.valid_time.values
    fig, axes = plt.subplots(2, 1, figsize=(9, 5.5), sharex=True)
    _curve(axes[0], times, point.u10_speed.values, 'Wind at 27N125E (m/s)', threshold=threshold.wind_threshold_ms.values)
    _curve(axes[1], times, point.hs.values, 'Hs at 27N125E (m)', color='#087f8c', threshold=threshold.hs_threshold_m.values)
    fig.suptitle('Development fixed-point diagnostic: wind >= P95 and wave < P95\n' + case['case_id'] + ' | ' + _utc(times[0]) + ' to ' + _utc(times[-1]) + ' UTC', fontsize=10)
    fig.text(.02, .02, 'Actual consecutive 3-hour samples; not a regional compound event or independent test sample.\nObserved window only; point reference does not establish whole-domain boundary completeness.', fontsize=8)
    fig.subplots_adjust(bottom=.16, top=.84, hspace=.2)
    figure = _save(fig, output, CONTROL_WIND)
    control = {'control_id': CONTROL_WIND, 'type': 'wind_exceedance_without_wave_exceedance_point',
        'window_utc': [_utc(times[0]), _utc(times[-1])], 'source_case_id': case['case_id'],
        'status': 'observed_fixed_point_development_diagnostic', 'role': 'development_diagnostic',
        'latitude': 27.0, 'longitude': 125.0, 'consecutive_samples': len(times),
        'sampled_span_hours': float((times[-1] - times[0]) / np.timedelta64(1, 'h')),
        'definition': 'joint_valid AND wind>=frozen local P95 AND wave<frozen local P95; >=3 consecutive original 3h times',
        'selection_policy': 'first qualifying maximal run in alphabetically ordered development cases; no holdout selection',
        'eligible_independent_scoring': False,
        'series': [{'time_utc': _utc(time), 'wind_ms': float(w), 'wind_P95_ms': float(wt),
                    'wave_m': float(h), 'wave_P95_m': float(ht)}
                   for time, w, wt, h, ht in zip(times, point.u10_speed.values, threshold.wind_threshold_ms.values,
                                                 point.hs.values, threshold.hs_threshold_m.values)]}
    return control, figure, bundle['source_refs']


def build_evidence(root, catalog, grouping, association, output_dir, boundary_summary=None):
    """生成36原事件科学图和两类开发control；所有路径均相对发布staging根。

    root 只读项目源；output_dir 为父发布器创建的新staging。association 接受
    AssociationData 或历史summary列表。图不绘制猜测路径，不补窗口外风浪或阈值。
    """
    root, output = Path(root).resolve(), Path(output_dir).resolve()
    if output == root or not output.is_relative_to(root / 'outputs'):
        raise ValueError('Scientific evidence output must be a new outputs subtree')
    output.mkdir(parents=True, exist_ok=True)
    cases = {case['case_id']: case for case in catalog['cases']}
    bundles = {case_id: _bundle(root, safe_path(root, case['run_directory']), case['run_manifest_sha256'])
               for case_id, case in cases.items()}
    rows = association.events('historical') if hasattr(association, 'events') else association
    links = association.json('historical/event_typhoon_links.json') if hasattr(association, 'json') else []
    amap = {row['event_id']: row for row in rows}
    groups = {row['event_id']: row for row in grouping['members'] if row['chain'] == 'historical'}
    figures, figure_records, refs = {}, {}, []
    for event in sorted(catalog['events'], key=lambda row: row['catalog_id']):
        key = event['catalog_id']
        bundle = bundles[event['canonical_case_id']]
        figures[key], figure_records[key] = _event_figure(output, event, bundle, amap.get(key, {}), groups[key],
            [row for row in links if row['event_id'] == key])
        refs.extend(bundle['source_refs'])
    wave, wave_figure, source_refs = _wave_control(root, output, boundary_summary)
    refs.extend(source_refs)
    wind, wind_figure, source_refs = _wind_control(output, bundles, list(cases.values()))
    refs.extend(source_refs)
    # 扫描全部开发case的来源亦纳入追溯，不能只记录最后选中候选。
    for case in cases.values():
        if case['role'] == 'development':
            refs.extend(bundles[case['case_id']]['source_refs'])
    return {'schema_version': SCHEMA, 'figures': figures, 'figure_records': figure_records,
            'controls': [wave, wind], 'control_figures': {CONTROL_WAVE: wave_figure, CONTROL_WIND: wind_figure},
            'source_refs': list({ref['path']: ref for ref in refs}.values()),
            'scope': 'observed_original_mask_and_actual_measurements_only; scientific_acceptance_pending',
            'human_labels_created': False, 'independent_scoring_enabled': False}

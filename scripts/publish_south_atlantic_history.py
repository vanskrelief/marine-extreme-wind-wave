"""Publish a cross-month regional ERA5 replay without asserting cyclone evidence."""
from datetime import datetime
import json
from pathlib import Path
import sys
import numpy as np
import xarray as xr
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.build_expanded_vis_preview import Inputs
from scripts.publish_expanded_typhoon import association, track_geometry, write_history_release
from src.member_a.build_expanded_climatology import expected_sample_path
from src.member_b.automatic_forecasts import atomic_json
from src.member_b.run_expanded_forecast_pilot import ASSOCIATION_CONTRACT, EVENT_CONTRACT, analyse, load_baseline
from src.member_b.stage3_handoff_reader import canonical_id
from src.member_b.vis_publish import common_context, digest, verify_release

def publish():
    from scripts import south_atlantic_domain as d
    case, storm, year, months, seam = 'SOUTHATLANTIC2012', None, 2012, (10,11), 280
    domain, output = d.DOMAIN, ROOT / 'outputs/south_atlantic'
    window = ('2012-10-20T00:00:00','2012-11-02T21:00:00')
    label, track_label = '南大西洋扩域回放（2012年10–11月）', '未提供气旋路径，关联未知'
    cid = 'expanded-history-' + case
    inputs = Inputs()
    climate, baseline_id, longitude = d.OUTPUT, d.BASELINE_ID, d.LON
    baseline, manifest = load_baseline(climate / 'baseline', baseline_id, [10, 11], expanded=True)
    receipt = inputs.json(manifest['path'], manifest['sha256'])
    inputs.add(baseline[1]['path'], baseline[1]['sha256'])
    source_refs = {str(m): receipt['monthly'][f'{year}-{m:02d}']['cube'] for m in months}
    chunks = []
    for m, ref in source_refs.items():
        path = expected_sample_path(climate, year, int(m))
        if path.relative_to(ROOT).as_posix() != ref['path']:
            raise ValueError('Unexpected history cube in baseline receipt')
        inputs.add(path, ref['sha256'])
        inputs.add(path, ref['sha256'])
        with xr.open_dataset(path, engine='h5netcdf') as opened:
            chunks.append(opened.sel(valid_time=slice(*window)).load())
        inputs.add(path, ref['sha256'])
    ds = xr.concat(chunks, 'valid_time', data_vars='minimal', coords='minimal', compat='equals')
    expected = np.arange(np.datetime64(window[0]), np.datetime64(window[1]) + np.timedelta64(3, 'h'), np.timedelta64(3, 'h'))
    np.testing.assert_array_equal(ds.valid_time, expected)
    ds = ds.assign_coords(lead_hours=('valid_time', np.arange(len(expected)) * 3)).assign_attrs(cycle_id=case)
    tracks = []
    contract, policy = inputs.json(EVENT_CONTRACT), inputs.json(ASSOCIATION_CONTRACT)
    for path in (__file__, 'scripts/south_atlantic_domain.py', 'scripts/publish_expanded_typhoon.py', 'src/member_a/track_evidence_v2.py',
                 'src/member_b/forecast_adapter.py', 'src/member_b/run_expanded_forecast_pilot.py',
                 'src/member_b/forecast_events.py', 'src/member_b/identify_events.py', 'src/member_b/verify_forecast_events.py',
                 'src/member_b/typhoon_association_v2.py', 'src/member_b/vis_publish.py',
                 'src/member_b/vis_diagnostics.py', 'src/member_b/vis_event_series.py'):
        inputs.add(path)
    identity = {'builder': 'south-atlantic-regional-replay-v1', 'window': list(window),
                'sources': sorted(inputs.refs.values(), key=lambda row: row['path'])}
    run_id = canonical_id(identity)
    release = output / 'releases' / run_id
    path = release / 'manifest.json'
    if not release.exists():
        record = {'cycle_id': case, 'source_id': 'ERA5_paired_merged_3h_0p5', 'cube_path': 'context.json',
                  'cube_sha256': canonical_id(source_refs)}
        result, coverage, validation = analyse(ds, record, contract, [baseline], run_id, retrospective_history=True)
        for event in result['events']:
            event['source_reference'] = 'context.json#/source_files/era5_monthly_cubes'
            for key in ('wind_peak', 'wave_peak'):
                peak = event[key]
                stamp = datetime.fromisoformat(peak['time_utc'])
                locator = peak['evidence_refs'][0]
                grid = locator['grid_indices_or_target_id']
                grid.pop('lead_index')
                grid['valid_time_index'] = (stamp.day - 1)*8 + stamp.hour//3
                locator.update(source_refs[str(stamp.month)])
                locator.pop('lead_hours')
        fields = result['masks']
        evidence = association(fields, result['events'], result['nodes'], result['edges'], tracks, policy)
        evidence.update(candidate_universe_complete=False, candidate_scope='No cyclone paths supplied; regional wind-wave replay only; association remains unknown')
        geometry = {'type': 'FeatureCollection', 'features': []}
        validation.update(supported_events=[], track_policy='not supplied; not a no-cyclone assertion')
        # Count actual regional events by their component membership on the added cells.
        new_nodes = set()
        for t in range(len(expected)):
            new_nodes.update(int(n) for n in np.unique(fields.component_id.isel(valid_time=t).values[d.ADDED]) if n > 0)
        validation['new_region_event_count'] = len({node['event_version_id'] for node in result['nodes']
                                                  if node['node_id'] in new_nodes and node.get('event_version_id')})
        sources = {'era5_monthly_cubes': source_refs, 'historical_track': []}
        context = common_context(cid, 'history', case, None, run_id, fields, sources, [baseline[1]])
        spatial = context['spatial_domain']
        bounds = spatial['center_bounds']
        spatial.update(bounds=spatial['bounds'], longitude_wrap_center=180.,
                       meaning='declared_bounds_including_edge_cell_centres')
        context['time_window']['scope'] = ('selected_cross_month_demonstration_window' if len(months) > 1
                                           else 'selected_demonstration_window')
        context['censoring']['window_is_full_storm_lifecycle'] = False
        context.update(dataset_version=run_id, init_time=None, lead_hours=None, declared_storm_id=storm,
                       coverage_by_time=coverage, diagnostic_scope='expanded_p95_event_analysis',
                       event_series_source='ERA5_event_timeseries_checked_against_membership',
                       path_coverage={'exact': 0, 'interpolated': 0, 'missing': len(expected)},
                       threshold_reference_note=f'2001–2020 月 P95，包含演示年份 {year}，供回顾演示')
        write_history_release(release, identity, context, result, geometry, evidence, validation)
    verify_release(path)
    ref = {'manifest_path': path.relative_to(ROOT).as_posix(), 'manifest_sha256': digest(path),
           'run_id': run_id, 'context_id': cid, 'case_id': case, 'storm_id': storm,
           'label': label, 'track_label': track_label, 'history_kind': 'regional_wind_wave'}
    atomic_json(output / 'history.json', ref)
    print(ref, flush=True)


if __name__ == '__main__':
    publish()

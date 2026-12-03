"""Publish a North Pacific history window to the main map catalog."""
import argparse
import csv
from datetime import datetime, timezone
import gzip
from pathlib import Path
import sys

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.build_expanded_vis_preview import Inputs
from scripts.build_north_pacific_climatology import DOMAIN, NORTHEAST_DOMAIN, domain_paths
from scripts.publish_expanded_typhoon import association, track_geometry, write_history_release
from src.member_a.build_expanded_climatology import expected_sample_path
from src.member_a.track_evidence_v2 import _annual_tracks
from src.member_b.automatic_forecasts import atomic_json
from src.member_b.run_expanded_forecast_pilot import (
    ASSOCIATION_CONTRACT, EVENT_CONTRACT, analyse, load_baseline,
)
from src.member_b.stage3_handoff_reader import canonical_id
from src.member_b.vis_publish import common_context, digest, verify_release


CASE, STORM = 'HUKO200224', '200224'
WINDOW = ('2002-10-24T00:00:00', '2002-11-08T21:00:00')
OUTPUT = ROOT / 'outputs/north_pacific'
TRACKS = ROOT / 'data/raw/track/expanded_history'
NOAA = TRACKS / 'bcp032002.dat.gz'
JMA = TRACKS / 'table2002.csv'


def atcf_best_track(inputs, path, storm_id, agency, *, before=None):
    basin_id, number_id, year = storm_id[:2], storm_id[2:4], storm_id[4:]
    source = {**inputs.add(path), 'source_url': f'https://ftp.nhc.noaa.gov/atcf/archive/{year}/{path.name}',
              'product': f'{agency.split("/")[-1]}_ATCF_BEST_{storm_id}', 'agency': agency}
    points = {}
    with gzip.open(path, 'rt', encoding='ascii', newline='') as stream:
        for line, fields in enumerate(csv.reader(stream), 1):
            basin, number, when, _, kind, _, latitude, longitude, *_ = map(str.strip, fields)
            if (basin, number, kind) != (basin_id, number_id, 'BEST'):
                raise ValueError(f'Unexpected ATCF row for {storm_id}')
            stamp = datetime.strptime(when, '%Y%m%d%H').replace(tzinfo=timezone.utc).isoformat().replace('+00:00', 'Z')
            if before and stamp >= before:
                continue
            lat = int(latitude[:-1]) / 10 * (1 if latitude.endswith('N') else -1)
            lon = int(longitude[:-1]) / 10 * (1 if longitude.endswith('E') else -1)
            point = {'point_id': f'{storm_id}:{when}', 'valid_time_utc': stamp, 'latitude': lat, 'longitude': lon,
                     'point_kind': 'best_track_fix', 'source_ref': {**source, 'source_row': line, 'source_columns': fields}}
            if stamp in points and (points[stamp]['latitude'], points[stamp]['longitude']) != (lat, lon):
                raise ValueError(f'{storm_id} best-track fixes disagree at the same time')
            points.setdefault(stamp, point)
    return source, [points[stamp] for stamp in sorted(points)]


def huko_track(inputs):
    inputs.add(JMA)
    track = next(row for row in _annual_tracks(JMA, ROOT) if row['storm_id'] == STORM)
    jma_points = track['points']
    cutoff = jma_points[0]['valid_time_utc']
    noaa, westbound = atcf_best_track(inputs, NOAA, 'CP032002', 'NOAA/CPHC', before=cutoff)
    if not westbound or not any(p['longitude'] > 0 for p in jma_points):
        raise ValueError('Huko track does not include both sides of 180 degrees')
    return {**track, 'track_id': 'CPHC-JMA:HUKO:2002:' + canonical_id([noaa, *track['source_refs']])[:12],
            'agency': 'NOAA/CPHC + JMA', 'source_refs': [noaa, *track['source_refs']],
            'points': westbound + jma_points,
            'source_transition': {'valid_time_utc': cutoff, 'policy': 'JMA from its first fix, CPHC beforehand'}}


def olaf_track(inputs):
    storm = 'EP192015'
    agency = 'NOAA/NHC'
    source, points = atcf_best_track(inputs, TRACKS / 'bep192015.dat.gz', storm, agency)
    sides = [point['longitude'] < -140 for point in points if point['longitude'] != -140]
    if sum(a != b for a, b in zip(sides, sides[1:])) != 2:
        raise ValueError('Olaf best track must cross 140°W twice')
    return {'track_id': f'NHC:{storm}:{canonical_id(source)[:12]}', 'storm_id': storm,
            'storm_name': 'Olaf', 'agency': agency, 'track_type': 'best_track',
            'source_refs': [source], 'points': points, 'issue_time_utc': None, 'received_at_utc': None}


def publish(case_name='huko'):
    if case_name == 'olaf':
        case, storm, year, months, seam = 'OLAF2015', 'EP192015', 2015, (10,), 220
        domain, output = NORTHEAST_DOMAIN, ROOT / 'outputs/northeast_pacific'
        window = ('2015-10-14T00:00:00', '2015-10-29T21:00:00')
        label, track_label = 'Olaf（2015）', 'NOAA/NHC 最佳路径（事后资料）'
        load_track = olaf_track
    else:
        case, storm, year, months, seam = CASE, STORM, 2002, (10, 11), 180
        domain, output, window = DOMAIN, OUTPUT, WINDOW
        label, track_label = 'Huko（2002）', 'NOAA/CPHC 和 JMA 最佳路径（事后资料）'
        load_track = huko_track
    cid = 'expanded-history-' + case
    inputs = Inputs()
    climate, baseline_id, longitude = domain_paths(domain)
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
        chunks.append(inputs.dataset(path, ref['sha256']).sel(valid_time=slice(*window)))
    ds = xr.concat(chunks, 'valid_time')
    expected = np.arange(np.datetime64(window[0]), np.datetime64(window[1]) + np.timedelta64(3, 'h'), np.timedelta64(3, 'h'))
    np.testing.assert_array_equal(ds.valid_time, expected)
    ds = ds.assign_coords(lead_hours=('valid_time', np.arange(len(expected)) * 3)).assign_attrs(cycle_id=case)
    track = load_track(inputs)
    contract, policy = inputs.json(EVENT_CONTRACT), inputs.json(ASSOCIATION_CONTRACT)
    for path in (__file__, 'scripts/publish_expanded_typhoon.py', 'src/member_a/track_evidence_v2.py',
                 'src/member_b/forecast_adapter.py', 'src/member_b/run_expanded_forecast_pilot.py',
                 'src/member_b/forecast_events.py', 'src/member_b/identify_events.py', 'src/member_b/verify_forecast_events.py',
                 'src/member_b/typhoon_association_v2.py', 'src/member_b/vis_publish.py',
                 'src/member_b/vis_diagnostics.py', 'src/member_b/vis_event_series.py'):
        inputs.add(path)
    identity = {'builder': f'north-pacific-{case_name}-v1', 'window': list(window),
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
        evidence = association(fields, result['events'], result['nodes'], result['edges'], [track], policy)
        declared = evidence['track_alignments'][0]
        geometry = track_geometry(declared, f'{case_name.title()} · {track_label}', continuous_longitude=True)
        validation['track_antimeridian_wrap_count'] = sum(f['geometry']['type'] == 'MultiLineString' for f in geometry['features'])
        validation['supported_events'] = [e['event_id'] for e in evidence['events'] if storm in e['supported_storm_ids']]
        validation['crossing_components'] = int(sum(
            np.count_nonzero(np.intersect1d(np.unique(frame[:, longitude < seam]),
                                            np.unique(frame[:, longitude > seam])) > 0)
            for frame in fields.component_id.values))
        sources = {'era5_monthly_cubes': source_refs, 'historical_track': track['source_refs']}
        if 'source_transition' in track:
            sources['track_source_transition'] = track['source_transition']
        context = common_context(cid, 'history', case, None, run_id, fields, sources, [baseline[1]])
        spatial = context['spatial_domain']
        bounds = spatial['center_bounds']
        spatial.update(bounds=bounds.copy(), longitude_wrap_center=(bounds[0] + bounds[2]) / 2,
                       meaning='declared_bounds_including_edge_cell_centres')
        context['time_window']['scope'] = ('selected_cross_month_demonstration_window' if len(months) > 1
                                           else 'selected_demonstration_window')
        context['censoring']['window_is_full_storm_lifecycle'] = False
        context.update(dataset_version=run_id, init_time=None, lead_hours=None, declared_storm_id=storm,
                       coverage_by_time=coverage, diagnostic_scope='expanded_p95_event_analysis',
                       event_series_source='ERA5_event_timeseries_checked_against_membership',
                       path_coverage=declared['alignment_counts'],
                       threshold_reference_note=f'2001–2020 月 P95，包含演示年份 {year}，供回顾演示')
        write_history_release(release, identity, context, result, geometry, evidence, validation)
    verify_release(path)
    ref = {'manifest_path': path.relative_to(ROOT).as_posix(), 'manifest_sha256': digest(path),
           'run_id': run_id, 'context_id': cid, 'case_id': case, 'storm_id': storm,
           'label': label, 'track_label': track_label}
    atomic_json(output / 'history.json', ref)
    print(ref, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', choices=('huko', 'olaf'), default='huko')
    publish(parser.parse_args().case)

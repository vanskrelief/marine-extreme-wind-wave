"""Publish the Sandy ERA5 replay with explicitly retrospective IBTrACS evidence."""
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

def sandy_track(inputs):
    validation = inputs.json('data/raw/track/expanded_history/SANDY2012.ibtracs_source_validation.json')
    source = inputs.add(validation['source']['local_path'], validation['source']['sha256'])
    source.update(source_url=validation['source']['source_url'], product='NOAA_IBTrACS_NA_v04r01_merged_best_track', agency='NOAA/IBTrACS')
    points = [{'point_id':f"SANDY:{row['source_time_index_zero_based']}",
               'valid_time_utc':row['valid_time_utc'], 'latitude':row['latitude'], 'longitude':row['longitude'],
               'point_kind':'ibtracs_merged_record',
               'source_ref':{**source,'source_storm_index':validation['source_storm_index_zero_based'],'source_time_index':row['source_time_index_zero_based'],
                             'iflag_raw':row['iflag_raw'],'wmo_agency_raw':row['wmo_agency_raw'],'nature_raw':row['nature_raw']}}
              for row in validation['points']]
    return {'track_id':'IBTrACS:SANDY2012:'+canonical_id(source)[:12], 'storm_id':validation['sid'],
            'storm_name':'Sandy','agency':'NOAA/IBTrACS','track_type':'best_track',
            'source_refs':[source],'points':points,'issue_time_utc':None,'received_at_utc':None}



def other_na_tracks(inputs):
    import xarray as xr
    import numpy as np
    audit = inputs.json('outputs/member_A_north_atlantic_era5_edh/track_acquisition_audit.json')
    source = inputs.add(audit['source']['local_path'], audit['source']['sha256'])
    source.update(source_url=audit['source']['source_url'], product='NOAA_IBTrACS_NA_v04r01_merged_best_track', agency='NOAA/IBTrACS')
    wanted = {r['sid'] for r in audit['other_NA_source_tracks_in_window'] if r['name'] != 'SANDY'}
    text = lambda x: (x.decode() if isinstance(x,bytes) else str(x)).strip()
    tracks=[]
    with xr.open_dataset(ROOT/source['path'],engine='h5netcdf') as dataset:
        for i, raw_sid in enumerate(dataset.sid.values):
            sid=text(raw_sid)
            if sid not in wanted: continue
            item=dataset.isel(storm=i); points=[]
            for j in range(int(item.numobs.item())):
                stamp=text(item.iso_time.values[j]);lat=float(item.lat.values[j]);lon=float(item.lon.values[j])
                if not stamp or not np.isfinite([lat,lon]).all(): continue
                points.append({'point_id':f'{sid}:{j}','valid_time_utc':stamp.replace(' ','T')+'Z',
                    'latitude':lat,'longitude':lon,'point_kind':'ibtracs_merged_record',
                    'source_ref':{**source,'source_storm_index':i,'source_time_index':j,'iflag_raw':text(item.iflag.values[j]),
                                  'wmo_agency_raw':text(item.wmo_agency.values[j]),'nature_raw':text(item.nature.values[j])}})
            tracks.append({'track_id':'IBTrACS:'+sid+':'+canonical_id(source)[:12], 'storm_id':sid,
                           'storm_name':text(item['name'].item()),'agency':'NOAA/IBTrACS','track_type':'best_track',
                           'source_refs':[source],'points':points,'issue_time_utc':None,'received_at_utc':None})
    if len(tracks)!=len(wanted): raise ValueError('Window candidate source tracks incomplete')
    return tracks

def publish(case_name='sandy'):
    from scripts import north_atlantic_domain as d
    case, storm, year, months, seam = 'SANDY2012', '2012296N14283', 2012, (10,11), 280
    domain, output = d.DOMAIN, ROOT / 'outputs/north_atlantic'
    window = ('2012-10-20T00:00:00','2012-11-02T21:00:00')
    label, track_label = 'Sandy（2012）', 'NOAA IBTrACS 合并最佳路径（含源插值的事后资料）'
    load_track = sandy_track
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
    track = load_track(inputs)
    tracks = [track, *other_na_tracks(inputs)]
    contract, policy = inputs.json(EVENT_CONTRACT), inputs.json(ASSOCIATION_CONTRACT)
    for path in (__file__, 'scripts/north_atlantic_domain.py', 'scripts/publish_expanded_typhoon.py', 'src/member_a/track_evidence_v2.py',
                 'src/member_b/forecast_adapter.py', 'src/member_b/run_expanded_forecast_pilot.py',
                 'src/member_b/forecast_events.py', 'src/member_b/identify_events.py', 'src/member_b/verify_forecast_events.py',
                 'src/member_b/typhoon_association_v2.py', 'src/member_b/vis_publish.py',
                 'src/member_b/vis_diagnostics.py', 'src/member_b/vis_event_series.py'):
        inputs.add(path)
    identity = {'builder': 'north-atlantic-sandy-v1', 'window': list(window),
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
        evidence.update(candidate_universe_complete=False, candidate_scope='Sandy, Rafael and Tony: NA source tracks overlapping selected window; not independent event truth')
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
        spatial.update(bounds=spatial['bounds'], longitude_wrap_center=180.,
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
    publish()

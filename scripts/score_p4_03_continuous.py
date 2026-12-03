"""Publish complete-cycle continuous verification, or explicitly partial development pilots."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import xarray as xr

from scripts import pair_p4_03_reference as pairing
from src.member_b.continuous_verification import VERSION, BANDS, error_cube, summarize
from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path
from src.member_c.map_style import matplotlib_field_style
from src.member_d.spatial_boundary_evidence_v1 import json_bytes

ROOT = pairing.ROOT
OUTPUT = ROOT/'outputs/p4_03c_audit'
POLICY = ROOT/'config/p4_03c_continuous_metrics_v1.json'
IMPLEMENTATION = ('src/member_b/continuous_verification.py', 'scripts/pair_p4_03_reference.py',
                  'scripts/score_p4_03_continuous.py', 'scripts/check_p4_03_continuous.py',
                  'src/member_c/map_style.py', 'assets/map/vis_style.json')
LOADED_HASHES = {path: digest(ROOT/path) for path in IMPLEMENTATION}


def guard_implementation():
    if any(digest(ROOT/path) != checksum for path, checksum in LOADED_HASHES.items()):
        raise ValueError('Scoring implementation changed; restart the process')


def ref(path):
    path = Path(path).resolve()
    return {'path': path.relative_to(ROOT).as_posix(), 'sha256': digest(path)}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json_bytes(value))


def source_inputs():
    frozen = read_json(pairing.COVERAGE.with_name('manifest.json'))
    if digest(pairing.COVERAGE) != frozen['files']['coverage.json']:
        raise ValueError('Frozen coverage changed')
    if digest(pairing.PROTOCOL) != frozen['implementation_and_protocol'][pairing.PROTOCOL.relative_to(ROOT).as_posix()]:
        raise ValueError('Frozen protocol changed')
    policy = read_json(POLICY)
    if policy['algorithm'] != VERSION or policy['lead_bands'] != [row[0] for row in BANDS]:
        raise ValueError('Metric policy and implementation differ')
    return read_json(pairing.COVERAGE)


def plots(directory, ds, pilot):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    scope = 'DEVELOPMENT PILOT - PARTIAL REFERENCE' if pilot else 'Reanalysis verification'
    available = (ds.wind_pair_valid.values == 1).any(axis=(1,2)) | (ds.wave_pair_valid.values == 1).any(axis=(1,2))
    index = int(np.flatnonzero(available)[0])
    when = np.datetime_as_string(ds.valid_time.values[index], unit='s')+'Z'
    figure, axes = plt.subplots(2, 3, figsize=(14, 8), constrained_layout=True)
    for i, (field, kind, unit, field_label) in enumerate([
            ('wind_speed', 'wind', 'm/s', '风速'), ('hs', 'wave', 'm', '有效波高')]):
        forecast = ds['forecast_'+field].where(ds['forecast_'+kind+'_eligible'] == 1).isel(valid_time=index).values
        reference = ds['reference_'+field].where(ds['reference_'+kind+'_eligible'] == 1).isel(valid_time=index).values
        error = ds[field+'_error'].isel(valid_time=index).values
        maximum = max(1., float(np.max(np.abs(error[np.isfinite(error)]), initial=0)))
        version = str(ds[kind+'_reference_version'].values[index])
        mesh_style, colorbar_style = matplotlib_field_style(field_label)
        error_colors = plt.get_cmap('RdBu_r').with_extremes(bad='#dddddd')
        for j, (title, values, style, bar) in enumerate([
                ('Forecast IFS', forecast, mesh_style, colorbar_style),
                ('Reference '+version, reference, mesh_style, colorbar_style),
                ('Forecast - reference', error, {'cmap': error_colors, 'vmin': -maximum, 'vmax': maximum}, {}),
        ]):
            image = axes[i,j].pcolormesh(ds.longitude, ds.latitude, np.ma.masked_invalid(values),
                                         shading='nearest', **style)
            axes[i,j].set(title=title+' | '+field, xlabel='Longitude (E)', ylabel='Latitude (N)')
            figure.colorbar(image, ax=axes[i,j], label=unit, **bar)
    figure.suptitle(scope+'\n'+str(ds.attrs['cycle_id'])+' | '+when+' | Gray: missing / ineligible')
    figure.savefig(directory/'field_comparison.png', dpi=150)
    plt.close(figure)
    point = ds.sel(latitude=27., longitude=125.)
    figure, axes = plt.subplots(2,2, figsize=(13,7), constrained_layout=True)
    for i, (field, kind, unit) in enumerate([('wind_speed', 'wind', 'm/s'), ('hs', 'wave', 'm')]):
        for side, color in [('forecast', '#c74343'), ('reference', '#2966a3')]:
            values = point[side+'_'+field].where(point[side+'_'+kind+'_eligible'] == 1)
            label = 'IFS forecast' if side == 'forecast' else ' / '.join(sorted(set(ds[kind+'_reference_version'].values)-{'unavailable'}))+' reanalysis'
            axes[i,0].plot(point.valid_time.values, values, '.-', label=label, color=color)
        axes[i,0].legend()
        axes[i,1].plot(point.valid_time.values, point[field+'_error'], '.-', color='#6946a5')
        axes[i,1].axhline(0, color='#888888', linewidth=.8)
        for ax in axes[i]:
            ax.set(ylabel=field+' ('+unit+')', xlabel='Valid time UTC')
            ax.set_xlim(ds.valid_time.values[0], ds.valid_time.values[-1])
            ax.xaxis.set_major_formatter(mdates.DateFormatter('%m-%d\n%H:%M'))
            ax.grid(alpha=.2)
    axes[0,0].set_title('Original grid point: 27 N, 125 E')
    axes[0,1].set_title('Paired error only; gaps remain missing')
    figure.suptitle(scope+' | '+str(ds.attrs['cycle_id']))
    figure.savefig(directory/'point_timeseries.png', dpi=150)
    plt.close(figure)
    return {'cycle_id': ds.attrs['cycle_id'], 'valid_time_utc': when,
            'point_latitude': 27., 'point_longitude': 125., 'selection': 'first_cycle_first_available_time_not_error_ranked',
            'time_axes': 'complete_requested_horizon_in_all_point_panels'}


def publish(*, pilot=False, pair_manifest=None):
    guard_implementation()
    coverage = source_inputs()
    candidates = [r for r in coverage['cycles'] if r['sample_role'] != 'vis_display_regression']
    metadata = {r['cycle_id']: r for r in candidates}
    datasets = {}
    pair_ref = None
    if pilot:
        references, reference_files = pairing.read_verified_references()
        if not all(kind in references for kind in ('wind', 'wave')):
            return {'status': 'waiting_for_any_valid_wind_and_wave_reference', 'published': False}
        for row in candidates:
            cid = row['cycle_id']
            source = row['published_files']['event_masks.nc']
            with xr.open_dataset(pairing.checked(ROOT, source['path'], source['sha256']), engine='h5netcdf') as opened:
                paired = pairing.build_pairs(opened.load(), references['wind'], references['wave'])
            if int(paired.wind_pair_valid.sum())+int(paired.wave_pair_valid.sum()) > 0:
                datasets[cid] = paired
    else:
        if pair_manifest is None:
            result = pairing.publish()
            if not result.get('ready_cycles'):
                status = {'status': 'waiting_for_complete_cycle_pairs', 'published': False, 'pair_status': result}
                write(OUTPUT/'pipeline_status.json', status)
                return status
            pair_manifest = pairing.RELEASES/result['run_id']/'manifest.json'
        pair_manifest = Path(pair_manifest).resolve()
        if not pair_manifest.is_relative_to(pairing.RELEASES.resolve()):
            raise ValueError('Formal scores require a published P4-03B pair release')
        pair = read_json(pair_manifest)
        if pair.get('status') != 'complete' or canonical_id(pair['identity']) != pair['run_id']:
            raise ValueError('Invalid pair release')
        for name, checksum in pair['files'].items():
            pairing.checked(pair_manifest.parent, name, checksum)
        pair_ref = ref(pair_manifest)
        reference_files = pair['identity']['reference_files']
        for name in pair['files']:
            if name.endswith('.nc'):
                cid = Path(name).stem
                if cid not in metadata:
                    raise ValueError('Pair cycle outside frozen candidate set')
                with xr.open_dataset(safe_path(pair_manifest.parent, name), engine='h5netcdf') as opened:
                    datasets[cid] = opened.load()
    if not datasets:
        return {'status': 'waiting_for_valid_pairs', 'published': False}
    for cid, ds in datasets.items():
        if [np.datetime_as_string(t, unit='s')+'Z' for t in ds.valid_time.values] != pairing.expected_times(cid):
            raise ValueError('Forecast UTC axis differs from frozen complete requested horizon')
        ds.attrs.update(cycle_id=cid, forecast_run_id=coverage['frozen_forecast']['source']['run_id'])
    identity = {'schema_version': 'p4-03c-continuous-release-v1',
                'mode': 'partial_reference_development_pilot' if pilot else 'complete_cycle_reanalysis_verification',
                'forecast_coverage': ref(pairing.COVERAGE), 'forecast_source': coverage['frozen_forecast'],
                'forecast_files': {cid: metadata[cid]['published_files']['event_masks.nc'] for cid in datasets},
                'reference_files': reference_files, 'pair_release': pair_ref,
                'protocol': ref(pairing.PROTOCOL), 'metric_policy': ref(POLICY),
                'implementation': [ref(ROOT/name) for name in IMPLEMENTATION]}
    run_id = canonical_id(identity)
    parent = OUTPUT/('pilots' if pilot else 'releases')
    destination = parent/run_id
    validation_path = OUTPUT/'validations'/run_id/'verification.json'
    if destination.exists():
        manifest = read_json(destination/'manifest.json')
        for name, checksum in manifest['files'].items():
            pairing.checked(destination, name, checksum)
        receipt = read_json(validation_path)
        if receipt['status'] != 'passed' or receipt['manifest_sha256'] != digest(destination/'manifest.json'):
            raise ValueError('Published score validation is missing or changed')
        return {'status': 'already_published', 'mode': identity['mode'], 'run_id': run_id,
                'manifest_path': str(destination/'manifest.json'), 'cycles': list(datasets)}
    parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.building-', dir=parent) as temporary:
        stage = Path(temporary)/'release'
        stage.mkdir()
        for source in identity['implementation']:
            original = pairing.checked(ROOT, source['path'], source['sha256'])
            target = safe_path(stage, 'implementation/'+source['path'])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(original.read_bytes())
        for name, source in [('metric_policy.json', identity['metric_policy']), ('protocol.json', identity['protocol'])]:
            (stage/name).write_bytes(pairing.checked(ROOT, source['path'], source['sha256']).read_bytes())
        records = []
        for cid, pairs in datasets.items():
            scored = error_cube(pairs)
            scored.attrs.update(cycle_id=cid, forecast_run_id=identity['forecast_source']['source']['run_id'],
                                evaluation_mode=identity['mode'])
            scored.to_netcdf(stage/(cid+'.nc'), engine='h5netcdf')
            records.append({'cycle_id': cid, 'sample_role': metadata[cid]['sample_role'], 'rows': summarize(pairs)})
        plot_selection = plots(stage, error_cube(next(iter(datasets.values()))), pilot)
        write(stage/'metrics.json', {'schema_version': 'p4-03c-metrics-v1', 'mode': identity['mode'],
            'scope': 'pointwise_physical_errors_against_reanalysis_not_observation_truth',
            'independent_scoring_enabled': False, 'independent_process_count': 0, 'event_scores_generated': False,
            'cycle_count': len(records), 'cycles': records, 'plot_selection': plot_selection,
            'requested_cycle_count': len(candidates),
            'sample_dependence': {'same_process_integration_cycles': [r['cycle_id'] for r in records if r['sample_role']=='same_process_integration'],
                                  'note': 'Forecast cycles are not independent storm processes; no across-cycle score is computed.'},
            'cycles_without_published_results': [r['cycle_id'] for r in candidates if r['cycle_id'] not in datasets],
            'interpretation': 'Partial reference windows are development diagnostics, not complete-cycle evaluation.' if pilot
                              else 'Each listed cycle has complete temporal reference files; field masks still apply.'})
        write(stage/'manifest.json', {'schema_version': identity['schema_version'], 'status': 'complete',
            'run_id': run_id, 'identity': identity,
            'files': {p.relative_to(stage).as_posix(): digest(p) for p in sorted(stage.rglob('*')) if p.is_file()}})
        from scripts.check_p4_03_continuous import check
        receipt = check(stage/'manifest.json')
        guard_implementation()
        if not destination.resolve().is_relative_to(parent.resolve()):
            raise ValueError('Score publication target outside release root')
        stage.rename(destination)
    write(validation_path, receipt)
    pointer = {'status': 'development_pilot' if pilot else 'verified', 'run_id': run_id,
               'manifest_path': (destination/'manifest.json').relative_to(ROOT).as_posix(),
               'manifest_sha256': digest(destination/'manifest.json'), 'validation': ref(validation_path),
               'independent_scoring_enabled': False}
    target = OUTPUT/('pilot_latest.json' if pilot else 'latest.json')
    temporary = target.with_suffix('.pending.json')
    write(temporary, pointer)
    temporary.replace(target)
    return {'status': 'published', 'mode': identity['mode'], 'run_id': run_id,
            'manifest_path': str(destination/'manifest.json'), 'cycles': list(datasets)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pilot', action='store_true')
    parser.add_argument('--pair-manifest', type=Path)
    args = parser.parse_args()
    if args.pilot and args.pair_manifest:
        parser.error('--pilot cannot consume a formal pair release')
    print(__import__('json').dumps(publish(pilot=args.pilot, pair_manifest=args.pair_manifest), ensure_ascii=False, indent=2))

"""Publish a hash-bound prerequisite audit, never regional event scores."""
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import xarray as xr

from scripts import pair_p4_03_reference as pairing
from scripts.audit_p4_03d_marine_candidates import ice_inputs
from src.member_b.event_verification_support import VERSION, REASONS, metric_gates, support_partition
from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path
from src.member_d.spatial_boundary_evidence_v1 import json_bytes

ROOT = pairing.ROOT
OUTPUT = ROOT/'outputs/p4_03d_audit'
ADMISSION = 'outputs/member_D_p4_02/targeted_admission/releases/8c2c948977846b1ee0b5e9780a765b6b656fcd50520bb2db3d34c63a1a400c1d/manifest.json'
OCEAN = 'data/processed/ocean_support/n00_n60_e100_e180/era5/v1/manifest.json'
RULE = 'config/member_b_stage3_contract_v1.json'
CODE = ('scripts/audit_p4_03d_support.py','scripts/check_p4_03d_support.py',
        'src/member_b/event_verification_support.py', 'scripts/pair_p4_03_reference.py',
        'scripts/download_p4_03_reference.py','src/member_b/continuous_verification.py',
        'scripts/download_p4_03_seaice.py','scripts/audit_p4_03d_marine_candidates.py',
        'scripts/check_p4_03d_marine_candidates.py')
LOADED_HASHES = {name:digest(ROOT/name) for name in CODE}


def guard_implementation():
    if any(digest(ROOT/name)!=checksum for name,checksum in LOADED_HASHES.items()):
        raise ValueError('Support audit implementation changed; restart the process')


def ref(path):
    path = Path(path)
    return {'path':path.relative_to(ROOT).as_posix(),'sha256':digest(path)}


def write(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(json_bytes(value))


def inputs():
    frozen = read_json(pairing.COVERAGE.with_name('manifest.json'))
    if digest(pairing.COVERAGE) != frozen['files']['coverage.json']:
        raise ValueError('Frozen forecast coverage changed')
    for key in ('config/p4_03a_verification_protocol_v1.json',):
        if digest(ROOT/key) != frozen['implementation_and_protocol'][key]:
            raise ValueError('Frozen verification protocol changed')
    manifest = read_json(ROOT/ADMISSION)
    if manifest['status']!='complete' or canonical_id(manifest['identity'])!=manifest['run_id']:
        raise ValueError('Invalid human admission identity')
    for name, checksum in manifest['files'].items():
        pairing.checked((ROOT/ADMISSION).parent,name,checksum)
    admission = read_json((ROOT/ADMISSION).parent/'metric_admission.json')
    return read_json(pairing.COVERAGE),admission


def ocean_inventory():
    """Read existing original fields without deciding ocean cutoffs or sea ice."""
    manifest = read_json(ROOT/OCEAN)
    if manifest['status']!='complete':
        raise ValueError('Existing auxiliary inventory is incomplete')
    records = []
    refs = []
    for record in manifest['records']:
        if record['task_id'] not in ('static_atmos','wave_reference'):
            continue
        path = pairing.checked(ROOT,record['processed_path'],record['processed_sha256'])
        raw = pairing.checked(ROOT,record['raw_path'],record['raw_sha256'])
        refs.extend([ref(path),ref(raw)])
        with xr.open_dataset(path,engine='h5netcdf') as ds:
            selected = ds.sel(latitude=pairing.LAT,longitude=pairing.LON)
            records.append({'task_id':record['task_id'], 'source':ref(path),'original_raw_source':ref(raw),
                'variables':{name:{'units':selected[name].attrs.get('units'),
                    'finite_cells':int(np.isfinite(selected[name]).sum()),
                    'minimum':float(selected[name].min(skipna=True)),
                    'maximum':float(selected[name].max(skipna=True))} for name in record['variables']}})
    if {r['task_id'] for r in records}!={'static_atmos','wave_reference'}:
        raise ValueError('Missing reusable static auxiliary fields')
    return {'status':'local_static_fields_verified_not_adopted_for_scoring', 'records':records,
            'historical_ice_scope':'2001-2020 October/November, not 2026 reference-valid ice',
            'reference_valid_time_sea_ice_admitted':False, 'ocean_policy_adopted':False,
            'new_downloads_submitted':False},refs


def build():
    coverage,admission = inputs()
    references,reference_files = pairing.read_verified_references()
    if not all(kind in references for kind in ('wind','wave')):
        raise ValueError('At least one verified wind and wave file required for support audit')
    rule = read_json(ROOT/RULE)
    if rule['forecast_rule_version']!='forecast-compound-p95-v1.0.0':
        raise ValueError('Unexpected forecast event rule')
    ocean,ocean_files = ocean_inventory()
    seaice_source, ice_frames = ice_inputs(pairing.LAT, pairing.LON, require_verified=False)
    snapshots = {}
    rows = []
    source_files = []
    for candidate in coverage['cycles']:
        if candidate['sample_role']=='vis_display_regression':
            continue
        cycle = candidate['cycle_id']
        source = candidate['published_files']['event_masks.nc']
        path = pairing.checked(ROOT,source['path'],source['sha256'])
        events_ref = candidate['published_files']['events.json']
        events = read_json(pairing.checked(ROOT,events_ref['path'],events_ref['sha256']))
        if {r['event_version_id'] for r in events}!=set(candidate['event_version_ids']):
            raise ValueError('Forecast event identities differ')
        with xr.open_dataset(path,engine='h5netcdf') as opened:
            forecast = opened.load()
        if [np.datetime_as_string(t,unit='s')+'Z' for t in forecast.valid_time.values]!=pairing.expected_times(cycle):
            raise ValueError('Forecast time axis differs')
        pairs = pairing.build_pairs(forecast,references['wind'],references['wave'])
        codes = support_partition(pairs)
        source_times = {'wind': set(), 'wave': set(), 'seaice': set(), 'matched': set()}
        for i,stamp in enumerate(pairs.valid_time.values):
            time = np.datetime_as_string(stamp,unit='s')+'Z'
            counts = {name:int((codes[i]==j).sum()) for j,name in enumerate(REASONS)}
            weights = pairs.cell_area_km2.values
            areas = {name:float(weights[codes[i]==j].sum()) for j,name in enumerate(REASONS)}
            versions = {'wind': str(pairs.wind_reference_version.values[i]),
                        'wave': str(pairs.wave_reference_version.values[i]),
                        'seaice': ice_frames[time][0] if time in ice_frames else 'unavailable'}
            missing = [kind for kind, version in versions.items() if version == 'unavailable']
            for kind in versions:
                if kind not in missing:
                    source_times[kind].add(time)
            matched = not missing and len(set(versions.values())) == 1
            if matched:
                source_times['matched'].add(time)
            rows.append({'cycle_id':cycle,'valid_time_utc':time,'lead_hours':int(pairs.lead_hours.values[i]),
                **{kind+'_reference_version': version for kind, version in versions.items()},
                'missing_reference_fields': missing,
                'three_field_reference_status': 'matched' if matched else ('missing' if missing else 'version_mismatch'),
                'grid_cells':int(codes[i].size), 'counts':counts, 'area_km2':areas,
                'full_grid_area_km2':float(weights.sum()),
                'forecast_event_cells':int((forecast.event_number.values[i]>0).sum()),
                'forecast_event_cells_with_joint_physical_support':int(((forecast.event_number.values[i]>0)&(codes[i]==4)).sum()),
                'event_scoring_support_admitted':False})
        expected = set(pairing.expected_times(cycle))
        complete = all(source_times[kind] == expected for kind in ('wind','wave'))
        time_coverage = {'expected_frames': len(expected),
            'wind_frames': len(source_times['wind']), 'wave_frames': len(source_times['wave']),
            'seaice_frames': len(source_times['seaice']), 'same_version_frames': len(source_times['matched']),
            'missing_utc_by_field': {kind: sorted(expected-source_times[kind]) for kind in ('wind','wave','seaice')},
            'complete_same_version_reference': source_times['matched'] == expected}
        # Historical judgments have exact event/source identities. Storm names or
        # overlapping dates alone never grant admission to these forecast events.
        matching = [r['task_id'] for r in admission['rows']
                    if r['source_event_id'] in candidate['event_version_ids']
                    and r['source_run_id']==forecast.attrs['run_id']]
        snapshots[cycle]={'cycle_id':cycle, 'sample_role':candidate['sample_role'],
            'forecast_event_count':len(events),'forecast_event_ids':candidate['event_version_ids'],
            'reference_event_count':None,'complete_wind_and_wave_reference':complete,
            'reference_time_coverage':time_coverage,
            'human_task_ids_matching_exact_forecast_identity':matching,
            'gates':metric_gates(complete_reference=complete,ocean_policy=False,reference_rules=False,
                coverage_policy=False,matching_protocol=False,reference_events=False,
                window_admission=False,full_event_admission=False,independent_process_admission=False),
            'outcome':'not_evaluable_prerequisites_missing',
            'hits':None,'misses':None,'false_alarms':None,'both_no_event':None,
            'pod':None,'far':None,'csi':None}
        source_files.extend([source,events_ref])
    source_files.extend(ref(ROOT/b['path']) for r in coverage['cycles']
                        if r['sample_role']!='vis_display_regression' for b in r['baselines'])
    identity = {'schema_version':'p4-03d-support-audit-v1','algorithm':VERSION,
        'scope':'prerequisite_diagnostics_not_event_scores','coverage':ref(pairing.COVERAGE),
        'forecast_sources':source_files,'reference_files':reference_files,'seaice':seaice_source,
        'human_admission':ref(ROOT/ADMISSION),'ocean_inventory_manifest':ref(ROOT/OCEAN),
        'ocean_static_files':ocean_files,'forecast_rule':ref(ROOT/RULE),'protocol':ref(pairing.PROTOCOL),
        'implementation':[ref(ROOT/name) for name in CODE]}
    gates={'status':'prerequisite_audit_only','event_scores_generated':False,'independent_process_count':0,
           'cycles':list(snapshots.values()),'ocean_inventory':ocean,
           'human_scope':{'reviewed_event_count':len(admission['rows']),
               'historical_window_acceptance_count':admission['summary']['event_decision_counts'].get('accept_observed_window',0),
               'automatic_inheritance_to_forecast_events':False},
           'required_next_steps':['complete_verified_reference_time_axes',
               'adopt_ocean_and_unknown_sea_ice_policy_from_existing_evidence',
               'adopt_reference_event_rules_and_common_support_coverage_policy',
               'develop_and_freeze_one_to_one_matching_before_evaluation',
               'publish_reference_events_then_bind_per_metric_admission']}
    return identity,rows,gates


def publish():
    guard_implementation()
    identity,rows,gates = build()
    run = canonical_id(identity)
    parent = OUTPUT/'releases'
    destination = parent/run
    parent.mkdir(parents=True,exist_ok=True)
    if not destination.exists():
        with TemporaryDirectory(prefix='.building-',dir=parent) as temporary:
            stage = Path(temporary)/'release'
            stage.mkdir()
            for source in identity['implementation']:
                original=pairing.checked(ROOT,source['path'],source['sha256'])
                archived=safe_path(stage,'implementation/'+source['path'])
                archived.parent.mkdir(parents=True,exist_ok=True)
                archived.write_bytes(original.read_bytes())
            write(stage/'support_by_time.json',{'reason_precedence':list(REASONS),'rows':rows,
                  'support_scope':'physical_pairs_and_thresholds_before_ocean_admission'})
            write(stage/'gates.json',gates)
            write(stage/'manifest.json',{'status':'complete','run_id':run,'identity':identity,
                'files':{p.relative_to(stage).as_posix():digest(p) for p in sorted(stage.rglob('*')) if p.is_file()}})
            from scripts.check_p4_03d_support import check
            receipt = check(stage/'manifest.json')
            guard_implementation()
            stage.rename(destination)
        write(OUTPUT/'validations'/run/'verification.json',receipt)
    else:
        from scripts.check_p4_03d_support import check
        receipt = check(destination/'manifest.json')
        write(OUTPUT/'validations'/run/'verification.json',receipt)
    target = OUTPUT/'latest.json'
    guard_implementation()
    temporary = OUTPUT/'latest.pending.json'
    write(temporary,{'status':'prerequisite_audit_only','run_id':run,
        'manifest':ref(destination/'manifest.json'),
        'validation':ref(OUTPUT/'validations'/run/'verification.json'),
        'event_scores_generated':False})
    temporary.replace(target)
    return {'status':'published','run_id':run,'cycle_count':len(gates['cycles']),
            'time_rows':len(rows),'event_scores_generated':False,'validation':receipt['status']}


if __name__=='__main__':
    print(__import__('json').dumps(publish(),ensure_ascii=False,indent=2))

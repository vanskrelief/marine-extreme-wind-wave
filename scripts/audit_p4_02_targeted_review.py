"""Independently compare displayed P4-02 grids/masks/witnesses with saved source runs.

No downloads, event detection, interpolation, active pointers or human labels are written.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile

import numpy as np
import pandas as pd
import xarray as xr

from src.member_b.stage3_handoff_reader import canonical_id, digest, safe_path
from src.member_d.p4_supplement_grid_v1 import decode_field
from src.member_d.targeted_review_v1 import verify_release

ROOT = Path(__file__).resolve().parents[1]
FIELDS = {'wind_ms': 'u10_speed', 'wave_m': 'hs', 'wind_P95_ms': 'wind_threshold_ms',
          'wave_P95_m': 'hs_threshold_m', 'wind_valid': 'wind_valid',
          'wave_valid': 'wave_valid', 'joint_valid': 'joint_valid'}


def need(condition, message):
    if not condition: raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def checked(root, source):
    path = safe_path(root, source['path'])
    need(path.is_file() and digest(path) == source['sha256'], 'audit source hash differs: '+source['path'])
    return path


def ref(root, path):
    return {'path': Path(path).resolve().relative_to(root).as_posix(), 'sha256': digest(path)}


def utc(value):
    stamp = pd.Timestamp(value)
    stamp = stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')
    return stamp.isoformat().replace('+00:00', 'Z')


def circle_fraction(latitude, longitude, cells, point):
    la, lo = np.meshgrid(latitude, longitude, indexing='ij')
    a, b = np.deg2rad(la.ravel()[cells]), np.deg2rad(lo.ravel()[cells])
    c, d = np.deg2rad([point['latitude'], point['longitude']])
    h = np.sin((a-c)/2)**2 + np.cos(a)*np.cos(c)*np.sin((b-d)/2)**2
    distance = 2*6371.0088*np.arcsin(np.sqrt(np.clip(h, 0, 1)))
    area = (6371.0088**2*np.deg2rad(.5)*(
        np.sin(np.deg2rad(la+.25))-np.sin(np.deg2rad(la-.25)))).ravel()[cells]
    return float(area[distance <= 800].sum()/area.sum()), float(distance.min())


def audit(entry, *, root=ROOT, write=False, output_root='outputs/p4_02_audit/targeted_review/releases'):
    root = Path(root).resolve(); path = Path(entry)
    path = path if path.is_absolute() else safe_path(root, path.as_posix())
    verify_release(path, root=root)
    manifest, folder = read(path), path.parent
    data = read(folder/'data.json'); cache, dataset_results = {}, []
    field_checks = mask_checks = candidate_checks = witness_edges = unknown_positions = 0
    for name, dataset in sorted(data['datasets'].items()):
        run_path = checked(root, dataset['manifest_ref']); run = read(run_path)
        need(run['run_id'] == dataset['source_run_id'], 'displayed run identity differs')
        artifacts = {}
        for member in ('config.json', 'thresholds.nc', 'region/event_masks.nc', 'region/nodes.csv', 'region/edges.csv'):
            artifacts[member] = checked(root, {'path': (run_path.parent/member).relative_to(root).as_posix(),
                                              'sha256': run['artifacts'][member]})
        config = read(artifacts['config.json'])
        cube_path = checked(root, {'path': config['input'], 'sha256': run['sources']['input']['sha256']})
        arrays = {}
        for key, source in [('cube', cube_path), ('thresholds', artifacts['thresholds.nc']), ('masks', artifacts['region/event_masks.nc'])]:
            with xr.open_dataset(source, engine='h5netcdf') as opened: arrays[key] = opened.load()
        cube, thresholds, masks = arrays['cube'], arrays['thresholds'], arrays['masks']
        np.testing.assert_array_equal(cube.latitude.values, dataset['latitudes'])
        np.testing.assert_array_equal(cube.longitude.values, dataset['longitudes'])
        need([utc(t) for t in cube.valid_time.values] == dataset['times_utc'], 'displayed UTC times differ')
        for owner in (thresholds, masks):
            for coordinate in ('valid_time', 'latitude', 'longitude'):
                np.testing.assert_array_equal(cube[coordinate].values, owner[coordinate].values)
        for field, variable in FIELDS.items():
            actual = decode_field(dataset['encoded_fields'][field])
            expected = (thresholds if 'P95' in field else cube)[variable].transpose('valid_time', 'latitude', 'longitude').values
            expected = expected.astype(np.uint8) if field.endswith('_valid') else expected
            need(actual.dtype == expected.dtype and actual.shape == expected.shape, 'displayed dtype/shape differs: '+field)
            np.testing.assert_array_equal(actual, expected)
            field_checks += 1
        nodes = pd.read_csv(artifacts['region/nodes.csv']).to_dict('records')
        edges = pd.read_csv(artifacts['region/edges.csv']).to_dict('records')
        cache[name] = {'cube': cube, 'masks': masks, 'nodes': {int(n['node_id']): n for n in nodes},
                       'edges': {(int(e['source']), int(e['target'])) for e in edges}}
        dataset_results.append({'dataset_id': name, 'manifest_ref': dataset['manifest_ref'],
            'physical_threshold_validity_fields_exact': 7, 'UTC_and_coordinates_exact': True})
    for group in data['groups']:
        for view in group['views']:
            source = cache[view['dataset_id']]; cube, masks = source['cube'], source['masks']
            mapping = json.loads(masks.attrs['event_number_mapping'])
            labels = [int(label) for label, event in mapping.items() if event == view['source_event_id']]
            need(len(labels) == 1, 'view event lacks one actual mask number')
            event = masks.event_number.values == labels[0]; valid = masks.joint_valid.values == 1
            need(event.any() and not (event & ~valid).any(), 'selected event mask is empty/invalid')
            expected = np.full(event.shape, 255, dtype=np.uint8); expected[valid] = event[valid].astype(np.uint8)
            np.testing.assert_array_equal(decode_field(view['mask']), expected); mask_checks += 1
            selected_nodes = {key: node for key, node in source['nodes'].items() if node['event_id'] == view['source_event_id']}
            for candidate in view['track']['candidates']:
                shown = {int(n['node_id']): n for n in candidate['nodes']}
                need(set(shown) == set(selected_nodes), 'candidate omits actual graph branches')
                for key, shown_node in shown.items():
                    node = selected_nodes[key]; t = int(node['t'])
                    need(shown_node['time_utc'] == node['time_utc'] == utc(cube.valid_time.values[t]), 'candidate source time differs')
                    cells = np.flatnonzero(masks.component_id.values[t].ravel() == key)
                    la, lo = np.meshgrid(cube.latitude.values, cube.longitude.values, indexing='ij')
                    geometry = [[float(la.ravel()[k]), float(lo.ravel()[k])] for k in cells]
                    need(shown_node['geometry']['cells_lat_lon'] == geometry, 'candidate displayed geometry differs')
                    if shown_node['track_known']:
                        point = shown_node['point']; need(point is not None, 'known track has no location')
                        fraction, distance = circle_fraction(cube.latitude.values, cube.longitude.values, cells, point)
                        np.testing.assert_allclose(fraction, shown_node['area_fraction_within_radius'], rtol=1e-11, atol=1e-11)
                        np.testing.assert_allclose(distance, shown_node['minimum_center_distance_km'], rtol=1e-11, atol=1e-8)
                        need(bool(shown_node['associated_node']) == (fraction >= .5), 'candidate node threshold differs')
                    else:
                        need(shown_node['point'] is None and shown_node['area_fraction_within_radius'] is None and
                             shown_node['minimum_center_distance_km'] is None, 'unknown location retained numeric evidence')
                        unknown_positions += 1
                witness = candidate['support_witness']; ids = [int(k) for k in witness['node_ids']]
                predecessors = {key: [] for key in shown}
                for a, b in source['edges']:
                    if a in shown and b in shown:
                        predecessors[b].append(a)
                longest = {}
                for key in sorted(shown, key=lambda value: (pd.Timestamp(shown[value]['time_utc']), value)):
                    supported = shown[key]['track_known'] and shown[key]['area_fraction_within_radius'] >= .5
                    longest[key] = (1+max((longest[a] for a in predecessors[key]), default=0)) if supported else 0
                best_length = max(longest.values(), default=0)
                need(len(ids) == best_length == candidate['max_associated_path_nodes'], 'witness is not the longest actual continuous branch')
                need(len(ids) == len(set(ids)) and witness['times_utc'] == [shown[k]['time_utc'] for k in ids], 'witness times/nodes differ')
                need(all(shown[k]['track_known'] and shown[k]['area_fraction_within_radius'] >= .5 for k in ids),
                     'continuous support includes an unknown or unsupported node')
                expected_edges = [(a, b) for a, b in zip(ids, ids[1:])]
                need([(int(e['source']), int(e['target'])) for e in witness['edges']] == expected_edges,
                     'witness contains an extraneous or parallel branch edge')
                for a, b in expected_edges:
                    need((a, b) in source['edges'] and
                         pd.Timestamp(shown[b]['time_utc'])-pd.Timestamp(shown[a]['time_utc']) == pd.Timedelta(hours=3),
                         'continuous support does not follow actual three-hour source edges')
                    witness_edges += 1
                span = 0. if not ids else (pd.Timestamp(shown[ids[-1]]['time_utc'])-pd.Timestamp(shown[ids[0]]['time_utc'])).total_seconds()/3600
                need(witness['first_to_last_hours'] == span and witness['meets_support_rule'] == (len(ids) >= 3), 'witness duration/support differs')
                status = 'supported' if best_length >= 3 else 'unknown' if any(not n['track_known'] for n in shown.values()) else 'insufficient_evidence'
                need(candidate['status'] == status, 'candidate support/unknown status differs')
                candidate_checks += 1
    result = {'schema_version': 'p4-targeted-review-independent-audit-v1.0', 'status': 'passed',
        'review_manifest_ref': ref(root, path), 'dataset_results': dataset_results,
        'dataset_count': len(cache), 'physical_threshold_validity_exact_field_checks': field_checks,
        'selected_event_mask_exact_checks': mask_checks, 'candidate_source_geometry_and_circle_checks': candidate_checks,
        'witness_actual_three_hour_edges_checked': witness_edges, 'unknown_positions_preserved': unknown_positions,
        'source_run_qualified_task_count': len(data['tasks']), 'review_group_count': len(data['groups']),
        'downloads_called': False, 'builder_or_detector_called': False, 'active_pointer_modified': False,
        'human_reference_or_scoring_granted': False, 'full_lifetime_verified': False}
    result['audit_run_id'] = canonical_id(result)
    if write:
        destination = safe_path(root, output_root)/result['audit_run_id']
        payload = (json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode('utf-8')
        implementation = Path(__file__).read_bytes()
        if destination.exists():
            need((destination/'audit.json').read_bytes() == payload and (destination/'audit_implementation.py').read_bytes() == implementation,
                 'immutable targeted audit already differs')
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='.building-', dir=destination.parent) as temporary:
                staged = Path(temporary)/'audit'; staged.mkdir()
                (staged/'audit.json').write_bytes(payload); (staged/'audit_implementation.py').write_bytes(implementation)
                (staged/'manifest.json').write_text(json.dumps({'schema_version': result['schema_version'],
                    'status': 'complete', 'run_id': result['audit_run_id'], 'files': {
                        'audit.json': hashlib.sha256(payload).hexdigest(),
                        'audit_implementation.py': hashlib.sha256(implementation).hexdigest()}}, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
                staged.rename(destination)
        return {'status': 'passed', 'audit_ref': ref(root, destination/'audit.json'),
                'audit_implementation_ref': ref(root, destination/'audit_implementation.py'), 'summary': {
                    key: result[key] for key in ('dataset_count', 'physical_threshold_validity_exact_field_checks',
                    'selected_event_mask_exact_checks', 'candidate_source_geometry_and_circle_checks',
                    'witness_actual_three_hour_edges_checked', 'unknown_positions_preserved')}}
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('--manifest', required=True)
    parser.add_argument('--write', action='store_true'); args = parser.parse_args()
    print(json.dumps(audit(args.manifest, write=args.write), ensure_ascii=False, indent=2, allow_nan=False))

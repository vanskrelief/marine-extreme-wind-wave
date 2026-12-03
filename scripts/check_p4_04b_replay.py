"""Independently check inherited payloads and all-grid new replay diagnostics."""
from pathlib import Path
import json
import hashlib
from datetime import datetime, timezone

import numpy as np
import xarray as xr

from scripts.check_vis_diagnostics import load_reference_sources, validate_diagnostics, independent_area, utc
from src.member_c.association_view import replay_snapshot
from src.member_c.verification_reader import MODE
from src.member_c.vis_reader import VisData
from src.member_b.stage3_handoff_reader import safe_path, digest, read_json

ROOT = Path(__file__).resolve().parents[1]


def check_verification(context, frozen):
    proof = context['p4_04b']['verification']
    if 'verification' not in frozen:
        assert proof['status'] == 'not_published'
        return
    assert proof == frozen['verification'] and proof['status'] == 'available_at_publication'
    documents = {}
    for name, reference in proof['evidence'].items():
        path = safe_path(ROOT, reference['path'])
        assert digest(path) == reference['sha256']
        documents[name] = read_json(path)
    cycle = context['cycle_id']
    manifest, validation, metrics = (documents[name] for name in ('manifest', 'validation', 'metrics'))
    assert manifest['run_id'] == validation['run_id'] == proof['run_id']
    assert validation['manifest_sha256'] == proof['evidence']['manifest']['sha256']
    assert validation['status'] == 'passed' and validation['mode'] == MODE
    assert manifest['identity']['forecast_files'][cycle]['sha256'] == context['source_files']['published_event_masks']['sha256']
    assert manifest['files']['metrics.json'] == proof['evidence']['metrics']['sha256']
    assert metrics['independent_process_count'] == 0 and metrics['event_scores_generated'] is False
    index = int(proof['evidence']['metrics']['json_pointer'].split('/')[-1])
    assert metrics['cycles'][index]['cycle_id'] == cycle and len(metrics['cycles'][index]['rows']) == 58
    assert any(row['cycle_id'] == cycle and row['metric_rows_verified'] == 58
               for row in validation['comparisons'])
    association = replay_snapshot(context, next(iter(context['event_identity_mapping'])))
    assert association['status'] == 'available', association
    assert association['sources']['forecast_run_id'] == context['source_run_id']


def check(entry):
    data = VisData(entry)
    path = data._manifest_path
    manifest = read_json(path)
    ext = manifest['identity']['extension']
    frozen_path = safe_path(ROOT, ext['frozen_inputs']['path'])
    assert digest(frozen_path) == ext['frozen_inputs']['sha256']
    frozen = read_json(frozen_path)
    parent_ref = ext['parent_vis']
    parent_path = safe_path(ROOT, parent_ref['manifest_path'])
    assert digest(parent_path) == parent_ref['manifest_sha256']
    validation_path = safe_path(ROOT, parent_ref['validation']['path'])
    assert digest(validation_path) == parent_ref['validation']['sha256']
    validation = read_json(validation_path)
    assert validation['status'] == 'passed' and validation['manifest_sha256'] == parent_ref['manifest_sha256']
    parent = VisData(parent_path, expected_manifest_sha256=parent_ref['manifest_sha256'])
    old = read_json(parent_path)
    expected = set(old['contexts']) | {'forecast-'+cycle for cycle in ext['new_cycles']}
    assert set(manifest['contexts']) == expected
    assert {p.relative_to(path.parent).as_posix() for p in path.parent.rglob('*') if p.is_file()} == set(manifest['files']) | {'manifest.json'}
    for key, checksum in manifest['files'].items():
        assert digest(safe_path(path.parent, key)) == checksum
    for source in manifest['identity']['sources']:
        assert digest(safe_path(ROOT, source['path'])) == source['sha256']
    inherited = []
    for cid, info in old['contexts'].items():
        before = parent.context(cid)
        after = data.context(cid)
        for context in (before, after):
            context.pop('dataset_version')
            context.pop('manifest_sha256')
        assert before == after, 'Inherited context changed: '+cid
        prefix = info['path']+'/'
        for key, checksum in old['files'].items():
            if not key.startswith(prefix) or key.endswith('/context.json'):
                continue
            target = safe_path(path.parent, key)
            source = safe_path(parent_path.parent, key)
            if key.endswith('.nc'):
                with xr.open_dataset(source, engine='h5netcdf') as a, xr.open_dataset(target, engine='h5netcdf') as b:
                    a, b = a.load(), b.load()
                    a.attrs.pop('dataset_version', None)
                    b.attrs.pop('dataset_version', None)
                    xr.testing.assert_identical(a, b)
            else:
                assert digest(target) == checksum, 'Inherited payload changed: '+key
        inherited.append(cid)
    checked, source_hashes = [], {}
    for cycle in ext['new_cycles']:
        cid = 'forecast-'+cycle
        context = data.context(cid)
        assert context['source_run_id'] == ext['forecast_source']['run_id']
        assert context['p4_04b']['forecast_manifest_sha256'] == ext['forecast_source']['manifest_sha256']
        source = load_reference_sources(context, ROOT.resolve(), source_hashes)
        bundle = data._load(cid)
        result = {'frames': bundle['frames'], 'membership': bundle['membership'],
                  'points': bundle['json']['point_statistics.json'],
                  'regional_series': bundle['json']['regional_series.json'], 'summary': bundle['json']['summary.json']}
        stats = validate_diagnostics(source['ds'], source['masks'], result, cell_area_km2=independent_area(source['ds']))
        assert stats['frame_count'] == 25 and stats['event_count'] > 0
        init = np.datetime64(context['init_time'].removesuffix('Z'), 'ns')
        np.testing.assert_array_equal(bundle['frames'].valid_time.values, init+np.arange(0,73,3).astype('timedelta64[h]'))
        assert {row['event_id'] for row in bundle['json']['events.json']} == set(source['masks'])
        normalized = {row['event_id']: row for row in bundle['json']['events.json']}
        for family, rows in source['event_groups'].items():
            assert normalized[family]['source_events'] == rows
        check_verification(context, frozen)
        checked.append({'context_id': cid, **stats})
    assert len(data.summary('forecast-2026110200')['events']) == 0
    return {'status': 'passed', 'run_id': data.run_id, 'manifest_sha256': digest(path),
            'context_count': len(expected), 'checked_at_utc': datetime.now(timezone.utc).isoformat(),
            'inherited_contexts_compared': inherited, 'new_contexts_independently_checked': checked,
            'source_files_checked': len(source_hashes), 'independent_scoring_enabled': False,
            'validation_implementation_sha256': digest(Path(__file__))}

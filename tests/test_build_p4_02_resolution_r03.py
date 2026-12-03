from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts.build_p4_02_resolution_r03 import (
    GAEMI_C002, NAN_C004, POINT, WAVE, POINTER, SCHEMA,
    _json_bytes, _validate_reference_source, _write_release,
    make_reference_catalog, verify_release,
)
from src.member_b.stage3_handoff_reader import canonical_id
from src.member_d.reference_labels_v1 import FIELDS, task_fingerprint, validate_human_labels


def example_sources():
    keys = [NAN_C004, GAEMI_C002, POINT, WAVE, 'REF-MATCH', 'REF-UNKNOWN', 'REF-OLD', 'REF-ACCEPT-UNKNOWN']
    parents, labels, supplements, revised, members = [], [], [], [], []
    for i, key in enumerate(keys):
        control = key.startswith('CTRL-')
        supported = key not in (NAN_C004, 'REF-UNKNOWN', 'REF-ACCEPT-UNKNOWN') and not control
        task = {'task_id': key, 'catalog_id': None if control else key[4:],
                'control_id': key[5:] if control else None,
                'task_kind': 'development_diagnostic_control' if control else 'historical_catalog_reference',
                'evaluation_group_id': None if control else 'GROUP-' + str(i),
                'split_role': 'development_diagnostic' if control else 'development',
                'original_role': 'development', 'boundary_flags': [],
                'allowed_reference_scopes': ['observed_window'], 'full_event_reference_available': False,
                'observed_window': {'start_utc': '2022-09-01T00:00:00Z', 'end_utc': '2022-09-01T06:00:00Z'},
                'machine_proposal': {'typhoon_association': {'case_id': 'CASE', 'association_status':
                    'single_candidate_support' if supported else 'unknown', 'supported_storm_ids': ['202214'] if supported else []}}}
        task['task_fingerprint'] = task_fingerprint(task)
        parents.append(task)
        if not control:
            members.append({'catalog_id': task['catalog_id'], 'event_id': task['catalog_id'], 'chain': 'historical',
                            'evaluation_group_id': task['evaluation_group_id'], 'split_role': task['split_role']})
        decision = 'accept_observed_window' if key == 'REF-OLD' else 'needs_revision'
        raw = {'task_id': key, 'task_fingerprint': task['task_fingerprint'], 'actor_type': 'human',
               'reviewer': 'test reviewer', 'reviewed_at_utc': '2026-10-22T00:00:00Z',
               'decision': decision, 'reference_scope': 'observed_window', 'notes': 'original human text',
               'field_decisions': {field: 'accept' if decision.startswith('accept') else 'needs_revision' for field in FIELDS}}
        labels.append(raw)
        if key == 'REF-OLD':
            continue
        new_task = deepcopy(task)
        new_task['source_task_fingerprint'] = task['task_fingerprint']
        new_task['field_applicability'] = {field: True for field in FIELDS}
        if control:
            new_task['field_applicability']['typhoon_support'] = False
        if key == POINT:
            new_task['field_applicability']['footprint'] = False
        new_task['task_fingerprint'] = task_fingerprint(new_task)
        supplements.append(new_task)
        new_label = deepcopy(raw)
        new_label['task_fingerprint'] = new_task['task_fingerprint']
        new_label['source_task_fingerprint'] = task['task_fingerprint']
        new_label['field_decisions'] = {field: 'accept' if value else 'not_applicable'
                                        for field, value in new_task['field_applicability'].items()}
        if key in ('REF-MATCH', 'REF-UNKNOWN'):
            new_label['field_decisions']['typhoon_support'] = 'needs_revision'
        if key in (GAEMI_C002, POINT, WAVE):
            new_label['field_decisions']['timing'] = 'needs_revision'
        if key == WAVE:
            new_label['field_decisions']['event_type'] = 'insufficient_data'
            new_label['field_decisions']['footprint'] = 'needs_revision'
        if key in (NAN_C004, 'REF-ACCEPT-UNKNOWN'):
            new_label['decision'] = 'accept_observed_window'
        revised.append(new_label)
    audit = {'records': [
        {'task_id': 'REF-MATCH', 'disposition': 'positive_object_matches_machine_but_human_revision_retained'},
        {'task_id': 'REF-UNKNOWN', 'disposition': 'missing_or_insufficient_track_evidence_human_revision_retained'}],
        'spatial_proximity_user_clarification': {'task_id': NAN_C004,
            'source': 'direct_user_message_in_current_chat', 'statement': 'only spatial proximity',
            'interpretation': 'spatial_proximity_only_not_confirmation_of_three_consecutive_supported_nodes',
            'maximum_supported_nodes': 2, 'frozen_rule_minimum_nodes': 3}}
    blobs = {'sources/round1_human_labels.json': _json_bytes(labels), 'sources/round2_human_labels.json': _json_bytes(revised)}
    label_refs = {str(i): {'path': f'sources/round{i}_human_labels.json',
                          'sha256': hashlib.sha256(blobs[f'sources/round{i}_human_labels.json']).hexdigest()} for i in (1, 2)}
    return parents, labels, supplements, revised, {'members': members}, audit, blobs, label_refs


def make_fixture_catalog():
    pt, pl, st, sl, groups, audit, blobs, refs = example_sources()
    result = make_reference_catalog(pt, pl, st, sl, groups, audit, {'records': []},
                                    {'candidates': []}, {'cases': []}, label_refs=refs)
    return result, blobs, refs


def fixture_release(root):
    catalog, blobs, refs = make_fixture_catalog()
    identity = {'schema_version': SCHEMA, 'snapshots': list(refs.values()), 'implementation': []}
    summary = {'reference_summary': catalog['summary'], 'formal_case_closed': False, 'independent_scoring_enabled': False}
    blobs.update({'reference_catalog.json': _json_bytes(catalog), 'summary.json': _json_bytes(summary),
                  'inputs.json': _json_bytes({'external_refs_are_provenance_only': True}),
                  'sources/index.json': _json_bytes(list(refs.values())), 'README.md': b'Program proposals, not human adjudication.'})
    return _write_release(root, identity, blobs, update_pointer=True), identity, blobs


class ReferenceResolutionTests(unittest.TestCase):
    def test_latest_raw_opinions_typed_clarification_and_na_remain_distinct(self):
        result, _, _ = make_fixture_catalog()
        rows = {row['task_id']: row for row in result['records']}
        nan = rows[NAN_C004]
        self.assertEqual(nan['raw_latest_human']['label']['decision'], 'accept_observed_window')
        self.assertEqual(nan['latest_human_field_decisions']['typhoon_support'], 'accept')
        self.assertFalse(nan['program_disposition']['continuous_support_confirmed'])
        self.assertEqual(nan['program_disposition']['continuous_support_review']['status'], 'typed_spatial_proximity_only')
        self.assertEqual(rows['REF-OLD']['raw_latest_human']['round'], 1)
        self.assertEqual(rows[POINT]['raw_latest_human']['round'], 2)
        self.assertEqual(rows[POINT]['latest_human_field_decisions']['footprint'], 'not_applicable')
        self.assertEqual(rows[WAVE]['program_disposition']['continuous_support_review']['status'], 'not_applicable')
        self.assertEqual(rows['REF-ACCEPT-UNKNOWN']['program_disposition']['continuous_support_review']['status'],
                         'human_accept_but_program_support_not_established')
        self.assertIsNone(rows['REF-ACCEPT-UNKNOWN']['program_disposition']['continuous_support_confirmed'])
        self.assertTrue(all(not row['independent_scoring'] and not row['full_event'] for row in rows.values()))

    def test_program_matches_does_not_resolve_revision_or_unknown_and_controls(self):
        catalog, _, _ = make_fixture_catalog()
        rows = {row['task_id']: row for row in catalog['records']}
        self.assertEqual(rows['REF-MATCH']['window_reference_status'], 'needs_revision')
        self.assertIn('supported_object_matches_program_human_revision_retained', rows['REF-MATCH']['program_disposition']['tags'])
        self.assertEqual(rows['REF-UNKNOWN']['program_disposition']['continuous_support_review']['status'], 'human_revision_retained_evidence_unknown')
        self.assertTrue(rows[GAEMI_C002]['program_disposition']['identity_sensitive'])
        self.assertEqual(rows[WAVE]['program_disposition']['disposition'], 'candidate_not_single_event')
        self.assertEqual(rows[POINT]['program_disposition']['disposition'], 'fixed_point_wind_only_condition_not_storm_lifetime')

    def test_changed_task_fingerprint_and_mixed_supplement_binding_rejected(self):
        pt, pl, st, sl, groups, audit, _, refs = example_sources()
        validation = validate_human_labels(pt, pl)
        self.assertFalse(validation['rejected'])
        _validate_reference_source(pt, pl, validation)
        pt[0]['observed_window']['end_utc'] = '2022-09-02T00:00:00Z'
        with self.assertRaisesRegex(ValueError, 'fingerprint'):
            _validate_reference_source(pt, pl, validation)
        pt, pl, st, sl, groups, audit, _, refs = example_sources()
        st[0]['source_task_fingerprint'] = 'wrong-source'
        with self.assertRaisesRegex(ValueError, 'fingerprints'):
            make_reference_catalog(pt, pl, st, sl, groups, audit, {}, {}, {}, label_refs=refs)

    def test_release_verifies_pointer_and_snapshots_without_live_source_dependency(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            final, identity, blobs = fixture_release(root)
            self.assertEqual(final.name, canonical_id(identity))
            check = verify_release(root / POINTER, root=root)
            self.assertEqual(check['reference_count'], 8)
            (root / 'unrelated_live_code.py').write_text('changed later', encoding='utf-8')
            self.assertEqual(verify_release(final / 'manifest.json', root=root)['status'], 'passed')
            same = _write_release(root, identity, blobs, update_pointer=False)
            self.assertEqual(same, final)

    def test_tampered_payload_pointer_canonical_identity_and_extra_file_rejected(self):
        for kind in ('payload', 'pointer', 'identity', 'unlisted'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                final, _, _ = fixture_release(root)
                if kind == 'payload':
                    (final / 'reference_catalog.json').write_bytes(b'{}')
                elif kind == 'pointer':
                    pointer = json.loads((root / POINTER).read_text())
                    pointer['run_id'] = 'mixed-version'
                    (root / POINTER).write_bytes(_json_bytes(pointer))
                elif kind == 'identity':
                    manifest = json.loads((final / 'manifest.json').read_text())
                    manifest['identity']['new_policy'] = 'silently-change'
                    (final / 'manifest.json').write_bytes(_json_bytes(manifest))
                else:
                    (final / 'unlisted.txt').write_text('unexpected', encoding='utf-8')
                with self.assertRaises(ValueError):
                    verify_release(root / POINTER if kind == 'pointer' else final / 'manifest.json', root=root)


if __name__ == '__main__':
    unittest.main()

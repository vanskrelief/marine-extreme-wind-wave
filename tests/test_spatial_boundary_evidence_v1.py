"""新空间证据必须保留原意见、实际多对多映射和不可变来源，不授予人工结论。"""
from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.member_d import spatial_boundary_evidence_v1 as evidence


def mapping(before, after, targets):
    rows, pairs = [], []
    for key in before:
        selected = targets[key]
        kept = 10 if selected else 0
        for target in selected:
            pairs.append({'before_event_id': key, 'after_event_id': target, 'shared_cell_times': kept//len(selected)})
        rows.append({'before_event_id': key, 'before_cell_times': 10, 'matched_after_event_ids': selected,
            'retained_before_cell_times': kept, 'lost_before_cell_times': 10-kept, 'retained_fraction': kept/10,
            'before_metrics': {}, 'after_metrics': []})
    return {'event_mapping': {'rows': rows, 'pairs': pairs, 'summary': {
        'before_event_record_count': len(before), 'after_unique_family_count': len(after)}}}


def fixture():
    cases, catalog, records = [], [], []
    for case, count in evidence.CASES.items():
        ids = {name: [f'{case}-C{i+1}' for i in range(count)] for name in ('A', 'B', 'C')}
        if count == 5:
            ids['B'] = [f'B{i}' for i in range(1, 7)]
            ids['C'] = [f'C{i}' for i in range(1, 5)]
            targets_ab = dict(zip(ids['A'], [['B1'], [], ['B2', 'B3'], ['B4'], ['B4']]))
            targets_bc = dict(zip(ids['B'], [['C1'], ['C2'], ['C2'], ['C2'], [], ['C3']]))
        else:
            targets_ab = {key: [key] for key in ids['A']}
            targets_bc = {key: [key] for key in ids['B']}
        arms = {name: {'source_run_id': case+'-'+name, 'manifest_ref': {
            'path': f'outputs/{case}/{name}/manifest.json', 'sha256': hashlib.sha256((case+name).encode()).hexdigest()},
            'events': [{'event_id': key} for key in keys]} for name, keys in ids.items()}
        cases.append({'case_id': case, 'role': 'development', 'arms': arms,
            'fixed_original_time_window_utc': ['2022-09-01T00:00:00Z', '2022-09-02T00:00:00Z'],
            'A_to_B': mapping(ids['A'], ids['B'], targets_ab), 'B_to_C': mapping(ids['B'], ids['C'], targets_bc),
            'B_C_old_domain_controls': {'joint_core': {'flip_count': 0}}})
        for key in ids['A']:
            catalog_id = 'CAT-'+key
            catalog.append({'catalog_id': catalog_id, 'canonical_case_id': case,
                'canonical_source_event_id': key, 'canonical_source_run_id': arms['A']['source_run_id'],
                'spatial_boundary_touched': not (case == 'MUIFA202212' and key.endswith('C1'))})
            records.append({'task_id': 'REF-'+catalog_id, 'catalog_id': catalog_id,
                'observed_window': {'start_utc': '2022-09-01T00:00:00Z'},
                'raw_latest_human': {'reviewed_task_fingerprint': 'original-'+key, 'round': 2,
                    'label': {'decision': 'needs_revision', 'notes': '人工意见不能因程序支持而改写'}},
                'dependency_metadata': {'evaluation_group_id': case}, 'evaluation_group_id': case, 'split_role': 'development'})
    for i in range(28):
        row = deepcopy(records[0]); row.update(task_id=f'OTHER-{i}', catalog_id=f'OTHER-{i}'); records.append(row)
        catalog.append({'catalog_id': f'OTHER-{i}', 'canonical_case_id': 'OTHER',
                        'spatial_boundary_touched': i < 24})
    for i in range(2):
        row = deepcopy(records[0]); row.update(task_id=f'CONTROL-{i}', catalog_id=None); records.append(row)
    report = {'case_results': cases, **{key: False for key in evidence.FALSE_FLAGS}}
    return report, {'events': catalog}, {'records': records}


class SpatialReviewTests(unittest.TestCase):
    def build(self, values=None, **kwargs):
        values = fixture() if values is None else values
        return evidence.make_review_items(*values, controlled_ref={'path': 'controlled/manifest.json', 'sha256': 'a'*64},
            audit_ref={'path': 'audit/audit.json', 'sha256': 'b'*64}, **kwargs)

    def test_actual_split_merge_unmatched_and_new_families_preserve_eight_and_raw38(self):
        values = fixture(); before = deepcopy(values)
        review = self.build(values)
        self.assertEqual(values, before)
        self.assertEqual(len(review['items']), 8)
        first_case = {x['evidence']['catalog_id']: x for x in review['items'] if x['evidence']['base_case_id'] == 'MUIFA202212'}
        unmatched = first_case['CAT-MUIFA202212-C2']['evidence']
        self.assertEqual(unmatched['arms']['B'], [])
        self.assertEqual(unmatched['arms']['C'], [])
        split = first_case['CAT-MUIFA202212-C3']['evidence']
        self.assertEqual(len(split['arms']['B']), 2)
        self.assertEqual(len(split['arms']['C']), 1)
        self.assertEqual([x['source_event_id'] for x in review['new_families_without_previous_arm_overlap'][3]['events']], ['C4'])
        self.assertEqual(len(review['new_family_review_items']), 3)
        for item in review['new_family_review_items']:
            self.assertIsNone(item['original_task_id'])
            self.assertIsNone(item['original_reference_context'])
            self.assertIsNone(item['evaluation_group_id'])
            self.assertIsNone(item['new_human_label'])
            self.assertTrue(item['development_diagnostic_only'])
            self.assertFalse(item['independent_scoring_enabled'])
        new_c = next(x for x in review['new_family_review_items'] if x['evidence']['arm'] == 'C')
        self.assertEqual(new_c['evidence']['event']['source_event_id'], 'C4')
        for row in review['items']:
            self.assertIsNone(row['new_human_label'])
            self.assertEqual(row['original_raw_latest_human']['label']['decision'], 'needs_revision')
            self.assertFalse(row['human_reference_transferred'])
            self.assertFalse(row['independent_scoring_enabled'])
            self.assertFalse(row['full_event_reference_available'])

    def test_fingerprint_binds_run_sha_and_mapping_not_numeric_suffix(self):
        values = fixture()
        before = self.build(values)['items']
        values[0]['case_results'][0]['arms']['C']['manifest_ref']['sha256'] = 'f'*64
        after = self.build(values)['items']
        left = next(x for x in before if x['evidence']['catalog_id'] == 'CAT-MUIFA202212-C1')
        right = next(x for x in after if x['evidence']['catalog_id'] == 'CAT-MUIFA202212-C1')
        self.assertNotEqual(left['evidence_fingerprint'], right['evidence_fingerprint'])
        self.assertNotEqual(left['evidence']['arms']['A'][0]['qualified_event_id'], left['evidence']['arms']['C'][0]['qualified_event_id'])

    def test_missing_duplicate_cases_or_false_mapping_accounting_rejected(self):
        for mode in ('missing', 'duplicate', 'count', 'pair', 'A_run'):
            values = fixture(); report = values[0]
            if mode == 'missing': report['case_results'].pop()
            elif mode == 'duplicate': report['case_results'][1] = deepcopy(report['case_results'][0])
            elif mode == 'count': report['case_results'][0]['A_to_B']['event_mapping']['rows'][0]['retained_before_cell_times'] = 0
            elif mode == 'pair': report['case_results'][0]['A_to_B']['event_mapping']['pairs'].pop()
            else: report['case_results'][0]['arms']['A']['source_run_id'] = 'other'
            with self.subTest(mode=mode), self.assertRaises(ValueError): self.build(values)

    def test_complete_count_does_not_hide_unverified_annual_or_mother(self):
        value = {'status': 'complete', 'verified_count': 48, 'request_count': 48, 'finished_utc': '2026-10-25T00:00:00Z',
            'records': [{'target': f'raw/{i}.nc', 'purpose': 'temporal_boundary_X' if i < 4 else 'spatial_buffer',
                         'status': 'verified', 'sha256': 'a'*64} for i in range(48)]}
        self.assertEqual(evidence.validate_download_snapshot(value)['spatial_verified'], 44)
        bad = deepcopy(value); bad['records'][0]['status'] = 'blocked'
        with self.assertRaises(ValueError): evidence.validate_download_snapshot(bad)
        bad = deepcopy(value); bad['batch_summary'] = {'mothers': [{'kind': 'wind', 'status': 'verified'}, {'kind': 'wave', 'status': 'blocked'}]}
        with self.assertRaises(ValueError): evidence.validate_download_snapshot(bad)

    def test_optional_association_is_run_bound_and_changes_the_review_fingerprint(self):
        values = fixture(); report = values[0]
        controlled, audit = {'path': 'controlled/manifest.json', 'sha256': 'a'*64}, {'path': 'audit/audit.json', 'sha256': 'b'*64}
        identity = {'controlled_manifest_ref': controlled, 'independent_audit_ref': audit,
                    'policy_ref': {'path': 'policy.json', 'sha256': 'c'*64}}
        association = {'schema_version': 'p4-spatial-association-v1.0', 'status': 'complete',
            **identity, 'identity': identity, 'run_id': evidence.canonical_id(identity), 'case_results': [],
            **{key: False for key in ('human_reference_transferred', 'physical_causal_attribution', 'independent_scoring_enabled', 'full_lifetime_verified')}}
        for case in report['case_results']:
            arms = {}
            for name, arm in case['arms'].items():
                mappings = [{'source_event_id': x['event_id'], 'association_event_id': 'SPA-'+name+x['event_id']} for x in arm['events']]
                arms[name] = {'source_run_manifest_ref': arm['manifest_ref'], 'source_run_id': arm['source_run_id'],
                    'source_event_mapping': mappings, 'candidate_storm_ids': ['TY'], 'result': {
                        'events': [{'event_id': x['association_event_id'], 'supported_storm_ids': ['TY']} for x in mappings],
                        'links': [{'event_id': x['association_event_id'], 'storm_id': 'TY'} for x in mappings]}}
            association['case_results'].append({'base_case_id': case['case_id'], 'arms': arms})
        evidence._validate_association(association, controlled, audit, report)
        original = self.build(values)
        with_overlay = self.build(values, association=association, association_ref={'path': 'overlay.json', 'sha256': 'd'*64})
        self.assertNotEqual(original['items'][0]['evidence_fingerprint'], with_overlay['items'][0]['evidence_fingerprint'])
        self.assertEqual(with_overlay['items'][0]['evidence']['association']['A']['events'][0]['supported_storm_ids'], ['TY'])
        bad = deepcopy(association); bad['case_results'][0]['arms']['C']['source_run_id'] = 'other'
        with self.assertRaisesRegex(ValueError, 'another run'): evidence._validate_association(bad, controlled, audit, report)


class ClosureAndReleaseTests(unittest.TestCase):
    def test_only_named_historical_active_observation_is_not_a_current_pointer_gate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); (root/'config').mkdir(); pointer = root/'config/forecast_active_source.json'
            pointer.write_bytes(b'current active selection\n'); original = pointer.read_bytes()
            folder = root/'outputs/frozen'; folder.mkdir(parents=True)
            selected = folder/'manifest.json'; selected.write_bytes(evidence.json_bytes({'files': {'historical_raw.nc': 'b'*64}}))
            audit = root/'outputs/source_audit.json'
            audit.write_bytes(evidence.json_bytes({'audit_schema_version': 'p4-01-source-audit-v1',
                'audited_at_utc': '2026-10-21T00:00:00Z', 'active_source': {
                    'active_pointer_ref': {'path': 'config/forecast_active_source.json', 'sha256': 'a'*64},
                    'source_manifest_ref': evidence.ref(root, selected)}}))
            sources, _ = evidence.collect_source_closure(root, [evidence.ref(root, audit)])
            self.assertNotIn('config/forecast_active_source.json', [row['path'] for row in sources['external_source_refs']])
            self.assertIn(evidence.ref(root, selected), sources['external_source_refs'])
            self.assertFalse(sources['historical_observations'][0]['current_pointer_match_asserted'])
            self.assertFalse(sources['historical_selected_manifest_contexts'][0]['manifest_payloads_and_raw_scientific_QC_revalidated'])
            self.assertEqual(pointer.read_bytes(), original)
            # The same manifest used as an ordinary scientific input still needs its payloads.
            with self.assertRaisesRegex(ValueError, 'manifest payload changed'):
                evidence.collect_source_closure(root, [evidence.ref(root, selected)])
            # A historical edge cannot suppress a separate actual source edge in the same scan.
            with self.assertRaisesRegex(ValueError, 'manifest payload changed'):
                evidence.collect_source_closure(root, [evidence.ref(root, audit), evidence.ref(root, selected)])
            selected.unlink()
            with self.assertRaisesRegex(ValueError, 'missing exact source'): evidence.collect_source_closure(root, [evidence.ref(root, audit)])
            ordinary = root/'outputs/ordinary.json'; ordinary.write_bytes(evidence.json_bytes({
                'source_ref': {'path': 'config/forecast_active_source.json', 'sha256': 'a'*64}}))
            with self.assertRaisesRegex(ValueError, 'missing exact source'): evidence.collect_source_closure(root, [evidence.ref(root, ordinary)])

    def test_relative_snapshot_paths_use_the_referenced_release_owner(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first, second = root/'outputs/first', root/'outputs/second'
            first.mkdir(parents=True); (second/'verification_snapshots').mkdir(parents=True)
            snapshot = second/'verification_snapshots/source.json'; snapshot.write_bytes(b'{}\n')
            report = second/'report.json'; report.write_bytes(evidence.json_bytes({'source_ref': {
                'path': 'verification_snapshots/source.json', 'sha256': evidence.digest(snapshot)}}))
            index = first/'index.json'; index.write_bytes(evidence.json_bytes({'report_ref': evidence.ref(root, report)}))
            manifest = first/'manifest.json'; manifest.write_bytes(evidence.json_bytes({'files': {'index.json': evidence.digest(index)}}))
            sources, _ = evidence.collect_source_closure(root, [evidence.ref(root, manifest)])
            self.assertIn(evidence.ref(root, snapshot), sources['external_source_refs'])

    def test_old_parent_context_checks_all_payload_bytes_without_claiming_upstream_revalidation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); folder = root/'outputs/parent'; folder.mkdir(parents=True)
            document = folder/'old_reference.json'
            document.write_bytes(evidence.json_bytes({'source_ref': {'path': 'unrelated_old_raw.nc', 'sha256': 'a'*64}}))
            archive = folder/'implementation/src/frozen.py'; archive.parent.mkdir(parents=True)
            archive.write_bytes(b'old code used by the source run\n')
            manifest = folder/'manifest.json'
            manifest.write_bytes(evidence.json_bytes({'files': {'old_reference.json': evidence.digest(document),
                'implementation/src/frozen.py': evidence.digest(archive)}}))
            parent_ref = evidence.ref(root, manifest)
            sources, _ = evidence.collect_source_closure(root, [], historical_parent_refs=[parent_ref])
            context = sources['historical_parent_contexts'][0]
            self.assertTrue(context['immutable_manifest_and_payload_bytes_verified'])
            self.assertFalse(context['transitive_historical_raw_sources_revalidated'])
            self.assertIn(evidence.ref(root, document), sources['external_source_refs'])
            # Actual source runs can bind an old implementation already verified in a parent.
            sources, payloads = evidence.collect_source_closure(root,
                [{'path': 'src/frozen.py', 'sha256': evidence.digest(archive)}], historical_parent_refs=[parent_ref])
            self.assertIn(archive.read_bytes(), payloads.values())
            self.assertEqual(sources['implementation_bindings'][0]['logical_source_ref']['path'], 'src/frozen.py')
            # The same payload reached by a current scientific edge is still fully expanded.
            with self.assertRaisesRegex(ValueError, 'missing exact source'):
                evidence.collect_source_closure(root, [evidence.ref(root, document)], historical_parent_refs=[parent_ref])
            document.write_bytes(b'changed old human evidence\n')
            with self.assertRaisesRegex(ValueError, 'historical parent payload changed'):
                evidence.collect_source_closure(root, [], historical_parent_refs=[parent_ref])

    def test_closure_expands_manifest_and_archives_exact_old_code_without_binding_live_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); folder = root/'outputs/old'; (folder/'implementation/src').mkdir(parents=True)
            archive = folder/'implementation/src/frozen.py'; archive.write_bytes(b'old implementation\n')
            physical = root/'data.nc'; physical.write_bytes(b'physical')
            document = {'sources': [{'path': 'src/frozen.py', 'sha256': evidence.digest(archive)}, evidence.ref(root, physical)]}
            labels = folder/'sources/labels.json'; labels.parent.mkdir(); labels.write_bytes(b'[]\n')
            document['relative_labels'] = {'path': 'sources/labels.json', 'sha256': evidence.digest(labels)}
            (folder/'record.json').write_bytes(evidence.json_bytes(document))
            files = {p.relative_to(folder).as_posix(): evidence.digest(p) for p in folder.rglob('*') if p.is_file()}
            files['record.json'] = {'sha256': files['record.json'], 'size_bytes': (folder/'record.json').stat().st_size}
            (folder/'manifest.json').write_bytes(evidence.json_bytes({'files': files}))
            live = root/'src/frozen.py'; live.parent.mkdir(); live.write_bytes(b'new implementation\n')
            sources, payloads = evidence.collect_source_closure(root, [evidence.ref(root, folder/'record.json'), evidence.ref(root, folder/'manifest.json')])
            self.assertNotIn('src/frozen.py', [x['path'] for x in sources['external_source_refs']])
            self.assertEqual(len(sources['implementation_bindings']), 1)
            self.assertIn(b'old implementation\n', payloads.values())
            self.assertIn(evidence.ref(root, labels), sources['external_source_refs'])
            physical.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                evidence.collect_source_closure(root, [evidence.ref(root, folder/'manifest.json')])

    def test_reader_rejects_missing_inventory_and_modified_human_payload_before_semantic_loading(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); folder = root/'outputs/release'; folder.mkdir(parents=True)
            (folder/'review_items.json').write_bytes(b'{}\n')
            files = {'review_items.json': evidence.digest(folder/'review_items.json')}
            identity = {'payload_sha256': files}
            (folder/'manifest.json').write_bytes(evidence.json_bytes({'schema_version': evidence.SCHEMA,
                'status': 'complete', 'run_id': evidence.canonical_id(identity), 'identity': identity, 'files': files}))
            with self.assertRaisesRegex(ValueError, 'missing'): evidence.verify_release(folder/'manifest.json', root=root)
            (folder/'review_items.json').write_bytes(b'{"new_human_label":"accept"}\n')
            with self.assertRaises(ValueError): evidence.verify_release(folder/'manifest.json', root=root)

    def test_audit_requires_same_manifest_and_published_implementation(self):
        report, _, _ = fixture()
        audit = {'schema_version': 'p4-independent-spatial-controls-audit-v1.0', 'status': 'passed',
            'manifest_ref': {'path': 'controlled/manifest.json', 'sha256': 'a'*64},
            'archived_implementation_refs': [{'path': 'archive.py', 'sha256': 'c'*64}],
            'downloads_called': False, 'builder_or_detector_called': False, 'active_pointer_modified': False,
            'human_reference_or_scoring_granted': False, 'case_results': []}
        for case in report['case_results']:
            audit['case_results'].append({'case_id': case['case_id'],
                'B_C_exact_dtype_values_NaN_validity_P95_P99_core': True, 'fixed_original_time_window_verified': True,
                'arm_event_count': {name: len(arm['events']) for name, arm in case['arms'].items()},
                **{name: {'mapping': case[name]['event_mapping']} for name in ('A_to_B', 'B_to_C')}})
        audit['audit_run_id'] = evidence.canonical_id(audit)
        evidence._validate_audit(audit, audit['manifest_ref'], report)
        with self.assertRaisesRegex(ValueError, 'bound'):
            evidence._validate_audit(audit, {'path': 'other', 'sha256': 'f'*64}, report)
        bad = deepcopy(audit); bad.pop('archived_implementation_refs'); bad.pop('audit_run_id'); bad['audit_run_id'] = evidence.canonical_id(bad)
        with self.assertRaisesRegex(ValueError, 'published'): evidence._validate_audit(bad, audit['manifest_ref'], report)

    def test_build_and_verify_roundtrip_rejects_rehashed_closure_and_human_context_changes(self):
        from src.member_b import spatial_controlled_diagnostic_v1 as controlled
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); report, catalog, context = fixture()
            def write(name, value):
                path = root/name; path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(value if isinstance(value, bytes) else evidence.json_bytes(value)); return path
            for case in report['case_results']:
                for name, arm in case['arms'].items():
                    path = write(arm['manifest_ref']['path'], {'files': {}})
                    arm['manifest_ref'] = evidence.ref(root, path)
            choice = write('config/choice.json', {'actor_type': 'human'})
            protocol = write('config/protocol.json', {'user_choice_ref': evidence.ref(root, choice)})
            cat = write('catalog.json', catalog)
            controlled_identity = {'protocol_ref': evidence.ref(root, protocol), 'user_choice_ref': evidence.ref(root, choice)}
            report.update(status='complete_controlled_diagnostic', run_id=evidence.canonical_id(controlled_identity))
            report_path = write('outputs/controlled/report.json', report)
            cm = write('outputs/controlled/manifest.json', {'schema_version': controlled.SCHEMA, 'status': 'complete',
                'identity': controlled_identity, 'run_id': evidence.canonical_id(controlled_identity),
                'files': {'report.json': evidence.digest(report_path)}})
            archive = write('outputs/audit/audit_implementation/source.py', b'frozen audit\n')
            audit = {'schema_version': 'p4-independent-spatial-controls-audit-v1.0', 'status': 'passed',
                'manifest_ref': evidence.ref(root, cm), 'archived_implementation_refs': [evidence.ref(root, archive)],
                **{key: False for key in ('downloads_called', 'builder_or_detector_called', 'active_pointer_modified', 'human_reference_or_scoring_granted')},
                'case_results': [{'case_id': case['case_id'], 'B_C_exact_dtype_values_NaN_validity_P95_P99_core': True,
                    'fixed_original_time_window_verified': True, 'arm_event_count': {name: len(arm['events']) for name, arm in case['arms'].items()},
                    **{name: {'mapping': case[name]['event_mapping']} for name in ('A_to_B', 'B_to_C')}} for case in report['case_results']]}
            audit['audit_run_id'] = evidence.canonical_id(audit)
            audit_path = write('outputs/audit/audit.json', audit)
            downloads = {'status': 'complete', 'request_count': 48, 'verified_count': 48, 'finished_utc': '2026-10-25T00:00:00Z', 'records': []}
            for i in range(48):
                physical = write(f'data/{i}.nc', str(i).encode())
                downloads['records'].append({'target': physical.relative_to(root).as_posix(), 'sha256': evidence.digest(physical),
                    'purpose': 'temporal_boundary_X' if i < 4 else 'spatial_buffer', 'status': 'verified'})
            snapshot = write('outputs/snapshot.json', downloads)
            parents, constants = {}, {}
            for name, (_, schema, _) in evidence.PARENTS.items():
                folder = root/'outputs/parents'/name; folder.mkdir(parents=True)
                files = {}
                if name == 'resolution':
                    p = write('outputs/parents/resolution/reference_catalog.json', context); files[p.name] = evidence.digest(p)
                ident = {'schema_version': schema, 'payload_sha256': files}
                rid = evidence.canonical_id(ident)
                parents[name] = write(f'outputs/parents/{name}/manifest.json', {'schema_version': schema, 'status': 'complete',
                    'identity': ident, 'run_id': rid, 'files': files})
                constants[name] = ('unused', schema, rid)
            for name in ('src/member_d/spatial_boundary_evidence_v1.py', 'src/member_b/stage3_handoff_reader.py'):
                write(name, (evidence.ROOT/name).read_bytes())
            with patch.object(evidence, 'PARENTS', constants), patch.object(controlled, 'verify_release'), \
                    patch.object(controlled, 'CATALOG', 'catalog.json'), patch.object(controlled, 'CATALOG_SHA256', evidence.digest(cat)), \
                    patch.object(controlled, 'PROTOCOL_SHA256', evidence.digest(protocol)):
                built = evidence.build_release(root=root, controlled_manifest=cm, independent_audit=audit_path,
                    download_snapshot=snapshot, parent_manifests=parents)
                path = root/built['manifest_ref']['path']; folder = path.parent
                self.assertEqual(evidence.verify_release(path, root=root)['review_item_count'], 8)
                self.assertFalse((root/'config/p4_evaluation_active.json').exists())
                original_manifest = path.read_bytes()
                summary_path = folder/'summary.json'; original_summary = summary_path.read_bytes()
                altered_summary = evidence.read(summary_path); altered_summary['new_pending_review_item_count'] = 99
                summary_path.write_bytes(evidence.json_bytes(altered_summary))
                changed = evidence.read(path); changed['files']['summary.json'] = evidence.digest(summary_path)
                changed['identity']['payload_sha256'] = changed['files']; changed['run_id'] = evidence.canonical_id(changed['identity'])
                path.write_bytes(evidence.json_bytes(changed))
                with self.assertRaisesRegex(ValueError, 'summary differs'): evidence.verify_release(path, root=root)
                summary_path.write_bytes(original_summary); path.write_bytes(original_manifest)
                source_path = folder/'sources.json'; original_sources = source_path.read_bytes()
                source_data = evidence.read(source_path); source_data['external_source_refs'] = []
                source_path.write_bytes(evidence.json_bytes(source_data))
                changed = evidence.read(path); changed['files']['sources.json'] = evidence.digest(source_path)
                changed['identity']['payload_sha256'] = changed['files']; changed['run_id'] = evidence.canonical_id(changed['identity'])
                path.write_bytes(evidence.json_bytes(changed))
                with self.assertRaisesRegex(ValueError, 'source closure'): evidence.verify_release(path, root=root)
                source_path.write_bytes(original_sources); path.write_bytes(original_manifest)
                context_path = folder/'reference_context.json'; altered = evidence.read(context_path)
                altered['records'][0]['raw_latest_human']['label']['decision'] = 'accept_observed_window'
                context_path.write_bytes(evidence.json_bytes(altered))
                changed = evidence.read(path); changed['files']['reference_context.json'] = evidence.digest(context_path)
                changed['identity']['payload_sha256'] = changed['files']; changed['run_id'] = evidence.canonical_id(changed['identity'])
                path.write_bytes(evidence.json_bytes(changed))
                with self.assertRaisesRegex(ValueError, 'human context'): evidence.verify_release(path, root=root)


if __name__ == '__main__':
    unittest.main()

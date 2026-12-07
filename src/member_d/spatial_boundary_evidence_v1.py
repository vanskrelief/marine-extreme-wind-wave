"""P4-02 三组空间对照的独立证据包；不改任何活动入口或人工意见。

只接受显式给出的已完成对照、已保存独立审计及48项完整资料快照。
新任务只表示程序整理的待判读证据，A的人工意见不转授给B/C。
"""
from __future__ import annotations

import argparse
from collections import deque
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile

from src.member_b.stage3_handoff_reader import canonical_id, digest, safe_path
from src.public_snapshot_checksums import matches_frozen_manifest_sha256

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'p4-spatial-boundary-evidence-release-v1.0'
OUTPUT = 'outputs/member_D_p4_02/spatial_boundary/releases'
CASES = {'MUIFA202212': 5, 'BEBINCA202413': 3}
PARENTS = {
    'evaluation': ('config/p4_evaluation_active.json', 'p4-evaluation-release-v1.0',
                   '2f04497b87cd5cd877c350b6d7fddf907c6d881532487f5047dba40bea69feab'),
    'supplement': ('config/p4_reference_supplement_active.json', 'p4-reference-supplement-release-v1.0',
                   '40f02b16a797dbad3ecdac4a2cac0329750b4cc674797140bb9830ccf5e9a645'),
    'resolution': ('config/p4_reference_resolution_active.json', 'p4-reference-resolution-release-v1.0',
                   '2d2d1ddf4f287d4493791f8989f742220edd608c2eca7ddbae0eb9b9afcc1918'),
    'temporal': ('config/p4_boundary_evidence_active.json', 'p4-boundary-evidence-release-v1.0',
                 'fd1a33adea780ed3a9aa969dfb252ec659c19ee6061cd3f9315b4c52a105fd59'),
}
FALSE_FLAGS = ('all_31_spatial_events_verified', 'full_lifetime_verified',
               'independent_scoring_enabled', 'human_reference_transferred')
HISTORICAL_AUDIT = {'path': 'outputs/p4_01_audit/source_audit.json',
                    'sha256': '8eb3e6a6be943b4129b0820ac2fef12185eee026a1c374969920a2157dc91372'}


def need(value, message):
    if not value:
        raise ValueError(message)


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode('utf-8')


def read(path):
    def invalid(token):
        raise ValueError('nonfinite JSON: '+token)
    return json.loads(Path(path).read_text(encoding='utf-8'), parse_constant=invalid)


def inside(root, path):
    root = Path(root).resolve()
    value = Path(path)
    value = value if value.is_absolute() else root/value
    need(not value.is_symlink(), 'symlink source or payload')
    resolved = value.resolve()
    need(resolved.is_relative_to(root), 'path outside workspace/package')
    # Do not follow a symlink in a parent directory either.
    need(all(not parent.is_symlink() for parent in (value, *value.parents) if parent != root.parent),
         'symlink source or payload ancestor')
    return resolved


def ref(root, path):
    path = inside(root, path)
    return {'path': path.relative_to(Path(root).resolve()).as_posix(), 'sha256': digest(path)}


def check(root, source):
    path = inside(root, source['path'])
    need(
        path.is_file() and matches_frozen_manifest_sha256(
            path, source['sha256'], digest(path), root=root
        ),
        'source hash differs: '+source['path'],
    )
    return path


def unique(rows, key, expected=None, label='rows'):
    need(isinstance(rows, list), label+' must be a list')
    names = [row[key] for row in rows]
    need(len(names) == len(set(names)), 'duplicate '+label)
    if expected is not None:
        need(set(names) == set(expected), 'missing or extra '+label)
    return dict(zip(names, rows))


def validate_download_snapshot(value):
    need(value.get('status') == 'complete' and value.get('verified_count') == 48 and
         value.get('request_count') == 48 and len(value.get('records', [])) == 48,
         'requires complete 48 logical source snapshot')
    rows = unique(value['records'], 'target', label='download targets')
    need(all(row.get('status') == 'verified' and len(str(row.get('sha256', ''))) == 64
             for row in rows.values()), 'unverified download source')
    priority = sum(row['purpose'].startswith('temporal_boundary_') for row in rows.values())
    need(priority == 4, 'snapshot must contain 4 temporal and 44 spatial logical sources')
    if 'batch_summary' in value:
        batch = value['batch_summary']
        mothers = unique(batch['mothers'], 'kind', ('wind', 'wave'), 'batch mothers')
        need(not batch.get('unresolved_submission_intent') and
             all(row.get('status') == 'verified' for row in mothers.values()), 'mother source chain not complete')
    return {'priority_verified': 4, 'spatial_verified': 44, 'logical_verified': 48,
            'snapshot_utc': value['finished_utc'], 'scope': 'frozen_local_snapshot_not_current_official_service_query'}


def qualified_event(arm, event_id):
    return {'source_event_id': event_id, 'source_run_id': arm['source_run_id'],
            'source_run_manifest_ref': deepcopy(arm['manifest_ref']),
            'qualified_event_id': 'SPREF-'+canonical_id({'manifest_sha256': arm['manifest_ref']['sha256'],
                                                        'source_event_id': event_id})[:24]}


def _mapping(contrast, before_ids, after_ids):
    mapping = contrast['event_mapping']
    rows = unique(mapping['rows'], 'before_event_id', before_ids, 'mapping before events')
    pairs = {}
    for pair in mapping['pairs']:
        key = pair['before_event_id'], pair['after_event_id']
        need(key not in pairs and key[0] in before_ids and key[1] in after_ids and
             type(pair['shared_cell_times']) is int and pair['shared_cell_times'] > 0,
             'invalid or duplicate actual cell-time pair')
        pairs[key] = pair
    for key, row in rows.items():
        targets = row['matched_after_event_ids']
        need(len(targets) == len(set(targets)) and set(targets).issubset(after_ids), 'invalid mapping targets')
        actual = {after for before, after in pairs if before == key}
        need(actual == set(targets), 'mapping rows/pairs disagree')
        before, kept, lost = (row[name] for name in ('before_cell_times', 'retained_before_cell_times', 'lost_before_cell_times'))
        need(all(type(x) is int for x in (before, kept, lost)) and before > 0 and kept >= 0 and lost >= 0 and
             kept+lost == before and sum(pairs[key, target]['shared_cell_times'] for target in targets) == kept and
             row['retained_fraction'] == kept/before, 'mapping cell-time accounting differs')
    return rows


def _association_for(association, case_id, arm_name, ids, arm):
    if association is None:
        return {'status': 'not_recomputed', 'legacy_single_candidate_columns_used': False,
                'candidate_registry_complete': False, 'events': [], 'links': []}
    cases = unique(association['case_results'], 'base_case_id', CASES, 'association cases')
    source = cases[case_id]['arms'][arm_name]
    need(source['source_run_manifest_ref'] == arm['manifest_ref'] and
         source['source_run_id'] == arm['source_run_id'], 'association arm belongs to another run')
    mappings = unique(source['source_event_mapping'], 'source_event_id',
                      [event['event_id'] for event in arm['events']], 'association source events')
    selected = [mappings[key] for key in ids]
    event_ids = {row['association_event_id'] for row in selected}
    events = unique(source['result']['events'], 'event_id',
                    [row['association_event_id'] for row in mappings.values()], 'association results')
    return {'status': 'frozen_P4_01_overlay_program_evidence_only',
            'candidate_registry_complete': False, 'legacy_single_candidate_columns_used': False,
            'candidate_storm_ids': deepcopy(source['candidate_storm_ids']),
            'mapping': deepcopy(selected), 'events': [deepcopy(events[key]) for key in sorted(event_ids)],
            'links': [deepcopy(row) for row in source['result'].get('links', []) if row['event_id'] in event_ids]}


def make_review_items(report, catalog, reference_catalog, *, controlled_ref, audit_ref,
                      association=None, association_ref=None):
    """Eight original records; never infer identity from a Cnn suffix or union two windows."""
    cases = unique(report['case_results'], 'case_id', CASES, 'controlled cases')
    prior = unique(reference_catalog['records'], 'task_id', label='reference tasks')
    prior_by_catalog = {row['catalog_id']: row for row in prior.values() if row.get('catalog_id')}
    need(len(prior) == 38 and len(prior_by_catalog) == 36, 'requires original 38-record reference context')
    rows, new_families, new_family_reviews, contrasts = [], [], [], []
    for case_id, case in sorted(cases.items()):
        need(case['role'] == 'development' and set(case['arms']) == {'A', 'B', 'C'}, 'only two development A/B/C cases')
        arms = case['arms']
        ids = {name: set(unique(arm['events'], 'event_id', label=name+' events')) for name, arm in arms.items()}
        original = {row['canonical_source_event_id']: row for row in catalog['events']
                    if row['canonical_case_id'] == case_id}
        need(len(original) == CASES[case_id] and set(original) == ids['A'], 'A differs from original catalog events')
        need(all(row['canonical_source_run_id'] == arms['A']['source_run_id'] for row in original.values()),
             'A source run differs from original catalog')
        ab = _mapping(case['A_to_B'], ids['A'], ids['B'])
        bc = _mapping(case['B_to_C'], ids['B'], ids['C'])
        for source_id, event in sorted(original.items()):
            old = prior_by_catalog[event['catalog_id']]
            b_ids = ab[source_id]['matched_after_event_ids']
            c_ids = sorted({target for key in b_ids for target in bc[key]['matched_after_event_ids']})
            selected_ids = {'A': [source_id], 'B': sorted(b_ids), 'C': c_ids}
            evidence = {'catalog_id': event['catalog_id'], 'base_case_id': case_id,
                'controlled_manifest_ref': deepcopy(controlled_ref), 'independent_audit_ref': deepcopy(audit_ref),
                'association_ref': deepcopy(association_ref),
                'fixed_original_case_time_window_utc': deepcopy(case['fixed_original_time_window_utc']),
                'arms': {name: [qualified_event(arms[name], key) for key in selected_ids[name]] for name in arms},
                'A_to_B_source_refresh_mapping': deepcopy(ab[source_id]),
                'B_to_C_spatial_buffer_mappings': [deepcopy(bc[key]) for key in sorted(b_ids)],
                'mapping_scope': 'A_to_B_to_C_composed_actual_cell_time_intersections_not_direct_A_C_retention',
                'association': {name: _association_for(association, case_id, name, selected_ids[name], arms[name]) for name in arms},
                'time_and_space_extensions_combined': False}
            fingerprint = canonical_id(evidence)
            rows.append({'review_item_id': 'SPB-REF-'+fingerprint[:24], 'evidence_fingerprint': fingerprint,
                'evidence': evidence, 'original_task_id': old['task_id'],
                'original_reviewed_fingerprint': old['raw_latest_human']['reviewed_task_fingerprint'],
                'original_observed_window': deepcopy(old['observed_window']),
                'original_raw_latest_human': deepcopy(old['raw_latest_human']),
                'dependency_metadata': deepcopy(old['dependency_metadata']),
                'evaluation_group_id': old['evaluation_group_id'], 'split_role': old['split_role'],
                'review_status': 'pending_new_spatial_evidence_reference', 'new_human_label': None,
                'human_reference_transferred': False, 'independent_scoring_enabled': False,
                'full_event_reference_available': False, 'full_lifetime_verified': False})
        for name, previous, mapping in [('B', 'A', ab), ('C', 'B', bc)]:
            used = {key for row in mapping.values() for key in row['matched_after_event_ids']}
            new_ids = sorted(ids[name]-used)
            new_families.append({'base_case_id': case_id, 'arm': name, 'relative_to_arm': previous,
                'events': [qualified_event(arms[name], key) for key in new_ids],
                'scope': 'no_cell_time_overlap_with_any_event_of_previous_arm_not_an_independent_process_count'})
            for key in new_ids:
                new_evidence = {'base_case_id': case_id, 'arm': name, 'relative_to_arm': previous,
                    'controlled_manifest_ref': deepcopy(controlled_ref), 'independent_audit_ref': deepcopy(audit_ref),
                    'association_ref': deepcopy(association_ref), 'event': qualified_event(arms[name], key),
                    'actual_event_metrics': deepcopy(next(event for event in arms[name]['events'] if event['event_id'] == key)),
                    'fixed_original_case_time_window_utc': deepcopy(case['fixed_original_time_window_utc']),
                    'B_to_C_spatial_buffer_mapping': deepcopy(bc[key]) if name == 'B' else None,
                    'association': _association_for(association, case_id, name, [key], arms[name]),
                    'scope': 'new_family_without_previous_arm_overlap_development_diagnostic_only'}
                fingerprint = canonical_id(new_evidence)
                new_family_reviews.append({'review_item_id': 'SPB-NEW-'+fingerprint[:24],
                    'evidence_fingerprint': fingerprint, 'evidence': new_evidence,
                    'original_task_id': None, 'original_reference_context': None,
                    'evaluation_group_id': None, 'split_role': 'development_diagnostic',
                    'development_diagnostic_only': True, 'new_human_label': None,
                    'review_status': 'pending_new_family_reference', 'human_reference_transferred': False,
                    'independent_scoring_enabled': False, 'full_event_reference_available': False, 'full_lifetime_verified': False})
        contrasts.append({'base_case_id': case_id, 'A_to_B': deepcopy(case['A_to_B']),
                          'B_to_C': deepcopy(case['B_to_C']), 'B_C_old_domain_controls': deepcopy(case['B_C_old_domain_controls'])})
    need(len(rows) == 8 and len({row['evidence']['catalog_id'] for row in rows}) == 8, 'requires exactly eight original review items')
    return {'schema_version': 'p4-spatial-boundary-pending-review-v1.0', 'items': rows,
            'new_family_review_items': new_family_reviews,
            'new_families_without_previous_arm_overlap': new_families, 'case_contrasts': contrasts,
            'old_human_labels_are_readonly_context': True, 'fillable_workbench_published': False,
            'original_record_count_is_not_unique_new_family_count': True,
            **{key: False for key in FALSE_FLAGS}}


def _validate_audit(audit, manifest_ref, report):
    value = deepcopy(audit)
    run_id = value.pop('audit_run_id', None)
    need(audit.get('schema_version') == 'p4-independent-spatial-controls-audit-v1.0' and
         audit.get('status') == 'passed' and run_id == canonical_id(value) and
         audit.get('manifest_ref') == manifest_ref and audit.get('archived_implementation_refs'),
         'requires published passing independent audit bound to controlled manifest')
    need(all(audit.get(key) is False for key in ('downloads_called', 'builder_or_detector_called',
         'active_pointer_modified', 'human_reference_or_scoring_granted')), 'independent audit scope differs')
    cases = unique(audit['case_results'], 'case_id', CASES, 'independently audited cases')
    for case in report['case_results']:
        audited = cases[case['case_id']]
        need(audited['B_C_exact_dtype_values_NaN_validity_P95_P99_core'] is True and
             audited['fixed_original_time_window_verified'] is True and
             audited['arm_event_count'] == {name: len(arm['events']) for name, arm in case['arms'].items()},
             'independent audit does not cover all actual arms')
        for name in ('A_to_B', 'B_to_C'):
            actual, asserted = case[name]['event_mapping'], audited[name]['mapping']
            need(actual['summary'] == asserted['summary'] and actual['pairs'] == asserted['pairs'] and
                 len(actual['rows']) == len(asserted['rows']) and
                 all(all(row.get(key) == val for key, val in expected.items())
                     for row, expected in zip(actual['rows'], asserted['rows'])), 'audited mapping differs from report')


def _validate_association(value, manifest_ref, audit_ref, report):
    identity = value['identity']
    need(value.get('schema_version') == 'p4-spatial-association-v1.0' and
         value.get('status') == 'complete' and value.get('run_id') == canonical_id(identity) and
         value['controlled_manifest_ref'] == manifest_ref and value['independent_audit_ref'] == audit_ref,
         'spatial association belongs to another controlled/audit version')
    need(identity['controlled_manifest_ref'] == manifest_ref and identity['independent_audit_ref'] == audit_ref and
         identity['policy_ref'] == value['policy_ref'], 'mixed spatial association identity inputs')
    need(all(value.get(key) is False for key in ('human_reference_transferred', 'physical_causal_attribution',
         'independent_scoring_enabled', 'full_lifetime_verified')), 'association grants unsupported scope')
    cases = unique(value['case_results'], 'base_case_id', CASES, 'association cases')
    for case in report['case_results']:
        need(set(cases[case['case_id']]['arms']) == {'A', 'B', 'C'}, 'association must cover all six arms')
        for name, arm in case['arms'].items():
            _association_for(value, case['case_id'], name, [x['event_id'] for x in arm['events']], arm)


def nested_refs(value):
    if isinstance(value, dict):
        if isinstance(value.get('path'), str) and isinstance(value.get('sha256'), str):
            yield {'path': value['path'], 'sha256': value['sha256']}
        elif isinstance(value.get('source_path'), str) and isinstance(value.get('source_sha256'), str):
            yield {'path': value['source_path'], 'sha256': value['source_sha256']}
        elif isinstance(value.get('run_directory'), str):
            checksum = value.get('manifest_sha256', value.get('run_manifest_sha256'))
            if isinstance(checksum, str):
                yield {'path': value['run_directory']+'/manifest.json', 'sha256': checksum}
        elif isinstance(value.get('manifest_path'), str) and isinstance(value.get('manifest_sha256'), str):
            yield {'path': value['manifest_path'], 'sha256': value['manifest_sha256']}
        for child in value.values():
            yield from nested_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from nested_refs(child)


def collect_source_closure(root, initial_refs, *, archive_aliases=None, historical_parent_refs=()):
    """Expand manifests and JSON refs; archive live implementations by recorded bytes.

    Package-relative source snapshots are resolved against their owning release;
    live source paths are replaced by immutable copies, never permanent live-code gates.
    Explicit old reference parents contribute verified manifest and payload bytes as
    context, not a claim to revalidate their transitive historical raw inputs.
    A separate scientific edge to any of those files still expands normally.
    """
    root = Path(root).resolve()
    initial_refs = list(initial_refs)
    queue = deque((deepcopy(source), root) for source in initial_refs)
    found, aliases, deferred, implementation, bindings = {}, dict(archive_aliases or {}), [], {}, {}
    historical_observations = {}
    historical_selected = {}
    historical_parents = []
    expanded = set()
    for parent_ref in historical_parent_refs:
        path = check(root, parent_ref)
        parent = read(path)
        need(path.name == 'manifest.json' and isinstance(parent.get('files'), dict),
             'historical reference context requires a manifest inventory')
        found[parent_ref['path']] = ref(root, path)
        members = []
        for member, checksum in parent['files'].items():
            target = inside(path.parent, member)
            metadata = checksum if isinstance(checksum, dict) else None
            checksum = metadata['sha256'] if metadata is not None else checksum
            need(target.is_file() and digest(target) == checksum,
                 'historical parent payload changed: '+parent_ref['path']+'/'+member)
            if metadata is not None and 'size_bytes' in metadata:
                need(target.stat().st_size == metadata['size_bytes'], 'historical parent payload size differs')
            payload_ref = ref(root, target)
            need(payload_ref['path'] not in found or found[payload_ref['path']] == payload_ref,
                 'mixed immutable historical parent payloads')
            found[payload_ref['path']] = payload_ref
            if 'implementation' in target.parts:
                aliases[checksum] = payload_ref
            members.append(payload_ref)
        historical_parents.append({'manifest_ref': deepcopy(parent_ref),
            'payload_refs': sorted(members, key=lambda row: row['path']),
            'immutable_manifest_and_payload_bytes_verified': True,
            'transitive_historical_raw_sources_revalidated': False,
            'used_as_current_spatial_numeric_input_by_this_context_edge': False,
            'other_real_source_edges_are_not_suppressed': True})
    # New association provenance explicitly includes this frozen method proof.
    # Visit it before old parent manifests can expand its 99-cycle background.
    for source in initial_refs:
        if Path(source['path']).suffix.lower() != '.json':
            continue
        source_path = check(root, source)
        if source == HISTORICAL_AUDIT or (source_path.suffix.lower() == '.json' and
                HISTORICAL_AUDIT in list(nested_refs(read(source_path)))):
            queue.appendleft((deepcopy(HISTORICAL_AUDIT), root))
            break
    seen = set()
    while queue or deferred:
        if not queue:
            pending, deferred = deferred, []
            for source, base in pending:
                candidate = aliases.get(source['sha256'])
                need(candidate is not None, 'missing exact source/archive: '+source['path']+' sha256='+source['sha256'])
                queue.append((dict(candidate, logical_path=source['path']), root))
        source, base = queue.popleft()
        logical = source.get('logical_path', source['path'])
        logical_key = logical, source['sha256']
        code = logical.replace('\\', '/').startswith(('src/', 'scripts/'))
        if logical_key in bindings:
            continue
        candidates = [source['path']]
        if not Path(source['path']).is_absolute():
            candidates.append(base/source['path'])
        path = None
        already_checked = False
        for candidate in candidates:
            try:
                actual = inside(root, candidate)
            except ValueError:
                continue
            normalized_name = actual.relative_to(root).as_posix()
            if normalized_name in found:
                need(found[normalized_name]['sha256'] == source['sha256'], 'mixed immutable source versions: '+normalized_name)
                if code:
                    path = actual
                    break
                if actual.suffix.lower() == '.json' and normalized_name not in expanded and not source.get('_historical_context_leaf'):
                    path = actual  # A real source edge still expands a previously observed historical leaf.
                    break
                already_checked = True
                break
            if actual.is_file() and digest(actual) == source['sha256']:
                path = actual
                break
        if already_checked:
            continue
        if path is None:
            if logical_key not in seen:
                seen.add(logical_key)
                deferred.append((source, base))
            continue
        normalized = ref(root, path)
        name = normalized['path']
        if code:
            payload = path.read_bytes()
            need(hashlib.sha256(payload).hexdigest() == source['sha256'], 'implementation changed while reading')
            archive = 'implementation/dependencies/'+source['sha256']+'/'+Path(logical).name
            implementation[archive] = payload
            bindings[logical_key] = {'logical_source_ref': {'path': logical, 'sha256': source['sha256']},
                                     'archived_path': archive, 'sha256': source['sha256']}
            continue
        if name in found:
            need(found[name] == normalized, 'mixed immutable source versions: '+name)
            if path.suffix.lower() != '.json' or name in expanded or source.get('_historical_context_leaf'):
                continue
        found[name] = normalized
        if source.get('_historical_context_leaf'):
            # Its immutable manifest bytes are a historical audit observation.
            # Its payloads/GRIB generation chain are not current spatial inputs.
            continue
        if 'implementation' in path.parts or '_implementation' in path.parent.name:
            aliases[source['sha256']] = normalized
        if path.suffix.lower() != '.json':
            continue
        data = read(path)
        expanded.add(name)
        if isinstance(data, dict) and data.get('audit_schema_version') == 'p4-01-source-audit-v1':
            # This single named field records the pointer at the old audit time.
            # The audit bytes and its explicitly selected immutable manifest remain checked.
            active = data.get('active_source', {})
            pointer = active.get('active_pointer_ref')
            if pointer is not None:
                selected = active.get('source_manifest_ref')
                need(isinstance(pointer, dict) and pointer.get('path') == 'config/forecast_active_source.json' and
                     len(str(pointer.get('sha256', ''))) == 64 and isinstance(selected, dict) and
                     isinstance(selected.get('path'), str) and selected['path'].endswith('/manifest.json') and
                     len(str(selected.get('sha256', ''))) == 64,
                     'historical active observation lacks selected frozen manifest')
                historical_observations[name] = {'owner_audit_ref': normalized,
                    'json_pointer': '/active_source/active_pointer_ref', 'recorded_pointer_ref': deepcopy(pointer),
                    'selected_frozen_manifest_ref': deepcopy(selected), 'observed_at_utc': data.get('audited_at_utc'),
                    'status': 'recorded_historical_observation_not_current_pointer_validation',
                    'original_pointer_bytes_archived': False, 'current_pointer_match_asserted': False}
                historical_selected[selected['path'], selected['sha256']] = {
                    'owner_audit_ref': normalized, 'json_pointer': '/active_source/source_manifest_ref',
                    'selected_frozen_manifest_ref': deepcopy(selected),
                    'status': 'historical_selected_manifest_bytes_verified_as_context_leaf',
                    'manifest_payloads_and_raw_scientific_QC_revalidated': False,
                    'used_as_current_spatial_numeric_input_by_this_context_edge': False,
                    'other_real_source_edges_are_not_suppressed': True}
                queue.append((dict(selected, _historical_context_leaf=True), root))
                data = deepcopy(data)
                del data['active_source']['active_pointer_ref']
                del data['active_source']['source_manifest_ref']
        owner = path.parent
        if path.name == 'manifest.json':
            inventory = data.get('files', data.get('artifacts', {}))
            need(isinstance(inventory, (dict, list)), 'unsupported source manifest inventory: '+name)
            if isinstance(inventory, list):
                # Member A raw forecast manifests list workspace-relative GRIB refs.
                need(all(isinstance(row, dict) and isinstance(row.get('path'), str) and
                         isinstance(row.get('sha256'), str) for row in inventory),
                     'unsupported listed source artifacts: '+name)
                queue.extend(({'path': row['path'], 'sha256': row['sha256']}, root) for row in inventory)
                inventory = {}
            for member, checksum in inventory.items():
                metadata = checksum if isinstance(checksum, dict) else None
                checksum = metadata.get('sha256') if metadata is not None else checksum
                need(isinstance(checksum, str), 'source manifest lacks artifact sha256: '+name+'/'+member)
                target = inside(owner, member)
                need(target.is_file() and digest(target) == checksum, 'source manifest payload changed: '+name+'/'+member)
                if metadata is not None and 'size_bytes' in metadata:
                    need(target.stat().st_size == metadata['size_bytes'], 'source artifact size differs: '+name+'/'+member)
                source_ref = ref(root, target)
                if 'implementation' in target.parts:
                    aliases[checksum] = source_ref
                queue.append((source_ref, owner))
            if data.get('baseline_path') and data.get('identity', {}).get('thresholds', {}).get('baseline_sha256'):
                queue.append(({'path': data['baseline_path'], 'sha256': data['identity']['thresholds']['baseline_sha256']}, owner))
            code_hashes = data.get('identity', {}).get('code_sha256', {})
            need(isinstance(code_hashes, dict), 'unsupported source code inventory: '+name)
            for code_name, checksum in code_hashes.items():
                queue.append(({'path': 'src/member_b/'+code_name, 'sha256': checksum}, root))
        # Preserve the original release base for relative snapshots under sources/.
        relative_base = owner if path.name == 'manifest.json' or base == root or not path.is_relative_to(base) else base
        queue.extend((source_ref, relative_base) for source_ref in nested_refs(data))
    for source in found.values():
        check(root, source)
    return {'external_source_refs': sorted(found.values(), key=lambda row: row['path']),
            'implementation_bindings': sorted(bindings.values(), key=lambda row: (row['logical_source_ref']['path'], row['sha256'])),
            'historical_observations': sorted(historical_observations.values(), key=lambda row: row['owner_audit_ref']['path']),
            'historical_parent_contexts': sorted(historical_parents, key=lambda row: row['manifest_ref']['path']),
            'historical_selected_manifest_contexts': sorted(historical_selected.values(), key=lambda row: row['selected_frozen_manifest_ref']['path'])}, implementation


def _parents(root, entries=None):
    selected = {}
    for name, (pointer_name, schema, expected_id) in PARENTS.items():
        if entries is None:
            pointer = read(inside(root, pointer_name))
            source = {'path': pointer['manifest_path'], 'sha256': pointer['manifest_sha256']}
        else:
            source = ref(root, entries[name])
        path = check(root, source)
        manifest = read(path)
        need(manifest.get('schema_version') == schema and manifest.get('status') == 'complete' and
             manifest.get('run_id') == expected_id and canonical_id(manifest['identity']) == expected_id,
             'unexpected frozen parent: '+name)
        selected[name] = source
    return selected


def _readme(summary):
    return ('# P4-02 两例三组空间证据包\n\n'
        'A→B说明原域资料与基准刷新，B→C说明固定资料版本的空间外扩。两例均属开发用途。\n\n'
        '8条原记录逐项保留运行限定的实际格点时次映射；一对多、多对一、未匹配及新family单列。'
        '无旧交集的新family另有空标签待判读项，不分配独立评估组，只作开发诊断。'
        '原38条人工意见保存在reference_context.json，只适用于A原窗口。新标签全部为空，未代替人工裁决；未发布填写页。\n\n'
        '空间对照使用原案例固定时间窗，不与已有时间外扩自动拼成完整生命周期。'
        '仅涉及原31条空间触边记录中的7条；其余24条未由本包验证，扩域后触边标记仍须逐项保留。\n\n'
        '新关联覆盖层：'+summary['association_status']+'。未使用旧单候选列作为P4-01或人工真值。\n\n'
        '尚待：变化证据的人工确认、7条支持对象一致但仍修改的意见裁决、2条缺路径来源、'
        'GAEMI连接身份争议、两个诊断控制的范围解释。NANMADOL-C004仅空间靠近的澄清继续保留。'
        '另有两条原接受记录未建立程序连续支持，不能转成无台风真值。'
        'DOKSURI时间修订仍右端截断。独立计分、完整事件参考及31条全部空间验证均关闭。\n\n'
        '四个旧参考父包逐一核验清单和全部包内文件字节，作为历史上下文保留；'
        '不宣称本轮重验了它们所引用的全部历史原始资料。本轮计算的实际来源另作完整闭合核验。\n\n'
        '资料数为输入的本地不可变快照，不表示本轮查询官网。生成器不下载、不修改活动入口或原意见。\n').encode('utf-8')


def summary_for(report, catalog, context, review, downloads, association):
    selected = {row['evidence']['catalog_id'] for row in review['items']}
    represented = sum(bool(row.get('spatial_boundary_touched')) for row in catalog['events'] if row['catalog_id'] in selected)
    total = sum(bool(row.get('spatial_boundary_touched')) for row in catalog['events'])
    need(len(context['records']) == 38 and len(review['items']) == 8 and len(report['case_results']) == 2 and
         total == 31 and represented == 7, 'frozen reference/spatial scope counts differ')
    return {'schema_version': SCHEMA, 'status': 'program_evidence_ready_pending_targeted_human_reference',
        'original_reference_count': len(context['records']), 'new_pending_review_item_count': len(review['items']),
        'development_case_count': len(report['case_results']),
        'new_family_pending_review_item_count': len(review['new_family_review_items']),
        'original_spatial_boundary_records_represented': represented, 'other_original_spatial_boundary_records': total-represented,
        'association_status': 'not_recomputed' if association is None else 'frozen_P4_01_overlay_recomputed_program_evidence_only',
        'download_snapshot': validate_download_snapshot(downloads), 'formal_case_closed': False, 'active_pointer_modified': False,
        'full_event_reference_available': False, 'time_and_space_extensions_combined': False,
        **{key: False for key in FALSE_FLAGS}}


def build_release(*, controlled_manifest, independent_audit, download_snapshot, association_path=None,
                  parent_manifests=None, root=ROOT, output_root=OUTPUT):
    root = Path(root).resolve()
    parents = _parents(root, parent_manifests)
    direct = {name: ref(root, path) for name, path in (
        ('controlled_manifest', controlled_manifest), ('independent_audit', independent_audit), ('download_snapshot', download_snapshot))}
    from src.member_b.spatial_controlled_diagnostic_v1 import verify_release as verify_controlled
    verify_controlled(check(root, direct['controlled_manifest']), root=root)
    controlled_path = check(root, direct['controlled_manifest'])
    controlled = read(controlled_path)
    report_ref = ref(root, controlled_path.parent/'report.json')
    direct['controlled_report'] = report_ref
    report = read(check(root, report_ref))
    need(all(report.get(key) is False for key in FALSE_FLAGS), 'controlled report grants unsupported scope')
    audit = read(check(root, direct['independent_audit']))
    _validate_audit(audit, direct['controlled_manifest'], report)
    downloads = read(check(root, direct['download_snapshot']))
    validate_download_snapshot(downloads)
    from src.member_b.spatial_controlled_diagnostic_v1 import CATALOG, CATALOG_SHA256, PROTOCOL_SHA256
    catalog_ref = ref(root, CATALOG)
    need(catalog_ref['sha256'] == CATALOG_SHA256 and controlled['identity']['protocol_ref']['sha256'] == PROTOCOL_SHA256,
         'frozen catalog/protocol anchor differs')
    direct.update(catalog=catalog_ref, protocol=controlled['identity']['protocol_ref'], user_choice=controlled['identity']['user_choice_ref'])
    reference_path = check(root, parents['resolution']).parent/'reference_catalog.json'
    context_ref = ref(root, reference_path)
    context, catalog = read(reference_path), read(check(root, catalog_ref))
    association = None
    if association_path is not None:
        direct['association'] = ref(root, association_path)
        association = read(check(root, direct['association']))
        _validate_association(association, direct['controlled_manifest'], direct['independent_audit'], report)
        association_manifest = inside(root, association_path).with_name('manifest.json')
        need(association_manifest.is_file(), 'association implementation manifest is required')
        from src.member_d.p4_spatial_association_v1 import verify_release as verify_association
        verify_association(association_manifest, root=root)
        direct['association_manifest'] = ref(root, association_manifest)
    review = make_review_items(report, catalog, context, controlled_ref=direct['controlled_manifest'],
        audit_ref=direct['independent_audit'], association=association, association_ref=direct.get('association'))
    inputs = {'schema_version': SCHEMA, 'input_refs': direct, 'parent_manifest_refs': parents,
              'reference_context_ref': context_ref, 'active_pointer_inputs_are_frozen_manifest_selections': True}
    initial = list(direct.values())
    initial += [{'path': row['target'], 'sha256': row['sha256']} for row in downloads['records']]
    sources, implementation = collect_source_closure(root, initial, historical_parent_refs=parents.values())
    payloads = {'inputs.json': json_bytes(inputs), 'sources.json': json_bytes(sources),
        'review_items.json': json_bytes(review), 'reference_context.json': json_bytes(context)}
    for name, source in {**direct, **{'parent_'+key: value for key, value in parents.items()}}.items():
        payload = check(root, source).read_bytes()
        need(hashlib.sha256(payload).hexdigest() == source['sha256'], 'source changed while snapshotting')
        payloads['snapshots/'+name+'.json'] = payload
    summary = summary_for(report, catalog, context, review, downloads, association)
    payloads['summary.json'], payloads['README.md'] = json_bytes(summary), _readme(summary)
    payloads.update(implementation)
    for name in ('src/member_d/spatial_boundary_evidence_v1.py', 'src/member_b/stage3_handoff_reader.py'):
        payloads['implementation/'+name] = inside(root, name).read_bytes()
    identity = {'schema_version': SCHEMA, 'input_refs': direct, 'parent_manifest_refs': parents,
                'policy': 'old38_readonly_new_spatial_labels_null_no_scoring_or_full_lifetime',
                'payload_sha256': {name: hashlib.sha256(value).hexdigest() for name, value in sorted(payloads.items())}}
    run_id = canonical_id(identity)
    manifest = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id,
                'identity': identity, 'files': identity['payload_sha256']}
    releases = inside(root, output_root)
    releases.mkdir(parents=True, exist_ok=True)
    final = releases/run_id
    if not final.exists():
        with tempfile.TemporaryDirectory(prefix='.building-', dir=releases) as temporary:
            folder = Path(temporary)/'release'
            folder.mkdir()
            for name, value in payloads.items():
                path = inside(folder, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(value)
            (folder/'manifest.json').write_bytes(json_bytes(manifest))
            verify_release(folder/'manifest.json', root=root)
            folder.rename(final)
    result = verify_release(final/'manifest.json', root=root)
    return {'run_id': run_id, 'manifest_ref': ref(root, final/'manifest.json'), 'verification': result,
            'active_pointer_modified': False}


def verify_release(entry, *, root=ROOT):
    root = Path(root).resolve()
    path = inside(root, entry)
    manifest, folder = read(path), path.parent
    need(manifest.get('schema_version') == SCHEMA and manifest.get('status') == 'complete' and
         manifest['run_id'] == canonical_id(manifest['identity']) and
         manifest['files'] == manifest['identity']['payload_sha256'], 'invalid spatial evidence identity')
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()}
    required = {'inputs.json', 'sources.json', 'summary.json', 'review_items.json', 'reference_context.json', 'README.md',
                'snapshots/catalog.json', 'snapshots/controlled_report.json', 'snapshots/independent_audit.json',
                'snapshots/download_snapshot.json', 'implementation/src/member_d/spatial_boundary_evidence_v1.py'}
    need(required.issubset(manifest['files']) and actual == set(manifest['files'])|{'manifest.json'}, 'unlisted or missing spatial evidence payload')
    for name, checksum in manifest['files'].items():
        need(digest(inside(folder, name)) == checksum, 'spatial evidence payload changed: '+name)
    inputs = read(folder/'inputs.json')
    need(inputs['input_refs'] == manifest['identity']['input_refs'] and
         inputs['parent_manifest_refs'] == manifest['identity']['parent_manifest_refs'], 'mixed spatial evidence inputs')
    need(set(inputs['parent_manifest_refs']) == set(PARENTS), 'missing original reference/time parents')
    for name, source in {**inputs['input_refs'], **{'parent_'+key: value for key, value in inputs['parent_manifest_refs'].items()}}.items():
        need(manifest['files'].get('snapshots/'+name+'.json') == source['sha256'], 'input snapshot hash differs: '+name)
    for name, (_, schema, expected_id) in PARENTS.items():
        parent = read(folder/('snapshots/parent_'+name+'.json'))
        need(parent.get('schema_version') == schema and parent.get('status') == 'complete' and
             parent.get('run_id') == expected_id == canonical_id(parent['identity']), 'frozen parent identity differs')
    resolution = read(folder/'snapshots/parent_resolution.json')
    context_path = Path(inputs['parent_manifest_refs']['resolution']['path']).with_name('reference_catalog.json').as_posix()
    need(inputs['reference_context_ref'] == {'path': context_path, 'sha256': resolution['files']['reference_catalog.json']},
         'old human context must belong to the frozen resolution manifest')
    need(manifest['files']['reference_context.json'] == inputs['reference_context_ref']['sha256'],
         'old human context differs from bound resolution source')
    sources = read(folder/'sources.json')
    unique(sources['external_source_refs'], 'path', label='external source closure')
    for source in sources['external_source_refs']:
        need(not source['path'].startswith(('src/', 'scripts/')), 'live code must not be a permanent external source')
        check(root, source)
    for binding in sources['implementation_bindings']:
        need(manifest['files'].get(binding['archived_path']) == binding['sha256'] == binding['logical_source_ref']['sha256'],
             'archived source implementation differs')
    initial = list(inputs['input_refs'].values())
    download_snapshot = read(folder/'snapshots/download_snapshot.json')
    initial.extend({'path': row['target'], 'sha256': row['sha256']} for row in download_snapshot['records'])
    aliases = {row['sha256']: ref(root, folder/row['archived_path']) for row in sources['implementation_bindings']}
    calculated, implementation = collect_source_closure(root, initial, archive_aliases=aliases,
        historical_parent_refs=inputs['parent_manifest_refs'].values())
    need(calculated == sources and all(manifest['files'].get(name) == hashlib.sha256(value).hexdigest()
         for name, value in implementation.items()), 'missing or altered reconstructable source closure')
    report, audit = read(folder/'snapshots/controlled_report.json'), read(folder/'snapshots/independent_audit.json')
    from src.member_b.spatial_controlled_diagnostic_v1 import CATALOG, CATALOG_SHA256, PROTOCOL_SHA256
    controlled = read(folder/'snapshots/controlled_manifest.json')
    need(controlled.get('schema_version') == 'p4-spatial-controlled-diagnostic-v1.0' and controlled.get('status') == 'complete' and
         controlled['run_id'] == canonical_id(controlled['identity']) and report.get('run_id') == controlled['run_id'] and
         report.get('status') == 'complete_controlled_diagnostic' and
         controlled['files']['report.json'] == manifest['files']['snapshots/controlled_report.json'] and
         inputs['input_refs']['protocol'] == controlled['identity']['protocol_ref'] and
         inputs['input_refs']['protocol']['sha256'] == PROTOCOL_SHA256 and
         inputs['input_refs']['catalog'] == {'path': CATALOG, 'sha256': CATALOG_SHA256} and
         inputs['input_refs']['user_choice'] == controlled['identity']['user_choice_ref'] and
         all(report.get(key) is False for key in FALSE_FLAGS), 'mixed controlled/catalog/protocol snapshot identity')
    _validate_audit(audit, inputs['input_refs']['controlled_manifest'], report)
    validate_download_snapshot(download_snapshot)
    association = None
    if 'association' in inputs['input_refs']:
        association = read(folder/'snapshots/association.json')
        _validate_association(association, inputs['input_refs']['controlled_manifest'], inputs['input_refs']['independent_audit'], report)
    expected = make_review_items(report, read(folder/'snapshots/catalog.json'), read(folder/'reference_context.json'),
        controlled_ref=inputs['input_refs']['controlled_manifest'], audit_ref=inputs['input_refs']['independent_audit'],
        association=association, association_ref=inputs['input_refs'].get('association'))
    need(read(folder/'review_items.json') == expected, 'spatial review altered human context, identity or mapping')
    summary = read(folder/'summary.json')
    need(summary == summary_for(report, read(folder/'snapshots/catalog.json'), read(folder/'reference_context.json'),
         expected, download_snapshot, association), 'spatial evidence summary differs from actual/frozen scope')
    return {'status': 'passed', 'run_id': manifest['run_id'], 'review_item_count': 8,
            'new_family_review_item_count': len(expected['new_family_review_items']),
            'old_reference_count': 38, 'independent_scoring_enabled': False, 'active_pointer_modified': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--controlled-manifest')
    parser.add_argument('--independent-audit')
    parser.add_argument('--download-snapshot')
    parser.add_argument('--association')
    parser.add_argument('--verify')
    args = parser.parse_args()
    if args.verify:
        result = verify_release(args.verify)
    else:
        if not all((args.controlled_manifest, args.independent_audit, args.download_snapshot)):
            parser.error('explicit controlled manifest, independent audit and complete download snapshot are required')
        result = build_release(controlled_manifest=args.controlled_manifest, independent_audit=args.independent_audit,
            download_snapshot=args.download_snapshot, association_path=args.association)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()

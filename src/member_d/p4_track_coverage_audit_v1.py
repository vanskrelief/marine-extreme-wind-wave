"""审计冻结历史台风候选定位覆盖，不改未知、规则、路径或人工意见。

缺口按事件×候选×唯一UTC时次统计；另列分支节点数。首fix前和末fix后仅指
这份已归档来源的覆盖范围，不代表此前/此后不存在气旋、台风或物理影响。
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
import csv
from datetime import datetime, timezone
import json
from pathlib import Path

from src.member_b.evaluation_reader_v1 import EvaluationData
from src.member_b.stage3_handoff_reader import digest, read_json, safe_path
from src.member_b.typhoon_link_reader import AssociationData
from src.member_d.reference_supplement_reader_v1 import SupplementData


ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'p4-frozen-historical-track-coverage-audit-v1.0'
PARENT = 'outputs/member_B_p4_02/releases/2f04497b87cd5cd877c350b6d7fddf907c6d881532487f5047dba40bea69feab/manifest.json'
SUPPLEMENT = 'outputs/member_D_p4_02/supplements/releases/c0afd39e1928f7e6b342e796b2874fe9ea2e21fceaeec4d6678cf610fb1c2290/manifest.json'
OUTPUT = 'outputs/p4_02_audit/resolution_r03/track_coverage.json'
KNOWN_CLASSES = {'exact_source_fix', 'bounded_source_interval'}
FOCUS_PAIRS = {
    ('HINNAMNOR202211-C002', '202212'), ('HINNAMNOR202211-C003', '202212'),
    ('HINNAMNOR202211-C004', '202212'), ('MUIFA202212-C004', '202211'),
    ('NANMADOL202214-C002', '202215'), ('NANMADOL202214-C002', '202216'),
    ('DOKSURI202305-C002', '202306'), ('GAEMI202403-C003', '202404'),
    ('GAEMI202403-C004', '202404'), ('GAEMI202403-C005', '202404'),
}


def _time(value):
    value = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if value.tzinfo is None:
        raise ValueError('Coverage audit requires timezone-aware times')
    return value.astimezone(timezone.utc)


def _utc(value):
    return _time(value).isoformat().replace('+00:00', 'Z')


def _hours(left, right):
    return (_time(right) - _time(left)).total_seconds() / 3600


def _require(value, message):
    if not value:
        raise ValueError(message)


def _ref(root, path):
    path = Path(path).resolve()
    return {'path': path.relative_to(root).as_posix(), 'sha256': digest(path)}


def _checked(root, ref):
    path = safe_path(root, ref['path'])
    _require(path.is_file() and digest(path) == ref['sha256'], 'Frozen track coverage source hash mismatch: ' + ref['path'])
    return path


def _source_ref(value):
    return {'path': value.get('path', value.get('source_path')),
            'sha256': value.get('sha256', value.get('source_sha256'))}


def _point_ref(point):
    """这里是已存源fix及其行引用，绝不是缺失目标时刻的估计定位。"""
    ref = point.get('source_ref', {})
    return {'point_id': point.get('point_id'), 'valid_time_utc': _utc(point['valid_time_utc']),
            'source_path': ref.get('source_path'), 'source_sha256': ref.get('source_sha256'),
            'source_row': ref.get('source_row'), 'point_kind': point.get('point_kind'),
            'position_applies_only_to_this_source_fix_time': True}


def classify_coverage(points, target_time_utc, *, max_source_gap_hours=6):
    """仅分类源覆盖和包围关系，不返回目标位置、不内插、不外推。"""
    _require(max_source_gap_hours > 0, 'source gap limit must be positive')
    target = _time(target_time_utc)
    ordered = sorted(points, key=lambda row: _time(row['valid_time_utc']))
    stamps = [_time(point['valid_time_utc']) for point in ordered]
    _require(len(stamps) == len(set(stamps)), 'duplicate frozen source fix time')
    result = {'time_utc': _utc(target_time_utc), 'target_position_inferred': False,
              'source_position_available_under_frozen_rule': False,
              'classification': 'no_frozen_source_fixes', 'source_bracket': [],
              'bracket_gap_hours': None, 'hours_outside_archived_source_range': None}
    if not ordered:
        return result
    index = bisect_left(stamps, target)
    if index < len(stamps) and stamps[index] == target:
        result.update(classification='exact_source_fix', source_position_available_under_frozen_rule=True,
                      source_bracket=[_point_ref(ordered[index])], bracket_gap_hours=0)
    elif index == 0:
        result.update(classification='before_first_archived_fix', source_bracket=[_point_ref(ordered[0])],
                      hours_outside_archived_source_range=(stamps[0] - target).total_seconds() / 3600)
    elif index == len(stamps):
        result.update(classification='after_last_archived_fix', source_bracket=[_point_ref(ordered[-1])],
                      hours_outside_archived_source_range=(target - stamps[-1]).total_seconds() / 3600)
    else:
        gap = (stamps[index] - stamps[index - 1]).total_seconds() / 3600
        result.update(classification='bounded_source_interval' if gap <= max_source_gap_hours else 'internal_source_gap_exceeds_frozen_limit',
                      source_position_available_under_frozen_rule=gap <= max_source_gap_hours,
                      source_bracket=[_point_ref(ordered[index - 1]), _point_ref(ordered[index])], bracket_gap_hours=gap)
    return result


def verify_track_source_rows(root, track):
    """独立逐行对照冻结原CSV：确认已保留该编号在该来源的全部原fix。"""
    refs = [_source_ref(ref) for ref in track.get('source_refs', [])]
    _require(len(refs) == 1, 'frozen historical track requires one original table source')
    path = _checked(root, refs[0])
    source = track['source_refs'][0]
    metadata = source.get('metadata_ref')
    if metadata:
        metadata = _source_ref(metadata)
        _checked(root, metadata)
        refs.append(metadata)
    points = track['points']
    product = source.get('product')
    if product == 'JMA_final_annual_position_table':
        with path.open('r', encoding=source.get('encoding', 'cp932'), newline='') as stream:
            all_rows = list(csv.reader(stream))
        selected = {number: row for number, row in enumerate(all_rows, 1) if row and row[0].strip().isdigit()
                    and len(row) >= 11 and f'{int(row[0]):04d}{str(row[4]).strip().zfill(4)[2:]}' == track['storm_id']}
        for point in points:
            ref = point['source_ref']
            row = all_rows[ref['source_row'] - 1]
            _require(ref['source_path'] == refs[0]['path'] and ref['source_sha256'] == refs[0]['sha256'], 'point original source differs from track')
            _require(ref['source_columns'] == row and ref['source_row'] in selected, 'frozen annual source row changed or wrong storm')
            stamp = datetime(int(row[0]), int(row[1]), int(row[2]), int(row[3]), tzinfo=timezone.utc)
            _require(_time(point['valid_time_utc']) == stamp and point['latitude'] == float(row[7]) and
                     abs((point['longitude'] - float(row[8]) + 180) % 360 - 180) < 1e-10, 'frozen point differs from original source time or coordinate')
    elif product == 'JMA_provisional_PDF_extraction':
        with path.open('r', encoding=source.get('encoding', 'utf-8-sig'), newline='') as stream:
            all_rows = {number: row for number, row in enumerate(csv.DictReader(stream), 2)}
        selected = {number: row for number, row in all_rows.items() if row['storm_id'] == track['storm_id']}
        for point in points:
            ref = point['source_ref']
            row = all_rows[ref['source_row']]
            _require(ref['source_path'] == refs[0]['path'] and ref['source_sha256'] == refs[0]['sha256'] and
                     ref['source_columns'] == row and ref['source_row'] in selected, 'frozen provisional source row changed')
            _require(_time(point['valid_time_utc']) == _time(row.get('time_utc') or row['valid_time_utc']) and
                     point['latitude'] == float(row['latitude']) and
                     abs((point['longitude'] - float(row['longitude']) + 180) % 360 - 180) < 1e-10,
                     'frozen provisional point differs from original row')
    else:
        raise ValueError('Unsupported frozen track source product: ' + str(product))
    _require(len(points) == len(selected) and {point['source_ref']['source_row'] for point in points} == set(selected),
             'frozen track omitted or duplicated original source rows')
    return {'status': 'passed', 'raw_source_storm_fix_count': len(selected), 'frozen_fix_count': len(points),
            'all_source_rows_of_this_storm_preserved': True}, refs


def build_audit(root=ROOT, *, parent_manifest=PARENT, supplement_manifest=SUPPLEMENT):
    root = Path(root).resolve()
    parent_path = safe_path(root, parent_manifest)
    parent = EvaluationData(parent_path).assert_sources(root)
    snapshot = parent.json('inputs.json')['snapshot']
    assoc_ref = snapshot['association_manifest_ref']
    association = AssociationData(_checked(root, assoc_ref))
    evidence = association.json('track_evidence.json')
    tracks = {track['track_id']: track for track in evidence['historical_tracks']}
    _require(len(tracks) == len(evidence['historical_tracks']), 'duplicate frozen historical track')
    links = [row for row in association.json('historical/event_typhoon_links.json') if row['method'] == 'bounded_interpolation']
    events = association.json('historical/events.json')
    _require(len(events) == 36 and {link['event_id'] for link in links} == {event['event_id'] for event in events}, 'incomplete historical event coverage')
    supplement_path = safe_path(root, supplement_manifest)
    supplement = SupplementData(supplement_path).assert_sources(root)
    round2_tasks = {task['task_id'] for task in supplement.json('reference/tasks.json')}
    source_refs = [_ref(root, parent_path), assoc_ref, _ref(root, association.root / 'track_evidence.json'),
                   _ref(root, association.root / 'historical/event_typhoon_links.json'), _ref(root, association.root / 'historical/events.json'),
                   _ref(root, supplement_path), _ref(root, supplement.path('reference/tasks.json')),
                   _ref(root, root / 'src/member_d/p4_track_coverage_audit_v1.py')]
    coverage = {}
    for track_id, track in sorted(tracks.items()):
        verified, refs = verify_track_source_rows(root, track)
        source_refs.extend(refs)
        points = sorted(track['points'], key=lambda row: _time(row['valid_time_utc']))
        intervals = [_hours(a['valid_time_utc'], b['valid_time_utc']) for a, b in zip(points, points[1:])]
        coverage[track_id] = {'track_id': track_id, 'storm_id': track['storm_id'], 'name': track['storm_name'],
            'track_type': track['track_type'], 'first_archived_fix_utc': _utc(points[0]['valid_time_utc']) if points else None,
            'last_archived_fix_utc': _utc(points[-1]['valid_time_utc']) if points else None,
            'source_fix_count': len(points), 'maximum_adjacent_source_gap_hours': max(intervals) if intervals else None,
            'source_interval_hours_counts': dict(sorted(Counter(intervals).items())),
            'source_refs': refs, 'raw_row_verification': verified,
            'coverage_boundary_interpretation': 'archived_source_range_only_not_a_claim_about_cyclone_existence_or_influence'}
    rows, overall, missing_counts = [], Counter(), Counter()
    missing_node_counts, candidate_missing_classes = Counter(), Counter()
    for link in sorted(links, key=lambda row: (row['event_id'], row['storm_id'], row['track_id'])):
        track = tracks.get(link['track_id'])
        _require(track is not None, 'candidate has no frozen track registry entry')
        limit = link['rules']['maximum_source_gap_hours']
        _require(limit == 6, 'unexpected historical frozen source gap policy')
        at_time = {}
        for node in link['node_evidence']:
            row = at_time.setdefault(node['time_utc'], {'known': node['track_known'], 'missing_reason': node['missing_reason'], 'nodes': []})
            _require(row['known'] == node['track_known'] and row['missing_reason'] == node['missing_reason'], 'same-time branches disagree on source availability')
            row['nodes'].append(node['node_id'])
        times, counts, missing_nodes = [], Counter(), Counter()
        for stamp, saved in sorted(at_time.items()):
            row = classify_coverage(track['points'], stamp, max_source_gap_hours=limit)
            classification = row['classification']
            _require(saved['known'] == row['source_position_available_under_frozen_rule'], 'frozen association known/missing disagrees with original source coverage')
            row.update(published_track_known=saved['known'], published_missing_reason=saved['missing_reason'],
                       original_event_node_ids=saved['nodes'], target_position_inferred=False)
            counts[classification] += 1
            overall[classification] += 1
            if not saved['known']:
                missing_counts[classification] += 1
                missing_nodes[classification] += len(saved['nodes'])
                missing_node_counts[classification] += len(saved['nodes'])
            times.append(row)
        absent_classes = {row['classification'] for row in times if not row['published_track_known']}
        candidate_missing_classes.update(absent_classes)
        focus = (link['source_event_id'], link['storm_id']) in FOCUS_PAIRS
        has_missing = any(not row['published_track_known'] for row in times)
        rows.append({'catalog_id': link['event_id'], 'task_id': 'REF-' + link['event_id'], 'case_id': link['case_id'],
            'source_event_id': link['source_event_id'], 'track_id': link['track_id'], 'storm_id': link['storm_id'],
            'name': track['storm_name'], 'published_association_status': link['association_status'],
            'in_round02_supplement': 'REF-' + link['event_id'] in round2_tasks,
            'focus_distance_comment_with_all_positions_missing': focus, 'event_time_count': len(times),
            'known_event_times': sum(row['published_track_known'] for row in times),
            'missing_event_times': sum(not row['published_track_known'] for row in times),
            'missing_branch_node_count': sum(missing_nodes.values()), 'time_classification_counts': dict(sorted(counts.items())),
            'missing_node_classification_counts': dict(sorted(missing_nodes.items())),
            'source_coverage': coverage[link['track_id']], 'per_time': times,
            'source_acquisition_assessment': ('no_missing_candidate_positions' if not has_missing else
                'original_annual_or_provisional_table_all_rows_verified_no_internal_missing_rows; '
                'outside_range_needs_a_distinct_verified_source_with_identity_and_time_coverage; '
                'availability_of_such_source_not_established_no_extrapolation_or_label_change'),
            'candidate_exclusion_or_causal_attribution_established': False})
    focus_rows = [row for row in rows if row['focus_distance_comment_with_all_positions_missing']]
    _require(len(focus_rows) == 10 and all(row['known_event_times'] == 0 for row in focus_rows), 'focus pair coverage changed')
    unique_refs = {ref['path']: ref for ref in source_refs}
    for ref in unique_refs.values():
        _checked(root, ref)
    return {'schema_version': SCHEMA, 'status': 'complete', 'parent_run_id': parent.manifest['run_id'],
        'association_run_id': association.run_id, 'round02_supplement_run_id': supplement.manifest['run_id'],
        'method': 'frozen_bounded_interpolation_original_JMA_source_rows_coverage_audit_only',
        'summary': {'historical_event_count': len(events), 'historical_candidate_link_count': len(rows),
            'used_source_track_count': len(tracks), 'candidate_links_with_missing_times': sum(row['missing_event_times'] > 0 for row in rows),
            'event_candidate_unique_time_count': sum(overall.values()), 'classification_counts': dict(sorted(overall.items())),
            'missing_event_candidate_time_count': sum(missing_counts.values()), 'missing_time_classification_counts': dict(sorted(missing_counts.items())),
            'missing_branch_node_count': sum(missing_node_counts.values()), 'missing_branch_node_classification_counts': dict(sorted(missing_node_counts.items())),
            'candidate_link_missing_class_counts': dict(sorted(candidate_missing_classes.items())),
            'internal_source_gap_missing_time_count': missing_counts['internal_source_gap_exceeds_frozen_limit'],
            'source_internal_fix_omissions_found': 0, 'focus_candidate_link_count': len(focus_rows),
            'focus_missing_event_candidate_time_count': sum(row['missing_event_times'] for row in focus_rows),
            'focus_missing_classification_counts': dict(sum((Counter({key: val for key, val in row['time_classification_counts'].items() if key not in KNOWN_CLASSES}) for row in focus_rows), Counter()))},
        'scope': {'counting_unit': 'event_candidate_unique_UTC_time; branch_node_counts_separate',
            'outside_first_or_last_fix_does_not_establish_no_cyclone': True,
            'missing_position_does_not_establish_distance_far': True, 'candidate_registry_completeness': 'not_asserted',
            'new_source_availability_checked_online': False, 'causal_attribution_established': False,
            'positions_inferred_or_extrapolated': False, 'old_track_sources_modified': False,
            'old_unknown_or_human_labels_modified': False, 'existing_rules_changed': False,
            'source_acquisition_conclusion': 'no_internal_gap_to_fill_in_these_frozen_tables; '
                'outside_table_range_would_require_distinct_official_material_with_verified_storm_identity_and_target_times; '
                'such_material_is_not_assumed_to_exist_or_to_establish_a_position'},
        'focus_selection_note': 'Ten review-priority candidate exclusions selected for source-range audit only; not new or revised human labels.',
        'focus': [{key: row[key] for key in ('catalog_id', 'source_event_id', 'storm_id', 'name', 'event_time_count',
                  'known_event_times', 'missing_event_times', 'time_classification_counts', 'source_coverage')} for row in focus_rows],
        'tracks': list(coverage.values()), 'candidates': rows, 'source_refs': sorted(unique_refs.values(), key=lambda ref: ref['path'])}


def publish_audit(root=ROOT, *, output=OUTPUT, parent_manifest=PARENT, supplement_manifest=SUPPLEMENT):
    root = Path(root).resolve()
    report = build_audit(root, parent_manifest=parent_manifest, supplement_manifest=supplement_manifest)
    path = safe_path(root, output)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n'
    if path.exists():
        _require(path.read_text(encoding='utf-8') == content, 'Existing immutable track coverage audit differs; select a new output path')
    else:
        path.write_text(content, encoding='utf-8')
    return {'status': 'passed', 'report_ref': _ref(root, path), 'summary': report['summary']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default=OUTPUT)
    parser.add_argument('--parent-manifest', default=PARENT)
    parser.add_argument('--supplement-manifest', default=SUPPLEMENT)
    args = parser.parse_args()
    print(json.dumps(publish_audit(output=args.output, parent_manifest=args.parent_manifest,
                                   supplement_manifest=args.supplement_manifest), ensure_ascii=False, indent=2))

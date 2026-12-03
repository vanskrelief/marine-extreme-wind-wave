"""Read published v2 association evidence without recomputing scientific labels."""
from __future__ import annotations

from datetime import datetime
from collections import Counter
import json

from src.member_b.typhoon_link_reader import AssociationData, load_association, ROOT, HISTORY_INDEX
from src.member_b.stage3_handoff_reader import digest
from src.member_b.stage3_handoff_reader import safe_path

MODES = {'strict_operational': '严格业务模式',
         'retrospective_issued_as_of': '事后按发布时间回看'}
STATUSES = {'single_candidate_support': '支持一个已提供的候选台风',
            'multiple_candidate_support': '支持多个已提供的候选台风',
            'unknown': '资料不足，关联未知',
            'insufficient_evidence': '已知证据未达到关联判据'}
REASONS = {'one_or_more_candidates_have_unknown_event_times': '一个或多个候选在部分事件时刻缺少合格定位',
           'some_event_times_unknown': '部分事件时刻缺少合格定位',
           'no_eligible_tracks': '没有满足该模式可用性要求的路径资料',
           'no_candidate_tracks': '没有可用候选路径',
           'no_candidate_tracks_supplied': '未提供满足该模式要求的候选路径',
           'all_supplied_candidates_cover_all_event_times': '已提供候选均覆盖全部事件时刻'}
SELECTION_REASONS = {'issue_after_as_of': '报文发布晚于起报',
                     'bulletin_older_than_max_age': '报文距起报过久',
                     'not_locally_held_at_as_of': '缺少起报时本地持有证据',
                     'local_availability_not_proven': '缺少起报时本地持有证据',
                     'local_reception_time_unknown': '起报时本地接收时间未知',
                     'local_reception_after_as_of': '本地接收晚于起报',
                     'superseded_by_newer_eligible_bulletin': '已有更新的合格报文',
                     'archived_after_as_of': '本地归档晚于起报'}


def snapshot(reader, event_id, chain='forecast', mode='strict_operational'):
    """Retain source hashes and pointers alongside every copied event/link record."""
    event = reader.event(event_id, chain, mode)
    links = reader.links(event_id, chain, mode, event['method'])
    event_file = ('forecast/retrospective_events.json' if mode == 'retrospective_issued_as_of'
                  else chain+'/events.json')
    link_file = chain+'/event_typhoon_links.json'
    manifest = reader.manifest
    envelopes = []
    for name, selected in ((event_file, [event]), (link_file, links)):
        rows = reader.json(name)
        for row in selected:
            envelopes.append({'value': row, 'source': {
                'association_run_id': reader.run_id, 'entry_key': name,
                'sha256': manifest['files'][name], 'json_pointer': '/'+str(rows.index(row))}})
    selection = None
    if chain == 'forecast':
        cycles = reader.json('forecast/cycles.json')
        index = next(i for i, row in enumerate(cycles) if row['cycle_id'] == event['cycle_id'])
        selection = cycles[index]['selections'][mode]
        envelopes.append({'value': selection, 'source': {
            'association_run_id': reader.run_id, 'entry_key': 'forecast/cycles.json',
            'sha256': manifest['files']['forecast/cycles.json'],
            'json_pointer': f'/{index}/selections/{mode}'}})
    return {'status': 'available', 'chain': chain, 'availability_mode': mode,
            'association_run_id': reader.run_id,
            'manifest_path': (reader.root/'manifest.json').relative_to(ROOT).as_posix(),
            'manifest_sha256': digest(reader.root/'manifest.json'),
            'sources': {k: manifest['identity'][k] for k in
                        ('forecast_run_id', 'forecast_manifest_sha256', 'historical_index_sha256')},
            'event': event, 'links': links, 'selection': selection, 'evidence': envelopes,
            'parameters': manifest['identity']['parameters']}


def forecast_snapshot(data, event_id, mode='strict_operational'):
    try:
        reader = load_association(forecast_run_id=data.run_id)
        reader.assert_sources(forecast_manifest_sha256=data.contract['source']['manifest_sha256'])
        return snapshot(reader, event_id, mode=mode)
    except (ValueError, OSError, KeyError) as error:
        return unavailable(mode, str(error))


def historical_snapshot(data, event_id, *, reader=None, index_sha256=None):
    try:
        if index_sha256 is None:
            index = ROOT/HISTORY_INDEX
            if json.loads(index.read_text(encoding='utf-8')) != data.index:
                raise ValueError('historical index changed; reload the catalog')
            index_sha256 = digest(index)
            reader = load_association()
        if reader is None:
            raise ValueError('historical association release unavailable')
        reader.assert_sources(historical_index_sha256=index_sha256)
        return snapshot(reader, event_id, chain='historical')
    except (ValueError, OSError, KeyError) as error:
        result = unavailable('strict_operational', str(error))
        result['chain'] = 'historical'
        return result


def replay_snapshot(context, event_id, mode='strict_operational'):
    """Use the replay's pinned association release even after the active source moves."""
    try:
        ref = context['p4_04b']['association_release']
        path = safe_path(ROOT, ref['manifest_path'])
        if digest(path) != ref['manifest_sha256']:
            raise ValueError('Replay association manifest changed')
        reader = AssociationData(path)
        if reader.run_id != ref['run_id']:
            raise ValueError('Replay association identity differs')
        reader.assert_sources(forecast_run_id=context['source_run_id'],
                              forecast_manifest_sha256=context['p4_04b']['forecast_manifest_sha256'])
        value = snapshot(reader, event_id, mode=mode)
        if value['event']['cycle_id'] != context['cycle_id']:
            raise ValueError('Replay association cycle differs')
        return value
    except (ValueError, OSError, KeyError) as error:
        return unavailable(mode, str(error))


def unavailable(mode, reason):
    return {'status': 'unavailable', 'availability_mode': mode, 'diagnostic': reason,
            'event': None, 'links': [], 'evidence': []}


def presentation(value):
    mode = ('历史最佳路径证据（事后资料）' if value.get('chain') == 'historical'
            else MODES[value['availability_mode']])
    if value['status'] != 'available':
        return {'mode': mode, 'conclusion': '关联证据暂不可用：资料缺失或版本未匹配。',
                'notes': ['请重新加载对应版本；当前不展示旧版本关联结论或路径。'], 'rows': []}
    event = value['event']
    status = STATUSES.get(event['association_status'], event['association_status'])
    storms = '、'.join(event.get('supported_storm_ids', []))
    conclusion = status + ('：'+storms if storms else '') + '。'
    notes = ['结论限定为已提供的候选，候选清单完整性未获证明；未知不表示排除台风，关联支持不证明因果。',
             '采用已发布的有界插值方法。地图圆点表示源时刻定位，空心菱形表示插值定位，缺口保留。']
    if value['chain'] == 'forecast':
        notes.append('严格业务模式只接受起报时已持有的合格资料。' if value['availability_mode']=='strict_operational'
                     else '事后回看仅表示报文发布时间不晚于起报时刻，不证明当时已在本地持有或实时运行。')
    reason = event.get('coverage_reason')
    if reason:
        notes.append(REASONS.get(reason, '覆盖原因代码：'+reason))
    excluded = (value.get('selection') or {}).get('excluded', [])
    counts = Counter(reason for row in excluded for reason in row.get('reasons', []))
    if counts:
        notes.append('未准入报文原因（同份可有多项）：'+'；'.join(
            SELECTION_REASONS.get(code, code)+f' {count} 份' for code, count in sorted(counts.items()))+'。完整报文时间和来源见 JSON。')
    rows = []
    for link in value['links']:
        rows.append({'候选台风': link.get('storm_id', '—'), '机构': link.get('agency', '—'),
                     '结论': {'supported': '支持', 'unknown': '未知',
                              'insufficient_evidence': '证据未达判据'}.get(link['association_status'], link['association_status']),
                     '已知时次数/事件时次数': f"{link.get('known_event_times', 0)}/{link.get('event_time_count', 0)}",
                     '最长连续满足节点数': link.get('max_associated_path_nodes', 0),
                     '报文发布时间 UTC': link.get('issue_time_utc') or '—',
                     '本地归档时间 UTC': link.get('archived_at_utc') or '—'})
    p = value['parameters']
    notes.append(f"判据：{p['radius_km']:g} km 内面积占比至少 {p['minimum_area_fraction']:.0%}，"
                 f"沿对象路径连续至少 {p['minimum_consecutive_nodes']} 个节点；最大源定位间隔 {p['max_source_gap_hours']:g} h。")
    return {'mode': mode, 'conclusion': conclusion, 'notes': notes, 'rows': rows}


def assert_forecast_snapshot(value, data, cycle, event_id):
    if value['status'] == 'available' and (
            value['chain'] != 'forecast' or value['event']['event_id'] != event_id
            or value['event']['cycle_id'] != cycle
            or value['sources']['forecast_run_id'] != data.run_id
            or value['sources']['forecast_manifest_sha256'] != data.contract['source']['manifest_sha256']):
        raise ValueError('关联证据与预报事件版本不匹配')


def map_layers(value, time=None):
    """Only render published node evidence; never bridge an unknown node/time."""
    points, lines, by_time = [], [], {}
    mode_label = presentation(value)['mode']
    for link in value.get('links', []):
        known = {}
        for node in link.get('node_evidence', []):
            point = node.get('point')
            if not node.get('track_known') or not point:
                continue
            when = node['time_utc']
            kind = '源时刻定位' if point['status'] == 'exact' else '有界插值定位'
            storm = str(link.get('storm_id', '候选台风'))
            feature = {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates':
                       [point['longitude'], point['latitude']]}, 'properties': {
                       'label': storm+' · '+kind, 'time': when, 'valid_time_utc': when,
                       'detail': mode_label+' · '+when,
                       'point_status': point['status'], 'storm_id': storm}}
            known[when] = feature
        previous = None
        for when, point in sorted(known.items()):
            points.append(point)
            by_time.setdefault(when, []).append(point)
            if previous is not None:
                gap = (datetime.fromisoformat(when)-datetime.fromisoformat(previous['properties']['time'])).total_seconds()/3600
                if 0 < gap <= 3:
                    lines.append({'type': 'Feature', 'geometry': {'type': 'LineString', 'coordinates':
                                 [previous['geometry']['coordinates'], point['geometry']['coordinates']]},
                                  'properties': {'label': point['properties']['label']}})
            previous = point
    collection = lambda features: {'type': 'FeatureCollection', 'features': features}
    return {'track': collection(lines+points), 'current': collection(by_time.get(time, [])),
            'association_tracks_by_time': by_time, 'show_track_layer': bool(points)}


def render_evidence(value, key):
    import streamlit as st
    shown = presentation(value)
    st.write(shown['conclusion'])
    st.caption('资料模式：'+shown['mode'])
    if shown['rows']:
        st.dataframe(shown['rows'], hide_index=True, width='stretch')
    for note in shown['notes']:
        st.caption(note)
    if value['status'] == 'available':
        st.download_button('下载台风关联依据（JSON）', json.dumps(value, ensure_ascii=False, indent=2),
                           file_name='association_v2.json', mime='application/json', key=key)
    else:
        with st.expander('关联读取诊断（维护用）'):
            st.code(value['diagnostic'], language=None)

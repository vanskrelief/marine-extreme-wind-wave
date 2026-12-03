"""Build the report from the exact published event selected on the map."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
from io import StringIO
import json

from src.member_b.vis_event_series import ACTIVE, ABSENT, UNKNOWN
from src.member_c.association_view import presentation as association_presentation
from src.member_c.forecast_labels import time_label
from src.member_c.report_presentation import md_table, number, peak_rows


PROCESS_STATUS = {ACTIVE: '事件活跃', ABSENT: '本时刻无此事件', UNKNOWN: '资料不足'}
BOUNDARY_FLAGS = {
    'left_time_censored': '起始可能受时间窗截断',
    'right_time_censored': '结束可能受时间窗截断',
    'spatial_boundary_touched': '触及空间边界',
    'invalid_boundary_touched': '邻接无效格点',
    'analysis_boundary_touched': '触及共同分析范围边界',
    'threshold_gap_boundary_touched': '邻接缺少阈值的格点',
    'previous_support_unknown': '起始前缺少共同分析支持',
    'next_support_unknown': '结束后缺少共同分析支持',
}


def build_context_report(window, event_id, *, event_label=None, association=None,
                         source_label=None, selected_time=None, generated_at=None):
    reader, cid = window.reader, window.context_id
    context = reader.context(cid)
    if context != window.context or event_id not in window.events:
        raise ValueError('报告事件与当前地图资料窗不一致。')

    event = window.events[event_id]
    event_series = reader.event_process(cid, event_id)
    rows = event_series['rows']
    if tuple(row['valid_time_utc'] for row in rows) != window.times:
        raise ValueError('事件过程与当前资料窗时间轴不一致。')
    active = [row for row in rows if row['event_status'] == ACTIVE]
    if not active:
        raise ValueError('所选事件在当前资料窗没有成员格点。')
    if selected_time is not None and selected_time not in window.times:
        raise ValueError('地图时刻不属于当前资料窗。')
    peak = reader.summary(cid)['events'][event_id]

    if association and association['status'] == 'available':
        associated_event, source = association['event'], association['sources']
        matches_context = (source.get('vis_run_id'), source.get('context_id')) == (reader.run_id, cid)
        matches_history = (context['mode'] == 'history'
                           and associated_event.get('case_id') == context['case_id']
                           and associated_event.get('source_run_id') == context['source_run_id']
                           and associated_event.get('source_event_id') in event['source_event_ids'])
        chain = 'forecast' if context['mode'] == 'forecast' else 'historical'
        if (associated_event['event_id'] != event_id or association['chain'] != chain
                or not (matches_context or matches_history)):
            raise ValueError('台风关联证据与当前地图事件不一致。')

    start, end = active[0]['valid_time_utc'], active[-1]['valid_time_utc']
    span = datetime.fromisoformat(end.replace('Z', '+00:00')) - datetime.fromisoformat(start.replace('Z', '+00:00'))
    source_events = event['source_events']
    flags = sorted({flag for source in source_events for flag in BOUNDARY_FLAGS
                    if source.get(flag) or flag in source.get('boundary_flags', ())})
    maximum_area = max(row['area_km2'] for row in active)
    report = {
        'schema_version': 'map-event-report-1',
        'generated_at_utc': generated_at or datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'source_label': source_label,
        'event_label': event_label or '所选风浪事件',
        'event_id': event_id,
        'release': {'manifest_path': reader.manifest_path, 'manifest_sha256': reader.manifest_sha256,
                    'run_id': reader.run_id, 'context_id': cid},
        'context': context,
        'event': event,
        'summary': {
            'start_utc': start, 'end_utc': end, 'sampled_span_hours': span.total_seconds() / 3600,
            'active_frame_count': len(active), 'boundary_flags': flags, **peak,
            'maximum_instant_area_km2': maximum_area,
            'maximum_instant_area_times_utc': [row['valid_time_utc'] for row in active
                                               if row['area_km2'] == maximum_area],
        },
        'selected_time_utc': selected_time,
        'event_series_source': event_series['source'],
        'event_process': [{**row, 'lead_hours': None if context['lead_hours'] is None else context['lead_hours'][i]}
                          for i, row in enumerate(rows)],
        'association_v2': association,
    }
    report['brief_id'] = sha256(_json(report)).hexdigest()
    return report


def _coordinates(point):
    latitude = point['latitude']
    longitude = (point['longitude'] + 180) % 360 - 180
    return f"{abs(latitude):g}°{'N' if latitude >= 0 else 'S'}，{abs(longitude):g}°{'E' if longitude >= 0 else 'W'}"


def _process_record(row, forecast):
    record = {'有效时刻': time_label(row['valid_time_utc'])}
    if forecast:
        record['预报时效'] = f"+{row['lead_hours']:g} h"
    return {**record, '状态': PROCESS_STATUS[row['event_status']], '事件面积': number(row['area_km2'], 'km²'),
            '风速峰值': number(row['wind_peak_ms'], 'm/s'), '有效波高峰值': number(row['wave_peak_m'], 'm')}


def context_report_model(report):
    context, summary = report['context'], report['summary']
    forecast = context['mode'] == 'forecast'
    frame = context['time_window']
    event = {'area': number(summary['maximum_instant_area_km2'], 'km²')}
    for name in ('wind', 'wave'):
        peak = summary[name + '_peak']
        at = peak['occurrences']
        event[name] = number(peak['value'], peak['unit'])
        event[name + '_time'] = '、'.join(dict.fromkeys(time_label(row['valid_time_utc']) for row in at)) or '—'
        event[name + '_position'] = _coordinates(at[0]) if at else '—'

    header = [report['source_label'] or context['case_id'],
              f"报告生成于 {time_label(report['generated_at_utc'])}",
              f"资料窗 {time_label(frame['start_utc'])} 至 {time_label(frame['end_utc'])}"]
    if forecast:
        header.insert(0, f"ECMWF IFS 风浪预报 {time_label(context['init_time'])} 起报")
    event_start, event_end = time_label(summary['start_utc']), time_label(summary['end_utc'])
    conclusion = [f"{report['event_label']} 在本资料窗的首末样本为 {event_start} 至 {event_end}，"
                  f"相隔 {summary['sampled_span_hours']:g} 小时，共 {summary['active_frame_count']} 个活跃时次。"]
    if summary['boundary_flags']:
        conclusion.append('范围提示　' + '、'.join(BOUNDARY_FLAGS[flag] for flag in summary['boundary_flags']) + '。')
    sections = [
        {'title': '事件概况', 'paragraphs': conclusion, 'rows': []},
        {'title': '关键指标', 'paragraphs': [
            '风峰与浪峰在所选事件成员格点内分别取值，峰时与位置可能不同。位置栏展示代表格点，所有并列位置见技术依据。',
            '最大瞬时事件面积 ' + event['area'] + '，出现于 ' +
            '、'.join(time_label(t) for t in summary['maximum_instant_area_times_utc']) + '。',
        ], 'rows': peak_rows(event)},
    ]
    rows = report['event_process']
    if report['selected_time_utc']:
        current = next(row for row in rows if row['valid_time_utc'] == report['selected_time_utc'])
        sections.append({'title': '地图所选时刻', 'paragraphs': [], 'rows': [_process_record(current, forecast)]})
    sections.append({'title': '逐时事件过程', 'paragraphs': [
        f"样本间隔为 {frame['sample_interval_hours']:g} 小时。所列数值取自对应时刻的事件成员格点，完整资料窗的状态见技术依据及 CSV。",
    ], 'rows': [_process_record(row, forecast) for row in rows if row['event_status'] == ACTIVE]})

    if report['association_v2']:
        evidence = association_presentation(report['association_v2'])
        sections.append({'title': '台风关联依据', 'paragraphs': [evidence['mode'], evidence['conclusion'], *evidence['notes']],
                         'rows': evidence['rows']})
    else:
        sections.append({'title': '台风关联依据', 'paragraphs': ['当前事件暂无与本资料窗匹配的台风关联证据。'], 'rows': []})
    if forecast:
        sections.append({'title': '预报更新对比', 'paragraphs': ['当前事件没有同范围的已发布跨轮匹配对照。'], 'rows': []})

    baselines = sorted({row['baseline_id'] for row in context['coverage_by_time'] if row.get('baseline_id')})
    rules = sorted({row['rule_version'] for row in report['event']['source_events'] if row.get('rule_version')})
    used = {key: '、'.join(values) for key, values in (('UTC 月 P95 基准', baselines), ('识别规则版本', rules)) if values}
    used.update({'事件 ID': report['event_id'], '资料版本': report['release']['run_id']})
    sections.append({'title': '数据与阅读说明', 'paragraphs': [
        '首末样本跨度由已识别时次确定。事件可能在资料窗之外开始或结束。',
    ], 'rows': [{'项目': key, '值': value} for key, value in used.items()]})
    return {'title': '预报风浪分析报告' if forecast else '历史风浪分析报告',
            'header': header, 'event_label': report['event_label'], 'event': event, 'sections': sections}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode('utf-8')


def export_context_report(report, model):
    markdown = ['# ' + model['title'], '## ' + model['event_label'], *model['header']]
    html = ['<h1>' + escape(model['title']) + '</h1>', '<h2>' + escape(model['event_label']) + '</h2>']
    html.extend('<p>' + escape(value) + '</p>' for value in model['header'])
    for section in model['sections']:
        title, paragraphs, rows = section['title'], section['paragraphs'], section['rows']
        markdown.extend(['## ' + title, *paragraphs, md_table(rows)])
        html.append('<h2>' + escape(title) + '</h2>')
        html.extend('<p>' + escape(value) + '</p>' for value in paragraphs)
        if rows:
            columns = list(rows[0])
            heading = ''.join('<th>' + escape(key) + '</th>' for key in columns)
            body = ''.join('<tr>' + ''.join('<td>' + escape(str(row[key])) + '</td>' for key in columns)
                           + '</tr>' for row in rows)
            html.append('<table><thead><tr>' + heading + '</tr></thead><tbody>' + body + '</tbody></table>')
    page = ('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>风浪分析报告</title><style>body{max-width:960px;margin:32px auto;padding:0 18px;'
            'font:16px/1.65 system-ui,sans-serif;color:#243348;overflow-wrap:anywhere}'
            'table{border-collapse:collapse;width:100%}th,td{border:1px solid #d9e1eb;text-align:left;padding:8px}'
            'th{background:#eff4fa}@media print{h2{break-after:avoid}tr{break-inside:avoid}}'
            '</style></head><body>' + ''.join(html) + '</body></html>')
    process = report['event_process']
    buffer = StringIO(newline='')
    writer = csv.DictWriter(buffer, fieldnames=list(process[0]))
    writer.writeheader()
    writer.writerows(process)
    files = {
        'brief.html': page.encode('utf-8'),
        'brief.md': ('\n\n'.join(line for line in markdown if line) + '\n').encode('utf-8'),
        'brief.json': _json(report),
        'process_series.csv': buffer.getvalue().encode('utf-8-sig'),
    }
    files['manifest.json'] = _json({'brief_id': report['brief_id'], 'release': report['release'],
                                    'event_id': report['event_id'],
                                    'files': {name: sha256(data).hexdigest() for name, data in files.items()}})
    return files

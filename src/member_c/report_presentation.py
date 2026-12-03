"""把已有证据快照整理为中文报告；不重新识别事件或计算影响时段。"""
import html
from src.member_c.forecast_labels import cycle_label, time_label


STATES = {'triggered': '达到限制条件', 'not_triggered': '未达到限制条件',
          'insufficient_information': '暂无法判断'}
VARIABLES = {'wind_ms': '风速', 'hs_m': '有效波高'}


def number(value, unit='', signed=False):
    if value is None:
        return '—'
    return (f'{value:+,.2f}' if signed else f'{value:,.2f}') + (' '+unit if unit else '')


def times_label(values, fallback=None):
    times = values or ([fallback] if fallback else [])
    return '、'.join(time_label(v) for v in times) or '暂无峰值时间'


def change_text(value, unit):
    if value is None:
        return '暂不提供变化结论'
    if value == 0:
        return '不变'
    return ('增加 ' if value > 0 else '减少 ') + number(abs(value), unit)


def shift_text(value):
    if value is None:
        return '暂不提供唯一峰时变化，完整峰时记录见技术附件'
    if value == 0:
        return '时间不变'
    return ('推迟 ' if value > 0 else '提前 ') + number(abs(value), '小时')


def fields(group):
    return {item['label']: item['value'] for item in group['items']}


def target_label(target, kind):
    geometry = target['geometry']
    if kind == 'point':
        lon, lat = geometry['coordinates']
        return f'演示点：{lat:g}°N，{lon:g}°E'
    # 地理坐标仅格式化目标范围，面积和时段均读取已发布值。
    rings = geometry['coordinates'] if geometry['type'] == 'Polygon' else [
        ring for polygon in geometry['coordinates'] for ring in polygon]
    coords = [point for ring in rings for point in ring]
    return (f"演示作业区：{min(p[1] for p in coords):g}—{max(p[1] for p in coords):g}°N，"
            f"{min(p[0] for p in coords):g}—{max(p[0] for p in coords):g}°E")


def impact_model(group, kind):
    values = fields(group)
    raw_rule = values['演示规则及版本']
    rule = raw_rule if kind == 'point' else raw_rule['cell']
    # 发布规则当前为 >= / OR；不把其他规则默认为同一中文条件。
    comparisons = {'>=': '≥', '>': '>', '<=': '≤', '<': '<', '==': '='}
    logic = {'OR': '或', 'AND': '且'}
    if rule['comparison'] not in comparisons or rule['logic'] not in logic:
        raise ValueError('报告展示尚不支持此目标规则，请核对规则配置。')
    op, join = comparisons[rule['comparison']], logic[rule['logic']]
    rule_text = f"风速 {op} {rule['wind_limit_ms']:g} m/s，{join}有效波高 {op} {rule['hs_limit_m']:g} m。"
    if kind == 'area':
        regional = raw_rule['regional']
        rule_text += (f"区域判断要求可判定面积覆盖率至少 {regional['minimum_rule_decidable_coverage']:.0%}，"
                      f"达到条件的已知面积占区域代表面积至少 {regional['minimum_triggered_fraction_of_represented_area']:.0%}。")
    hours = values['触发时长']
    pending = values['信息不足时长']
    if hours is None:
        conclusion = '当前尚无完整的达到条件时长结论。'
    elif hours > 0:
        conclusion = f'分析时段内，达到限制条件的估计时长为 {number(hours, "小时")}。'
    elif pending is None or pending > 0:
        conclusion = '已有可判定时段未达到限制条件；其余时段暂无法判断。'
    else:
        conclusion = '整个分析时段未达到所配置的限制条件。'
    if hours is not None and hours > 0 and (pending is None or pending > 0):
        conclusion += '另有时段暂无法判断，未计入条件已解除的时段。'
    rows = []
    for interval in values['发布时窗及边界截断']:
        rows.append({'开始时间': time_label(interval['window_start']),
                     '结束时间': time_label(interval['window_end']),
                     '影响判断': STATES.get(interval['state'], '暂无法判断'),
                     '估计时长': number(interval['estimated_duration_hours'], '小时'),
                     '达到条件的指标': '、'.join(VARIABLES.get(v, '其他指标') for v in interval['triggered_variables']) or '无'})
    return {'kind': kind, 'title': '目标点影响' if kind == 'point' else '作业区影响',
            'target': target_label(values['目标定义'], kind), 'rule': rule_text,
            'start': time_label(values['窗口开始 UTC']), 'end': time_label(values['窗口结束 UTC']),
            'triggered_hours': number(hours, '小时'), 'pending_hours': number(pending, '小时'),
            'has_pending': pending is None or pending > 0,
            'conclusion': conclusion, 'rows': rows}


def comparison_models(group):
    # 多条修订按“旧轮”分组，不遗漏分裂/合并时发布的其他比较。
    groups = []
    for item in group['items']:
        if item['label'] == '旧轮':
            groups.append({})
        if groups:
            groups[-1][item['label']] = item['value']
    results = []
    for values in groups:
        times = values['共同有效时刻 UTC'] or []
        comparable = values['比较状态'] == 'comparable_on_observed_support' and values['共同支持说明']['status'] == 'comparable'
        rows = []
        if comparable:
            for label, field, unit in [('风速峰值', '风峰变化（新−旧）', 'm/s'),
                                        ('有效波高峰值', '浪峰变化（新−旧）', 'm'),
                                        ('最大瞬时事件面积', '最大面积变化（新−旧）', 'km²')]:
                rows.append({'比较指标': label, '新版相对上版': change_text(values.get(field), unit)})
            rows.append({'比较指标': '浪峰时间', '新版相对上版': shift_text(values.get('浪峰时移（正值推迟）'))})
        results.append({'title': cycle_label(values['旧轮'])+' → '+cycle_label(values['新轮']),
                        'window': time_label(times[0])+' → '+time_label(times[-1]) if times else '暂无统一比较时段',
                        'rows': rows, 'note': '' if comparable else '这两版暂不支持完整比较，本报告不提供增强或减弱结论。'})
    return results


def report_model(brief, *, include_demo_impacts=False):
    """普通中文报告聚焦事件；演示目标仅供内部显式调用，原技术快照保留。"""
    groups = {g['title']: g for g in brief['sections']}
    context = fields(groups['版本与资料状态'])
    values = fields(groups['本轮事件（完整预报窗口）'])
    name = f"风浪事件 {values['事件序号']}" if values.get('事件序号') is not None else '所选风浪事件'
    event = {'name': name, 'start': time_label(values['开始 UTC']), 'end': time_label(values['结束 UTC']),
             'wind': number(values['风峰'], 'm/s'), 'wave': number(values['浪峰'], 'm'),
             'area': number(values['最大瞬时面积'], 'km²'),
             'wind_time': times_label(values.get('全部风峰时间 UTC'), values['风峰时间 UTC']),
             'wave_time': times_label(values.get('全部浪峰时间 UTC'), values['浪峰时间 UTC'])}
    for prefix, key in [('风峰', 'wind_position'), ('浪峰', 'wave_position')]:
        lat, lon = values[prefix+'纬度'], values[prefix+'经度']
        event[key] = '—' if lat is None or lon is None else f'{lat:g}°N，{lon:g}°E'
    flags = values.get('边界标记') or []
    event['extent_note'] = '事件时段表示本版预报中已识别的样本范围。'
    if flags:
        event['extent_note'] += '事件涉及分析边界，显示的开始、结束或空间范围可能被截断。'
    event['peak_note'] = '风峰与浪峰是整个事件范围内的极值，可能出现在不同地点。'
    if len(values.get('全部风峰时间 UTC') or []) > 1 or len(values.get('全部浪峰时间 UTC') or []) > 1:
        event['peak_note'] += '存在并列峰时；表中列出全部峰时，位置展示已发布的代表位置。'
    impacts = ([impact_model(groups['演示点影响（固定任务窗口）'], 'point'),
                impact_model(groups['演示作业区影响（固定任务窗口）'], 'area')]
               if include_demo_impacts else [])
    conclusion = [f"本版预报识别到{name}，事件时段为 {event['start']} 至 {event['end']}。",
                  f"全事件风峰为 {event['wind']}，全事件浪峰为 {event['wave']}，最大瞬时事件面积为 {event['area']}。"]
    if values['风峰'] is None or values['浪峰'] is None:
        conclusion[1] += '尚未发布的指标以“—”表示。'
    conclusion += [item['target']+'。'+item['conclusion'] for item in impacts]
    comparisons = comparison_models(groups['相对前轮修订（仅共同窗口）'])
    association = None
    if 'association_v2' in brief:
        from src.member_c.association_view import presentation
        association = presentation(brief['association_v2'])
        conclusion.append(association['mode']+'：'+association['conclusion'])
    verification = None
    if 'continuous_verification' in brief:
        from src.member_c.verification_presentation import report_summary
        verification = report_summary(brief['continuous_verification'])
    return {'title': '预报风浪分析报告', 'cycle': cycle_label(brief['cycle_id']),
            'association': association, 'verification':verification,
            'generated': time_label(brief['generated_at_utc']), 'event': event,
            'forecast_start': time_label(context['预报开始 UTC']), 'forecast_end': time_label(context['预报结束 UTC']),
            'conclusion': conclusion, 'impacts': impacts, 'comparisons': comparisons,
            'comparison_note': '当前事件没有已发布的前版对照；本报告仅展示本版结果。' if not comparisons else '',
            'scope_note': ('事件指标对应所选事件的完整预报窗口；目标影响对应同版预报下的固定分析时段，未限定为该事件造成的影响。'
                           if include_demo_impacts else '事件指标对应所选事件的完整预报窗口；更新对比限定为两版共同覆盖时段。'),
            'appendix': ['数据来源：ECMWF IFS 风浪预报。本报告读取已发布的分析成果。',
                        '时间统一采用 UTC；北京时间为 UTC 加 8 小时。',
                        '事件时段基于离散采样识别，可能受预报时间和研究区域边界截断。',
                        '预报更新只比较相同的未来时段和共同可分析范围，不能把覆盖时段差异解释为增强或减弱。',
                        '原始编号、规则版本、逐项数据来源、完整边界标记及内部记录保存在技术依据文件中。']
                        + (['目标及限制条件为项目演示配置；未达到条件不等于安全，不构成作业许可。',
                            '影响时段按每 3 小时采样估计，末端样本不额外延长，端点不表示实际越限瞬间。']
                           if include_demo_impacts else [])}


def md_table(rows):
    if not rows:
        return ''
    columns = list(rows[0])
    def cell(value): return str(value).replace('|', '\\|').replace('\n', ' ')
    return '\n'.join(['| '+' | '.join(columns)+' |', '| '+' | '.join(['---']*len(columns))+' |']+
                     ['| '+' | '.join(cell(row[c]) for c in columns)+' |' for row in rows])


def peak_rows(event):
    return [{'指标': '全事件风峰', '数值': event['wind'], '峰值时间': event['wind_time'], '位置': event['wind_position']},
            {'指标': '全事件浪峰', '数值': event['wave'], '峰值时间': event['wave_time'], '位置': event['wave_position']}]


def report_markdown(model):
    event = model['event']
    lines = ['# '+model['title'], '预报起报时间：'+model['cycle'], '报告生成时间：'+model['generated'],
             '完整预报覆盖：'+model['forecast_start']+' → '+model['forecast_end'],
             '## 中文结论'] + model['conclusion']
    lines += ['## 关键指标', md_table(peak_rows(event)), '最大瞬时事件面积：'+event['area'],
              event['peak_note'], event['extent_note'], model['scope_note']]
    if model.get('association'):
        a = model['association']
        lines += ['## 台风关联依据', '资料模式：'+a['mode'], a['conclusion'], md_table(a['rows']), *a['notes']]
    if model.get('verification'):
        v = model['verification']
        lines += ['## '+v['title'],v['note'],md_table(v['rows']),*v['notes']]
    if model['impacts']:
        lines += ['## 目标影响与时段']
    for impact in model['impacts']:
        lines += ['### '+impact['target'], impact['rule'], '分析时段：'+impact['start']+' → '+impact['end'],
                  impact['conclusion'], md_table(impact['rows'])]
        if impact['has_pending']:
            lines += ['待补充资料时段：'+impact['pending_hours']+'，不计为已解除限制。']
    lines += ['## 预报更新对比']
    if model['comparison_note']:
        lines.append(model['comparison_note'])
    for comparison in model['comparisons']:
        lines += ['### '+comparison['title'], '统一比较时段：'+comparison['window'], comparison['note'], md_table(comparison['rows'])]
    lines += ['## 附录：数据与阅读说明'] + ['- '+v for v in model['appendix']]
    return '\n\n'.join(line for line in lines if line)+'\n'


def report_html(model):
    # HTML 是排版后的报告，逐项转义文本，避免把技术字段或意见作为 HTML 执行。
    esc = lambda value: html.escape(str(value))
    def paragraph(text): return '<p>'+esc(text)+'</p>' if text else ''
    def table(rows):
        if not rows:
            return ''
        cols = list(rows[0])
        return '<div class="table"><table><thead><tr>'+''.join('<th>'+esc(c)+'</th>' for c in cols)+\
            '</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(row[c])+'</td>' for c in cols)+'</tr>' for row in rows)+'</tbody></table></div>'
    event = model['event']
    parts = ['<h1>'+esc(model['title'])+'</h1>', paragraph('预报起报时间：'+model['cycle']),
             paragraph('报告生成时间：'+model['generated']),
             paragraph('完整预报覆盖：'+model['forecast_start']+' → '+model['forecast_end']), '<h2>中文结论</h2>']
    parts += [paragraph(v) for v in model['conclusion']]
    parts += ['<h2>关键指标</h2>', table(peak_rows(event)), paragraph('最大瞬时事件面积：'+event['area']),
              paragraph(event['peak_note']), paragraph(event['extent_note']), paragraph(model['scope_note'])]
    if model.get('association'):
        a = model['association']
        parts += ['<h2>台风关联依据</h2>', paragraph('资料模式：'+a['mode']), paragraph(a['conclusion']),
                  table(a['rows']), *[paragraph(note) for note in a['notes']]]
    if model.get('verification'):
        v = model['verification']
        parts += ['<h2>'+esc(v['title'])+'</h2>',paragraph(v['note']),table(v['rows']),
                  *[paragraph(note) for note in v['notes']]]
    if model['impacts']:
        parts.append('<h2>目标影响与时段</h2>')
    for impact in model['impacts']:
        parts += ['<h3>'+esc(impact['target'])+'</h3>', paragraph(impact['rule']),
                  paragraph('分析时段：'+impact['start']+' → '+impact['end']), paragraph(impact['conclusion']), table(impact['rows'])]
        if impact['has_pending']:
            parts.append(paragraph('待补充资料时段：'+impact['pending_hours']+'，不计为已解除限制。'))
    parts += ['<h2>预报更新对比</h2>', paragraph(model['comparison_note'])]
    for comparison in model['comparisons']:
        parts += ['<h3>'+esc(comparison['title'])+'</h3>', paragraph('统一比较时段：'+comparison['window']),
                  paragraph(comparison['note']), table(comparison['rows'])]
    parts += ['<h2>附录：数据与阅读说明</h2>', '<ul>'+''.join('<li>'+esc(v)+'</li>' for v in model['appendix'])+'</ul>']
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>预报风浪分析报告</title><style>body{max-width:1060px;margin:40px auto;padding:0 24px;color:#243348;background:#fff;'
            'font:16px/1.8 "Microsoft YaHei",sans-serif}h1,h2,h3{line-height:1.4}h2{border-bottom:1px solid #ddd;padding-bottom:8px;margin-top:32px}'
            'table{border-collapse:collapse;width:100%;font-size:14px}th,td{border:1px solid #d9e1eb;padding:10px;text-align:left;vertical-align:top}'
            'th{background:#eff4fa}.table{overflow-x:auto}p,td{overflow-wrap:anywhere}@media print{body{margin:0}h2,h3{break-after:avoid}tr{break-inside:avoid}}'
            '</style></head><body>'+''.join(parts)+'</body></html>')

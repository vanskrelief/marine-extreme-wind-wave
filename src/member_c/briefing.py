"""确定性证据简报：数值只读、版本隔离、离线导出。"""
from datetime import datetime, timezone
import hashlib
import io
import json
import zipfile
from src.member_c.review_store import subjects, subject_key, DECISIONS, canonical

CORE_TEMPLATE_VERSION = '1.5.0'


def build_brief(data, cycle, event_id, store, generated_at=None, *, include_demo_impacts=True,
                association=None, verification=None):
    event_key = f'events/cycles/{cycle}/events.json'
    events = data.read_json(event_key)
    ei = next((i for i,e in enumerate(events) if e['event_version_id']==event_id), None)
    if ei is None: raise ValueError('所选事件不属于当前轮次。')
    evidence, sections, review_roots = {}, [], set()
    def section(title):
        group = {'title': title, 'items': []};sections.append(group);return group
    def field(group, label, key, pointer, unit=None):
        envelope = data.value(key, pointer, units=unit)
        eid = 'E' + str(len(evidence)+1).zfill(3)
        evidence[eid] = envelope
        group['items'].append({'label': label, 'value': envelope['value'], 'unit': unit, 'evidence_id': eid})
    def root(key, pointer): review_roots.add((key,pointer))
    g = section('版本与资料状态')
    context_key = f'events/cycles/{cycle}/input_context.json'
    record = data.read_json(context_key)['input_record']
    for label, name in [('产品','source_id'),('起报时间 UTC','init_time_utc'),('预报开始 UTC','valid_time_start_utc'),
                        ('预报结束 UTC','valid_time_end_utc'),('资料状态','status'),('本地就绪 UTC','ready_at_utc'),
                        ('官方发布时间 UTC','provider_published_at_utc'),('历史基准','baseline_id')]:
        if name == 'baseline_id' and name not in record:
            field(g,'历史基准（按有效时刻月份）',context_key,'/coverage_by_time')
        else:
            field(g,label,context_key,'/input_record/'+name)
    g = section('本轮事件（完整预报窗口）')
    ep = f'/{ei}';root(event_key,ep)
    for label,pointer,unit in [('事件序号','/event_number',None),('事件版本','/event_version_id',None),('开始 UTC','/start_utc',None),('结束 UTC','/end_utc',None),
        ('风峰','/wind_peak/value','m/s'),('风峰时间 UTC','/wind_peak/time_utc',None),('风峰经度','/wind_peak/longitude','°E'),
        ('风峰纬度','/wind_peak/latitude','°N'),('浪峰','/wave_peak/value','m'),('浪峰时间 UTC','/wave_peak/time_utc',None),
        ('全部风峰时间 UTC','/wind_peak/times_utc',None),('全部浪峰时间 UTC','/wave_peak/times_utc',None),
        ('浪峰经度','/wave_peak/longitude','°E'),('浪峰纬度','/wave_peak/latitude','°N'),
        ('最大瞬时面积','/maximum_instant_area_km2','km²'),('质量标记','/quality_flags',None),('边界标记','/boundary_flags',None),
        ('识别规则版本','/rule_version',None)]: field(g,label,event_key,ep+pointer,unit)
    if include_demo_impacts:
        field(g,'旧版台风关联（仅原始兼容）',event_key,ep+'/association_status')
        field(g,'旧版关联台风（仅原始兼容）',event_key,ep+'/storm_id')
    if association is not None and association['status'] == 'available':
        from src.member_c.association_view import assert_forecast_snapshot
        assert_forecast_snapshot(association, data, cycle, event_id)
    g = section('相对前轮修订（仅共同窗口）')
    revisions = data.adjacent_revisions()
    selected = [(i,r) for i,r in enumerate(revisions) if r['new']['event_version_id']==event_id and r['new']['cycle_id']==cycle]
    if not selected: g['note']='当前事件无已发布的前轮比较；不推断增强、减弱或消失。'
    for i,r in selected:
        key='revisions/adjacent_revisions.json';p=f'/{i}';root(key,p)
        for label,ptr in [('旧轮','/old/cycle_id'),('新轮','/new/cycle_id'),('共同有效时刻 UTC','/window/valid_times_utc'),
                          ('比较状态','/revision/status'),('共同支持说明','/window')]:field(g,label,key,p+ptr)
        if r['revision']['status']=='comparable_on_observed_support' and r['window']['status']=='comparable':
            for label,ptr,unit in [('风峰变化（新−旧）','/deltas/u10_speed/peak_change','m/s'),
                ('浪峰变化（新−旧）','/deltas/hs/peak_change','m'),('浪峰时移（正值推迟）','/deltas/hs/peak_time_shift_hours','h'),
                ('最大面积变化（新−旧）','/deltas/maximum_instantaneous_area_km2','km²'),('时空 IoU','/spacetime_iou','1')]:
                field(g,label,key,p+'/revision'+ptr,unit)
        else:g['note']='资料不足或不可比较，未生成修订数值结论。'
    demo_sections = [('point','演示点'),('area','演示作业区')] if include_demo_impacts else []
    for kind, label in demo_sections:
        g=section(label+'影响（固定任务窗口）')
        field(g,'目标定义',f'{kind}/target.json','')
        field(g,'演示规则及版本',f'{kind}/parameters.json','')
        rule_key=f'{kind}/parameters.json'
        prefix='' if kind=='point' else '/cell'
        for name,ptr,unit in [('风速演示阈值','/wind_limit_ms','m/s'),('浪高演示阈值','/hs_limit_m','m'),
                              ('比较符','/comparison',None),('逻辑','/logic',None)]:field(g,name,rule_key,prefix+ptr,unit)
        if kind=='area':
            field(g,'最低可判定覆盖率',rule_key,'/regional/minimum_rule_decidable_coverage','1')
            field(g,'超限面积占代表面积触发门槛',rule_key,'/regional/minimum_triggered_fraction_of_represented_area','1')
        key=f'{kind}/{kind}_windows.json'
        wi=next((i for i,w in enumerate(data.read_json(key)) if w['cycle_id']==cycle and w['scope']=='fixed_demo_task_window'),None)
        if wi is None:raise ValueError('缺少固定任务时窗，停止生成简报。')
        p=f'/{wi}';root(key,p)
        for label,ptr,unit in [('窗口开始 UTC','/window_start',None),('窗口结束 UTC','/window_end',None),
            ('触发时长','/hours_by_state/triggered','h'),('未触发时长','/hours_by_state/not_triggered','h'),
            ('信息不足时长','/hours_by_state/insufficient_information','h'),('可判定比例','/decidable_fraction','1'),
            ('发布时窗及边界截断','/windows',None)]:field(g,label,key,p+ptr,unit)
    # 一次读取审核快照，避免同份简报中多次读取造成时间不一致。
    records=store.records(); reviews=[]
    for option in subjects(data, roots=review_roots):
        s=option['subject']
        history=[r for r in records if r['subject_key']==subject_key(s)]
        latest=history[-1] if history else None
        status='未审核' if latest is None else ('已撤回，待重新审核' if latest['decision']=='withdrawn' else DECISIONS[latest['decision']])
        reviews.append({'label':option['label'],'subject':s,'status':status,'latest_record':latest})
    brief={'schema_version':'member-c-evidence-brief-v1',
        'template_version':'1.2.0' if include_demo_impacts else CORE_TEMPLATE_VERSION,
        'generated_at_utc':generated_at or datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
        'handoff_run_id':data.run_id,'cycle_id':cycle,'event_version_id':event_id,'document_status':'预报风浪分析报告',
        'sections':sections,'evidence':evidence,'human_review_snapshot':reviews,
        'limitations':['事后真实预报回放，不代表当前实时预报或已复现当时实时运行。',
            '区域风峰与浪峰可能位于不同地点，峰时差不能解释为同点响应。',
            '气候基准仅用于已发布阈值；本简报未接入历史相似事件或历史排名，不推断重现期。',
            *(['点区任务规则为工程演示；未触发不等于安全，人工认可不构成作业许可。',
               '超限比例与覆盖率的分母不同；区域门槛及面积取值以发布规则为准。',
               '时窗为离散采样的左闭右开区间估计，末端样本不延长；边界不是实际越限时刻。']
              if include_demo_impacts else []),
            '审核是生成时的快照，后续意见不会自动更新已导出文件。']}
    if association is not None:
        from copy import deepcopy
        brief['association_v2'] = deepcopy(association)
        g = section('台风关联 v2')
        for envelope in association['evidence']:
            eid = 'E' + str(len(evidence)+1).zfill(3)
            evidence[eid] = envelope
            g['items'].append({'label': '已发布关联记录', 'value': envelope['value'],
                               'unit': None, 'evidence_id': eid})
    if verification is not None:
        from copy import deepcopy
        from src.member_c.verification_reader import assert_forecast_result
        assert_forecast_result(verification, data, cycle)
        brief['continuous_verification'] = deepcopy(verification)
        g = section('同期再分析回验（整轮原域）')
        if verification['status']=='available':
            eid = 'E' + str(len(evidence)+1).zfill(3)
            record = {name:deepcopy(verification[name]) for name in ('cycle_id','sample_role','rows')}
            evidence[eid] = {'value':record, 'source':{
                **verification['evidence']['metrics'], 'verification_run_id':verification['verification_run_id'],
                'entry_key':'metrics.json','units':None,'source_kind':'p4_continuous_verification_release'}}
            g['items'].append({'label':'整轮原域连续误差','value':record,'unit':None,'evidence_id':eid})
            brief['limitations'].append('连续误差对应整轮预报原域；参考是同期再分析，独立可计分过程为 0。')
        else:
            g['note']='该轮暂无回验结果。' if verification['status']=='not_published' else '该轮回验资料暂不可用。'
    brief['brief_id']=hashlib.sha256(canonical(brief).encode('utf-8')).hexdigest()
    return brief


def display(value):
    if value is None:return '信息不足'
    if isinstance(value,(dict,list)):return json.dumps(value,ensure_ascii=False,indent=2)
    return str(value)


def technical_markdown(brief, include_review=False):
    lines=['# 台风风浪证据简报',brief['document_status'],f"生成时间（UTC）：{brief['generated_at_utc']}",
           f"交付版本：{brief['handoff_run_id']}",f"简报 ID：{brief['brief_id']}"]
    for section in brief['sections']:
        lines += ['','## '+section['title']]
        if section.get('note'):lines.append(section['note'])
        for item in section['items']:
            lines.append(f"### {item['label']} [{item['evidence_id']}]"+(f"（{item['unit']}）" if item['unit'] else ''))
            value = item['value']
            if item['label']=='发布时窗及边界截断' and isinstance(value,list):
                for w in value:
                    lines.append('    '+f"{w['window_start']} → {w['window_end']}：{w['state']}；{w['estimated_duration_hours']} h；左截断={w['left_censored']}，右截断={w['right_censored']}")
            elif item['label']=='共同有效时刻 UTC' and value:
                lines.append('    '+value[0]+' → '+value[-1]+'（完整时刻列表见 JSON）')
            elif isinstance(value,(dict,list)) and item['label'] not in ('质量标记','边界标记'):
                lines.append('    完整定义与原始记录见 brief.json 中对应证据值；定位见文末证据索引。')
            else:
                lines.extend(['    '+line for line in display(value).splitlines()])
    # 普通简报不展示内部审核流程；原始快照继续保留在技术 JSON 中。
    if include_review:
        lines += ['','## 人工审核快照（按对象，非整份认可）']
        for review in brief['human_review_snapshot']:
            lines += [review['label']+'：'+review['status']]
            if review['latest_record']:
                lines.extend('    '+line for line in json.dumps(review['latest_record'],ensure_ascii=False,indent=2).splitlines())
    limits = brief['limitations'] if include_review else [
        v.replace('，人工认可不构成作业许可。', '，不构成作业许可。')
        for v in brief['limitations'] if not v.startswith('审核是生成时的快照')]
    lines += ['','## 资料与解释限制']+['- '+v for v in limits]
    lines += ['','## 证据索引']
    for eid,envelope in brief['evidence'].items():
        lines += ['### '+eid]+['    '+line for line in json.dumps(envelope['source'],ensure_ascii=False,indent=2).splitlines()]
    return '\n\n'.join(lines)+'\n'


def markdown(brief, include_review=False):
    if include_review:
        return technical_markdown(brief, include_review=True)
    from src.member_c.report_presentation import report_model, report_markdown
    return report_markdown(report_model(brief))


def export_files(brief):
    from src.member_c.report_presentation import report_model, report_html
    md=markdown(brief)
    page=report_html(report_model(brief))
    files={'brief.md':md.encode('utf-8'),'brief.html':page.encode('utf-8'),
           'brief.json':json.dumps(brief,ensure_ascii=False,indent=2).encode('utf-8'),
           'technical_appendix.md':technical_markdown(brief).encode('utf-8')}
    manifest={'brief_id':brief['brief_id'],'handoff_run_id':brief['handoff_run_id'],
              'files':{name:hashlib.sha256(content).hexdigest() for name,content in files.items()},
              'note':'自包含引用值与证据定位；不复制上游 NetCDF，不构成数字签名。'}
    files['manifest.json']=json.dumps(manifest,ensure_ascii=False,indent=2).encode('utf-8')
    return files


def export_zip(files):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,content in files.items():archive.writestr(name,content)
    return stream.getvalue()

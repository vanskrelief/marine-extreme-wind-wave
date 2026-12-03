"""点位活动规则独立于气候异常；三态判断与半开估计时间窗。"""
import numpy as np
import pandas as pd

from .forecast_adapter import require

VERSION = 'point-activity-1.0.0'
STATES = ('triggered', 'not_triggered', 'insufficient_information')


def timestamp(value):
    t=pd.Timestamp(value)
    return t.tz_localize('UTC') if t.tzinfo is None else t.tz_convert('UTC')


def utc(value):
    return timestamp(value).isoformat().replace('+00:00','Z')


def judge(wind, wave, wind_valid, wave_valid, rule):
    """已知单变量超限足以触发 OR，另一变量缺测仍明确保留。"""
    require(rule['logic']=='OR' and rule['comparison']=='>=', '仅支持冻结 OR >= 规则')
    values={'wind_ms':wind,'hs_m':wave}
    valid={'wind_ms':bool(wind_valid) and bool(np.isfinite(wind)), 'hs_m':bool(wave_valid) and bool(np.isfinite(wave))}
    limits={'wind_ms':rule['wind_limit_ms'],'hs_m':rule['hs_limit_m']}
    require(all(np.isfinite(v) and v>0 for v in limits.values()),'非法活动阈值')
    require(all(not valid[k] or values[k]>=0 for k in values),'负物理量')
    triggered=[k for k in values if valid[k] and values[k]>=limits[k]]
    state='triggered' if triggered else ('not_triggered' if all(valid.values()) else 'insufficient_information')
    return {'state':state,'triggered_variables':triggered,'missing_variables':[k for k in values if not valid[k]],
            'wind_ms':float(wind) if valid['wind_ms'] else None,'hs_m':float(wave) if valid['hs_m'] else None,
            'data_coverage':{'wind_valid':valid['wind_ms'],'wave_valid':valid['hs_m'],
                             'joint_valid':all(valid.values()),'rule_decidable':state!='insufficient_information'}}


def sample_point(ds, target, rule):
    lon,lat=target['geometry']['coordinates']
    ys=np.flatnonzero(ds.latitude.values==lat);xs=np.flatnonzero(ds.longitude.values==lon)
    exact=len(ys)==1 and len(xs)==1
    rows=[]
    for t,value in enumerate(ds.valid_time.values):
        if exact:
            y,x=int(ys[0]),int(xs[0])
            result=judge(ds.u10_speed.values[t,y,x],ds.hs.values[t,y,x],ds.wind_valid.values[t,y,x]==1,ds.wave_valid.values[t,y,x]==1,rule)
            event_number=int(ds.event_number.values[t,y,x]) if 'event_number' in ds else None
            analysis_valid=bool(ds.analysis_valid.values[t,y,x]) if 'analysis_valid' in ds else None
        else:
            y=x=None;result=judge(np.nan,np.nan,False,False,rule);event_number=None;analysis_valid=None
        time=timestamp(value)
        effective=timestamp(rule['effective_period']['start_utc'])<=time<=timestamp(rule['effective_period']['end_utc'])
        if not effective:
            result.update(state='insufficient_information',triggered_variables=[])
            result['data_coverage']['rule_decidable']=False
        rows.append({'target_id':rule['target_id'],'target_version':rule['target_version'],'cycle_id':ds.attrs['cycle_id'],
                     'valid_time_utc':utc(value),'lead_hours':float((value-ds.init_time.values)/np.timedelta64(1,'h')),
                     'rule_id':rule['rule_id'],'rule_version':rule['rule_version'],**result,
                     'reason': 'outside_rule_effective_period' if not effective else ('exact_grid_sample' if exact else 'target_not_on_exact_grid'),
                     'grid_indices':[t,y,x] if exact else None,'sample_coordinates':[lon,lat] if exact else None,
                     'climate_analysis_available':analysis_valid,'event_number':event_number,
                     'event_relation':'inside_detected_event' if event_number else ('no_detected_event_at_point' if analysis_valid else 'climate_context_unknown')})
    return rows


def time_windows(samples, start, end, step_hours=3):
    """任务窗口外资料不外推；缺步不让左样本跨过缺口。"""
    start,end=timestamp(start),timestamp(end)
    require(start<end and step_hours==3,'非法任务窗口或采样步长')
    times=[timestamp(r['valid_time_utc']) for r in samples]
    require(all(a<b for a,b in zip(times,times[1:])), '样本时间重复或乱序')
    require(all(r['state'] in STATES for r in samples),'未知状态枚举')
    # 按任务边界和样本时刻切分，覆盖不到的区间显式记为未知。
    cuts=sorted({start,end,*[t for t in times if start<t<end]})
    bytime={t:i for i,t in enumerate(times)};pieces=[]
    for left,right in zip(cuts,cuts[1:]):
        prior=[t for t in times if t<=left]
        i=bytime[prior[-1]] if prior else None
        usable=i is not None and i+1<len(times) and times[i+1]-times[i]==pd.Timedelta(hours=step_hours) and right<=times[i+1]
        row=samples[i] if usable else None
        pieces.append({'window_start':utc(left),'window_end':utc(right),'estimated_duration_hours':(right-left).total_seconds()/3600,
                       'state':row['state'] if row else 'insufficient_information',
                       'triggered_variables':row['triggered_variables'] if row else [],
                       'sample_indices':[i] if row else [],
                       'reasons':[row.get('reason','sampled_state')] if row else ['missing_interval_or_outside_forecast_horizon']})
    merged=[]
    for p in pieces:
        if merged and merged[-1]['state']==p['state']:
            m=merged[-1];m['window_end']=p['window_end'];m['estimated_duration_hours']+=p['estimated_duration_hours']
            for key in ('triggered_variables','sample_indices','reasons'):m[key]=sorted(set(m[key]+p[key]))
        else:merged.append(dict(p))
    for i,m in enumerate(merged):
        # 未知邻段或任务边界意味着无法从本窗口确定实际转变时间。
        m['left_censored']=i==0 or merged[i-1]['state']=='insufficient_information'
        m['right_censored']=i==len(merged)-1 or merged[i+1]['state']=='insufficient_information'
        m['interval_method']='left_sample_half_open_no_terminal_extension'
    totals={s:sum(p['estimated_duration_hours'] for p in pieces if p['state']==s) for s in STATES}
    return {'window_start':utc(start),'window_end':utc(end),'estimated_duration_hours':(end-start).total_seconds()/3600,
            'hours_by_state':totals,'decidable_fraction':(totals['triggered']+totals['not_triggered'])/((end-start).total_seconds()/3600),
            'intervals':pieces,'windows':merged,'actual_crossing_times_known':False}


def compare_windows(old,new):
    require(old['window_start']==new['window_start'] and old['window_end']==new['window_end'],'必须比较相同任务时窗')
    transitions={a+'__to__'+b:0. for a in STATES for b in STATES}
    for a in old['intervals']:
        for b in new['intervals']:
            start=max(timestamp(a['window_start']),timestamp(b['window_start']));end=min(timestamp(a['window_end']),timestamp(b['window_end']))
            if end>start:transitions[a['state']+'__to__'+b['state']]+=(end-start).total_seconds()/3600
    known=sum(v for k,v in transitions.items() if 'insufficient_information' not in k)
    return {'transitions_hours':transitions,'both_decidable_hours':known,
            'newly_triggered_hours':transitions['not_triggered__to__triggered'],
            'no_longer_triggered_hours':transitions['triggered__to__not_triggered'],
            'triggered_duration_change_hours':new['hours_by_state']['triggered']-old['hours_by_state']['triggered'] if known==old['estimated_duration_hours'] else None,
            'status':'comparable' if known==old['estimated_duration_hours'] else 'partial_information'}

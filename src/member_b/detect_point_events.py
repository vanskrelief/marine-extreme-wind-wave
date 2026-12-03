"""单点共同超阈事件分段；不跨缺测、低阈值或时间缺口。"""
import numpy as np
import pandas as pd


def segments(times,states,min_nodes=3,min_span=6,step=3):
    """返回闭区间样本下标；持续跨度不是时次数乘采样间隔。"""
    times=pd.DatetimeIndex(times)
    if len(times)!=len(states) or not times.is_unique or not times.is_monotonic_increasing:
        raise ValueError('时间须唯一递增且与状态等长')
    candidates=[];start=None
    for i,state in enumerate(states):
        gap=i>0 and times[i]-times[i-1]!=pd.Timedelta(hours=step)
        if start is not None and (gap or state!='compound'):
            candidates.append((start,i-1));start=None
        if state=='compound' and start is None:start=i
    if start is not None:candidates.append((start,len(times)-1))
    kept=[];rejected=[]
    for a,b in candidates:
        span=(times[b]-times[a]).total_seconds()/3600
        (kept if b-a+1>=min_nodes and span>=min_span else rejected).append((a,b))
    return kept,rejected

def tests():
    cases=[('exact_three',['compound']*3,[(0,2)]),('short_two',['compound']*2,[]),
        ('below_break',['compound']*3+['neither']+['compound']*3,[(0,2),(4,6)]),
        ('missing_break',['compound']*3+['insufficient_data']+['compound']*3,[(0,2),(4,6)]),
        ('single_variable_break',['compound']*2+['wave_only']+['compound']*2,[]),
        ('no_event',['neither']*4,[])]
    for name,states,expected in cases:
        t=pd.date_range('2026-01-01',periods=len(states),freq='3h',tz='UTC')
        assert segments(t,states)[0]==expected,name
    gap=pd.to_datetime(['2026-01-01T00Z','2026-01-01T03Z','2026-01-01T09Z','2026-01-01T12Z'],utc=True)
    assert segments(gap,['compound']*4)[0]==[]
    try:segments([gap[0],gap[0]],['compound']*2)
    except ValueError:pass
    else:raise AssertionError('重复时刻未拒绝')
    return [c[0] for c in cases]+['missing_timestamp_break','duplicate_timestamp_rejected']


def main():
    # 所有命令统一进入同一个版本化入口，避免独立脚本混用旧缓存。
    from .run_member_b import cli
    cli()

if __name__ == '__main__':
    main()

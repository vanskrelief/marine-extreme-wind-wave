"""读取同一次运行的点序列与事件绘图，支持逐月变化的阈值线。"""
from pathlib import Path
import json
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.font_manager import FontProperties
from matplotlib.patches import Patch
from zoneinfo import ZoneInfo
from .threshold_modes import sha256


def plot_versioned(folder, context, cfg):
    folder = Path(folder)
    paths = [folder/'point_series_with_events.csv', folder/'point_events.json']
    before = [sha256(p) for p in paths]
    data = pd.read_csv(paths[0])
    events = json.loads(paths[1].read_text(encoding='utf-8'))
    if not data.run_id.eq(context['run_id']).all() or any(e['run_id'] != context['run_id'] for e in events):
        raise ValueError('绘图拒绝混用不同run_id')
    times = pd.to_datetime(data.time_utc, utc=True)
    tz = ZoneInfo('Asia/Shanghai')
    font = Path('C:/Windows/Fonts/msyh.ttc')
    if font.exists():
        from matplotlib import font_manager
        font_manager.fontManager.addfont(str(font))
        plt.rcParams['font.family'] = FontProperties(fname=str(font)).get_name()
    plt.rcParams['axes.unicode_minus'] = False
    plt.rcParams['svg.hashsalt'] = context['run_id']
    label_mode = ('人工基准测试' if context['is_demo'] else
                  '试验绝对阈值' if context['threshold_mode'] == 'experimental_absolute' else '外部基准P95阈值')
    fig, axes = plt.subplots(2, 1, figsize=(13,8), sharex=True, layout='constrained')
    for ax, col, threshold, valid, key, label, color in zip(axes,
            ['wind_speed_ms','hs_m'], ['wind_threshold_ms','hs_threshold_m'], ['wind_valid','wave_valid'],
            ['wind_peak','wave_peak'], ['10米风速（m/s）','有效波高（m）'], ['#1565a5','#b8561c']):
        values = data[col].where(data[valid])
        ax.plot(times, values, 'o-', color=color, lw=1.5, ms=3, label=label)
        ax.plot(times, data[threshold], '--', color='#555555', label=label_mode+'（≥）')
        for event in events:
            start, end = pd.Timestamp(event['start_utc']), pd.Timestamp(event['end_utc'])
            ax.axvspan(start, end, color='#f4c95d', alpha=.25)
            for stamp in event[key]['times_utc']:
                t = pd.Timestamp(stamp); ix = np.flatnonzero(times == t)
                if len(ix) != 1 or not start <= t <= end: raise ValueError('峰值时间与序列不一致')
                value = float(values.iloc[ix[0]])
                np.testing.assert_allclose(value, event[key]['value'], rtol=1e-6)
                ax.scatter(t, value, s=45, color='#bd2342', zorder=4)
                ax.annotate(f'{value:.2f}', (mdates.date2num(t),value), xytext=(5,6), textcoords='offset points')
        finite = np.concatenate([values.to_numpy(), data[threshold].to_numpy()])
        finite = finite[np.isfinite(finite)]
        ax.set_ylim(0, max(float(finite.max()) if len(finite) else 1, 1)*1.2)
        ax.set_ylabel(label); ax.grid(alpha=.18)
        handles, _ = ax.get_legend_handles_labels()
        handles.append(Patch(facecolor='#f4c95d', alpha=.35, label='事件首末样本区间' if events else '无保留事件'))
        ax.legend(handles=handles, loc='upper left', fontsize=9)
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter('%m-%d\n%H:%M', tz=tz))
    axes[-1].set_xlabel('北京时间（UTC+8），3小时瞬时采样')
    fig.suptitle(f"{cfg['case_id']} · 固定点 {cfg['point_latitude']:g}°N、{cfg['point_longitude']:g}°E\n{label_mode} · 规则 {context['rule_version']}")
    fig.supxlabel(f"{context['run_id']}\n阴影外仍可能有高浪；样本跨度不证明连续超阈；不是作业风险评级。", fontsize=9)
    fig.savefig(folder/'point_events_curve.png', dpi=150, metadata={'run_id':context['run_id'], 'schema_version':context['schema_version']})
    fig.savefig(folder/'point_events_curve.svg', metadata={'Date':None, 'Description':json.dumps(context)})
    plt.close(fig)
    if before != [sha256(p) for p in paths]: raise ValueError('绘图输入发生变化')
    (folder/'曲线图说明.md').write_text(f"# 固定点风浪事件曲线\n\n运行：{context['run_id']}；接口：{context['schema_version']}。\n阈值：{label_mode}，按序列逐时读取；阴影为事件首末样本区间。\n当前保留{len(events)}个点事件。峰值与同目录JSON核对，未重新识别事件。\n区域事件与点事件不能混用；无事件不等于安全。\n", encoding='utf-8')


if __name__ == '__main__':
    from .run_member_b import cli
    cli()

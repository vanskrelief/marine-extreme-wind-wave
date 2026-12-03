"""目标影响展示：格式化已发布结果，原始状态和证据通过下载保留。"""
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st
from src.member_c.forecast_reader import load_forecast, ForecastReadError
from src.member_c.forecast_labels import cycle_label, time_label, evidence_download

STATES = {'triggered': '达到限制条件', 'not_triggered': '未达到限制条件',
          'insufficient_information': '暂无法判断'}
COLORS = {'triggered': '#d9534f', 'not_triggered': '#397cb8', 'insufficient_information': '#8c8c8c'}
SCOPES = {'固定任务窗口': 'fixed_demo_task_window', '各轮完整预报窗口': 'full_forecast_horizon'}
VARIABLES = {'wind_ms': '风速', 'hs_m': '有效波高'}


def state_label(state):
    return STATES.get(state, '暂无法判断')


def number(value, unit='', signed=False):
    if value is None:
        return '—'
    return (f'{value:+.2f}' if signed else f'{value:,.2f}') + (' '+unit if unit else '')


def percentage(value):
    return '—' if value is None else f'{value:.1%}'


def variable_names(values):
    return '、'.join(VARIABLES.get(v, '其他指标') for v in values) or '无'


def selected_samples(samples, window):
    # 仅筛选显示范围；末端样本保留在曲线，但不额外延长影响时段。
    return [s for s in samples if window['window_start'] <= s['valid_time_utc'] <= window['window_end']]


def point_figure(samples, windows, parameters):
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, subplot_titles=['目标点风速', '目标点有效波高'])
    palette = ['#2878b5', '#e28724', '#6b57a3', '#269979']
    for n, w in enumerate(windows):
        rows = selected_samples([s for s in samples if s['cycle_id'] == w['cycle_id']], w)
        for row, field in [(1, 'wind_ms'), (2, 'hs_m')]:
            fig.add_trace(go.Scatter(x=[s['valid_time_utc'] for s in rows], y=[s[field] for s in rows],
                name=cycle_label(w['cycle_id']), legendgroup=w['cycle_id'], showlegend=row == 1,
                mode='lines+markers', connectgaps=False, line=dict(color=palette[n % len(palette)])), row=row, col=1)
    for row, field in [(1, 'wind_limit_ms'), (2, 'hs_limit_m')]:
        fig.add_hline(y=parameters[field], line_dash='dash', annotation_text='限制条件', row=row, col=1)
    fig.update_yaxes(title_text='m/s', row=1, col=1)
    fig.update_yaxes(title_text='m', row=2, col=1)
    fig.update_xaxes(title_text='预报时刻（UTC）', row=2, col=1)
    fig.update_layout(height=560, legend={'orientation': 'h', 'y': 1.17}, margin={'t': 110},
                      meta={'scope': windows[0]['scope'] if windows else None})
    return fig


def window_figure(windows):
    fig = go.Figure()
    seen = set()
    for w in windows:
        for interval in w['windows']:
            state = interval['state']
            label = state_label(state)
            # 读取已发布时窗端点，不从样本重新推导区间。
            fig.add_trace(go.Scatter(x=[interval['window_start'], interval['window_end']],
                y=[cycle_label(w['cycle_id'])] * 2, mode='lines',
                line=dict(color=COLORS.get(state, '#8c8c8c'), width=18),
                name=label, legendgroup=state, showlegend=state not in seen,
                text=[f"{label}；{interval['estimated_duration_hours']:g} 小时"] * 2,
                hovertemplate='%{x}<br>%{y}<br>%{text}<extra></extra>'))
            seen.add(state)
    fig.update_yaxes(type='category', title_text='预报起报时间')
    fig.update_xaxes(type='date', title_text='预报时刻（UTC）')
    fig.update_layout(height=330, legend={'orientation': 'h'})
    return fig


def summary_rows(windows):
    # 全部资料可判定时不展示空的待判断列；非零或未发布值必须保留。
    pending = any(w['hours_by_state'].get('insufficient_information') != 0 for w in windows)
    rows = []
    for w in windows:
        row = {'预报起报时间': cycle_label(w['cycle_id']), '分析时段开始': time_label(w['window_start']),
               '分析时段结束': time_label(w['window_end']),
               '达到限制条件（小时）': w['hours_by_state'].get('triggered'),
               '未达到限制条件（小时）': w['hours_by_state'].get('not_triggered')}
        if pending:
            row['待补充资料时段（小时）'] = w['hours_by_state'].get('insufficient_information')
        rows.append(row)
    return rows


def window_rows(window):
    return [{'开始时间': time_label(v['window_start']), '结束时间': time_label(v['window_end']),
             '影响判断': state_label(v['state']), '估计时长（小时）': v['estimated_duration_hours'],
             '达到条件的指标': variable_names(v['triggered_variables'])} for v in window['windows']]


def select_sample(result, kind):
    cycles = [w['cycle_id'] for w in result['windows']]
    if not cycles:
        st.info('当前没有可展示的目标影响时段。')
        return None
    left, right = st.columns(2)
    with left:
        cycle = st.selectbox('预报起报时间（版本）', cycles, index=len(cycles)-1,
                             format_func=cycle_label, key=kind+'_cycle')
    window = next(w for w in result['windows'] if w['cycle_id'] == cycle)
    samples = selected_samples([s for s in result['samples'] if s['cycle_id'] == cycle], window)
    if not samples:
        st.info('所选时段暂时没有目标点或作业区的预报资料。')
        return None
    times = [s['valid_time_utc'] for s in samples]
    previous = st.session_state.get(kind+'_time')
    if previous is not None and previous not in times:
        st.session_state.pop(kind+'_time', None)
        st.caption('原选时刻不在当前分析时段内，已切换至该时段的第一个时刻。')
    with right:
        time = st.selectbox('查看的预报时刻', times, format_func=time_label, key=kind+'_time')
    return cycle, time, window, next(s for s in samples if s['valid_time_utc'] == time)


def sample_notice(sample):
    st.markdown('**所选时刻：'+state_label(sample['state'])+'**')
    if sample['state'] not in ('triggered', 'not_triggered'):
        st.info('当前资料暂不能给出完整影响判断，请补齐相关预报资料后再查看。')
    elif sample.get('missing_variables'):
        st.caption('部分指标尚无数值；当前判断依据已有指标，缺测项不按零值处理。')


def window_notice(windows, scope):
    if windows and scope == '固定任务窗口':
        st.caption(f"统一分析时段：{time_label(windows[0]['window_start'])} → {time_label(windows[0]['window_end'])}。各版对照使用相同的未来时段。")
    elif windows:
        st.caption('各版完整预报的覆盖时段不同，时长差异不能直接解释为影响增强或减弱。下方更新对比始终使用固定任务窗口。')


def render_revisions(revisions, kind):
    st.subheader('预报更新后，影响时段如何变化')
    if not revisions:
        st.info('当前没有已发布的两版影响对比。')
        return
    index = st.selectbox('选择两版预报', list(range(len(revisions))), index=len(revisions)-1, key=kind+'_pair',
                         format_func=lambda i: cycle_label(revisions[i]['old_cycle_id'])+' → '+cycle_label(revisions[i]['new_cycle_id']))
    revision = revisions[index]
    st.caption(f"统一比较时段：{time_label(revision['window_start'])} → {time_label(revision['window_end'])}")
    if revision['status'] != 'comparable':
        st.info('这两版暂不支持完整的影响对比，请补齐对应预报资料后再查看。')
        return
    a, b, c = st.columns(3)
    a.metric('新增达到限制条件时段', number(revision['newly_triggered_hours'], '小时'))
    b.metric('新版不再达到条件时段', number(revision['no_longer_triggered_hours'], '小时'))
    c.metric('达到条件时长变化', number(revision['triggered_duration_change_hours'], '小时', True))
    transitions = [{'上版判断': state_label(k.split('__to__')[0]), '新版判断': state_label(k.split('__to__')[1]),
                    '对应时长（小时）': v} for k, v in revision['transitions_hours'].items() if v is None or v != 0]
    if transitions:
        with st.expander('查看时段变化明细'):
            st.dataframe(transitions, hide_index=True, width='stretch')
    st.caption('这里只说明所配置条件在新旧预报中的变化。无法判断的时段不会算作限制已解除。')


def target_evidence(data, kind, result, cycle, time):
    with st.expander('数据与判定依据'):
        st.write('来源为已归档的 ECMWF IFS 风浪预报，页面直接展示已发布的目标影响结果。')
        st.write('影响时段按每 3 小时采样估计，每个样本代表至下一个样本前的时段；末端样本不额外延长。状态可能延续至分析窗口之外，条带端点不是实际越限瞬间。')
        if kind == 'point':
            st.write('目标为项目已有的固定演示点，按相同经纬度的预报格点取值。任一指标达到条件即可触发；只有两项均有效且未达到条件，才能判为未达到条件。')
        else:
            st.write('作业区按中心位于边界内的完整 0.5° 网格单元表示，面积使用已发布网格权重。超出资料覆盖或分辨率不足时暂不作完整区域判断。')
            st.write('先检查可判定面积是否达到覆盖门槛；再用超限面积占代表面积的上下界判断区域是否达到条件。曲线中的超限占比以可判定面积为分母，与区域判定使用的分母不同。')
        record = {'handoff_run_id': data.run_id, 'selection': {'cycle_id': cycle, 'valid_time_utc': time,
                   'scope': result['window_scope']}, 'target': result['target'], 'parameters': result['parameters'],
                  'samples': data.read_json(f'{kind}/{kind}_samples.json'),
                  'windows': data.read_json(f'{kind}/{kind}_windows.json'), 'window_revisions': result['window_revisions']}
        if kind == 'area':
            record['cells_at_selected_time'] = data.area_cells(cycle, time)
        evidence_download('下载原始目标影响记录', record, f'{kind}_impact_evidence.json', kind+'_impact_evidence')


def render():
    st.set_page_config(page_title='目标影响 · 台风风浪分析', page_icon='🌊', layout='wide')
    st.title('目标影响')
    kind = st.radio('目标类型', ['演示点', '演示作业区'], horizontal=True, key='target_kind')
    st.info('当前为演示目标及条件，结果用于影响分析。预报版本随系统已接入的数据更新。')
    st.caption('时间均为 UTC；北京时间加 8 小时。')
    try:
        data = load_forecast()
        if kind == '演示点':
            render_point(data)
        else:
            from src.member_c.area_page import render_area
            render_area(data)
    except (ForecastReadError, OSError, KeyError, ValueError) as exc:
        st.error('目标影响数据暂时无法读取，请检查本地文件是否完整。')
        with st.expander('读取诊断（维护用）'):
            st.code(str(exc), language=None)


def render_point(data):
    scope = st.radio('分析时段', list(SCOPES), horizontal=True, key='point_scope')
    result = data.target_results('point', scope=SCOPES[scope])
    target, rule = result['target'], result['parameters']
    lon, lat = target['geometry']['coordinates']
    st.subheader(f'演示点：{lat:g}°N，{lon:g}°E')
    st.write(f"限制条件：风速 ≥ {rule['wind_limit_ms']:g} m/s，或有效波高 ≥ {rule['hs_limit_m']:g} m。任一条件满足即达到限制条件。")
    window_notice(result['windows'], scope)
    selected = select_sample(result, 'point')
    if selected is None:
        return
    cycle, time, window, sample = selected
    sample_notice(sample)
    a, b, c = st.columns(3)
    a.metric('目标点风速', number(sample['wind_ms'], 'm/s'))
    b.metric('目标点有效波高', number(sample['hs_m'], 'm'))
    c.metric('本版分析时段内达到条件时长', number(window['hours_by_state'].get('triggered'), '小时'))
    st.caption(f"所选预报时效：{sample['lead_hours']:g} 小时。上述时长对应整段分析时段。")
    st.subheader('各版预报的风浪过程')
    st.plotly_chart(point_figure(result['samples'], result['windows'], rule), width='stretch', key='point_curves')
    st.subheader('达到限制条件的时段')
    st.plotly_chart(window_figure(result['windows']), width='stretch', key='point_windows')
    st.dataframe(summary_rows(result['windows']), hide_index=True, width='stretch')
    with st.expander('查看所选版本的时段明细'):
        st.dataframe(window_rows(window), hide_index=True, width='stretch')
    render_revisions(result['window_revisions'], 'point')
    target_evidence(data, 'point', result, cycle, time)

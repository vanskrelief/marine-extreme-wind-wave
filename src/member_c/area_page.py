"""作业区影响的只读展示；图表不重算面积、判定或影响时窗。"""
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st
from src.member_c.forecast_labels import cycle_label
from src.member_c.target_page import (SCOPES, COLORS, state_label, selected_samples, window_figure,
    summary_rows, window_rows, number, percentage, variable_names, select_sample,
    sample_notice, window_notice, render_revisions, target_evidence)


def area_figure(samples, windows):
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True,
                        subplot_titles=['达到条件的面积占比（占可判定面积）', '可判定资料覆盖率（占代表面积）'])
    colors = ['#2878b5', '#e28724', '#6b57a3', '#269979']
    for i, w in enumerate(windows):
        rows = selected_samples([s for s in samples if s['cycle_id'] == w['cycle_id']], w)
        for row, field in [(1, 'exceedance_fraction'), (2, 'coverage_fraction')]:
            fig.add_trace(go.Scatter(x=[s['valid_time_utc'] for s in rows], y=[s[field] for s in rows],
                mode='lines+markers', connectgaps=False, name=cycle_label(w['cycle_id']), legendgroup=w['cycle_id'],
                showlegend=row == 1, line=dict(color=colors[i % len(colors)])), row=row, col=1)
    fig.update_yaxes(range=[0, 1], tickformat='.0%')
    fig.update_xaxes(title_text='预报时刻（UTC）', row=2, col=1)
    fig.update_layout(height=540, legend={'orientation': 'h', 'y': 1.17}, margin={'t': 110})
    return fig


def cell_figure(cells, target):
    fig = go.Figure()
    seen = set()
    for c in cells:
        x, y, state = c['longitude'], c['latitude'], c['state']
        # 仅生成绘图顶点；面积和状态都来自发布结果。
        text = f"{x:g}°E，{y:g}°N；{state_label(state)}；风速 {number(c['wind_ms'], 'm/s')}；有效波高 {number(c['hs_m'], 'm')}"
        if c['missing_variables']:
            text += '；待补充：'+variable_names(c['missing_variables'])
        fig.add_trace(go.Scatter(x=[x-.25,x+.25,x+.25,x-.25,x-.25],
            y=[y-.25,y-.25,y+.25,y+.25,y-.25], mode='lines', fill='toself',
            fillcolor=COLORS.get(state, '#8c8c8c'), line=dict(color='white', width=1),
            name=state_label(state), legendgroup=state, showlegend=state not in seen,
            text=text, hovertemplate='%{text}<extra></extra>'))
        seen.add(state)
    ring = target['geometry']['coordinates'][0]
    fig.add_trace(go.Scatter(x=[p[0] for p in ring], y=[p[1] for p in ring], mode='lines',
                            line=dict(color='#eaf5f8', width=3), name='作业区边界'))
    fig.update_xaxes(title_text='经度 °E')
    fig.update_yaxes(title_text='纬度 °N', scaleanchor='x', scaleratio=1)
    fig.update_layout(height=420, title='所选时刻的格点影响分布', legend={'orientation': 'h'})
    return fig


def metric_rows(sample):
    fields = [('网格代表面积', 'represented_area_km2'), ('可判定面积', 'rule_decidable_area_km2'),
              ('达到条件的面积', 'triggered_area_km2'), ('未达到条件的面积', 'known_not_triggered_area_km2'),
              ('风浪同时有数值的面积', 'joint_valid_area_km2')]
    rows = [{'指标': label, '数值': number(sample.get(key), 'km²')} for label, key in fields]
    if sample.get('unknown_area_km2') != 0:
        rows.append({'指标': '待补充资料的面积', '数值': number(sample.get('unknown_area_km2'), 'km²')})
    rows.extend([{'指标': '可判定资料覆盖率', '数值': percentage(sample.get('coverage_fraction'))},
                 {'指标': '达到条件的面积占比（占可判定面积）', '数值': percentage(sample.get('exceedance_fraction'))},
                 {'指标': '风浪同时有数值的面积占比', '数值': percentage(sample.get('joint_valid_fraction'))}])
    return rows


def cell_rows(cells):
    rows = []
    for cell in cells:
        row = {'经度 °E': cell['longitude'], '纬度 °N': cell['latitude'],
               '代表面积 km²': cell['area_km2'], '影响判断': state_label(cell['state']),
               '风速': number(cell['wind_ms'], 'm/s'), '有效波高': number(cell['hs_m'], 'm')}
        if any(c['missing_variables'] for c in cells):
            row['待补充指标'] = variable_names(cell['missing_variables'])
        rows.append(row)
    return rows


def render_area(data):
    scope = st.radio('分析时段', list(SCOPES), horizontal=True, key='area_scope')
    result = data.target_results('area', scope=SCOPES[scope])
    target, rule = result['target'], result['parameters']['regional']
    cell_rule = result['parameters']['cell']
    ring = target['geometry']['coordinates'][0]
    st.subheader(f"演示作业区：{min(p[0] for p in ring):g}–{max(p[0] for p in ring):g}°E，{min(p[1] for p in ring):g}–{max(p[1] for p in ring):g}°N")
    st.write(f"格点条件：风速 ≥ {cell_rule['wind_limit_ms']:g} m/s，或有效波高 ≥ {cell_rule['hs_limit_m']:g} m。")
    st.write(f"区域条件：可判定资料覆盖率至少 {rule['minimum_rule_decidable_coverage']:.0%}，且达到格点条件的面积占代表面积至少 {rule['minimum_triggered_fraction_of_represented_area']:.0%}。")
    window_notice(result['windows'], scope)
    selected = select_sample(result, 'area')
    if selected is None:
        return
    cycle, time, window, sample = selected
    sample_notice(sample)
    a, b, c = st.columns(3)
    a.metric('达到条件的面积', number(sample.get('triggered_area_km2'), 'km²'))
    b.metric('可判定资料覆盖率', percentage(sample.get('coverage_fraction')))
    c.metric('本版分析时段内达到条件时长', number(window['hours_by_state'].get('triggered'), '小时'))
    st.caption(f"所选预报时效：{sample['lead_hours']:g} 小时。上述时长对应整段分析时段。")
    st.subheader('各版预报的区域影响过程')
    st.plotly_chart(area_figure(result['samples'], result['windows']), width='stretch', key='area_curves')
    st.caption('上图占比以可判定面积为分母；区域条件以网格代表面积为分母，二者含义不同。')
    st.subheader('达到限制条件的时段')
    st.plotly_chart(window_figure(result['windows']), width='stretch', key='area_windows')
    st.dataframe(summary_rows(result['windows']), hide_index=True, width='stretch')
    with st.expander('查看所选版本的时段明细'):
        st.dataframe(window_rows(window), hide_index=True, width='stretch')
    cells = data.area_cells(cycle, time)
    st.subheader('所选时刻的区域分布')
    st.plotly_chart(cell_figure(cells, target), width='stretch', key='area_cells')
    labels = '红色达到条件，蓝色未达到条件'
    if any(c['state'] not in ('triggered', 'not_triggered') for c in cells):
        labels += '，灰色暂无法判断'
    st.caption(f'当前共 {len(cells)} 个代表格点。{labels}。此图为经纬度示意，面积数值以已发布统计为准。')
    with st.expander('查看面积与格点明细'):
        st.dataframe(metric_rows(sample), hide_index=True, width='stretch')
        st.dataframe(cell_rows(cells), hide_index=True, width='stretch')
        st.caption('任一已知指标达到条件即可判断该格点，因此可判定覆盖率与风浪同时有数值的比例可能不同。缺失数值显示为“—”，不按零值处理。')
    render_revisions(result['window_revisions'], 'area')
    target_evidence(data, 'area', result, cycle, time)

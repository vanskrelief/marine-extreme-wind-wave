"""Display and export the event report within its current detail view."""
from hashlib import sha256

import streamlit as st

from src.member_c.context_report import build_context_report, context_report_model, export_context_report
from src.member_c.forecast_reader import ForecastReadError
from src.member_c.review_store import ReviewStore, ReviewError
from src.member_c.briefing import CORE_TEMPLATE_VERSION, build_brief, export_files, export_zip
from src.member_c.report_presentation import report_model, peak_rows
from src.member_c.association_view import forecast_snapshot
from src.member_c.verification_reader import forecast_result


def render_report(model):
    st.subheader('中文结论')
    for paragraph in model['conclusion']:
        st.write(paragraph)
    st.caption(model['scope_note'])
    st.subheader('关键指标')
    event = model['event']
    a, b, c = st.columns(3)
    a.metric('全事件风峰', event['wind'])
    b.metric('全事件浪峰', event['wave'])
    c.metric('最大瞬时事件面积', event['area'])
    st.dataframe(peak_rows(event), hide_index=True, width='stretch')
    st.caption(event['peak_note']+' '+event['extent_note'])
    if model.get('association'):
        a = model['association']
        with st.expander('台风关联依据', expanded=True):
            st.write(a['conclusion'])
            st.caption('资料模式：'+a['mode'])
            if a['rows']:
                st.dataframe(a['rows'], hide_index=True, width='stretch')
            for note in a['notes']:
                st.caption(note)
    if model.get('verification'):
        v = model['verification']
        with st.expander(v['title'], expanded=v['status']=='available'):
            st.write(v['note'])
            if v['rows']:
                st.dataframe(v['rows'], hide_index=True, width='stretch')
            for note in v['notes']:
                st.caption(note)
    with st.expander('预报更新对比'):
        if model['comparison_note']:
            st.write(model['comparison_note'])
        for comparison in model['comparisons']:
            st.markdown('**'+comparison['title']+'**')
            st.caption('统一比较时段：'+comparison['window'])
            if comparison['note']:
                st.write(comparison['note'])
            if comparison['rows']:
                st.dataframe(comparison['rows'], hide_index=True, width='stretch')
        st.caption('对比限定为相同的未来时段和共同可分析范围；变化量读取已发布结果。')


def report_downloads(files, stem, key, *, appendix=()):
    st.subheader('导出分析报告')
    a, b = st.columns(2)
    a.download_button('下载中文报告（HTML）', files['brief.html'], file_name=f'风浪分析报告_{stem}.html',
                      mime='text/html', key=key + '_html', on_click='ignore')
    b.download_button('下载中文报告（Markdown）', files['brief.md'], file_name=f'风浪分析报告_{stem}.md',
                      mime='text/markdown', key=key + '_md', on_click='ignore')
    with st.expander('技术依据与完整资料包'):
        for line in appendix:
            st.write(line)
        st.download_button('下载原始技术依据（JSON）', files['brief.json'], file_name=f'技术依据_{stem}.json',
                           mime='application/json', key=key + '_json', on_click='ignore')
        st.download_button('下载报告与完整资料包（ZIP）', export_zip(files), file_name=f'分析报告与依据_{stem}.zip',
                           mime='application/zip', key=key + '_zip', on_click='ignore')


def render_context_report(window, event_id, *, event_label=None, association=None, source_label=None,
                          selected_time=None):
    try:
        report = build_context_report(window, event_id, event_label=event_label, association=association,
                                      source_label=source_label, selected_time=selected_time)
        model = context_report_model(report)
        files = export_context_report(report, model)
    except (OSError, ValueError, KeyError) as exc:
        st.error('当前事件的报告暂时无法生成。')
        with st.expander('读取诊断（维护用）'):
            st.code(str(exc), language=None)
        return

    st.subheader(model['event_label'])
    st.caption(' · '.join(model['header']))
    event = model['event']
    columns = st.columns(3)
    for column, label, value in zip(columns, ('全事件风峰', '全事件浪峰', '最大瞬时事件面积'),
                                    (event['wind'], event['wave'], event['area']), strict=True):
        column.metric(label, value)
    for section in model['sections']:
        with st.expander(section['title'], expanded=section['title'] in ('事件概况', '关键指标')):
            for paragraph in section['paragraphs']:
                st.write(paragraph)
            if section['rows']:
                st.dataframe(section['rows'], hide_index=True, width='stretch')
    version = report['release']
    suffix = sha256(event_id.encode('utf-8')).hexdigest()[:12]
    stem = f"{version['context_id']}_{version['run_id'][:12]}_{suffix}"
    report_downloads(files, stem, 'map_report_' + stem)


def render_pinned_forecast_report(data, cycle, event, mode):
    """Keep original-area verification and revisions bound to the selected event."""
    try:
        if event not in {row['event_version_id'] for row in data.events(cycle)}:
            raise ValueError('报告事件不属于当前预报版本。')
        refresh = st.button('刷新报告', key='build_brief')
        association = forecast_snapshot(data, event, mode)
        verification = forecast_result(data, cycle)
        brief = st.session_state.get('brief_snapshot')
        if refresh or not brief or brief.get('template_version') != CORE_TEMPLATE_VERSION or (
            brief['cycle_id'], brief['event_version_id'], brief['handoff_run_id']) != (cycle, event, data.run_id) or (
                brief.get('association_v2') != association or brief.get('continuous_verification') != verification):
            # 对象切换即生成新快照，失败时不继续展示或导出旧对象的报告。
            st.session_state.pop('brief_snapshot', None)
            brief = build_brief(data, cycle, event, ReviewStore(), include_demo_impacts=False,
                                association=association, verification=verification)
            st.session_state['brief_snapshot'] = brief
        model = report_model(brief)
        st.subheader(model['event']['name'])
        st.caption(f"起报时间 {model['cycle']} · 报告生成于 {model['generated']}")
        render_report(model)
        report_downloads(export_files(brief), f'{cycle}_{event[:12]}', 'pinned_forecast_report', appendix=model['appendix'])
    except (ForecastReadError, ReviewError, OSError, ValueError, KeyError) as exc:
        st.session_state.pop('brief_snapshot', None)
        st.error('报告暂时无法生成，请检查本地数据与配置是否完整。')
        with st.expander('读取诊断（维护用）'):
            st.code(str(exc), language=None)

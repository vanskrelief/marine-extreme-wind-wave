"""独立人工审核入口；不自动生成或代签审核结论。"""
import uuid
import streamlit as st
from src.member_c.forecast_reader import load_forecast, ForecastReadError
from src.member_c.review_store import ReviewStore, ReviewError, DECISIONS, subjects, subject_key, canonical


def render():
    st.set_page_config(page_title='人工审核 · 台风风浪分析', page_icon='🌊', layout='wide')
    st.title('独立人工审核记录')
    st.info('人工意见独立存储，不修改计算结果；认可所选结果不构成作业许可。')
    try:
        render_reviews(load_forecast(), ReviewStore())
    except (ForecastReadError, ReviewError, OSError, KeyError, ValueError) as exc:
        st.error(f'审核读取或保存失败：{exc}')


def render_reviews(data, store):
    with st.expander('B 发布的待复核队列'):
        st.json(data.review_queues())
        st.caption('空队列不等于人工认可；算法自动接受匹配与人工审核是不同状态。')
    options = subjects(data)
    by_key = {subject_key(x['subject']): x for x in options}
    key = st.selectbox('审核对象（绑定具体版本）', list(by_key), key='review_subject', format_func=lambda k: by_key[k]['label'])
    subject = by_key[key]['subject']
    evidence = subject['evidence']
    st.caption('审核仅适用于当前 handoff、结果版本和证据；新轮次、新规则或新交付不会继承。')
    with st.expander('所选对象与原始证据', expanded=True):
        st.json(subject)
        st.json(data.value(evidence['entry_key'], evidence['json_pointer']))
    records = store.records(subject)
    latest = records[-1] if records else None
    head = latest['review_id'] if latest else None
    status = '未审核' if latest is None else ('已撤回，待重新审核' if latest['decision']=='withdrawn' else DECISIONS[latest['decision']])
    status_box = st.empty()
    status_box.write(f'当前人工状态：{status}')
    st.caption(f'本地存储：{store.path}。审核人由本人填写，当前没有账户认证或电子签名。')
    # 保存用户上次看到的版本，提交事务再检查，避免并发时覆盖未读意见。
    snapshot_key = 'review_snapshot_' + key
    expected = st.session_state.get(snapshot_key, head)
    token_key = 'review_token_' + key
    if token_key not in st.session_state: st.session_state[token_key] = str(uuid.uuid4())
    with st.form('review_form_' + key, clear_on_submit=True):
        reviewer = st.text_input('审核人（必填）', max_chars=100)
        decision = st.selectbox('审核决定', list(DECISIONS), index=1, format_func=DECISIONS.get)
        comment = st.text_area('具体意见与依据（必填）', max_chars=10000)
        acknowledge = st.checkbox('我已阅读所选版本及证据，确认以本人填写的身份提交')
        submitted = st.form_submit_button('追加审核记录')
    if submitted:
        if not acknowledge:
            st.error('请先确认已阅读证据并以本人身份提交。')
        else:
            try:
                signature = canonical([reviewer.strip(), decision, comment.strip()])
                if st.session_state.get('review_last_submit_' + key) == [expected, signature]:
                    raise ReviewError('这份意见已经保存；如需更正，请修改意见或决定后再提交。')
                # 再次走只读校验，阻止对已变动的证据提交。
                fresh = data.value(evidence['entry_key'], evidence['json_pointer'])['source']
                if fresh != evidence: raise ReviewError('证据已变化，请重新选择对象。')
                record = store.append(subject, reviewer, decision, comment, expected,
                                      st.session_state[token_key])
                st.success(f"审核记录已保存：{record['review_id']}")
                st.session_state['review_last_submit_' + key] = [record['review_id'], signature]
                st.session_state[snapshot_key] = record['review_id']
                st.session_state[token_key] = str(uuid.uuid4())
                records = store.records(subject)
                status_box.write('当前人工状态：' + ('已撤回，待重新审核' if record['decision']=='withdrawn' else DECISIONS[record['decision']]))
            except ReviewError as exc:
                st.error(str(exc))
    else:
        st.session_state[snapshot_key] = head
    st.caption('更正或撤回均追加新记录，旧意见保留。并发冲突时刷新页面、阅读最新意见后再提交。')
    st.subheader('所选对象的完整审核历史')
    if not records: st.write('尚无人工记录。')
    else:
        st.dataframe([{'审核时间 UTC': r['reviewed_at'], '审核人': r['reviewer'], '决定': DECISIONS[r['decision']],
                       '意见': r['comment'], '记录 ID': r['review_id'], '替代记录': r['supersedes_review_id']} for r in records], hide_index=True)
    with st.expander('独立记录导出（包含旧版本历史）'):
        all_records = store.records()
        st.caption(f'本地共有 {len(all_records)} 条记录；跨版本历史不会改变当前对象状态。')
        st.download_button('下载审核记录 JSON', canonical(all_records), file_name='human_reviews.json', mime='application/json')

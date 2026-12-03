"""Present published per-cycle reanalysis errors, keeping denominators visible."""
import json

import streamlit as st
from src.member_c.verification_presentation import table_rows


def render_result(value, key):
    if value['status'] == 'not_published':
        st.info('该轮暂无回验结果。')
        return
    if value['status'] != 'available':
        st.warning('该轮回验资料未通过来源或完整性校验，指标暂不可用。')
        with st.expander('回验读取诊断（维护用）'):
            st.code(value.get('diagnostic', 'unknown'), language=None)
        return
    with st.expander('同期再分析回验', expanded=False):
        st.caption('以下为所选起报轮次整个 0–72 h 窗口的结果，误差 = 预报 − 参考；+0 h 单列。')
        st.caption('参考为 ERA5 / ERA5T 再分析。格点等权为主指标，面积加权另列；独立可计分过程为 0。')
        st.caption('覆盖分母为完整时效组的原始网格时次数；面积覆盖按网格面积计算。多参考版本分别列出，仅版本时段的分母另标。')
        st.dataframe(table_rows(value['rows'], 'band'), hide_index=True, width='stretch')
        st.caption('空值表示无有效对或不合并不同参考版本。区域事件命中、漏报和空报尚未计分。')
        with st.expander('逐时效结果'):
            st.dataframe(table_rows(value['rows'], 'lead'), hide_index=True, width='stretch')
        st.download_button('下载本轮回验指标与来源',
            json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8'),
            file_name='reanalysis_verification_'+value['cycle_id']+'.json', mime='application/json',
            key=key+'_verification_download', on_click='ignore')

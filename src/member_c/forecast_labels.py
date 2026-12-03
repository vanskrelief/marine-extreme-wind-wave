"""预报界面的时间与证据格式化；内部身份仍使用原始编号。"""
from datetime import datetime, timezone
import json

import streamlit as st


def time_label(value):
    if value is None:
        return '未记录'
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')


def cycle_label(cycle):
    return datetime.strptime(cycle, '%Y%m%d%H').strftime('%Y-%m-%d %H:%M UTC')


def evidence_download(label, value, filename, key):
    # 原始身份、状态及证据供下载核查，不作为普通用户的页面标题。
    st.download_button(label, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8'),
                       file_name=filename, mime='application/json', key=key)

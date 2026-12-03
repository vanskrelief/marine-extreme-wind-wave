"""风浪事件地图、目录和分析入口。"""

from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import streamlit as st

st.set_page_config(initial_sidebar_state=200)

SECTIONS = ["风浪事件地图", "全球事件目录", "预报版本对比", "历史分析"]


def open_catalog_event(cycle_id, run_id, event_id, valid_time):
    st.session_state["_catalog_event_selection"] = (cycle_id, run_id, event_id, valid_time)
    st.rerun()


forecast_selection = st.session_state.pop("_catalog_event_selection", None)
if forecast_selection is not None:
    st.session_state["analysis_section"] = "风浪事件地图"
# 恢复旧会话时将已下线的入口切换到地图。
if st.session_state.get('analysis_section') not in SECTIONS:
    st.session_state['analysis_section'] = '风浪事件地图'
section = st.sidebar.radio("分析入口", SECTIONS, key="analysis_section", format_func=lambda value:
                           "历史案例列表" if value == "历史分析" else value)
if section == "风浪事件地图":
    from src.member_c.map_home import render
    render(forecast_selection=forecast_selection)
elif section == "全球事件目录":
    from src.member_c.global_event_catalog_view import render_global_event_catalog
    render_global_event_catalog(on_event=open_catalog_event)
elif section == "预报版本对比":
    from src.member_c.map_home import render_version_comparison
    render_version_comparison()
else:
    from src.member_c.app_v2 import render
    render()

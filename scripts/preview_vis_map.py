"""Standalone VIS-02 map preview using the same component as history details."""
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import streamlit as st
from src.member_c.vis_map import session_data,render_map,FIELDS
st.set_page_config(page_title="风浪过程回放",layout="wide")
st.title("风浪过程回放")
data=session_data()
options=[r["context_id"] for r in data.contexts()]
cid=st.selectbox("资料窗口",options,index=options.index("history-MUIFA202212"))
frame_key = "preview_frame_" + cid
index = st.session_state.get(frame_key, 0)
field=st.radio("地图变量",list(FIELDS),horizontal=True)
event_id=st.selectbox("正式区域事件", [None, *data.summary(cid)["events"]],
                      format_func=lambda value: value or "未选择（显示全部当前轮廓）")
st.caption("完整案例窗；预报窗口使用固定归档版本，来源台风定位不足时保留未知。")
render_map(data,cid,index,field,event_id=event_id,
           on_frame=lambda frame:st.session_state.__setitem__(frame_key,frame))

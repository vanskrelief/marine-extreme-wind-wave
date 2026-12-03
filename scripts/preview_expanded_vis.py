"""Standalone VIS replay for the verified expanded-domain pilot."""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import streamlit as st

from src.member_c.vis_map import FIELDS, _reader, component_key, render_map

ENTRY = ROOT / "outputs/member_C_expanded_vis_preview_v1/preview_entry.json"

st.set_page_config(page_title="扩大区域风浪预报回放", layout="wide")
st.title("扩大区域风浪预报回放")
st.caption("0–60°N、100–180°E · 原始 0.5°格点 · UTC · 四轮固定归档")
if not ENTRY.is_file():
    st.error("请先在项目根目录运行 scripts/build_expanded_vis_preview.py 生成预览诊断包。")
    st.stop()

entry = json.loads(ENTRY.read_text(encoding="utf-8"))
binding = st.session_state.setdefault("vis_map_binding", (entry["manifest_path"], entry["manifest_sha256"]))
if binding[1] != entry["manifest_sha256"] and st.button("切换到新扩区预览资料"):
    st.session_state["vis_map_binding"] = (entry["manifest_path"], entry["manifest_sha256"])
    st.rerun()
data = _reader(*binding)
options = {row["context_id"]: row["cycle_id"] for row in data.contexts()}
cid = st.selectbox("归档起报轮次", list(reversed(options)), format_func=options.get)
context = data.context(cid)
if context["diagnostic_scope"] == "physical_only":
    st.info("当前为物理风浪预览。扩区 P95 尚未接入，超阈与区域事件归属显示资料不足。")
else:
    st.info("当前读取扩区 P95 与区域事件诊断。")
st.caption(f"起报 {context['init_time']} · 资料版本 {data.run_id[:12]}")
field = st.radio("地图变量", list(FIELDS), horizontal=True)
events = data.summary(cid)["events"]
event_id = st.selectbox("区域事件", [None, *events], format_func=lambda value: value or "全部轮廓") if events else None
frame_key = component_key(data, cid) + "_frame"
render_map(data, cid, st.session_state.get(frame_key, 0), field, event_id=event_id,
           on_frame=lambda frame: st.session_state.__setitem__(frame_key, frame))

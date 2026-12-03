"""成员C：台风驱动极端风浪事件本地交互页面。"""
from __future__ import annotations

from pathlib import Path
import json
import sys

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.member_c.page_reader import BundleError, event_edges, event_nodes
from src.member_c.stage2_reader import load_stage2
from src.member_c.catalog_view import CASE_NAMES, QUALITY_FLAGS, catalog_row, filter_events
from src.member_c.map_layers import FIELDS
from src.member_c.satellite_map import render_satellite_map
from src.member_c.similarity_view import REASONS, coverage_rows, excluded_rows, feature_rows, rank_rows
from src.member_c.evidence_view import (case_rows, handoff_file_rows, quality_rows,
                                        source_file_rows, version_rows)


st.set_page_config(page_title="台风风浪事件分析", page_icon="🌊", layout="wide", initial_sidebar_state="collapsed")
st.markdown("""
<style>
  .stApp {background: linear-gradient(145deg,#07131c 0%,#0b202c 45%,#102f3b 100%); color:#eaf7fa;}
  [data-testid="stSidebar"] {background:#071923;border-right:1px solid #17485a;}
  .block-container {padding-top:1.5rem;max-width:1500px;}
  .hero {padding:1.2rem 1.45rem;border:1px solid #1b5569;border-radius:18px;
         background:linear-gradient(120deg,rgba(15,63,78,.92),rgba(9,32,44,.96));margin-bottom:1rem;}
  .hero h1 {margin:0;color:#effcff;font-size:2rem;letter-spacing:.02em;}
  .hero p {margin:.4rem 0 0;color:#a9ced8;}
  .eyebrow {color:#5bd6c8;font-weight:700;font-size:.78rem;letter-spacing:.15em;text-transform:uppercase;}
  .status-card {padding:.75rem 1rem;border-left:4px solid #ffbd59;background:#172b35;border-radius:8px;color:#dceef2;}
  [data-testid="stMetric"] {background:#0b2531;border:1px solid #18495b;padding:.85rem;border-radius:13px;}
  [data-testid="stMetricLabel"] {color:#9fc7d1;}
  [data-testid="stMetricValue"] {color:#f2fbfd;font-size:1.65rem;}
  .small-note {color:#8eb7c2;font-size:.86rem;}
  .stTabs [data-baseweb="tab-list"] {gap:.5rem;}
  .stTabs [data-baseweb="tab"] {background:#0b2531;border-radius:9px;padding:.55rem 1rem;}
</style>
""", unsafe_allow_html=True)


def fmt_area(value: float) -> str:
    return f"{value / 10_000:,.1f} 万 km²"


def fmt_utc(value: str) -> str:
    return pd.Timestamp(value).tz_convert("UTC").strftime("%Y-%m-%d %H:%M UTC")


def open_catalog_event(catalog_id: str) -> None:
    """A button callback runs before the directory widgets are created again."""
    for key in ("filter_case", "filter_year", "filter_storm", "filter_quality"):
        st.session_state[key] = "全部"
    st.session_state["catalog_id"] = catalog_id


def show_comparison_summary(label: str, item: dict) -> None:
    st.markdown(f"#### {label} · {CASE_NAMES.get(item['canonical_case_id'], item['canonical_case_id'])}")
    st.code(item["catalog_id"], language=None)
    st.caption(f"{fmt_utc(item['start_utc'])} → {fmt_utc(item['end_utc'])}")
    st.metric("风峰", f"{item['wind_peak']['value']:.2f} m/s")
    st.caption(f"风峰当地同月分位 {item['wind_peak']['empirical_percentile']:.2f}%")
    st.metric("浪峰", f"{item['wave_peak']['value']:.2f} m")
    st.caption(f"浪峰当地同月分位 {item['wave_peak']['empirical_percentile']:.2f}%")
    st.metric("最大瞬时面积", fmt_area(item["maximum_instant_area_km2"]))
    st.caption("质量标记：" + ("、".join(QUALITY_FLAGS.get(flag, flag)
                                for flag in item["quality"]["flags"]) or "无"))


def show_peak(label: str, peak: dict) -> None:
    """Keep each peak's value, grid point, time and empirical query together."""
    st.metric(label, f"{peak['value']:.2f} {peak['unit']}")
    st.caption(f"峰值格点：{peak['latitude']:g}°N，{peak['longitude']:g}°E")
    st.caption(f"峰值时刻：{fmt_utc(peak['time_utc'])}")
    if len(peak.get("times_utc", [])) > 1:
        st.caption(f"并列峰值 {len(peak['times_utc'])} 个时次；显示时刻取最早 UTC。")
    if peak["query_status"] == "ok":
        st.metric("峰值格点当地同月经验分位", f"{peak['empirical_percentile']:.2f}%")
        st.caption(f"历史有效样本 {peak['sample_count']:,} 个 · UTC {peak['month']} 月")
    else:
        st.warning(f"经验分位不可计算：{peak['query_status']}；不显示为 0%。")


def regional_series(data, event_id: str, chosen_time: pd.Timestamp, catalog_event: dict) -> go.Figure:
    frame = data.event_timeseries.loc[data.event_timeseries["event_id"].eq(event_id)].copy()
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_trace(go.Scatter(x=frame["time_utc"], y=frame["wind_peak"], name="区域风速峰值",
                             line=dict(color="#ff6b6b", width=2.4)), secondary_y=False)
    fig.add_trace(go.Scatter(x=frame["time_utc"], y=frame["wave_peak"], name="区域波高峰值",
                             line=dict(color="#6ea8ff", width=2.4)), secondary_y=True)
    for peak_key, label, color, secondary in (
        ("wind_peak", "事件风峰时刻", "#ff6b6b", False),
        ("wave_peak", "事件浪峰时刻", "#6ea8ff", True),
    ):
        peak = catalog_event[peak_key]
        fig.add_trace(go.Scatter(
            x=[peak["time_utc"]], y=[peak["value"]], mode="markers", name=label,
            marker=dict(size=12, color=color, symbol="diamond", line=dict(color="#ffffff", width=1)),
            hovertemplate=f"{label}<br>%{{x}}<br>%{{y:.2f}} {peak['unit']}<extra></extra>",
        ), secondary_y=secondary)
    fig.add_vline(x=chosen_time.timestamp() * 1000, line_dash="dot", line_color="#ffbd59")
    fig.update_yaxes(title_text="风速 m/s", secondary_y=False)
    fig.update_yaxes(title_text="有效波高 m", secondary_y=True)
    fig.update_layout(height=310, margin=dict(l=10, r=10, t=20, b=10), hovermode="x unified",
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#091c26",
                      font=dict(color="#dff7fa"), legend=dict(orientation="h", y=1.12))
    return fig


def point_chart(data) -> go.Figure:
    frame = data.point_series
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_trace(go.Scatter(x=frame["time_utc"], y=frame["wind_speed_ms"], name="27°N,125°E 风速",
                             line=dict(color="#ff6b6b", width=2.2)), secondary_y=False)
    fig.add_trace(go.Scatter(x=frame["time_utc"], y=frame["wind_threshold_ms"], name="风速阈值",
                             line=dict(color="#ff9b9b", dash="dash")), secondary_y=False)
    fig.add_trace(go.Scatter(x=frame["time_utc"], y=frame["hs_m"], name="有效波高",
                             line=dict(color="#70a5ff", width=2.2)), secondary_y=True)
    fig.add_trace(go.Scatter(x=frame["time_utc"], y=frame["hs_threshold_m"], name="波高阈值",
                             line=dict(color="#a9c5ff", dash="dash")), secondary_y=True)
    for event in data.point_events:
        fig.add_vrect(x0=event["start_utc"], x1=event["end_utc"], fillcolor="#26c6a7", opacity=.12,
                      line_width=0, annotation_text="单点候选事件", annotation_position="top left")
    fig.update_yaxes(title_text="风速 m/s", secondary_y=False)
    fig.update_yaxes(title_text="有效波高 m", secondary_y=True)
    fig.update_layout(height=500, margin=dict(l=10, r=10, t=25, b=10), hovermode="x unified",
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#091c26",
                      font=dict(color="#dff7fa"), legend=dict(orientation="h", y=1.1))
    return fig


try:
    stage2 = load_stage2()
except (OSError, KeyError, ValueError, BundleError, json.JSONDecodeError) as exc:
    st.error(f"无法读取完整的成员 B 第二阶段交付：{exc}")
    st.stop()

st.markdown("""
<div class="hero"><div class="eyebrow">EVENT-CENTRIC MARINE SAFETY</div>
<h1>台风驱动极端风–浪事件分析</h1>
<p>从事件出发，查看范围、演变与来源证据。当前为三个选定窗口的历史案例回放。</p></div>
""", unsafe_allow_html=True)

st.markdown("### 3 个选定案例窗口 · 区域事件目录")
st.caption("覆盖 2022 梅花、2024 贝碧嘉、2026 巴威的选定时段；仅统计已收录的独立区域事件族，并非完整历史普查。时间均为 UTC。")

case_ids = sorted(stage2.cases_by_id)
years = sorted({int(event["start_utc"][:4]) for event in stage2.events})
storm_ids = sorted({storm for event in stage2.events for storm in event["storm_ids"]})
quality_flags = sorted({flag for event in stage2.events for flag in event["quality"]["flags"]})
f1, f2, f3, f4 = st.columns(4)
with f1:
    chosen_case = st.selectbox("案例", ["全部", *case_ids], key="filter_case",
                               format_func=lambda value: CASE_NAMES.get(value, value))
with f2:
    chosen_year = st.selectbox("发生年份（UTC 起始年）", ["全部", *years], key="filter_year")
with f3:
    chosen_storm = st.selectbox("台风编号", ["全部", *storm_ids], key="filter_storm")
with f4:
    chosen_quality = st.selectbox("质量标记", ["全部", "__none__", *quality_flags], key="filter_quality",
                                  format_func=lambda value: "无标记" if value == "__none__" else QUALITY_FLAGS.get(value, value))

visible_events = filter_events(
    stage2.events,
    case_id=None if chosen_case == "全部" else chosen_case,
    year=None if chosen_year == "全部" else chosen_year,
    storm_id=None if chosen_storm == "全部" else chosen_storm,
    quality_flag=None if chosen_quality == "全部" else chosen_quality,
)
st.caption(f"当前筛选显示 {len(visible_events)} / {len(stage2.events)} 条区域事件；固定点过程不计入目录。")
if not visible_events:
    st.info("当前筛选没有区域事件，请调整案例、年份、台风编号或质量标记。")
    st.stop()
st.dataframe(pd.DataFrame(catalog_row(event) for event in visible_events), hide_index=True, width="stretch", height=325)
st.caption("风、浪历史分位分别取各自峰值格点的当地同月样本；分位空白表示查询不可用。最大瞬时面积不是事件累计面积。")

catalog_ids = [event["catalog_id"] for event in visible_events]
if st.session_state.get("catalog_id") not in catalog_ids:
    st.session_state["catalog_id"] = catalog_ids[0]
selected_catalog_id = st.selectbox(
    "查看目录事件详情", catalog_ids, key="catalog_id",
    format_func=lambda catalog_id: (
        f"{stage2.event_by_catalog_id(catalog_id)['canonical_case_id']} · {catalog_id}"
    ),
)
try:
    catalog_event, ranking, data, event = stage2.load_event_source(selected_catalog_id)
    case_evidence = {case_id: stage2.inspect_case(case_id) for case_id in stage2.cases_by_id}
except (OSError, KeyError, ValueError, BundleError, json.JSONDecodeError) as exc:
    st.error(f"无法读取所选事件的来源运行：{exc}")
    st.stop()
selected_id = event["event_id"]
baseline = data.thresholds["metadata"]
case_coverage = next(row for row in catalog_event["case_coverage"]
                     if row["case_id"] == catalog_event["canonical_case_id"])
if any(peak["baseline_id"] != catalog_event["baseline_id"] for peak in
       (catalog_event["wind_peak"], catalog_event["wave_peak"])) or baseline["baseline_id"] != catalog_event["baseline_id"]:
    st.error("峰值分位与来源运行的基准版本不一致。")
    st.stop()

with st.sidebar:
    st.markdown("### 第二阶段交付")
    st.code(selected_catalog_id, language=None)
    st.caption(f"来源案例 {catalog_event['canonical_case_id']} · 运行 {data.run_id}")
    st.caption(f"交付 {stage2.manifest['handoff_schema_version']} · 目录 {stage2.manifest['catalog_schema_version']} · 相似 {stage2.manifest['similarity_version']}")
    st.success("交付清单、来源运行与 SHA-256 核验通过")
    st.markdown("### 口径")
    st.write(f"阈值模式：`{data.manifest['threshold_mode']}`")
    st.write(f"当地同月基准：`{catalog_event['baseline_id']}`")
    st.caption("区域事件族与固定点事件分别展示，不推定ID对应。")
    if data.track_warning:
        st.warning(data.track_warning)

tab_region, tab_point, tab_comparison, tab_evidence = st.tabs(
    ["区域事件", "固定点过程", "已收录案例对比", "证据与版本"])

with tab_region:
    if not data.events:
        st.info("来源运行没有区域事件。")
    else:
        st.caption(f"目录主键：{selected_catalog_id} · 来源事件：{selected_id}")
        nodes = event_nodes(data, selected_id)
        times = nodes["time_utc"].drop_duplicates().sort_values().tolist()
        st.markdown("#### 事件时间轴")
        st.write(f"{fmt_utc(catalog_event['start_utc'])} → {fmt_utc(catalog_event['end_utc'])}")
        span_col, area_col, association_col = st.columns(3)
        with span_col:
            st.metric("采样事件跨度", f"{catalog_event['sampled_span_hours']:g} h")
            if catalog_event["needs_window_extension"]:
                flags = "、".join(QUALITY_FLAGS.get(flag, flag) for flag in catalog_event["time_boundary_flags"])
                st.warning(f"{flags}：该跨度不代表完整生命周期。")
        with area_col:
            st.metric("最大瞬时影响面积", fmt_area(catalog_event["maximum_instant_area_km2"]))
            area_flags = [flag for flag in ("spatial_boundary_touched", "invalid_boundary_touched")
                          if flag in catalog_event["quality"]["flags"]]
            if area_flags:
                st.warning("、".join(QUALITY_FLAGS[flag] for flag in area_flags) + "；面积解释需留意边界。")
        with association_col:
            association_label = {"associated": "满足时空关联判据", "unknown": "关联未知"}.get(
                catalog_event["association_status"], catalog_event["association_status"])
            st.metric("台风时空关联", association_label)
            missing_nodes = catalog_event["association_evidence"].get("track_missing_node_count", 0)
            if missing_nodes:
                st.warning(f"本事件 {missing_nodes} 个对象节点缺路径源定位；未知不等于无关联。")
            if "provisional_track" in catalog_event["quality"]["flags"]:
                st.warning("台风路径为暂定资料，关联判断需随最终路径复核。")
            if catalog_event["association_status"] == "unknown" and not missing_nodes:
                st.warning("台风关联证据不足，状态保持未知。")
        chosen = st.select_slider("回放时次（UTC）", times, value=times[len(times)//2],
                                  format_func=lambda value: pd.Timestamp(value).tz_convert("UTC").strftime("%m-%d %H:%M UTC"))
        chosen = pd.Timestamp(chosen)
        current_nodes = nodes.loc[nodes["time_utc"].eq(chosen)]
        st.markdown("#### 事件峰值与当地同月历史")
        wind_col, wave_col = st.columns(2)
        with wind_col:
            show_peak("事件风峰", catalog_event["wind_peak"])
        with wave_col:
            show_peak("事件浪峰", catalog_event["wave_peak"])
        st.caption("风、浪峰值分别在各自格点与 UTC 月份查询经验分位；两处峰值可能不在同一格点，不据其时刻计算同点峰时差。")
        st.caption(f"比较基准：{baseline['reference_start']}—{baseline['reference_end']} · 当地同月 · {baseline['sample_interval_hours']:g} 小时采样 · {catalog_event['baseline_id']}")
        st.caption(f"资料来源：{baseline['source']}；台风路径来源：{case_coverage['track_agency']}（{case_coverage['track_quality_status']}）。")
        st.markdown("#### 逐时空间回放")
        field_name = st.radio("地图格点场", list(FIELDS), horizontal=True, key="map_field")
        try:
            map_payload = render_satellite_map(data, catalog_event, selected_id, chosen, field_name, current_nodes)
        except (OSError, KeyError, ValueError) as exc:
            st.error(f"无法绘制已核验的案例格点场：{exc}")
            st.stop()
        st.caption(f"全球卫星底图 · ERA5 0.5°格点 · {field_name}色标 0—{map_payload['zmax']:g} {FIELDS[field_name][2]}，在本案例全部回放时次固定；缺测格点留空，不做近岸插值。研究区外无风浪分析数据。")
        if not data.track.empty and not data.track["valid_time_utc"].eq(chosen).any():
            st.caption("当前时次无台风路径源定位；地图未补点或跨缺口连线。")
        case_missing = case_coverage["track_no_source_fix_times"]
        if case_missing:
            st.caption(f"来源案例共 {case_missing} 个分析时次缺路径源定位；地图只显示已有定位。")
        st.markdown("#### 当前时次证据")
        if current_nodes.empty:
            st.info("该时次无对象。")
        else:
            for _, node in current_nodes.iterrows():
                st.markdown(f"**对象 {int(node.node_id)}** · {int(node.cell_count)} 格 · {fmt_area(node.area_km2)}")
                st.write(f"质心：{node.latitude:.2f}°N, {node.longitude:.2f}°E")
                st.write(f"风速峰值：{node.wind_peak:.2f} m/s")
                st.write(f"波高峰值：{node.wave_peak:.2f} m")
                flags = []
                if bool(node.spatial_boundary_touched): flags.append("触及下载边界")
                if bool(node.invalid_boundary_touched): flags.append("邻接无效格点")
                st.caption("；".join(flags) if flags else "未触发边界标志")
        st.markdown("#### 过程关系")
        st.write(f"分裂节点 {catalog_event['split_node_count']} · 合并节点 {catalog_event['merge_node_count']}")
        st.caption("台风关联仅为时空证据，不构成因果归因。")
        st.markdown("#### 风浪过程曲线")
        st.plotly_chart(regional_series(data, selected_id, chosen, catalog_event), width="stretch", config={"displaylogo": False})
        st.caption("曲线为每个时次的区域风、浪峰值，峰值格点可能随时次变化；菱形标出本事件的风峰与浪峰时刻。")
        with st.expander("查看事件连接与导出"):
            edges = event_edges(data, selected_id)
            st.dataframe(edges[["source","target","method","overlap_fraction","centroid_distance_km"]], hide_index=True, width="stretch")
            d1, d2 = st.columns(2)
            d1.download_button("下载事件 JSON", json.dumps(event, ensure_ascii=False, indent=2),
                               file_name=f"{data.run_id}_{selected_id}.json", mime="application/json")
            d2.download_button("下载逐时对象 CSV", nodes.to_csv(index=False).encode("utf-8-sig"),
                               file_name=f"{data.run_id}_{selected_id}_nodes.csv", mime="text/csv")

with tab_point:
    if data.point_series.empty:
        st.info("当前运行没有固定点序列。")
    else:
        st.markdown("#### 27°N，125°E 风浪过程")
        st.plotly_chart(point_chart(data), width="stretch", config={"displaylogo": False})
        if not data.point_events:
            st.info("该点没有满足连续样本与跨度要求的候选事件。")
        else:
            point_event = data.point_events[0]
            p1, p2 = st.columns(2)
            p1.metric("候选事件", point_event["event_id"])
            p2.metric("样本数", point_event["sample_count"])
            p3, p4 = st.columns(2)
            p3.metric("点位风峰", f"{point_event['wind_peak']['value']:.2f} m/s")
            p4.metric("点位浪峰", f"{point_event['wave_peak']['value']:.2f} m")
            st.caption("点位曲线只说明该固定坐标的过程，不代表区域事件峰值位置。")
        state_counts = data.point_series["state"].value_counts().rename_axis("状态").reset_index(name="样本数")
        st.dataframe(state_counts, hide_index=True, width="stretch")

with tab_comparison:
    st.markdown("#### B 返回的候选排序")
    st.caption(f"查询目录 ID：{ranking['query_catalog_id']} · 气象季节：{ranking['query_season']} · "
               f"排序版本：{ranking['ranking_version']}")
    st.caption("距离仅用于当前合格候选排序，不是概率或经验证的相似阈值；标准化尺度由 3 个冻结开发事件确定。")
    count_a, count_b, count_c = st.columns(3)
    count_a.metric("筛选前目录事件", ranking["candidate_count_before_filter"])
    count_b.metric("合格候选", ranking["eligible_candidate_count"])
    count_c.metric("筛除记录", ranking["excluded_candidate_count"])
    if ranking["query_quality_reasons"]:
        st.warning("当前事件质量限制：" + "、".join(
            REASONS.get(reason, reason) for reason in ranking["query_quality_reasons"]))

    ranked = ranking["ranked_candidates"]
    if ranked:
        st.dataframe(pd.DataFrame(rank_rows(ranking)), hide_index=True, width="stretch")
        candidate_ids = [candidate["catalog_id"] for candidate in ranked]
        if st.session_state.get("compare_catalog_id") not in candidate_ids:
            st.session_state["compare_catalog_id"] = candidate_ids[0]
        chosen_candidate_id = st.radio(
            "选择候选并排比较", candidate_ids, key="compare_catalog_id",
            format_func=lambda catalog_id: next(
                f"第 {candidate['rank']} 名 · {CASE_NAMES.get(candidate['case_ids'][0], candidate['case_ids'][0])} "
                f"· {catalog_id} · 距离 {candidate['distance']:.4f}"
                for candidate in ranked if candidate["catalog_id"] == catalog_id),
        )
        chosen_candidate = next(candidate for candidate in ranked
                                if candidate["catalog_id"] == chosen_candidate_id)
        candidate_event = stage2.event_by_catalog_id(chosen_candidate_id)
        query_col, candidate_col = st.columns(2)
        with query_col:
            show_comparison_summary("当前事件", catalog_event)
        with candidate_col:
            show_comparison_summary("候选事件", candidate_event)
        st.markdown("##### 四项排序特征：原值与差值")
        st.dataframe(pd.DataFrame(feature_rows(chosen_candidate)), hide_index=True, width="stretch")
        st.caption("“候选－当前”、标准化差值和距离贡献均直接读取 B 的结果；面积原值单位为 km²。")
        st.button("打开候选完整详情", on_click=open_catalog_event,
                  args=(chosen_candidate_id,), key="open_comparison_candidate")
    else:
        if ranking["query_season"] == "JJA" and any(
            "different_meteorological_season" in candidate["reasons"]
            for candidate in ranking["excluded_candidates"]
        ):
            st.info("当前巴威事件无合格同季候选：本目录其他案例窗口属于 SON，按 B 的气象季节规则筛除。"
                    "这是现有目录覆盖下的空结果，不表示历史上没有相似事件。")
        else:
            st.info("B 返回的合格候选为空；具体筛除原因见下表。")

    st.markdown("#### B 返回的逐条筛除原因")
    st.dataframe(pd.DataFrame(excluded_rows(ranking)), hide_index=True, width="stretch")
    st.caption("自身也列为筛除记录；一条事件可同时有多项原因。保留原始原因码便于回查 B 的结果。")

    coverage = ranking["catalog_coverage"]
    st.markdown("#### 目录覆盖范围")
    st.caption(f"{coverage['case_count']} 个选定案例窗口 · {coverage['independent_event_count']} 条独立区域事件 · "
               f"年份 {', '.join(map(str, coverage['years_with_cases']))} · "
               f"月份 {', '.join(map(str, coverage['wave_peak_calendar_months']))} · "
               f"气象季节 {', '.join(coverage['meteorological_seasons'])}")
    area = coverage["area_by_case"][catalog_event["canonical_case_id"]]
    st.caption(f"海域格网 {area['sea_area_id']}：{area['latitude_min']:g}—{area['latitude_max']:g}°N、"
               f"{area['longitude_min']:g}—{area['longitude_max']:g}°E，"
               f"{area['grid_degrees']:g}°，{area['grid_shape'][0]}×{area['grid_shape'][1]} 格。")
    st.dataframe(pd.DataFrame(coverage_rows(ranking)), hide_index=True, width="stretch")
    if not coverage["is_complete_historical_catalog"]:
        st.warning("仅覆盖以上 3 个选定案例窗口，不是完整历史普查；排序结论只适用于当前已收录目录。")

with tab_evidence:
    st.markdown("#### 案例窗口、当地同月基准与路径")
    st.dataframe(pd.DataFrame(case_rows(stage2, case_evidence)), hide_index=True, width="stretch")
    st.caption("2001—2020 年 ERA5 当地同月基准：巴威取 7 月，梅花与贝碧嘉取 9 月；"
               "UTC 每 3 小时、0.5°共同格网。P95 是风速和波高各自的边际阈值，不是联合重现期。")
    st.caption("梅花、贝碧嘉的路径缺定位时次保持空白，不插值或外推；巴威路径为暂定资料。")

    st.markdown("#### 规则、算法与交付版本")
    st.dataframe(pd.DataFrame(version_rows(stage2.manifest, case_evidence)),
                 hide_index=True, width="stretch")
    st.caption(f"当前事件目录 ID：{selected_catalog_id} · 来源运行：{data.run_id} · "
               f"阈值模式：{data.manifest['threshold_mode']}")

    st.markdown("#### 8 条目录事件的质量与来源映射")
    st.dataframe(pd.DataFrame(quality_rows(stage2.events)), hide_index=True, width="stretch")
    st.caption("当前事件：" + ("、".join(QUALITY_FLAGS.get(flag, flag)
                                   for flag in catalog_event["quality"]["flags"]) or "无质量标记") +
               f"；关联状态 {catalog_event['association_status']}；来源事件 {selected_id}。")
    truncated_count = sum(any(flag in event["quality"]["flags"] for flag in
                              ("left_time_censored", "right_time_censored"))
                          for event in stage2.events)
    unknown_count = sum(event["association_status"] == "unknown" for event in stage2.events)
    st.caption(f"{truncated_count} 条事件触及时间窗口，{unknown_count} 条事件的台风关联仍为未知；"
               "未知不等于无关联。")

    st.markdown("#### 文件与身份校验")
    handoff_checks = handoff_file_rows(stage2.manifest)
    input_checks = source_file_rows(case_evidence)
    if any(row["校验"] != "通过" for row in input_checks):
        st.error("至少一项来源输入文件校验失败；受影响案例的完整详情将停止加载。")
    else:
        st.success(f"交付入口、{len(handoff_checks)} 项清单引用、3 个来源运行产物清单及 "
                   f"{len(input_checks)} 项来源输入 SHA-256 校验通过。")
    st.caption("交付与运行产物在加载时核验；来源格点、路径和基准按 B 记录的 SHA-256 逐项复核。")
    with st.expander("查看逐文件 SHA-256 与结果"):
        st.dataframe(pd.DataFrame(handoff_checks + input_checks), hide_index=True, width="stretch")

    st.markdown("#### 固定点过程与结果边界")
    st.caption(f"当前来源运行有 {data.validation['point_event_count']} 条固定点事件；"
               f"三个案例合计 {stage2.manifest['point_event_count']} 条。"
               "固定点事件在独立标签页展示，不计入上面的 8 条区域事件目录，也不建立推定的 ID 对应。")
    st.markdown("- 三个选定窗口的历史回放，不是完整历史普查或实时预报。\n- 台风邻近是关联证据，不是因果证明。\n- 尚未接入船型或作业风险规则。")
    if data.review_queue.empty:
        st.success("当前案例没有 fallback、分裂或合并疑难边。")
    else:
        st.dataframe(data.review_queue, hide_index=True, width="stretch")
    with st.expander("运行上下文与阈值来源"):
        st.json({key: data.manifest[key] for key in ("run_id","schema_version","algorithm_version","rule_version","threshold_mode","is_demo")})
        st.json(data.thresholds)

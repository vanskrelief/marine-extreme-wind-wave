"""历史目录、事件详情、相似案例和数据依据；只展示已发布结果。"""
from __future__ import annotations
import json
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st
from src.member_c.map_layers import FIELDS
from src.member_c.satellite_map import PEAK_COLORS
from src.member_b.typhoon_link_reader import load_association
from src.member_b.threshold_modes import sha256
from src.member_c.analysis_catalog import history_event, history_window
from src.member_c.stage2_v2_reader import DEFAULT_INDEX, load_stage2_v2
from src.member_c.v2_view import CASE_NAMES, FLAGS, catalog_row, event_flags, filtered
from src.member_c.association_view import historical_snapshot, presentation, render_evidence as render_association
from src.member_c.vis_map import component_key, render_map, session_data


def utc(value):
    return pd.Timestamp(value).tz_convert("UTC").strftime("%Y-%m-%d %H:%M UTC")


def regional_figure(source, event):
    series = source.event_timeseries.loc[source.event_timeseries.event_id.eq(event["event_id"])]
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    for kind, label, secondary in (("wind", "区域风速峰值", False), ("wave", "区域波高峰值", True)):
        color = PEAK_COLORS[kind + "_peak"]
        fig.add_trace(go.Scatter(x=series.time_utc, y=series[kind+"_peak"], name=label,
                                connectgaps=False, line=dict(color=color, width=2)), secondary_y=secondary)
        fig.add_trace(go.Scatter(x=[event[kind+"_peak_time_utc"]], y=[event[kind+"_peak"]],
                                mode="markers", marker=dict(symbol="diamond", size=12, color=color),
                                name="全事件风峰" if kind=="wind" else "全事件浪峰"), secondary_y=secondary)
    fig.update_yaxes(title_text="风速 m/s", secondary_y=False)
    fig.update_yaxes(title_text="有效波高 m", secondary_y=True)
    fig.update_layout(height=335, hovermode="x unified", paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="#0c2632", font=dict(color="#e7f8fa"),
                      legend=dict(orientation="h", y=1.12), margin=dict(l=25,r=20,t=25,b=25))
    return fig


def open_candidate(catalog_id):
    for key in ("v2_case", "v2_year", "v2_storm"):
        st.session_state[key] = "全部"
    st.session_state["v2_catalog_id"] = catalog_id
    st.session_state["history_sections"] = "事件详情"


def render_details(data, event, source, original, case, window, association):
    selected_id = event["catalog_id"]
    is_canonical = case["case_id"] == event["canonical_case_id"]
    st.subheader(CASE_NAMES.get(case["case_id"],case["case_id"])+" · 事件详情")
    st.caption(f"资料窗 {utc(window.times[0])} → {utc(window.times[-1])} · {len(window.times)} 帧 · {window.status}")
    st.caption(f"台风编号 {window.context['declared_storm_id']} · 目录事件 {selected_id} · 来源事件 {original['event_id']}")
    st.caption(f"事件时段 {utc(original['start_utc'])} → {utc(original['end_utc'])}")
    if is_canonical:
        st.caption('台风关联 v2：'+presentation(association)['conclusion'])
    else:
        st.info(f"已打开 {CASE_NAMES[case['case_id']]} 的来源资料窗。目录代表来源为 "
                f"{CASE_NAMES[event['canonical_case_id']]}，其关联 v2 结论和历史分位只适用于该来源窗。")
    if original["left_time_censored"] or original["right_time_censored"]:
        st.info("事件延伸至分析窗口边缘，所示起止时间可能未覆盖完整过程。")
    if original["spatial_boundary_touched"]:
        st.caption("事件范围触及数据覆盖边缘，实际范围可能延伸到覆盖区外。")
    vis, context_id = window.reader, window.context_id
    times = [pd.Timestamp(t) for t in window.times]
    key = component_key(vis, context_id) + "_time_" + original["event_id"]
    if st.session_state.get(key) not in times:
        st.session_state[key] = times[len(times)//2]
    chosen = st.session_state[key]
    field = st.radio("地图格点场",list(FIELDS),horizontal=True,key="history_map_field")
    west, south, east, north = window.context["spatial_domain"]["center_bounds"]
    st.caption(f"扩域视图 0–60°N、100–180°E · 本案例风浪格点 {south:g}–{north:g}°N、{west:g}–{east:g}°E。"
               "覆盖区外只显示底图。")
    show_association = association is not None and association["status"] == "available"
    render_map(vis,context_id,times.index(chosen),field,event_id=selected_id,source_event_id=original["event_id"],
                         on_frame=lambda index:st.session_state.__setitem__(key,times[index]),
                         association=association if show_association else None, compact_disclosures=True)
    st.caption('台风路径读取关联 v2 的事件节点证据。圆点表示源时刻定位，空心菱形表示有界插值，缺口保留。'
               if show_association else '台风路径使用本案例发布的源时刻定位，缺口保留。')
    st.caption("风峰与浪峰可能发生在不同地点，不能直接解释为同一地点的风浪响应时间差。")
    if not is_canonical:
        return
    with st.expander("峰值在历史同月样本中的位置"):
        for kind,label in (("wind","风峰"),("wave","浪峰")):
            peak = data.peak_percentiles["events"][selected_id][kind]
            if peak["query_status"]=="ok":
                st.write(f"{label}当地同月经验分位：{peak['empirical_percentile']:.2f}%")
                st.caption(f"2001—2020 年 UTC {peak['month']} 月，{peak['sample_count']:,} 个有效样本。")
            else:
                st.write(f"{label}分位暂无有效结果。")
        st.caption("风、浪分别使用各自峰值格点的历史样本，不是联合重现期。")


def render_similar(data,selected_id):
    st.subheader("相似历史案例")
    st.caption("按风峰、浪峰、采样跨度、最大瞬时面积寻找相近的已收录事件，作为历史参照。")
    ranking = data.ranking_for(selected_id)
    ranked = ranking["ranked_candidates"] if ranking else []
    if ranking is None:
        st.info("当前事件尚未发布相似排名，可以从下方手动选择历史事件参照。")
    elif not ranked:
        st.info("当前已收录候选中没有符合检索条件的事件，可以手动选择参照事件。")
    else:
        st.dataframe(pd.DataFrame({"名次":r["rank"],"案例":"、".join(CASE_NAMES.get(c,c) for c in r["case_ids"]),
            "事件":r["catalog_id"],"特征距离":round(r["distance"],4)} for r in ranked),hide_index=True,width="stretch")
    st.caption("当前合格候选只有 6 条；距离越小表示所用特征越接近，不是相似概率，也不能直接预测未来。")
    options = [r["catalog_id"] for r in ranked]
    options += [e["catalog_id"] for e in data.events if e["catalog_id"]!=selected_id and e["catalog_id"] not in options]
    if not options:
        return
    if st.session_state.get("v2_compare_id") not in options:
        st.session_state["v2_compare_id"] = options[0]
    cid = st.selectbox("选择参照事件",options,key="v2_compare_id",
        format_func=lambda c:f"{CASE_NAMES.get(data.event_by_catalog_id(c)['canonical_case_id'],c)} · {c}")
    candidate,current = data.event_by_catalog_id(cid),data.event_by_catalog_id(selected_id)
    span = lambda e:(pd.Timestamp(e['end_utc'])-pd.Timestamp(e['start_utc'])).total_seconds()/3600
    rows = [{"指标":label,"单位":unit,"当前事件":current[key],"参照事件":candidate[key]} for key,label,unit in
            (("wind_peak","风峰","m/s"),("wave_peak","浪峰","m"),("maximum_instant_area_km2","最大瞬时面积","km²"))]
    rows.append({"指标":"首末采样跨度","单位":"h","当前事件":span(current),"参照事件":span(candidate)})
    st.dataframe(pd.DataFrame(rows),hide_index=True,width="stretch")
    st.caption("首末采样跨度不代表完整生命周期；手动参照事件不一定属于相似排名。")
    st.button("打开参照事件详情",on_click=open_candidate,args=(cid,),key="v2_open_candidate")
    if ranking:
        with st.expander("检索依据与候选筛选"):
            st.write(f"筛选前 {ranking['candidate_count_before_filter']} 条，合格 {ranking['eligible_candidate_count']} 条。")
            if not ranking["independent_holdout_evidence"]:
                st.write("该查询事件与开发窗口事件重叠，不能作为独立检验。")
            if ranking["query_quality_reasons"]:
                st.write("查询限制："+"、".join(ranking["query_quality_reasons"]))
            detail = next((r for r in ranked if r["catalog_id"]==cid),None)
            if detail:
                st.dataframe(pd.DataFrame({"特征":key,"单位":v["unit"],"当前原值":v["query_value"],
                    "参照原值":v["candidate_value"],"标准化差值":v["normalized_difference"]}
                    for key,v in detail["feature_comparison"].items()),hide_index=True)
            st.json(ranking["excluded_candidates"])


def render_evidence(data,event,source,original,case,window,flags,association):
    st.subheader("数据与依据")
    st.write("目录收录 10 个选定案例窗口中的 36 条区域事件，不是全部历史事件普查。")
    with st.expander("当前事件的来源与适用范围",expanded=True):
        if association is not None:
            render_association(association, 'history_association_evidence')
            st.write("资料限制："+"、".join(FLAGS.get(f,f) for f in flags) if flags else "本事件未触发已记录的资料限制标记。")
        else:
            st.info(f"本来源窗为 {CASE_NAMES[case['case_id']]}。目录代表来源为 "
                    f"{CASE_NAMES[event['canonical_case_id']]}，关联 v2 证据按代表来源窗发布。")
        st.caption("资料限制标记由规则生成，不是人工审核状态；文件完整性校验也不等于人工复核。")
        st.caption(f"目录 ID {event['catalog_id']} · 来源事件 {original['event_id']} · 运行 {source.run_id}")
        baselines = dict.fromkeys(row["baseline_id"] for row in window.context["coverage_by_time"] if row["baseline_id"])
        st.caption("月 P95 基准 · " + "、".join(baselines))
    with st.expander("案例覆盖与目录说明"):
        st.dataframe(pd.DataFrame({"案例":CASE_NAMES.get(c["case_id"],c["case_id"]),
            "开始 UTC":c["coverage"]["analysis_start_utc"],"结束 UTC":c["coverage"]["analysis_end_utc"],
            "路径缺定位时次":c["coverage"]["track_no_source_fix_times"],"区域事件":c["regional_event_count"],
            "截断事件":c["regional_truncated_count"]} for c in data.cases),hide_index=True,width="stretch")
        st.write("36 条记录按开发／留出角色分别去重；南玛都 3 条留出事件与梅花开发事件重叠，不能计为独立检验。")
        st.write("非台风大浪诊断窗口尚未完成独立核验；路径缺口不补画，缺测不解释为没有风浪。")
    with st.expander("高级分析：参数试验"):
        st.caption("以下是已计算的开发集试验，不会修改当前事件。")
        rows = []
        for r in data.sensitivity["threshold_duration_results"]:
            s = r["independent_summary"]
            rows.append({"分位":f"P{r['quantile']}","最短首末跨度 h":r["minimum_sampled_span_hours"],
                "去重后事件":r["independent_event_count"],"最大风峰 m/s":s["wind_peak_max_ms"],
                "最大浪峰 m":s["wave_peak_max_m"],"最大瞬时面积 km²":s["maximum_instant_area_max_km2"]})
        st.dataframe(pd.DataFrame(rows),hide_index=True,width="stretch")
        st.dataframe(pd.DataFrame({"半径 km":r["radius_km"],"回看窗口 h":r["lag_hours"],
            "关联":r["associated_count"],"未知":r["unknown_count"],"证据不足":r["insufficient_evidence_count"]}
            for r in data.sensitivity["association_results"]),hide_index=True,width="stretch")
        st.caption("半径和回看窗口试验只改变关联标签，事件形状仍使用 P95、6 h 的冻结结果。")
    with st.expander("版本与文件完整性"):
        st.caption(f"规则 v0.1 · 算法 v0.3.0 · 目录 {data.catalog['version']} · 相似 {data.similarity_config['version']}")
        st.dataframe(pd.DataFrame({"引用":name,"相对路径":ref["path"],"SHA-256":ref["sha256"],"完整性校验":"通过"}
            for name,ref in data.index["references"].items()),hide_index=True,width="stretch")


def session_history():
    key = "_history_catalog_binding"
    if key not in st.session_state:
        digest = sha256(DEFAULT_INDEX)
        data = load_stage2_v2()
        if sha256(DEFAULT_INDEX) != digest:
            raise ValueError("历史目录在读取时发生变化")
        st.session_state[key] = (data, digest)
    return st.session_state[key]


def session_association(data, digest, event, source, original):
    key = "_history_association_reader"
    reader = st.session_state.get(key)
    if reader is None:
        try:
            reader = load_association()
        except (OSError, ValueError, KeyError):
            pass
        else:
            st.session_state[key] = reader
    value = historical_snapshot(data, event["catalog_id"], reader=reader, index_sha256=digest)
    row = value["event"]
    if row and (row["case_id"], row["source_run_id"], row["source_event_id"]) != (
            event["canonical_case_id"], source.run_id, original["event_id"]):
        raise ValueError("台风关联证据与当前来源事件不一致")
    return value


def render():
    st.set_page_config(page_title="历史风浪事件分析",page_icon="🌊",layout="wide")
    st.markdown("""<style>.stApp{background:#081b27;color:#e5f5f8}.block-container{max-width:1500px;padding-top:1.3rem}
    [data-testid="stMetric"]{background:#102d3b;border:1px solid #27576a;padding:.7rem;border-radius:10px}
    [data-testid="stSidebar"]{background:#0a2330}</style>""",unsafe_allow_html=True)
    try:
        data, index_digest = session_history()
    except (OSError,KeyError,ValueError,json.JSONDecodeError) as exc:
        st.error(f"无法读取历史事件数据：{exc}")
        st.stop()
    cases = {c["case_id"]:c for c in data.cases}
    nonindependent = {r["query_catalog_id"] for r in data.rankings["results"] if not r["independent_holdout_evidence"]}
    st.title("历史风浪事件分析")
    st.caption(f"{len(cases)} 个选定案例窗口 · {len(data.events)} 条区域事件目录记录。时间均为 UTC，北京时间加 8 小时。")
    tabs = st.tabs(["事件目录","事件详情","相似历史案例","数据与依据"],key="history_sections",on_change="rerun")
    with tabs[0]:
        c1,c2,c3 = st.columns(3)
        case_filter = c1.selectbox("案例",["全部",*sorted(cases)],key="v2_case",
            format_func=lambda x: f"{CASE_NAMES.get(x, x)} · {cases[x]['coverage']['storm_id']}" if x in cases else x)
        year_filter = c2.selectbox("年份",["全部",*sorted({int(e['start_utc'][:4]) for e in data.events})],key="v2_year")
        storm_filter = c3.selectbox("台风编号",["全部",*sorted({s for e in data.events for s in e['storm_ids']})],key="v2_storm")
        visible = filtered(data.events,cases,nonindependent,case_id=None if case_filter=="全部" else case_filter,
            year=None if year_filter=="全部" else year_filter,storm_id=None if storm_filter=="全部" else storm_filter)
        st.caption(f"当前显示 {len(visible)} / {len(data.events)} 条区域事件。选择事件后查看“事件详情”。")
        if not visible:
            st.info("当前筛选没有事件，请调整筛选条件。")
            return
        rows = [catalog_row(e,event_flags(e,cases,nonindependent)) for e in visible]
        columns = ["目录 ID","案例","开始 UTC","结束 UTC","风峰 m/s","浪峰 m","最大瞬时面积 万km²"]
        st.dataframe(pd.DataFrame(rows)[columns],hide_index=True,width="stretch",height=320)
        st.caption("目录表中的数值按代表来源窗列出。选定案例后，详情按该案例的来源窗展示。")
        ids = [e["catalog_id"] for e in visible]
        source_cases = {e["catalog_id"]: e["canonical_case_id"] if case_filter == "全部" else case_filter
                        for e in visible}
        if st.session_state.get("v2_catalog_id") not in ids:
            st.session_state["v2_catalog_id"] = ids[0]
        selected_id = st.selectbox("查看目录事件详情",ids,key="v2_catalog_id",
            format_func=lambda cid: f"{CASE_NAMES.get(source_cases[cid], source_cases[cid])} · {cid}")
    try:
        case_id = source_cases[selected_id]
        event,source,original = data.load_event_source(selected_id, case_id)
        case = cases[case_id]
        window = history_window(session_data(), case)
        history_event(window, selected_id, original["event_id"])
        association = (session_association(data, index_digest, event, source, original)
                       if case_id == event["canonical_case_id"] else None)
    except (OSError,KeyError,ValueError,json.JSONDecodeError) as exc:
        st.error(f"事件来源读取失败：{exc}")
        st.stop()
    flags = event_flags(event,cases,nonindependent)
    with st.sidebar:
        st.caption("当前历史事件："+CASE_NAMES.get(case["case_id"],case["case_id"]))
        st.caption(selected_id)
    with tabs[1]:
        render_details(data,event,source,original,case,window,association)
    with tabs[2]:
        render_similar(data,selected_id)
    with tabs[3]:
        render_evidence(data,event,source,original,case,window,flags,association)


if __name__=="__main__":
    render()

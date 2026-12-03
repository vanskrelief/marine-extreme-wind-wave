"""Map-first analysis over the pinned history and forecast publications."""
import streamlit as st

from src.member_c.analysis_catalog import history_event, history_window, resolve_window
from src.member_c.expanded_forecast_view import render_comparison, session_entries
from src.member_c.expanded_typhoon import (
    association_snapshot, forecast_evidence, session_typhoon_index,
    supported_storm_terms, window_metadata,
)
from src.member_c.association_view import MODES, presentation
from src.member_c.forecast_labels import time_label
from src.member_c.history_page import session_association, session_history
from src.member_c.v2_view import CASE_NAMES
from src.member_c.vis_map import (
    FIELDS, _reader, component_key, event_frame, event_navigation_catalog, event_time_label, render_map, session_data,
)

STATE = "_analysis_map_home"


def render_version_comparison():
    st.set_page_config(page_title="预报版本对比", layout="wide")
    st.title("预报版本对比")
    try:
        render_comparison(session_entries())
    except (OSError, ValueError, KeyError, TypeError) as error:
        st.error(f"扩域对比资料暂不可用：{error}")


def update_toolbar(state, control, value, frame, datasets, events):
    """Apply a validated choice from the currently committed map frame."""
    if not isinstance(value, str):
        return False
    if control == "dataset" and value in datasets and value != state["dataset"]:
        state["dataset"] = value
    elif control == "event" and (value == "" or value in events):
        state["event"] = value or None
        state["frame"] = frame
    elif control == "field" and value in FIELDS:
        state["field"] = value
        state["frame"] = frame
    elif control == "association-mode" and value in MODES:
        state["association_mode"] = value
        state["frame"] = frame
    else:
        return False
    return True


def render(forecast_selection=None):
    st.set_page_config(page_title="风浪事件地图", page_icon="🌊", layout="wide")
    st.markdown("<style>.block-container{padding-top:3.2rem;padding-bottom:2rem}</style>",
                unsafe_allow_html=True)
    try:
        _render_home(forecast_selection)
    except (OSError, ValueError, KeyError, TypeError) as error:
        st.error(f"地图资料暂不可用：{error}")


@st.dialog("事件分析报告", width="large")
def show_event_report(window, event_id, selected_time, association, source_label, event_label):
    from src.member_c.briefing_page import render_context_report

    render_context_report(window, event_id, selected_time=selected_time, association=association,
                          source_label=source_label, event_label=event_label)


def _render_home(forecast_selection=None):
    history, history_digest = session_history()
    forecasts = session_entries(catalog_target=forecast_selection[:2] if forecast_selection is not None else None)
    typhoon = session_typhoon_index()
    expanded_cases = typhoon['historical_cases']
    cases = {row["case_id"]: row for row in history.cases}
    ordered_forecasts = sorted(forecasts, key=lambda key: (forecasts[key].cycle_id, key.endswith("@automatic")),
                               reverse=True)
    datasets = {
        **{key: {"id": key, "label": f"{forecasts[key].label} · {forecasts[key].cycle_id}",
                 "group": "扩域预报"} for key in ordered_forecasts},
        **{cid: {"id": cid, "label": f"{CASE_NAMES.get(cid, cid)} · {row['coverage']['storm_id']}",
                 "group": "历史台风案例"} for cid, row in cases.items()},
    }
    for cid, ref in expanded_cases.items():
        suffix = f" · {ref['storm_id']}" if ref.get('storm_id') else ''
        datasets[cid] = {'id': cid, 'label': ref['label'] + suffix, 'group': '扩域历史案例'}
    if not datasets:
        st.info("当前没有可回放的地图资料。")
        return

    state = st.session_state.setdefault(STATE, {"field": "风速", "epoch": 0})
    if state.get("dataset") not in datasets:
        state["dataset"] = next(iter(datasets))
    catalog_choice = None
    if forecast_selection is not None:
        cycle_id, run_id, selected_event, selected_time = forecast_selection
        catalog_choice = next((key for key in ordered_forecasts
                               if forecasts[key].cycle_id == cycle_id and forecasts[key].run_id == run_id), None)
        if catalog_choice is None:
            st.warning("当前地图资料中没有目录所选的预报版本。")
        else:
            state["dataset"] = catalog_choice
    choice = state["dataset"]
    entry = forecasts.get(choice)
    historical_ref = expanded_cases.get(choice)
    expanded_history = historical_ref is not None
    if entry is not None:
        window = resolve_window(entry.reader(), entry.context_id)
        if window.context["cycle_id"] != entry.cycle_id:
            raise ValueError("扩域轮次与资料窗身份不一致")
        title = "扩域预报 " + entry.cycle_id
        source_label = f"{entry.origin} · 起报 {time_label(window.context['init_time'])}"
    elif expanded_history:
        ref = historical_ref
        window = resolve_window(_reader(ref['manifest_path'], ref['manifest_sha256']), ref['context_id'])
        if window.reader.run_id != ref['run_id'] or window.context['case_id'] != choice:
            raise ValueError('扩域历史资料窗身份不一致')
        scope = window.context['time_window'].get('scope')
        title = ref['label'] + (' · 历史资料窗' if scope == 'selected_demonstration_window' else ' · 跨月资料窗')
        source_label = '历史 ERA5 · ' + ref['track_label']
    else:
        window = history_window(session_data(), cases[choice])
        title = CASE_NAMES.get(choice, choice)
        source_label = f"历史案例 · 台风 {window.context['declared_storm_id']}"

    data, cid = window.reader, window.context_id
    identity = (choice, data.manifest_sha256, cid)
    catalog_event = None
    if catalog_choice is not None:
        if selected_event in window.events and selected_time in window.times:
            index = window.times.index(selected_time)
            if data.event_process(cid, selected_event)["rows"][index]["event_status"] == "active":
                catalog_event = (selected_event, index)
        if catalog_event is None:
            st.warning("所选预报版本在该有效时刻没有目录指定的事件。")
    if state.get("identity") != identity or catalog_event is not None:
        previous = state.get("component_state")
        if previous:
            st.session_state.pop(previous, None)
        event_id, index = catalog_event or (None, 0)
        state.update(identity=identity, event=event_id, frame=index, epoch=state["epoch"] + 1,
                     association_mode='strict_operational')
        state["component_state"] = f'{component_key(data, cid)}_home_{state["epoch"]}_state'

    event_id = state["event"]
    association = None
    evidence = None
    association_note = ''
    mode = state.get('association_mode', 'strict_operational')
    if expanded_history:
        evidence = data.context_evidence(cid, 'association.json')
        if {row['event_id'] for row in evidence['events']} != set(window.events):
            raise ValueError('扩域历史关联与当前事件清单不一致')
        association = association_snapshot(window, evidence, event_id, historical_ref)
        counts = window.context['path_coverage']
        association_note = (f"{historical_ref['track_label']} · 源定位 {counts['exact']} 帧、"
                            f"有界插值 {counts['interpolated']} 帧、缺定位 {counts['missing']} 帧")
    elif entry is not None:
        evidence = forecast_evidence(window, typhoon.get('forecast'))
        if evidence:
            association = association_snapshot(window, evidence, event_id, typhoon['forecast'], mode=mode)
            eligible = evidence['modes'][mode]['track_alignments']
            association_note = f"{MODES[mode]} · 起报时点合格报文 {len(eligible)} 份"
            if eligible:
                association_note += ' · 候选 ' + '、'.join(f"{track['storm_name']} {track['storm_id']}" for track in eligible)
                association_note += ' · 选择事件查看有效时次与关联判据'
            else:
                association_note += ' · 关联未知'
    elif event_id is not None:
        event, source, original = history.load_event_source(event_id, choice)
        history_event(window, event_id, original["event_id"])
        if choice == event["canonical_case_id"]:
            evidence = session_association(history, history_digest, event, source, original)
            if evidence["status"] == "available":
                association = evidence
            else:
                association_note = '当前来源窗的事件关联证据暂不可用'
        else:
            association_note = '此来源窗保留案例路径，目录关联证据适用于代表来源窗'
    if entry is None and not expanded_history and not association_note:
        label = 'JMA 暂定路径' if choice == 'BAVI202609' else 'JMA 历史路径（事后资料）'
        association_note = label + (' · 选择事件查看关联证据' if not association else '')
    if association:
        shown = presentation(association)
        association_note = ' · '.join(part for part in (association_note or shown['mode'], shown['conclusion']) if part)

    events = [{"id": "", "label": "全部当前事件"}]
    navigation = event_navigation_catalog(data.manifest_path, data.manifest_sha256, cid)
    association_rows = (evidence['events'] if expanded_history else evidence['modes'][mode]['events']
                        if entry and evidence else [])
    storm_terms = {row['event_id']: supported_storm_terms(row) for row in association_rows}
    for i, (eid, row) in enumerate(window.events.items(), 1):
        source = row["source_events"][0]
        label = f"风浪事件 {i}" if entry or expanded_history else source["event_id"]
        terms = storm_terms.get(eid, '')
        events.append({**navigation[eid], "short_label": label,
                       "label": f"{label} · {event_time_label(row['source_events'])}", "storm_terms": terms})
    context = window.context
    scope = "本轮" if entry is not None else "本窗"
    has_analysis = any(row["analysis_valid_cells"] for row in context["coverage_by_time"])
    status = f"{scope}全过程 {len(window.events)} 个事件" if has_analysis else ""
    coverage = window_metadata(context)
    coverage["details"] = window.status
    if has_analysis:
        coverage["details"] += " · 事件跨时次连接，统计覆盖整个资料窗"
    toolbar = {
        "title": title, "dataset": choice, "datasets": list(datasets.values()), "events": events,
        "event": event_id or "", "status": status, "coverage": coverage,
        "association_note": association_note,
        "association_mode": mode if entry and evidence else None,
        "association_modes": MODES if entry and evidence else {},
        "has_event_storm_filter": any(storm_terms.values()),
        "event_report": event_id in window.events,
        "open_event_details": catalog_event is not None,
    }

    def control(action, value, index):
        if action == 'event-report':
            if value == event_id and event_id in window.events:
                state["frame"] = index
                state["report_request"] = (identity, event_id, window.times[index])
                st.rerun()
            return
        if action == 'association-mode' and not (entry and evidence):
            return
        if update_toolbar(state, action, value, index, datasets, window.events):
            if action == "event" and value:
                rows = data.event_process(cid, value)["rows"]
                state["frame"] = event_frame(rows, data.summary(cid)["events"][value], index)
            st.rerun()

    render_map(
        data, cid, state["frame"], state["field"], event_id=event_id,
        on_frame=lambda index: state.__setitem__("frame", index),
        association=association, source_label=f"{source_label} · {data.run_id[:12]}",
        toolbar=toolbar, on_control=control, instance=state["epoch"], carry_point=state.get("point"),
        on_point=lambda coords: state.__setitem__("point", (coords["longitude"], coords["latitude"])),
    )
    report_request = state.pop("report_request", None)
    if report_request is not None:
        report_identity, report_event, selected_time = report_request
        if (report_identity == identity and report_event == event_id
                and event_id in window.events and selected_time in window.times):
            event_label = next(row["short_label"] for row in events if row["id"] == event_id)
            report_source = entry.origin if entry is not None else source_label
            show_event_report(window, event_id, selected_time, association, report_source, event_label)

    if expanded_history or (entry and evidence):
        from src.member_c.forecast_labels import evidence_download
        release = historical_ref if expanded_history else typhoon['forecast']
        with st.expander('台风路径与关联发布依据'):
            st.write(association_note)
            st.caption('关联表示已提供候选的时空支持。未知保留资料缺口。')
            if association:
                shown = presentation(association)
                if shown['rows']:
                    st.dataframe(shown['rows'], hide_index=True, width='stretch')
                for note in shown['notes']:
                    st.caption(note)
            st.json(release, expanded=False)
            evidence_download('下载关联与路径证据', {'release': release, 'event': event_id, 'evidence': evidence},
                              f'{cid}_typhoon_evidence.json', 'expanded_typhoon_evidence')

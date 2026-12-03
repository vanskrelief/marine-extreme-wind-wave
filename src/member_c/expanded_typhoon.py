"""Version-bound read access to the separately published expanded typhoon evidence."""
import json

import streamlit as st

from src.member_b.stage3_handoff_reader import canonical_id, digest, safe_path
from src.member_c.vis_reader import ROOT

INDEX = ROOT / 'outputs/expanded_map_step7/latest.json'
NORTH_PACIFIC_HISTORY = ROOT / 'outputs/north_pacific/history.json'
NORTHEAST_PACIFIC_HISTORY = ROOT / 'outputs/northeast_pacific/history.json'
SOUTH_INDIAN_HISTORY = ROOT / 'outputs/south_indian/history.json'
NORTH_ATLANTIC_HISTORY = ROOT / 'outputs/north_atlantic/history.json'
SOUTH_ATLANTIC_HISTORY = ROOT / 'outputs/south_atlantic/history.json'
INDIAN_RECTANGLE_HISTORY = ROOT / 'outputs/indian_rectangle/history.json'
HISTORICAL_CASE = 'GONI202019'
HISTORICAL_LABEL = '天鹅（GONI，2020）'


@st.cache_data(show_spinner=False, max_entries=4)
def _forecast_evidence(path, sha):
    source = safe_path(ROOT, path)
    if digest(source) != sha:
        raise ValueError('扩域预报关联文件校验失败')
    data = json.loads(source.read_text(encoding='utf-8'))
    if digest(source) != sha or data['run_id'] != canonical_id(data['identity']):
        raise ValueError('扩域预报关联身份校验失败')
    return data


def session_typhoon_index():
    key = '_expanded_typhoon_index'
    if key not in st.session_state:
        data = {}
        if INDEX.is_file():
            data = json.loads(INDEX.read_text(encoding='utf-8'))
            if data.get('status') != 'verified':
                raise ValueError('扩域台风发布尚未核验')
        cases = {}
        if 'history' in data:
            cases[HISTORICAL_CASE] = {**data['history'], 'label': HISTORICAL_LABEL, 'storm_id': '202019',
                                     'track_label': 'JMA 最佳路径（事后资料）'}
        for path in (NORTH_PACIFIC_HISTORY, NORTHEAST_PACIFIC_HISTORY, SOUTH_INDIAN_HISTORY, INDIAN_RECTANGLE_HISTORY, NORTH_ATLANTIC_HISTORY, SOUTH_ATLANTIC_HISTORY):
            if path.is_file():
                ref = json.loads(path.read_text(encoding='utf-8'))
                cases[ref['case_id']] = ref
        data['historical_cases'] = cases
        st.session_state[key] = data
    return st.session_state[key]


def forecast_evidence(window, reference):
    if not reference:
        return None
    if reference.get('context_id') and reference['context_id'] != window.context_id:
        return None
    data = _forecast_evidence(reference['path'], reference['sha256'])
    identity = data['identity']
    expected = {'run_id': window.reader.run_id, 'manifest_sha256': window.reader.manifest_sha256,
                'manifest_path': window.reader.manifest_path}
    if identity['source_vis'] != expected or identity['context_id'] != window.context_id:
        return None
    if identity['init_time'] != window.context['init_time'] or data['run_id'] != reference['run_id']:
        raise ValueError('扩域预报关联与起报身份不一致')
    for mode, value in data['modes'].items():
        if (value['selection']['as_of_utc'] != identity['init_time'] or value['selection']['mode'] != mode
                or {row['event_id'] for row in value['events']} != set(window.events)):
            raise ValueError('扩域预报关联与当前事件清单不一致')
    return data


def association_snapshot(window, evidence, event_id, reference, *, mode=None):
    if evidence is None or event_id is None:
        return None
    result = evidence['modes'][mode] if mode else evidence
    event = next(row for row in result['events'] if row['event_id'] == event_id)
    return {'status': 'available', 'chain': 'forecast' if mode else 'historical',
            'availability_mode': mode or 'strict_operational', 'event': event,
            'links': [link for link in result['links'] if link['event_id'] == event_id],
            'selection': result.get('selection'), 'association_run_id': reference['run_id'],
            'manifest_path': reference.get('manifest_path', reference.get('path')),
            'manifest_sha256': reference.get('manifest_sha256', reference.get('sha256')),
            'sources': {'vis_run_id': window.reader.run_id, 'context_id': window.context_id},
            'parameters': evidence.get('policy') or {
                'radius_km': result['rules']['radius_km'],
                'minimum_area_fraction': result['rules']['minimum_component_area_fraction_in_radius'],
                'minimum_consecutive_nodes': result['rules']['minimum_consecutive_associated_nodes_on_directed_path'],
                'max_source_gap_hours': result['rules']['maximum_source_gap_hours'],
            }, 'evidence': []}


def window_metadata(context):
    bounds = context['spatial_domain']['center_bounds']
    coverage = context['coverage_by_time']
    thresholds = sorted({(row['utc_month'], row['baseline_id']) for row in coverage if row.get('baseline_id')})
    return {'window': context['time_window'], 'bounds': bounds, 'thresholds': thresholds,
            'domain_coverage': context['spatial_domain'].get('coverage'),
            'reference_note': context.get('threshold_reference_note'),
            'version': context['dataset_version'], 'manifest_sha256': context['manifest_sha256']}


def supported_storm_terms(row):
    """Only supported associations enter event search."""
    ids = set(row['supported_storm_ids'])
    labels = {'202019': '天鹅 GONI', '202631': '烟花 IN-FA', '200224': 'Huko', 'EP192015': 'Olaf'}
    return ' '.join(storm + ' ' + labels.get(storm, '') for storm in sorted(ids))

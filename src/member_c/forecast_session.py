"""Reuse one verified forecast reader per Streamlit session and source version."""
from pathlib import Path

import streamlit as st

from src.member_c.forecast_reader import ROOT, CONTRACT_PATH, load_forecast, ForecastReadError
from src.member_b.stage3_handoff_reader import digest


def session_forecast():
    preference = ROOT/'config/forecast_active_source.json'
    entry = preference if preference.exists() else CONTRACT_PATH
    binding = (str(entry), digest(entry))
    cached = st.session_state.get('_verified_forecast_reader')
    if cached is not None and cached[0] == binding:
        try:
            return cached[1].verify_version()
        except (ValueError, OSError):
            st.session_state.pop('_verified_forecast_reader', None)
            raise
    st.session_state.pop('_verified_forecast_reader', None)
    data = load_forecast()
    if digest(entry) != binding[1]:
        raise ForecastReadError('version_changed', '活动入口在读取期间变化，请重新加载')
    st.session_state['_verified_forecast_reader'] = (binding, data)
    return data

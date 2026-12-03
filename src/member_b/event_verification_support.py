"""P4-03D prerequisite diagnostics, separate from event identification and scores."""
import numpy as np

VERSION = 'p4-event-support-audit-1.0'
REASONS = ('forecast_physical_invalid', 'reference_physical_invalid', 'threshold_unavailable',
           'reference_version_mismatch', 'joint_physical_threshold_support')


def support_partition(pairs):
    """Return mutually exclusive reasons; joint support has no ocean admission."""
    dims = ('valid_time','latitude','longitude')
    f = (pairs.forecast_wind_eligible.values==1) & (pairs.forecast_wave_eligible.values==1)
    r = (pairs.reference_wind_eligible.values==1) & (pairs.reference_wave_eligible.values==1)
    threshold = np.isfinite(pairs.wind_threshold_ms.values) & (pairs.wind_threshold_ms.values>0)
    threshold &= np.isfinite(pairs.hs_threshold_m.values) & (pairs.hs_threshold_m.values>0)
    known = np.isin(pairs.wind_reference_version.values, ['ERA5','ERA5T'])
    known &= pairs.wind_reference_version.values == pairs.wave_reference_version.values
    if pairs.forecast_hs.dims != dims or f.shape != pairs.forecast_hs.shape:
        raise ValueError('Unexpected support grid dimensions')
    codes = np.zeros(f.shape, dtype='int8')
    codes[f & ~r] = 1
    codes[f & r & ~threshold] = 2
    codes[f & r & threshold & ~known[:,None,None]] = 3
    codes[f & r & threshold & known[:,None,None]] = 4
    return codes


def metric_gates(*, complete_reference, ocean_policy, reference_rules, coverage_policy,
                 matching_protocol, reference_events, window_admission, full_event_admission,
                 independent_process_admission):
    """These facts must come from verified artifact adapters; missing never passes."""
    facts = {'complete_reference':complete_reference, 'ocean_policy':ocean_policy,
             'reference_rules':reference_rules, 'coverage_policy':coverage_policy,
             'matching_protocol':matching_protocol, 'reference_events':reference_events,
             'window_admission':window_admission, 'full_event_admission':full_event_admission,
             'independent_process_admission':independent_process_admission}
    if any(type(value) is not bool for value in facts.values()):
        raise ValueError('Admission facts must be explicit booleans')
    base = ('complete_reference','ocean_policy','reference_rules','coverage_policy',
            'matching_protocol','reference_events')
    requirements = {'development_matching':base, 'window_event_scores':(*base,'window_admission'),
                    'full_event_metrics':(*base,'window_admission','full_event_admission'),
                    'independent_event_scores':(*base,'window_admission','independent_process_admission')}
    return {name:{'eligible':all(facts[key] for key in keys),
                  'missing_prerequisites':[key for key in keys if not facts[key]]}
            for name,keys in requirements.items()}

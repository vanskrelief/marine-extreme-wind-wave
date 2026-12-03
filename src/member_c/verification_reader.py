"""Read validated physical-error releases; never execute scoring or accept pilots."""
from pathlib import Path

from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path

ROOT = Path(__file__).resolve().parents[2]
AUDIT = 'outputs/p4_03c_audit'
MODE = 'complete_cycle_reanalysis_verification'
SCHEMA = 'p4-03c-continuous-release-v1'


def checked(root, ref):
    path = safe_path(root, ref['path'])
    if digest(path) != ref['sha256']:
        raise ValueError('Verification file hash differs: '+ref['path'])
    return path


def load_result(cycle, source, *, root=ROOT):
    """source comes from a validated forecast/replay reader, not widget text.

    Physical metrics can cross publication versions only when the exact cycle's
    event_masks.nc bytes match. This conveys no event/association identity.
    """
    root = Path(root)
    pointer_path = root/AUDIT/'latest.json'
    if not pointer_path.exists():
        return {'status': 'not_published', 'cycle_id': cycle}
    try:
        pointer = read_json(pointer_path)
        if pointer['status'] != 'verified' or pointer['independent_scoring_enabled'] is not False:
            raise ValueError('Not a formal physical verification pointer')
        run = pointer['run_id']
        expected = f'{AUDIT}/releases/{run}/manifest.json'
        if pointer['manifest_path'] != expected:
            raise ValueError('Only formal release paths are allowed')
        manifest_path = checked(root, {'path': expected, 'sha256': pointer['manifest_sha256']})
        manifest = read_json(manifest_path)
        identity = manifest['identity']
        if (manifest['status'] != 'complete' or manifest['schema_version'] != SCHEMA
                or manifest['run_id'] != run or canonical_id(identity) != run
                or identity['mode'] != MODE or identity['pair_release'] is None):
            raise ValueError('Incomplete or mixed verification identity')
        folder = manifest_path.parent
        actual = {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()}
        if actual != set(manifest['files']) | {'manifest.json'}:
            raise ValueError('Unlisted or missing verification payload')
        for name, checksum in manifest['files'].items():
            checked(folder, {'path': name, 'sha256': checksum})
        validation = pointer['validation']
        if validation['path'] != f'{AUDIT}/validations/{run}/verification.json':
            raise ValueError('Validation path differs')
        receipt = read_json(checked(root, validation))
        archived_checker = manifest['files']['implementation/scripts/check_p4_03_continuous.py']
        if (receipt['status'] != 'passed' or receipt['run_id'] != run
                or receipt['mode'] != MODE or receipt['manifest_sha256'] != pointer['manifest_sha256']
                or receipt['oracle'] != 'independent_scalar_math_hypot_fsum_original_files'
                or receipt['validation_code_sha256'] != archived_checker
                or receipt['independent_scoring_enabled'] is not False):
            raise ValueError('Independent verification receipt differs')
        metrics = read_json(folder/'metrics.json')
        if (metrics['schema_version'] != 'p4-03c-metrics-v1' or metrics['mode'] != MODE
                or metrics['independent_scoring_enabled'] is not False
                or metrics['independent_process_count'] != 0 or metrics['event_scores_generated'] is not False
                or metrics['cycle_count'] != len(metrics['cycles'])):
            raise ValueError('Unsupported metric scope')
        cycles = {r['cycle_id']: r for r in metrics['cycles']}
        if len(cycles) != metrics['cycle_count'] or set(cycles) != set(identity['forecast_files']):
            raise ValueError('Metric cycles differ from frozen source files')
        if cycle not in cycles:
            return {'status': 'not_published', 'cycle_id': cycle, 'verification_run_id': run}
        forecast = identity['forecast_source']['source']
        expected_file = identity['forecast_files'][cycle]
        if source['event_masks_sha256'] != expected_file['sha256']:
            raise ValueError('Selected cycle forecast bytes differ from verified forecast')
        same_run = source['run_id'] == forecast['run_id']
        if same_run and source['manifest_sha256'] != forecast['manifest_sha256']:
            raise ValueError('Same forecast run has a different manifest')
        rows = cycles[cycle]['rows']
        expected_keys = {(field, 'lead', str(lead)) for field in ('wind_speed', 'hs') for lead in range(0,73,3)}
        expected_keys |= {(field, 'band', band) for field in ('wind_speed','hs') for band in ('0','(0,24]','(24,48]','(48,72]')}
        if len(rows) != 58 or {(r['field'],r['scope'],r['lead_group']) for r in rows} != expected_keys:
            raise ValueError('Metric lead groups are missing or duplicated')
        if any(r['units'] != ('m/s' if r['field']=='wind_speed' else 'm')
               or r['reference_time_window_complete'] is not True for r in rows):
            raise ValueError('Metric units or temporal coverage differ')
        comparisons = [r for r in receipt['comparisons'] if r['cycle_id']==cycle]
        if (len(comparisons) != 1 or comparisons[0]['metric_rows_verified'] != 58
                or comparisons[0]['grid_time_samples_per_variable'] != 25*29*29):
            raise ValueError('Selected cycle lacks an independent complete-window check')
        index = list(cycles).index(cycle)
        return {'status': 'available', 'cycle_id': cycle, 'verification_run_id': run,
                'scope': metrics['scope'], 'sample_role': cycles[cycle]['sample_role'], 'rows': rows,
                'independent_scoring_enabled': False, 'independent_process_count': 0,
                'event_scores_generated': False, 'reference_files': identity['reference_files'],
                'binding': {'method': 'same_forecast_release' if same_run else 'identical_cycle_file',
                            'selected_forecast': source, 'verified_forecast': forecast,
                            'verified_cycle_file': expected_file},
                'evidence': {'manifest': {'path': expected, 'sha256': pointer['manifest_sha256']},
                             'validation': validation, 'metrics': {'sha256': manifest['files']['metrics.json'],
                                 'path': f'{AUDIT}/releases/{run}/metrics.json',
                                 'json_pointer': f'/cycles/{index}'}}}
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {'status': 'unavailable', 'cycle_id': cycle, 'diagnostic': str(error)}


def forecast_result(data, cycle):
    return load_result(cycle, data.verification_source(cycle))


def assert_forecast_result(value, data, cycle):
    """Reject stale, forged or cross-cycle snapshots at report generation time."""
    if value != forecast_result(data, cycle):
        raise ValueError('Report verification snapshot differs from current validated result')


def replay_result(context):
    return load_result(context['cycle_id'], {
        'run_id': context['source_run_id'],
        'manifest_sha256': context['source_files']['source_run_manifest']['sha256'],
        'event_masks_sha256': context['source_files']['published_event_masks']['sha256']})

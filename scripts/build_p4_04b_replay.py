"""Add pinned representative forecast cycles to the complete VIS release."""
import argparse
from copy import deepcopy
from pathlib import Path

from src.member_b import vis_publish as pub

ROOT = pub.ROOT
FREEZE = ROOT/'outputs/p4_04b_audit/baseline-20261107-v1.json'
VERIFIED_FREEZE = ROOT/'outputs/p4_04b_audit/verified-replay-2026092606-v1.json'
CYCLES = {'2026092706': 'retrospective_association_example',
          '2026110600': 'recent_formal_event_example'}
VERIFIED_CYCLE = '2026092606'


def ref(path):
    return {'path': Path(path).relative_to(ROOT).as_posix(), 'sha256': pub.digest(path)}


def freeze(path=FREEZE, *, with_verification=False):
    if path.exists():
        return pub.read(path)
    active = pub.read(ROOT/'config/forecast_active_source.json')
    if active['status'] != 'verified':
        raise ValueError('Active forecast is not verified')
    contract = pub.safe(ROOT, active['contract_path'])
    if pub.digest(contract) != active['contract_sha256']:
        raise ValueError('Forecast contract changed')
    source = pub.read(contract)['source']
    cycles = {VERIFIED_CYCLE: 'same_process_verified_replay_example'} if with_verification else CYCLES
    if not set(cycles).issubset(source['cycles']):
        raise ValueError('Representative forecast cycles are absent')
    parent = pub.read(ROOT/'outputs/member_B_vis_v1/latest.json')
    if parent['status'] != 'verified':
        raise ValueError('VIS parent is not verified')
    parent_path = pub.safe(ROOT, parent['manifest_path'])
    if pub.digest(parent_path) != parent['manifest_sha256']:
        raise ValueError('VIS parent changed')
    frozen = {'schema_version': 'p4-04b-replay-inputs-v1', 'forecast_contract': ref(contract),
              'forecast_source': source, 'parent_vis': deepcopy(parent),
              'association_release': deepcopy(active['typhoon_association_v2']),
              'new_cycles': cycles, 'verification_policy': 'only_bind_published_results_for_this_exact_cycle_and_source',
              'independent_scoring_enabled': False}
    if with_verification:
        from src.member_c.forecast_reader import ForecastData
        from src.member_c.verification_reader import forecast_result

        data = ForecastData(contract_path=contract, contract_sha256=active['contract_sha256'])
        result = forecast_result(data, VERIFIED_CYCLE)
        if result['status'] != 'available':
            raise ValueError('The replay example requires a validated exact-cycle result')
        frozen['verification'] = {'status': 'available_at_publication',
                                  'run_id': result['verification_run_id'],
                                  'evidence': result['evidence']}
    pub.write(path, frozen)
    return frozen


def append_cases(inputs, cases, freeze_path, frozen):
    inputs.add(freeze_path)
    contract = frozen['forecast_contract']
    inputs.add(contract['path'], contract['sha256'])
    parent = frozen['parent_vis']
    inputs.add(parent['manifest_path'], parent['manifest_sha256'])
    inputs.add(parent['validation']['path'], parent['validation']['sha256'])
    association = frozen['association_release']
    inputs.add(association['manifest_path'], association['manifest_sha256'])
    verification = frozen.get('verification', {'status': 'not_published', 'reason': 'no_matching_p4_03c_release'})
    for evidence in verification.get('evidence', {}).values():
        inputs.add(evidence['path'], evidence['sha256'])
    source = frozen['forecast_source']
    inputs.expected[source['entry']] = source['manifest_sha256']
    main_path = pub.safe(ROOT, source['entry'])
    main = inputs.json(main_path, source['manifest_sha256'])
    index = inputs.json(main_path.parent/'index.json', main['files']['index.json'])
    for cycle, role in frozen['new_cycles'].items():
        mask_ref = index['entries'][f'events/cycles/{cycle}/event_masks.nc']
        masks = inputs.dataset(main_path.parent/mask_ref['path'], mask_ref['sha256'])
        inputs.audit['forecast'] = {'release_manifest_path': source['entry'], 'selected_cycle': cycle,
                                    'run_id': source['run_id'], 'rule_version': masks.attrs['rule_version']}
        case = pub.load_forecast(inputs)
        if not case['masks']:
            raise ValueError('Representative cycle must contain a formal event: '+cycle)
        case['context']['p4_04b'] = {
            'sample_role': role, 'association_release': association,
            'forecast_manifest_sha256': source['manifest_sha256'],
            'verification': verification}
        cases.append(case)


def build(with_verified_example=False):
    frozen = freeze()
    inputs = pub.PinnedInputs()
    cases = pub.load_history(inputs) + [pub.load_forecast(inputs)]
    original = deepcopy(inputs.audit['forecast'])
    append_cases(inputs, cases, FREEZE, frozen)
    freeze_path = FREEZE
    if with_verified_example:
        freeze_path = VERIFIED_FREEZE
        frozen = freeze(freeze_path, with_verification=True)
        append_cases(inputs, cases, freeze_path, frozen)
    inputs.audit['forecast'] = original
    return pub.build(inputs=inputs, cases=cases, extension_identity={
        'schema_version': 'p4-04b-replay-extension-v1', 'frozen_inputs': ref(freeze_path),
        'parent_vis': frozen['parent_vis'], 'new_cycles': frozen['new_cycles'],
        'forecast_source': frozen['forecast_source']},
        extra_implementation=['scripts/build_p4_04b_replay.py', 'scripts/check_p4_04b_replay.py'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--adopt', action='store_true')
    parser.add_argument('--with-verified-example', action='store_true')
    args = parser.parse_args()
    path = build(args.with_verified_example)
    from scripts.check_p4_04b_replay import check
    receipt = check(path)
    dest = ROOT/'outputs/p4_04b_audit/validations'/pub.read(path)['run_id']/'verification.json'
    if dest.exists():
        saved = pub.read(dest)
        saved.pop('checked_at_utc')
        receipt.pop('checked_at_utc')
        if saved != receipt:
            raise ValueError('Stored validation differs from the new check')
    else:
        pub.write(dest, receipt)
    result = {'status': 'validated', 'manifest_path': str(path), 'validation': str(dest)}
    if args.adopt:
        manifest = pub.read(path)
        parent = manifest['identity']['extension']['parent_vis']
        current = pub.read(pub.OUTPUT/'latest.json')
        if current['run_id'] == manifest['run_id']:
            if current['validation'] != ref(dest):
                raise ValueError('Active VIS validation reference differs')
            result['adoption'] = current
        elif current == parent:
            result['adoption'] = pub.adopt(path, dest)
        else:
            raise ValueError('Active VIS has moved since the replay parent was frozen')
    print(__import__('json').dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    main()

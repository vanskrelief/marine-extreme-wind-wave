"""只读核查 P4-01 活动关联版本、事件身份和来源版本；不下载或重算事件。"""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from src.member_b.typhoon_link_reader import load_association
    from src.member_b.stage3_handoff_reader import Handoff, digest, read_json, safe_path
    data = load_association(ROOT)
    active = read_json(ROOT / 'config/forecast_active_source.json')
    contract = read_json(safe_path(ROOT, active['contract_path']))
    forecast = Handoff(safe_path(ROOT, contract['source']['entry']))
    index = read_json(ROOT / 'outputs/member_C_stage2_v2/handoff_v2_r02/index.json')
    catalog = read_json(safe_path(ROOT, index['references']['catalog']['path']))
    history_ids = {event['catalog_id'] for event in catalog['events']}
    forecast_ids = {event['event_version_id'] for cycle in forecast.entry('events/cycle_catalog.json')
                    for event in forecast.entry(f'events/cycles/{cycle["cycle_id"]}/events.json')}
    if history_ids != {e['event_id'] for e in data.events('historical')}:
        raise ValueError('Historical event identities changed')
    for mode in ('strict_operational', 'retrospective_issued_as_of'):
        if forecast_ids != {e['event_id'] for e in data.events('forecast', mode)}:
            raise ValueError('Forecast event identities changed')
    manifest = data.manifest
    for ref in manifest['identity']['source_refs']:
        if digest(safe_path(ROOT, ref['path'])) != ref['sha256']:
            raise ValueError('Source changed: ' + ref['path'])
    for ref in manifest['identity']['code_refs']:
        name = 'implementation/' + ref['path']
        if digest(data.root / name) != ref['sha256']:
            raise ValueError('Archived implementation hash mismatch: ' + name)
    print(json.dumps({'status':'passed','association_run_id':data.run_id,
        'forecast_run_id':forecast.manifest['run_id'],'summary':data.json('summary.json')},ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()

"""任意两版分析的标准库只读核验器；不导入数值分析算法。"""
from copy import deepcopy
from .stage3_handoff_reader import read_json, safe_path, digest, canonical_id


def read_pair(root, source_run_id, source_manifest_sha256, old_cycle, new_cycle, family):
    folder = root/'outputs/member_B_stage3/pair_comparisons'
    pointer = read_json(folder/'latest.json')
    if pointer.get('status')!='complete' or pointer.get('schema_version')!='forecast-pair-comparisons-v1':
        raise ValueError('incomplete comparison publication')
    path = safe_path(folder,pointer['manifest_path'])
    if digest(path)!=pointer['manifest_sha256']:
        raise ValueError('comparison manifest hash mismatch')
    manifest = read_json(path)
    identity = manifest['identity']
    if manifest.get('status')!='complete' or manifest.get('schema_version')!=pointer['schema_version'] or manifest['run_id']!=canonical_id(identity) or manifest['run_id']!=pointer['run_id']:
        raise ValueError('comparison release identity mismatch')
    if identity['source_handoff_run_id']!=source_run_id or identity['source_manifest_sha256']!=source_manifest_sha256:
        raise ValueError('comparison source version mismatch')
    if set(manifest['files'])!={'comparisons.json','validation.json'}:
        raise ValueError('comparison release file list mismatch')
    for name,h in manifest['files'].items():
        if digest(safe_path(path.parent,name))!=h:
            raise ValueError('comparison file hash mismatch')
    records = read_json(safe_path(path.parent,'comparisons.json'))
    matches = [r for r in records if r['forecast_family_id']==family and r['old']['cycle_id']==old_cycle and r['new']['cycle_id']==new_cycle]
    if len(matches)!=1:
        raise ValueError('selected comparison not published')
    result = deepcopy(matches[0])
    result['publication_evidence'] = dict(run_id=manifest['run_id'],
        manifest_path=str(path.relative_to(root)).replace('\\','/'),
        manifest_sha256=pointer['manifest_sha256'], identity=deepcopy(identity),
        files=deepcopy(manifest['files']))
    return result

"""Continue exact CDS jobs, then publish/verify complete-cycle pairs and continuous errors."""
import argparse
from pathlib import Path
from time import monotonic, sleep

from scripts import download_p4_03_reference as download
from scripts import pair_p4_03_reference as pairing
from scripts import score_p4_03_continuous as scoring
from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json

ROOT = download.ROOT
STATE = scoring.OUTPUT/'advance_status.json'
WATCH = ('scripts/advance_p4_03.py', 'scripts/download_p4_03_reference.py',
         'scripts/pair_p4_03_reference.py', 'scripts/score_p4_03_continuous.py',
         'scripts/check_p4_03_continuous.py', 'src/member_b/continuous_verification.py',
         'config/p4_03c_continuous_metrics_v1.json', 'config/p4_03a_verification_protocol_v1.json')


def guard(hashes):
    if any(digest(ROOT/name) != checksum for name, checksum in hashes.items()):
        raise ValueError('Implementation or policy changed; restart continuation process')


def advance(client, records, submit, hashes, previous):
    guard(hashes)
    counts = download.step(client, records, submit)
    guard(hashes)
    verified = []
    for record in records:
        status = read_json(record['target'].with_name('download_status.json'))
        if status['status'] == 'verified':
            verified.append({'request_id': record['request_id'], 'sha256': status['sha256']})
    signature = canonical_id({'verified_references': verified, 'implementation_and_policy': hashes})
    result = {**previous, 'updated_at_utc': download.now(), 'reference_counts': counts,
              'verified_references': verified, 'implementation_and_policy': hashes}
    for key in ('error_type','http_status','error_category','error'):
        result.pop(key, None)
    if any(key in counts for key in ('blocked', 'remote_terminal_state', 'existing_file_rejected')):
        result.update(status='reference_requires_attention')
        return result
    if previous.get('completed_signature') != signature:
        paired = pairing.publish()
        guard(hashes)
        if paired.get('ready_cycles'):
            manifest = pairing.RELEASES/paired['run_id']/'manifest.json'
            scores = scoring.publish(pair_manifest=manifest)
        else:
            scores = {'status': 'waiting_for_complete_cycle_pairs', 'published': False}
        guard(hashes)
        result.update(pairing=paired, continuous_verification=scores, completed_signature=signature)
    ready = result.get('pairing', {}).get('ready_cycles', [])
    result['status'] = ('first_batch_continuous_results_published' if counts.get('verified')==len(records) and len(ready)==5
                        else 'complete_cycles_published_waiting_for_other_references' if ready
                        else 'waiting_for_complete_cycle_reference')
    result['independent_scoring_enabled'] = False
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--submit', action='store_true')
    parser.add_argument('--follow-minutes', type=int, default=0)
    args = parser.parse_args()
    hashes = {name: digest(ROOT/name) for name in WATCH}
    records = list(download.requests())
    previous = read_json(STATE) if STATE.is_file() else {}
    end = monotonic()+args.follow_minutes*60
    with download.lock():
        client = download.client_for(25)
        while True:
            try:
                result = advance(client, records, args.submit, hashes, previous)
            except Exception as error:
                result = {**previous, 'updated_at_utc': download.now(), 'status': 'continuation_requires_attention',
                          **download.safe_error(error)}
                if 'changed; restart' in str(error):
                    result.update(status='restart_required', error_category='implementation_or_policy_changed')
            download.write(STATE, result)
            print(result['status'], result.get('reference_counts'), flush=True)
            previous = result
            if result['status'] in ('reference_requires_attention', 'continuation_requires_attention', 'restart_required',
                                     'first_batch_continuous_results_published') or monotonic() >= end:
                break
            sleep(30)


if __name__ == '__main__':
    main()

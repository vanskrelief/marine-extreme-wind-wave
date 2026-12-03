"""本地追加式人工记录；SQLite 事务防止并发覆盖，独立于 A/B 交付。"""
from datetime import datetime, timezone
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

DEFAULT_PATH = Path(__file__).resolve().parents[2] / 'outputs/member_C_stage3/human_reviews/reviews.sqlite3'
DECISIONS = {'approved': '认可所选结果', 'needs_revision': '需修订／复核', 'rejected': '不认可所选结果', 'withdrawn': '撤回此前意见'}


class ReviewError(ValueError): pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def subject_key(subject):
    return hashlib.sha256(canonical(subject).encode('utf-8')).hexdigest()


def subjects(data, roots=None):
    """List subjects, or limit reads to specific evidence entries for a report."""
    rows = []
    def add(kind, label, key, pointer, identifier):
        if roots is not None and (key, pointer) not in roots:
            return
        source = data.value(key, pointer)['source']
        section = key.split('/')[0]
        subject = dict(handoff_run_id=data.run_id, section_run_id=data._sections[section],
                       subject_type=kind, subject_id=identifier, evidence=source)
        rows.append({'label': label, 'subject': subject})
    def selected(key):
        return roots is None or any(entry == key for entry, _ in roots)
    event_entries = (sorted({key for key, _ in roots if key.startswith('events/cycles/')
                            and key.endswith('/events.json')}) if roots is not None else
                     [f"events/cycles/{cycle['cycle_id']}/events.json" for cycle in data.cycles()])
    for key in event_entries:
        c = key.split('/')[2]
        for i,e in enumerate(data.read_json(key)):
            add('event', f"事件 · {c} · {e['local_event_id']}", key, f'/{i}', e['event_version_id'])
    revisions = data.adjacent_revisions() if selected('revisions/adjacent_revisions.json') else []
    for i,r in enumerate(revisions):
        add('comparison', f"修订 · {r['old']['cycle_id']} → {r['new']['cycle_id']}",
            'revisions/adjacent_revisions.json', f'/{i}', r['old']['event_version_id']+'→'+r['new']['event_version_id'])
    for kind in ('point','area'):
        key = f'{kind}/{kind}_windows.json'
        if not selected(key):
            continue
        for i,r in enumerate(data.read_json(key)):
            add('exposure', f"{'点' if kind=='point' else '区'}影响 · {r['cycle_id']} · {r['scope']}", key, f'/{i}',
                ':'.join([r['target_id'],r['cycle_id'],r['scope'],r['rule_id'],r['rule_version']]))
    # 匹配结果单独审核；自动 accepted 标记不代表人工认可。
    matches = data.matches() if selected('matching/matches.json') else []
    for i,r in enumerate(matches):
        add('matching', f'跨轮匹配结果 · {i+1}', 'matching/matches.json', f'/{i}', f'matching-pair-{i}')
    return rows


class ReviewStore:
    def __init__(self, path=DEFAULT_PATH): self.path = Path(path)

    def records(self, subject=None):
        if not self.path.exists(): return []
        try:
            with closing(sqlite3.connect(f'{self.path.resolve().as_uri()}?mode=ro', uri=True)) as db:
                rows = [json.loads(r[0]) for r in db.execute('SELECT payload FROM reviews ORDER BY seq')]
        except (sqlite3.Error, json.JSONDecodeError) as exc:
            raise ReviewError(f'审核库读取失败：{exc}') from exc
        return rows if subject is None else [r for r in rows if r['subject_key'] == subject_key(subject)]

    def append(self, subject, reviewer, decision, comment, expected_head=None, submission_id=None):
        reviewer, comment = reviewer.strip(), comment.strip()
        if not reviewer or not comment: raise ReviewError('请填写审核人和具体意见。')
        if len(reviewer)>100 or len(comment)>10000: raise ReviewError('审核人最多 100 字，意见最多 10000 字。')
        if decision not in DECISIONS: raise ReviewError('无效审核决定。')
        for key in ('handoff_run_id','section_run_id','subject_type','subject_id','evidence'):
            if not subject.get(key): raise ReviewError(f'缺少版本或证据字段：{key}')
        if decision == 'withdrawn' and expected_head is None:
            raise ReviewError('没有可撤回的既有意见。')
        sid = submission_id or str(uuid.uuid4())
        sk = subject_key(subject)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS reviews (seq INTEGER PRIMARY KEY AUTOINCREMENT, review_id TEXT UNIQUE NOT NULL, submission_id TEXT UNIQUE NOT NULL, subject_key TEXT NOT NULL, payload TEXT NOT NULL)')
                db.execute("CREATE TRIGGER IF NOT EXISTS reviews_no_update BEFORE UPDATE ON reviews BEGIN SELECT RAISE(ABORT, 'append only'); END")
                db.execute("CREATE TRIGGER IF NOT EXISTS reviews_no_delete BEFORE DELETE ON reviews BEGIN SELECT RAISE(ABORT, 'append only'); END")
                db.execute('BEGIN IMMEDIATE')
                duplicate = db.execute('SELECT payload FROM reviews WHERE submission_id=?',(sid,)).fetchone()
                if duplicate:
                    old = json.loads(duplicate[0])
                    if (old['subject_key'],old['reviewer'],old['decision'],old['comment'],old['supersedes_review_id']) != (sk,reviewer,decision,comment,expected_head):
                        raise ReviewError('提交标识已用于不同内容。')
                    return old
                previous = db.execute('SELECT payload FROM reviews WHERE subject_key=? ORDER BY seq DESC LIMIT 1',(sk,)).fetchone()
                head = json.loads(previous[0])['review_id'] if previous else None
                if expected_head != head: raise ReviewError('该对象已出现新意见，请刷新并阅读后重新提交。')
                if decision == 'withdrawn' and head is None: raise ReviewError('没有可撤回的既有意见。')
                record = dict(subject, review_id=str(uuid.uuid4()), reviewer=reviewer,
                    reviewed_at=datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), decision=decision,
                    comment=comment, supersedes_review_id=head, subject_key=sk, submission_id=sid, schema_version='member-c-review-v1')
                db.execute('INSERT INTO reviews(review_id,submission_id,subject_key,payload) VALUES (?,?,?,?)',
                           (record['review_id'],sid,sk,canonical(record)))
                return record
        except sqlite3.Error as exc:
            raise ReviewError(f'审核库写入失败：{exc}') from exc

"""人工二轮补证包的冻结只读入口；与P4评估主入口分开。"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from ..member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path

SCHEMA = 'p4-reference-supplement-release-v1.0'
ROOT = Path(__file__).resolve().parents[2]
REQUIRED = {'inputs.json', 'protocol.json', 'reference/tasks.json', 'reference/prior_human_labels.json',
            'reference/human_labels.json', 'reference/validation.json', 'evidence_index.json',
            'receipt.json', 'review.html'}


def _snapshot(path):
    payload = Path(path).read_bytes()
    value = json.loads(payload.decode('utf-8'), parse_constant=lambda token: (_ for _ in ()).throw(ValueError('nonfinite JSON')))
    return hashlib.sha256(payload).hexdigest(), value


class SupplementData:
    def __init__(self, entry):
        entry = Path(entry)
        if entry.is_symlink():
            raise ValueError('symlink supplement entry')
        entry = entry.resolve()
        entry_hash, pointer = _snapshot(entry)
        if entry.name == 'manifest.json':
            manifest_path = entry
        else:
            if pointer.get('schema_version') != SCHEMA or pointer.get('status') != 'complete':
                raise ValueError('incomplete supplement pointer')
            base = entry.parent.parent if entry.name == 'p4_reference_supplement_active.json' else entry.parent
            manifest_path = safe_path(base, pointer['manifest_path'])
            if digest(manifest_path) != pointer['manifest_sha256']:
                raise ValueError('supplement manifest hash mismatch')
        self.root = manifest_path.parent
        self._entry, self._manifest_path = entry, manifest_path
        self._entry_hash = entry_hash
        self._manifest_hash, self._manifest = (entry_hash, pointer) if manifest_path == entry else _snapshot(manifest_path)
        if entry.name != 'manifest.json' and self._manifest_hash != pointer['manifest_sha256']:
            raise ValueError('supplement manifest changed during snapshot')
        m = self._manifest
        if (m.get('schema_version') != SCHEMA or m.get('status') != 'complete' or
            not isinstance(m.get('identity'), dict) or m['identity'].get('schema_version') != SCHEMA or
            m.get('run_id') != canonical_id(m['identity'])):
            raise ValueError('invalid supplement identity')
        if entry.name != 'manifest.json' and pointer.get('run_id') != m['run_id']:
            raise ValueError('mixed supplement pointer')
        self._files = deepcopy(m['files'])
        if not REQUIRED.issubset(self._files) or 'manifest.json' in self._files:
            raise ValueError('missing supplement payload')
        self._guard()
        for name in self._files:
            self.path(name)
        for source in m['identity'].get('implementation', []):
            name = 'implementation/' + source['path']
            if self._files.get(name) != source['sha256']:
                raise ValueError('supplement archived implementation differs from identity')

    def _guard(self):
        if (self._entry.is_symlink() or self._manifest_path.is_symlink() or
            digest(self._entry) != self._entry_hash or digest(self._manifest_path) != self._manifest_hash):
            raise ValueError('supplement metadata changed; reload explicit version')
        actual = set()
        for path in self.root.rglob('*'):
            if path.is_symlink():
                raise ValueError('symlink supplement payload')
            if path.is_file():
                actual.add(path.relative_to(self.root).as_posix())
        if actual != set(self._files) | {'manifest.json'}:
            raise ValueError('unlisted or missing supplement files')

    @property
    def manifest(self):
        self._guard()
        return deepcopy(self._manifest)

    def path(self, name):
        self._guard()
        if name not in self._files:
            raise ValueError('unlisted supplement path')
        path = safe_path(self.root, name)
        if not path.is_file() or digest(path) != self._files[name]:
            raise ValueError('supplement file hash mismatch: ' + name)
        return path

    def json(self, name):
        return read_json(self.path(name))

    def assert_sources(self, root=ROOT):
        for ref in self.json('inputs.json')['source_refs']:
            path = safe_path(root, ref['path'])
            if not path.is_file() or digest(path) != ref['sha256']:
                raise ValueError('supplement source changed: ' + ref['path'])
        return self


def load_supplement(root=ROOT):
    return SupplementData(Path(root) / 'config/p4_reference_supplement_active.json')

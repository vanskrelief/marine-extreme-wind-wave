"""P4-02 冻结评估包的标准库只读入口；不跟随业务预报指针漂移。"""
from copy import deepcopy
from pathlib import Path

from .stage3_handoff_reader import canonical_id, digest, read_json, safe_path

SCHEMA = 'p4-evaluation-release-v1.0'
ROOT = Path(__file__).resolve().parents[2]
REQUIRED = {'inputs.json', 'protocol.json', 'evaluation/groups.json', 'evaluation/split.json',
            'reference/tasks.json', 'reference/human_labels.json', 'reference/validation.json',
            'boundary/report.json', 'evaluation/metric_scope.json', 'receipt.json', 'review.html'}


class EvaluationData:
    def __init__(self, entry):
        entry = Path(entry)
        if entry.is_symlink():
            raise ValueError('symlink entry not allowed')
        entry = entry.resolve()
        record = read_json(entry)
        if entry.name != 'manifest.json':
            if record.get('status') != 'complete' or record.get('schema_version') != SCHEMA:
                raise ValueError('invalid evaluation pointer')
            pointer_root = entry.parent.parent if entry.name == 'p4_evaluation_active.json' else entry.parent
            manifest = safe_path(pointer_root, record['manifest_path'])
            if digest(manifest) != record['manifest_sha256']:
                raise ValueError('evaluation manifest hash mismatch')
        else:
            manifest = entry
        self.root = manifest.parent
        self._entry, self._manifest_path = entry, manifest
        self._entry_hash, self._manifest_hash = digest(entry), digest(manifest)
        self._manifest = read_json(manifest)
        m = self._manifest
        if (m.get('schema_version') != SCHEMA or m.get('status') != 'complete' or
                not isinstance(m.get('identity'), dict) or m['identity'].get('schema_version') != SCHEMA or
                m.get('run_id') != canonical_id(m.get('identity'))):
            raise ValueError('invalid evaluation identity')
        if entry.name != 'manifest.json' and record.get('run_id') != m['run_id']:
            raise ValueError('mixed evaluation pointer identity')
        self._files = deepcopy(m['files'])
        if not REQUIRED.issubset(self._files) or 'manifest.json' in self._files:
            raise ValueError('missing evaluation payload')
        self._guard()
        for name in self._files:
            self.path(name)

    @property
    def manifest(self):
        self._guard()
        return deepcopy(self._manifest)

    def _guard(self):
        if (self._entry.is_symlink() or self._manifest_path.is_symlink() or
                digest(self._entry) != self._entry_hash or digest(self._manifest_path) != self._manifest_hash):
            raise ValueError('evaluation entry changed; reload version')
        actual = set()
        for p in self.root.rglob('*'):
            if p.is_symlink():
                raise ValueError('symlink in evaluation payload')
            if p.is_file():
                actual.add(p.relative_to(self.root).as_posix())
        if actual != set(self._files) | {'manifest.json'}:
            raise ValueError('unlisted or missing evaluation files')

    def path(self, name):
        self._guard()
        if name not in self._files:
            raise ValueError('unlisted evaluation file')
        path = safe_path(self.root, name)
        if not path.is_file() or digest(path) != self._files[name]:
            raise ValueError('evaluation payload hash mismatch: ' + name)
        return path

    def json(self, name):
        return read_json(self.path(name))

    def assert_sources(self, root=ROOT):
        """显式验证本机冻结的外部源；无需当前活动预报仍为同一版本。"""
        for ref in self.json('inputs.json')['source_refs']:
            path = safe_path(root, ref['path'])
            if not path.is_file() or digest(path) != ref['sha256']:
                raise ValueError('evaluation external source changed: ' + ref['path'])
        return self


def load_evaluation(root=ROOT):
    return EvaluationData(Path(root) / 'config/p4_evaluation_active.json')

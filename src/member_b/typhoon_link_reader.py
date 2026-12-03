"""P4-01 关联侧包只读接口：只依赖标准库及通用哈希/安全路径工具。"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from .stage3_handoff_reader import SCHEMA as FORECAST_SCHEMA, canonical_id, digest, read_json, safe_path


SCHEMA = 'typhoon-association-release-v2.0'
ROOT = Path(__file__).resolve().parents[2]
HISTORY_INDEX = 'outputs/member_C_stage2_v2/handoff_v2_r02/index.json'
METHODS = ('source_times_only', 'bounded_interpolation')
AVAILABILITY_MODES = ('strict_operational', 'retrospective_issued_as_of')
REQUIRED_FILES = {
    'historical/events.json', 'historical/event_typhoon_links.json',
    'forecast/events.json', 'forecast/event_typhoon_links.json',
}


class AssociationData:
    """绑定一个冻结发布版本，入口改变后须新建实例，不静默切换版本。

    接受 latest.json 或发布目录中的 manifest.json。只读发布包内文件；外部源
    档案不由本接口打开。通过 assert_sources 显式确认当前事件目录/预报版本。
    """
    def __init__(self, entry):
        try:
            original = Path(entry)
            if original.is_symlink():
                raise ValueError('symlink entry not allowed')
            self._entry = original.resolve()
            if self._entry.name not in ('latest.json', 'manifest.json'):
                raise ValueError('entry must be latest.json or manifest.json')
            self._entry_hash = digest(self._entry)
            record = read_json(self._entry)
            if not isinstance(record, dict):
                raise ValueError('invalid association release entry')
            if self._entry.name == 'latest.json':
                if record.get('status') != 'complete' or record.get('schema_version') != SCHEMA:
                    raise ValueError('incomplete or unsupported association pointer')
                self._manifest_path = safe_path(self._entry.parent, record['manifest_path'])
                if self._manifest_path.name != 'manifest.json':
                    raise ValueError('pointer must reference manifest.json')
                self._manifest_hash = digest(self._manifest_path)
                if self._manifest_hash != record['manifest_sha256']:
                    raise ValueError('association manifest hash mismatch')
            else:
                self._manifest_path = self._entry
                self._manifest_hash = self._entry_hash
            self._root = self._manifest_path.parent
            manifest = read_json(self._manifest_path)
            if not isinstance(manifest, dict) or not isinstance(manifest.get('identity'), dict):
                raise ValueError('invalid association manifest identity')
            identity = manifest['identity']
            if (manifest.get('status') != 'complete' or manifest.get('schema_version') != SCHEMA
                    or identity.get('schema_version') != SCHEMA
                    or manifest.get('run_id') != canonical_id(identity)):
                raise ValueError('invalid association release identity or schema')
            if self._entry.name == 'latest.json' and record.get('run_id') != manifest['run_id']:
                raise ValueError('association pointer run_id mismatch')
            files = manifest.get('files')
            if not isinstance(files, dict) or not REQUIRED_FILES.issubset(files):
                raise ValueError('missing required association files')
            if 'manifest.json' in files:
                raise ValueError('manifest cannot list itself as a payload file')
            self._manifest, self._files = deepcopy(manifest), deepcopy(files)
            self._run_id = manifest['run_id']
            for name, checksum in self._files.items():
                if not isinstance(checksum, str) or len(checksum) != 64 or any(char not in '0123456789abcdef' for char in checksum):
                    raise ValueError('invalid file checksum: ' + str(name))
                self._checked_path(name)
            self._guard()
        except (OSError, KeyError, TypeError) as error:
            raise ValueError('invalid association release: ' + str(error)) from error

    @property
    def root(self):
        return self._root

    @property
    def run_id(self):
        self._guard()
        return self._run_id

    @property
    def manifest(self):
        self._guard()
        return deepcopy(self._manifest)

    def _inventory(self):
        actual = set()
        for path in self._root.rglob('*'):
            if path.is_symlink():
                raise ValueError('symlink not allowed in association release')
            if path.is_file():
                actual.add(path.relative_to(self._root).as_posix())
        if actual != set(self._files) | {'manifest.json'}:
            raise ValueError('unlisted or missing association bundle files')

    def _guard(self):
        try:
            if digest(self._entry) != self._entry_hash or digest(self._manifest_path) != self._manifest_hash:
                raise ValueError('association entry or manifest changed; reload and verify the version')
            if self._entry.is_symlink() or self._manifest_path.is_symlink():
                raise ValueError('symlink metadata not allowed')
            self._inventory()
        except OSError as error:
            raise ValueError('association file missing: ' + str(error)) from error

    def _checked_path(self, name):
        path = safe_path(self._root, name)
        if name not in self._files:
            raise ValueError('file not listed in association release: ' + str(name))
        if not path.is_file() or digest(path) != self._files[name]:
            raise ValueError('association file hash mismatch: ' + name)
        return path

    def json(self, name):
        """每次检查入口与目标字节；重新解析自然返回独立副本。"""
        self._guard()
        try:
            path = self._checked_path(name)
            if path.suffix not in ('.json', '.geojson'):
                raise ValueError('requested association payload is not JSON')
            value = read_json(path)
            self._guard()
            return deepcopy(value)
        except (OSError, KeyError, TypeError) as error:
            raise ValueError('cannot read association JSON: ' + str(name)) from error

    def assert_sources(self, forecast_run_id=None, historical_index_sha256=None, forecast_manifest_sha256=None):
        self._guard()
        identity = self._manifest['identity']
        if forecast_run_id is not None and identity.get('forecast_run_id') != forecast_run_id:
            raise ValueError('association forecast source version mismatch')
        if historical_index_sha256 is not None and identity.get('historical_index_sha256') != historical_index_sha256:
            raise ValueError('association historical source version mismatch')
        if forecast_manifest_sha256 is not None and identity.get('forecast_manifest_sha256') != forecast_manifest_sha256:
            raise ValueError('association forecast manifest hash mismatch')
        return self

    @staticmethod
    def _selection(chain, availability_mode):
        if chain not in ('historical', 'forecast'):
            raise ValueError('unknown association chain: ' + str(chain))
        if availability_mode not in AVAILABILITY_MODES:
            raise ValueError('unknown association availability mode: ' + str(availability_mode))
        if chain == 'historical' and availability_mode != 'strict_operational':
            raise ValueError('availability mode only applies to forecast association')

    def _rows(self, name):
        value = self.json(name)
        if not isinstance(value, list) or any(not isinstance(row, dict) or
                                             not isinstance(row.get('event_id'), str) or not row['event_id'] for row in value):
            raise ValueError('invalid association event/link rows: ' + name)
        return value

    def events(self, chain='historical', availability_mode='strict_operational'):
        self._selection(chain, availability_mode)
        name = ('forecast/retrospective_events.json' if chain == 'forecast' and
                availability_mode == 'retrospective_issued_as_of' else chain + '/events.json')
        rows = self._rows(name)
        if len({row['event_id'] for row in rows}) != len(rows):
            raise ValueError('duplicate association event identity')
        if chain == 'forecast' and any(row.get('availability_mode') != availability_mode for row in rows):
            raise ValueError('mixed forecast association availability modes')
        return rows

    def event(self, event_id, chain='historical', availability_mode='strict_operational'):
        rows = [row for row in self.events(chain, availability_mode) if row['event_id'] == event_id]
        if len(rows) != 1:
            raise ValueError('unknown association event: ' + str(event_id))
        return rows[0]

    def links(self, event_id, chain='historical', availability_mode='strict_operational', method=None):
        event = self.event(event_id, chain, availability_mode)
        if method is None:
            method = event.get('method', self._manifest['identity'].get('parameters', {}).get('default_method'))
        if method not in METHODS:
            raise ValueError('unknown association method: ' + str(method))
        rows = self._rows(chain + '/event_typhoon_links.json')
        if chain == 'forecast':
            if any(row.get('availability_mode') not in AVAILABILITY_MODES for row in rows):
                raise ValueError('unknown forecast link availability mode')
            rows = [row for row in rows if row['availability_mode'] == availability_mode]
        if any(row.get('method') not in METHODS for row in rows):
            raise ValueError('unknown method in association links')
        return [row for row in rows if row['event_id'] == event_id and row['method'] == method]


def load_association(root=None, *, forecast_run_id=None):
    """按唯一活动主入口加载匹配的关联包，无关联引用时明确报错。

    同时绑定主 manifest 的实际字节哈希和历史 index 哈希，不能仅凭主 run_id
    相同而接受内容不同的结果。主入口为 latest.json 时先解析其指向的 manifest。
    此处只核主版本元数据，主预报 payload 仍由原 ForecastData/Handoff 验证。
    """
    project = Path(ROOT if root is None else root).resolve()
    try:
        active_path = safe_path(project, 'config/forecast_active_source.json')
        active_hash = digest(active_path)
        active = read_json(active_path)
        if not isinstance(active, dict) or active.get('status') != 'verified':
            raise ValueError('active forecast source is not verified')
        ref = active.get('typhoon_association_v2')
        if not isinstance(ref, dict):
            raise ValueError('active forecast source has no typhoon_association_v2 reference')
        contract_path = safe_path(project, active['contract_path'])
        if digest(contract_path) != active['contract_sha256']:
            raise ValueError('active forecast contract hash mismatch')
        contract = read_json(contract_path)
        source = contract['source']
        main_entry = safe_path(project, source['entry'])
        main_entry_hash = digest(main_entry)
        main_record = read_json(main_entry)
        if main_entry.name == 'latest.json':
            if not isinstance(main_record, dict) or main_record.get('status') != 'complete':
                raise ValueError('incomplete main forecast pointer')
            main_manifest_path = safe_path(main_entry.parent, main_record['manifest_path'])
            if digest(main_manifest_path) != main_record['manifest_sha256']:
                raise ValueError('main forecast pointer manifest hash mismatch')
            main_manifest = read_json(main_manifest_path)
            if main_record.get('run_id') != main_manifest.get('run_id'):
                raise ValueError('main forecast pointer identity mismatch')
        elif main_entry.name == 'manifest.json':
            main_manifest_path, main_manifest = main_entry, main_record
        else:
            raise ValueError('main forecast entry must be latest.json or manifest.json')
        main_manifest_hash = digest(main_manifest_path)
        if main_manifest_path.name != 'manifest.json' or not isinstance(main_manifest, dict):
            raise ValueError('invalid main forecast manifest')
        identity = main_manifest.get('identity')
        if (not isinstance(identity, dict) or main_manifest.get('status') != 'complete'
                or main_manifest.get('schema_version') != FORECAST_SCHEMA
                or identity.get('schema_version') != FORECAST_SCHEMA
                or main_manifest.get('run_id') != canonical_id(identity)):
            raise ValueError('invalid main forecast identity or schema')
        if source.get('run_id') != main_manifest['run_id'] or source.get('manifest_sha256') != main_manifest_hash:
            raise ValueError('active main forecast release mismatch')
        if forecast_run_id is not None and forecast_run_id != main_manifest['run_id']:
            raise ValueError('requested forecast run differs from active source')
        association_manifest = safe_path(project, ref['manifest_path'])
        if association_manifest.name != 'manifest.json':
            raise ValueError('active association reference must be an immutable manifest')
        if digest(association_manifest) != ref['manifest_sha256']:
            raise ValueError('active association manifest hash mismatch')
        data = AssociationData(association_manifest)
        if data.run_id != ref['run_id']:
            raise ValueError('active association run_id mismatch')
        history_path = safe_path(project, HISTORY_INDEX)
        history_hash = digest(history_path)
        data.assert_sources(forecast_run_id=main_manifest['run_id'], historical_index_sha256=history_hash,
                            forecast_manifest_sha256=main_manifest_hash)
        # 关联包完整核验期间，活动指针或任何一个绑定元数据不得悄悄切换。
        for path, checksum in ((active_path, active_hash), (contract_path, active['contract_sha256']),
                               (main_entry, main_entry_hash), (main_manifest_path, main_manifest_hash),
                               (association_manifest, ref['manifest_sha256']), (history_path, history_hash)):
            if digest(path) != checksum:
                raise ValueError('active association source changed while loading')
        return data
    except (OSError, KeyError, TypeError, AttributeError) as error:
        raise ValueError('invalid active association binding: ' + str(error)) from error

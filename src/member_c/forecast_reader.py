"""第三阶段统一只读接口：只选择冻结结果，不导入或执行 B 数值算法。"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from src.member_b.stage3_handoff_reader import Handoff, digest, safe_path
from src.member_c.verify_stage3_display_contract import select

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = ROOT / 'config/member_c_stage3_display_contract_v1.json'
CONTRACT_SHA256 = 'fd29b90381a515d3cce759674d089e05050dcffbaee079ad35e3b9e70f8d357c'


class ForecastReadError(ValueError):
    """供页面展示的可定位错误；不把损坏结果降级为正常空列表。"""
    def __init__(self, code, detail):
        self.code = code
        super().__init__(f'{code}: {detail}')


def utc(value):
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ForecastReadError('invalid_time', '时间必须含时区')
    return stamp.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def pointer_value(value, pointer):
    """证据仅接受具体 JSON Pointer，不支持契约通配符及负数组下标。"""
    if pointer == '':
        return value
    if not isinstance(pointer, str) or not pointer.startswith('/'):
        raise ForecastReadError('invalid_pointer', str(pointer))
    for token in pointer[1:].split('/'):
        token = token.replace('~1', '/').replace('~0', '~')
        if isinstance(value, list):
            if not token.isdigit() or (len(token) > 1 and token.startswith('0')):
                raise ForecastReadError('invalid_pointer', pointer)
            value = value[int(token)]
        else:
            value = value[token]
    return value


class ForecastData:
    """一个实例绑定一个冻结版本；返回副本，每次读取仍重新校验文件哈希。"""
    def __init__(self, entry=None, *, contract_path=CONTRACT_PATH, contract_sha256=CONTRACT_SHA256):
        contract_path = Path(contract_path)
        if digest(contract_path) != contract_sha256:
            raise ForecastReadError('contract_changed', '第一步冻结契约已变化')
        self._contract_path, self._contract_hash = contract_path, contract_sha256
        self._contract = json.loads(contract_path.read_text(encoding='utf-8'))
        source = self._contract['source']
        self._entry = Path(entry or ROOT / source['entry']).resolve()
        self._cache = {}
        try:
            self._bundle = Handoff(self._entry)
            self._manifest_path = self._bundle.root / 'manifest.json'
            if (self._bundle.manifest['run_id'] != source['run_id'] or
                    digest(self._manifest_path) != source['manifest_sha256']):
                raise ForecastReadError('version_mismatch', '需要重新核验新发布版本')
            self._entry_hash = digest(self._entry)
            self._metadata_hashes = {name: self._bundle.files[name] for name in ['index.json']}
            # Handoff 已校验索引。初始化按内存索引核对全部绑定，结束后再核验一次，
            # 避免上百轮资料对同一大型索引重复计算上千次哈希。
            self._defer_index_check = True
            self._sections = {name: self._bundle.json(info['manifest']['path'])['run_id']
                              for name, info in self._bundle.index['sections'].items()}
            if set(self._sections) != {'events', 'matching', 'revisions', 'point', 'area'}:
                raise ForecastReadError('missing_section', '五类结果不完整')
            self._cycles = tuple(source['cycles'])
            if [r['cycle_id'] for r in self.cycles()] != list(self._cycles):
                raise ForecastReadError('cycle_mismatch', '起报循环与契约不一致')
            # 验证全部约定字段，空队列根对象合法；保留允许的 null。
            for binding in self._contract['bindings']:
                keys = [binding['entry'].format(cycle=c) for c in self._cycles] if '{cycle}' in binding['entry'] else [binding['entry']]
                for key in keys:
                    values = select(self.read_json(key), binding['pointer'])
                    if (not values and not binding.get('allow_empty')) or (not binding.get('nullable') and any(v is None for v in values)):
                        raise ForecastReadError('missing_field', binding['id'])
            events = [e for c in self._cycles for e in self.read_json(f'events/cycles/{c}/events.json')]
            members = self.families()['members']
            ids = [e['event_version_id'] for e in events]
            mids = [m['event_version_id'] for m in members]
            if len(ids) != len(set(ids)) or len(mids) != len(set(mids)) or set(ids) != set(mids):
                raise ForecastReadError('identity_mismatch', '事件与家族映射不一致')
            self._defer_index_check = False
            self._guard()
        except ForecastReadError:
            raise
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            raise ForecastReadError('invalid_bundle', str(exc)) from exc

    @property
    def contract(self):
        return deepcopy(self._contract)

    @property
    def run_id(self):
        return self._contract['source']['run_id']

    def verify_version(self):
        """Recheck the bound contract, manifest and index before session reuse."""
        self._guard()
        return self

    @contextmanager
    def verified_batch(self):
        """Bind a batch to the same metadata while still checking each data file on access."""
        self._guard()
        previous = self._defer_index_check
        self._defer_index_check = True
        try:
            yield
        finally:
            self._defer_index_check = previous
            self._guard()

    def _guard(self):
        try:
            if digest(self._contract_path) != self._contract_hash:
                raise ForecastReadError('contract_changed', '展示契约已变化，请重新核验')
            if digest(self._entry) != self._entry_hash or digest(self._manifest_path) != self._contract['source']['manifest_sha256']:
                raise ForecastReadError('version_changed', '入口或清单已变化，请重新加载并核验')
            if not self._defer_index_check:
                for name, expected in self._metadata_hashes.items():
                    if digest(self._bundle.root / name) != expected:
                        raise ForecastReadError('integrity_error', name)
        except OSError as exc:
            raise ForecastReadError('missing_file', str(exc)) from exc

    def _path(self, key):
        self._guard()
        try:
            return self._bundle.path(self._bundle.index['entries'][key]['path'])
        except (OSError, ValueError, KeyError) as exc:
            raise ForecastReadError('integrity_or_entry_error', f'{key}: {exc}') from exc

    def read_json(self, key):
        path = self._path(key)
        if path.suffix not in ('.json', '.geojson'):
            raise ForecastReadError('wrong_format', key)
        try:
            # 缓存仅减少解析；上面的 _path 每次仍核验磁盘字节。
            if key not in self._cache:
                self._cache[key] = self._bundle.json(self._bundle.index['entries'][key]['path'])
            return deepcopy(self._cache[key])
        except (OSError, ValueError) as exc:
            raise ForecastReadError('invalid_json', key) from exc

    def _cycle(self, cycle):
        if cycle not in self._cycles:
            raise ForecastReadError('unknown_cycle', str(cycle))
        return cycle

    def cycles(self):
        return self.read_json('events/cycle_catalog.json')

    def context(self, cycle):
        return self.read_json(f'events/cycles/{self._cycle(cycle)}/input_context.json')

    def verification_source(self, cycle):
        """Bind physical verification to the validated bytes of this cycle."""
        path = self._path(f'events/cycles/{self._cycle(cycle)}/event_masks.nc')
        return {'run_id': self.run_id, 'manifest_sha256': self._contract['source']['manifest_sha256'],
                'event_masks_sha256': digest(path)}

    def valid_times(self, cycle):
        return [r['valid_time_utc'] for r in self.context(cycle)['coverage_by_time']]

    def _time(self, cycle, time):
        time = utc(time)
        if time not in self.valid_times(cycle):
            raise ForecastReadError('time_unavailable', f'{cycle}: {time}')
        return time

    def families(self):
        return self.read_json('matching/family_mapping.json')

    @property
    def supports_regional_comparison(self):
        self._guard()
        return 'revisions/regional_pair_comparisons.json' in self._bundle.index['entries']

    def events(self, cycle):
        rows = self.read_json(f'events/cycles/{self._cycle(cycle)}/events.json')
        mapping = {m['event_version_id']: m for m in self.families()['members']}
        # 不覆盖源文件的 forecast_family_id / not_performed；另附展示映射。
        for row in rows:
            row['display_family_mapping'] = mapping[row['event_version_id']]
        return rows

    def event(self, cycle, event_id):
        rows = [e for e in self.events(cycle) if e['event_version_id'] == event_id]
        if len(rows) != 1:
            raise ForecastReadError('unknown_event', event_id)
        return rows[0]

    def timeseries(self, cycle, event_id):
        self.event(cycle, event_id)
        return [r for r in self.read_json(f'events/cycles/{cycle}/timeseries.json') if r['event_version_id'] == event_id]

    def aggregate_timeseries(self, cycle):
        return self.read_json(f'events/cycles/{self._cycle(cycle)}/all_events_timeseries.json')

    def geometry(self, cycle, time, event_id=None):
        time = self._time(cycle, time)
        if event_id is not None:
            self.event(cycle, event_id)
        result = self.read_json(f'events/cycles/{cycle}/objects.geojson')
        result['features'] = [f for f in result['features'] if f['properties'].get('event_version_id') is not None and f['properties']['time_utc'] == time and
                              (event_id is None or f['properties']['event_version_id'] == event_id)]
        return result

    def matches(self):
        return self.read_json('matching/matches.json')

    def adjacent_revisions(self, old_cycle=None, new_cycle=None):
        rows = self.read_json('revisions/adjacent_revisions.json')
        if old_cycle is None and new_cycle is None:
            return rows
        self._cycle(old_cycle); self._cycle(new_cycle)
        selected = [r for r in rows if r['old']['cycle_id'] == old_cycle and r['new']['cycle_id'] == new_cycle]
        if not selected:
            raise ForecastReadError('comparison_unavailable', f'{old_cycle} -> {new_cycle}')
        return selected

    def fixed_trends(self):
        return self.read_json('revisions/fixed_window_trends.json')

    def process_revision(self, old_cycle, new_cycle, family):
        self._guard()
        self._cycle(old_cycle); self._cycle(new_cycle)
        key = 'revisions/regional_pair_comparisons.json' if family is None else 'revisions/pair_comparisons.json'
        if key in self._bundle.index['entries']:
            self._path(key)
            if key not in self._cache:
                self._cache[key] = self._bundle.json(self._bundle.index['entries'][key]['path'])
            rows = [r for r in self._cache[key] if r['forecast_family_id'] == family and
                    r['old']['cycle_id'] == old_cycle and r['new']['cycle_id'] == new_cycle]
            if len(rows) != 1:
                raise ForecastReadError('comparison_unavailable', '所选两版没有已发布的共同窗口分析')
            return deepcopy(rows[0])
        from src.member_b.forecast_pair_reader import read_pair
        try:
            return read_pair(ROOT, self.run_id, self._contract['source']['manifest_sha256'],
                             old_cycle, new_cycle, family)
        except (OSError, ValueError, KeyError) as exc:
            raise ForecastReadError('comparison_unavailable', str(exc)) from exc

    def target_results(self, kind, cycle=None, scope='fixed_demo_task_window'):
        if kind not in ('point', 'area') or scope not in ('fixed_demo_task_window', 'full_forecast_horizon'):
            raise ForecastReadError('invalid_selection', f'{kind}/{scope}')
        if cycle is not None:
            self._cycle(cycle)
        samples = self.read_json(f'{kind}/{kind}_samples.json')
        windows = self.read_json(f'{kind}/{kind}_windows.json')
        return {'target': self.read_json(f'{kind}/target.json'), 'parameters': self.read_json(f'{kind}/parameters.json'),
                'samples': [r for r in samples if cycle is None or r['cycle_id'] == cycle],
                'windows': [r for r in windows if r['scope'] == scope and (cycle is None or r['cycle_id'] == cycle)],
                'sample_scope': 'full_forecast_horizon', 'window_scope': scope,
                'window_revisions': self.read_json(f'{kind}/window_revisions.json')}

    def area_cells(self, cycle, time):
        time = self._time(cycle, time)
        return [r for r in self.read_json('area/area_cells.json') if r['cycle_id'] == cycle and r['valid_time_utc'] == time]

    def review_queues(self):
        return {'matching': self.read_json('matching/review_queue.json'),
                'cycles': {c: self.read_json(f'events/cycles/{c}/review_queue.json') for c in self._cycles},
                'human_review_status': 'not_loaded', 'empty_queue_means_approved': False}

    def field_slice(self, cycle, time, variables=('u10_speed', 'hs', 'event_number', 'analysis_valid')):
        import xarray as xr
        import numpy as np
        time = self._time(cycle, time)
        key = f'events/cycles/{cycle}/event_masks.nc'
        try:
            with xr.open_dataset(self._path(key), engine='h5netcdf') as ds:
                # 仅精确选择；返回已加载副本，关闭文件句柄，不插值或填补 NaN。
                result = ds[list(variables)].sel(valid_time=np.datetime64(time.removesuffix('Z'))).load().copy(deep=True)
            return result
        except (KeyError, ValueError, OSError) as exc:
            raise ForecastReadError('field_unavailable', f'{key}: {exc}') from exc

    def value(self, key, pointer='', units=None):
        """值及来源封套供页面/简报使用；索引指向原始 JSON，不指向派生展示对象。"""
        try:
            value = pointer_value(self.read_json(key), pointer)
        except (KeyError, IndexError, TypeError) as exc:
            raise ForecastReadError('invalid_pointer', f'{key}{pointer}') from exc
        ref = self._bundle.index['entries'][key]
        return {'value': value, 'source': {'handoff_run_id': self.run_id, 'entry_key': key,
                'bundle_path': ref['path'], 'sha256': ref['sha256'], 'json_pointer': pointer, 'units': units}}

    def evidence(self, owner_key, ref):
        self._path(owner_key)
        owner = self._bundle.index['entries'][owner_key]['path']
        try:
            resolved = self._bundle.resolve(ref, owner)
            if resolved['status'] != 'bundled':
                return resolved  # 明确返回外部依赖，不打开外部档案。
            locator = ref.get('field_or_json_pointer')
            if isinstance(locator, str):
                value = pointer_value(self._bundle.json(resolved['bundle_path']), locator)
                if ref.get('evidence_id') and (not isinstance(value, dict) or value.get('evidence_id') != ref['evidence_id']):
                    raise ForecastReadError('evidence_identity_mismatch', ref['evidence_id'])
                resolved['value'] = value
            elif isinstance(locator, list):
                import xarray as xr
                indices = ref['grid_indices']
                if len(indices) != 3 or any(type(i) is not int or i < 0 for i in indices):
                    raise ForecastReadError('invalid_grid_indices', str(indices))
                with xr.open_dataset(resolved['path'], engine='h5netcdf') as ds:
                    selection = dict(zip(('valid_time', 'latitude', 'longitude'), indices))
                    resolved['value'] = {v: ds[v].isel({d: selection[d] for d in ds[v].dims}).item() for v in locator}
                    resolved['coordinates'] = {d: str(ds[d].isel({d: i}).values) for d, i in selection.items()}
            resolved['source_ref'] = deepcopy(ref)
            return resolved
        except ForecastReadError:
            raise
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise ForecastReadError('invalid_evidence', str(exc)) from exc

    def cache_key(self, section, *, cycle=None, event_id=None, valid_time=None, variable=None, comparison_window=None):
        self._guard()
        if section not in self._sections:
            raise ForecastReadError('unknown_section', section)
        if cycle is not None:
            self._cycle(cycle)
        values = [self.run_id, self._contract['source']['manifest_sha256'], self._sections[section],
                  cycle, event_id, valid_time, variable, comparison_window]
        return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=True).encode()).hexdigest()

    def state_label(self, group, code):
        labels = self._contract['state_labels'].get(group, {})
        return {'code': code, 'label': labels.get(code, f'未映射状态：{code}'), 'mapped': code in labels}


def load_forecast(entry=None, *, legacy=False):
    preference = ROOT/'config/forecast_active_source.json'
    if entry is None and not legacy and preference.exists():
        selected = json.loads(preference.read_text(encoding='utf-8'))
        if selected.get('status') != 'verified':
            return ForecastData(entry)
        return ForecastData(contract_path=safe_path(ROOT, selected['contract_path']),
                            contract_sha256=selected['contract_sha256'])
    return ForecastData(entry)

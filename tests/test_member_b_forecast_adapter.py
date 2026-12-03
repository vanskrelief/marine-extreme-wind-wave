"""预报适配专项：真实四轮和真实跨月轮 + 明确标注的异常/人工阈值夹具。"""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import xarray as xr

from src.member_b import forecast_adapter as a
from src.member_b import prepare_stage3_forecasts as p
from src.member_b.threshold_modes import read_thresholds, sha256


class ForecastAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = a.read_json(a.ROOT / a.CONTRACT_PATH)
        package = a.ROOT / cls.contract['input_package']['path']
        cls.records = a.read_json(package.parent / 'four_cycles.json')
        cls.record = cls.records[0]
        with xr.open_dataset(a.ROOT / cls.record['cube_path'], engine='h5netcdf') as ds:
            cls.cube = ds.load()
        cls.ref = cls.contract['baseline_references'][0]
        with xr.open_dataset(a.ROOT / cls.ref['path'], engine='h5netcdf') as ds:
            cls.base = ds.load()

    def adapted(self):
        return a.adapt_cube(self.cube, self.record, self.contract)

    def cross_month(self):
        # 真实跨月资料只用于专项检验，不加入正式四轮回放集。
        stem = 'data/forecast/ecmwf_ifs/2026092800'
        manifest_path = a.ROOT / stem / 'manifest.json'
        manifest = a.read_json(manifest_path)
        cube_path = a.ROOT / stem / 'forecast_cube.nc'
        self.assertEqual(sha256(cube_path), manifest['nc_sha256'])
        row = {**self.record, 'cycle_id': manifest['cycle'], 'init_time_utc': manifest['init_time'],
               'valid_time_start_utc': '2026-09-28T00:00:00Z', 'valid_time_end_utc': '2026-10-01T00:00:00Z',
               'manifest_sha256': sha256(manifest_path), 'cube_sha256': manifest['nc_sha256'],
               'manifest_path': f'{stem}/manifest.json', 'cube_path': f'{stem}/forecast_cube.nc'}
        # 仅传入接口必需字段，避免继承首轮的其他时间、路径证据。
        keys = ('cycle_id', 'source_id', 'status', 'lead_count', 'init_time_utc', 'valid_time_start_utc',
                'valid_time_end_utc', 'manifest_sha256', 'cube_sha256', 'manifest_path', 'cube_path')
        row = {k: row[k] for k in keys}
        with xr.open_dataset(cube_path, engine='h5netcdf') as ds:
            return a.adapt_cube(ds.load(), row, self.contract)

    def test_four_real_cycles_preserve_values_and_independent_threshold_selection(self):
        for record in self.records:
            with self.subTest(cycle=record['cycle_id']):
                ds, meta = a.load_forecast_cycle(record['cycle_id'])
                with xr.open_dataset(a.ROOT / record['cube_path'], engine='h5netcdf') as raw:
                    for name in self.contract['adapter']['required_fields']:
                        np.testing.assert_array_equal(ds[name].values, raw[name].values)
                    np.testing.assert_array_equal(ds.valid_time, raw.valid_time)
                self.assertEqual(ds.u10_speed.dims, a.OUTPUT_DIMS)
                self.assertEqual(ds.lead_hours.dims, ('valid_time',))
                self.assertEqual(ds.init_time.dims, ())
                self.assertEqual(ds.u10_speed.attrs['units'], 'm/s')
                b = self.base.sel(month=9)
                expected = (ds.joint_valid.values == 1) & np.isfinite(b.wind_threshold_ms.values) & np.isfinite(b.hs_threshold_m.values)
                np.testing.assert_array_equal(ds.analysis_valid, expected.astype('uint8'))
                self.assertEqual(set(ds.analysis_valid.sum(('latitude', 'longitude')).values), {691})
                self.assertTrue(all(r['joint_threshold_missing_cells'] == 3 for r in meta['coverage_by_time']))

    def test_real_cross_month_missing_october(self):
        original = self.cross_month()
        ds, coverage = a.attach_monthly_thresholds(original, [(self.base, self.ref)])
        self.assertEqual(coverage[-1]['valid_time_utc'], '2026-10-01T00:00:00Z')
        self.assertEqual(coverage[-1]['analysis_status'], 'missing_month_baseline')
        self.assertIsNone(coverage[-1]['baseline_id'])
        self.assertTrue(np.isnan(ds.wind_threshold_ms.values[-1]).all())
        self.assertEqual(int(ds.analysis_valid.values[-1].sum()), 0)
        self.assertEqual(int(ds.joint_valid.values[-1].sum()), 694)
        np.testing.assert_array_equal(ds.hs, original.hs)
        self.assertTrue(all(r['analysis_valid_cells'] == 691 for r in coverage[:-1]))

    def test_two_months_select_by_valid_time_not_init_time(self):
        # 人工夹具仅用于分支测试，绝不作为正式发布基准。
        b = xr.concat([self.base.sel(month=[9]), self.base.sel(month=[9]).assign_coords(month=[10])], dim='month')
        b.wind_threshold_ms.loc[dict(month=9)] = 11
        b.wind_threshold_ms.loc[dict(month=10)] = 22
        b.hs_threshold_m.loc[dict(month=9)] = 3
        b.hs_threshold_m.loc[dict(month=10)] = 6
        ds, coverage = a.attach_monthly_thresholds(self.cross_month(), [(b, self.ref)])
        self.assertTrue((ds.wind_threshold_ms.values[:-1] == 11).all())
        self.assertTrue((ds.wind_threshold_ms.values[-1] == 22).all())
        self.assertTrue((ds.hs_threshold_m.values[-1] == 6).all())
        self.assertEqual(coverage[-1]['analysis_status'], 'available')

    def test_baseline_coordinate_reorder_is_exact(self):
        expected, _ = a.attach_monthly_thresholds(self.adapted(), [(self.base, self.ref)])
        reordered = self.base.isel(latitude=slice(None, None, -1), longitude=slice(None, None, -1))
        actual, _ = a.attach_monthly_thresholds(self.adapted(), [(reordered, self.ref)])
        xr.testing.assert_equal(expected, actual)

    def test_coordinate_mismatch_and_duplicate_rejected(self):
        for b in [self.base.assign_coords(longitude=self.base.longitude + .01),
                  self.base.assign_coords(latitude=np.full(29, 27.))]:
            with self.assertRaises(ValueError):
                a.attach_monthly_thresholds(self.adapted(), [(b, self.ref)])

    def test_duplicate_month_providers_rejected(self):
        with self.assertRaisesRegex(ValueError, '重复基准'):
            a.attach_monthly_thresholds(self.adapted(), [(self.base, self.ref), (self.base, self.ref)])

    def test_bad_baseline_metadata_rejected(self):
        for key, value in [('quantile', .99), ('is_demo', 1), ('reference_end', '2026-10-01'),
                           ('sample_interval_hours', 6), ('wave_variable', 'maximum_wave')]:
            with self.subTest(key=key):
                b = self.base.copy(deep=True)
                b.attrs[key] = value
                with self.assertRaises(ValueError):
                    a.attach_monthly_thresholds(self.adapted(), [(b, self.ref)])

    def test_invalid_threshold_rejected_and_nan_retained(self):
        for bad in [0, -1, np.inf]:
            b = self.base.copy(deep=True)
            b.wind_threshold_ms.values[0, 0, 0] = bad
            with self.assertRaises(ValueError):
                a.attach_monthly_thresholds(self.adapted(), [(b, self.ref)])
        b = self.base.copy(deep=True)
        b.wind_threshold_ms.values[:] = np.nan
        ds, coverage = a.attach_monthly_thresholds(self.adapted(), [(b, self.ref)])
        self.assertEqual(int(ds.analysis_valid.sum()), 0)
        self.assertEqual(coverage[0]['analysis_status'], 'no_usable_threshold_support')
        self.assertGreater(int(ds.wave_analysis_valid.sum()), 0)

    def test_no_baselines_retains_all_physical_data(self):
        original = self.adapted()
        ds, coverage = a.attach_monthly_thresholds(original, [])
        self.assertTrue(np.isnan(ds.hs_threshold_m).all())
        np.testing.assert_array_equal(ds.joint_valid, original.joint_valid)
        self.assertEqual(set(r['analysis_status'] for r in coverage), {'missing_month_baseline'})
        json.dumps(coverage, allow_nan=False)

    def test_missing_one_variable_and_all_missing_have_separate_masks(self):
        raw = self.cube.copy(deep=True)
        # 精确演示点为有效海洋格点；浪缺测不应抹掉可分析的风。
        i, j = 14, 14
        raw.hs.values[0, i, j] = np.nan
        raw.wave_valid.values[0, i, j] = 0
        raw.joint_valid.values[0, i, j] = 0
        for name in ('u10', 'v10', 'u10_speed', 'hs'):
            raw[name].values[1] = np.nan
        for name in ('wind_valid', 'wave_valid', 'joint_valid'):
            raw[name].values[1] = 0
        ds, coverage = a.attach_monthly_thresholds(a.adapt_cube(raw, self.record, self.contract), [(self.base, self.ref)])
        self.assertEqual(ds.wind_analysis_valid.values[0, i, j], 1)
        self.assertEqual(ds.analysis_valid.values[0, i, j], 0)
        self.assertEqual(coverage[1]['analysis_status'], 'no_joint_valid_forecast')
        self.assertIsNone(coverage[1]['analysis_fraction_of_joint_valid_cells'])
        self.assertIsNone(coverage[1]['analysis_area_fraction_of_joint_valid'])

    def test_bad_time_units_masks_values_rejected(self):
        fixtures = []
        bad = self.cube.copy(deep=True)
        bad = bad.assign_coords(valid_time=bad.valid_time + np.timedelta64(3, 'h'))
        fixtures.append(bad)
        bad = self.cube.copy(deep=True)
        bad.u10_speed.attrs['units'] = 'knots'
        fixtures.append(bad)
        bad = self.cube.copy(deep=True)
        bad.joint_valid.values[0, 0, 0] = 2
        fixtures.append(bad)
        bad = self.cube.copy(deep=True)
        bad.hs.values[0, 0, 0] = -1
        fixtures.append(bad)
        bad = self.cube.copy(deep=True)
        bad.u10_speed.values[0, 0, 0] += 1
        fixtures.append(bad)
        fixtures.append(self.cube.isel(lead_hours=list(range(24)) + [23]))
        for index, bad in enumerate(fixtures):
            with self.subTest(case=index), self.assertRaises(ValueError):
                a.adapt_cube(bad, self.record, self.contract)

    def test_partial_cycle_and_outside_frozen_set_rejected(self):
        with self.assertRaises(ValueError):
            a.adapt_cube(self.cube, {**self.record, 'status': 'partial'}, self.contract)
        with self.assertRaises(ValueError):
            a.load_forecast_cycle('2026092800')

    def test_hash_mismatch_rejected(self):
        with self.assertRaisesRegex(ValueError, '哈希不符'):
            a.checked_path({**self.ref, 'sha256': '0' * 64})

    def test_historical_strict_threshold_reader_unchanged(self):
        with self.assertRaisesRegex(ValueError, '缺失覆盖'):
            read_thresholds(self.adapted(), {'threshold_mode': 'climatology_p95', 'time_step_hours': 3},
                            a.ROOT / self.ref['path'])

    def test_netcdf_roundtrip_preserves_unknowns(self):
        ds, _ = a.attach_monthly_thresholds(self.cross_month(), [(self.base, self.ref)])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / '跨月.nc'
            ds.to_netcdf(path, engine='h5netcdf')
            with xr.open_dataset(path, engine='h5netcdf') as actual:
                xr.testing.assert_equal(ds, actual.load())

    def test_failure_does_not_replace_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            pointer = Path(tmp) / 'latest.json'
            pointer.write_text('previous snapshot', encoding='utf-8')
            with patch.object(p, 'load_forecast_cycle', side_effect=ValueError('injected failure')):
                with self.assertRaises(ValueError):
                    p.publish(tmp)
            self.assertEqual(pointer.read_text(encoding='utf-8'), 'previous snapshot')
            self.assertEqual(len(list(Path(tmp).glob('.pending-*/failure.json'))), 1)


if __name__ == '__main__':
    unittest.main()

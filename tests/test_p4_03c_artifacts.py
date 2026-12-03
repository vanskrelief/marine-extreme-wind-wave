"""Tamper checks against a copied real pilot; published source files stay unchanged."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import shutil
import unittest
from unittest.mock import patch
import xarray as xr

from scripts.check_p4_03_continuous import check
from scripts.score_p4_03_continuous import OUTPUT, publish, plots
from src.member_b.stage3_handoff_reader import digest, read_json


class ScoreArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pointer = OUTPUT/'pilot_latest.json'
        if not pointer.exists():
            raise unittest.SkipTest('No real development pilot available')
        root = Path(__file__).resolve().parents[1]
        cls.source = (root/read_json(pointer)['manifest_path']).parent

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)/'copied-pilot'
        shutil.copytree(self.source, self.root)

    def corrupt_metric(self, update_hash):
        path = self.root/'metrics.json'
        metrics = read_json(path)
        row = next(r for r in metrics['cycles'][0]['rows'] if r['bias'] is not None)
        row['bias'] += 100
        path.write_text(json.dumps(metrics),encoding='utf-8')
        if update_hash:
            manifest = read_json(self.root/'manifest.json')
            manifest['files']['metrics.json'] = digest(path)
            (self.root/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')

    def test_changed_artifact_is_rejected_before_source_reductions(self):
        self.corrupt_metric(False)
        with self.assertRaises(AssertionError):
            check(self.root/'manifest.json')

    def test_independent_oracle_rejects_wrong_metric_even_with_matching_file_hash(self):
        self.corrupt_metric(True)
        with self.assertRaises(AssertionError):
            check(self.root/'manifest.json')

    def test_development_pilot_cannot_be_consumed_as_a_formal_pair_release(self):
        with self.assertRaisesRegex(ValueError,'published P4-03B'):
            publish(pair_manifest=self.root/'manifest.json')

    def test_point_forecast_reference_and_error_panels_share_the_full_time_window(self):
        import matplotlib.dates as mdates
        captured = []
        def save(figure, *args, **kwargs):
            if len(figure.axes) == 4:
                captured.extend(ax.get_xlim() for ax in figure.axes)
        with xr.open_dataset(next(self.root.glob('*.nc')), engine='h5netcdf') as opened:
            dataset = opened.load()
        with patch('matplotlib.figure.Figure.savefig', save):
            plots(self.root,dataset,True)
        self.assertEqual(len(captured),4)
        expected = tuple(mdates.date2num(dataset.valid_time.values[[0,-1]]))
        self.assertTrue(all(tuple(limits)==expected for limits in captured))


if __name__ == '__main__':
    unittest.main()

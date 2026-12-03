from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

from src.member_c.forecast_session import session_forecast


class ForecastSessionTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.entry = self.root/'config/forecast_active_source.json'
        self.entry.parent.mkdir()
        self.entry.write_text('version-one')
        self.state = {}
        self.reader = Mock()
        self.reader.verify_version.return_value = self.reader
        for target, value in [('ROOT', self.root), ('st', SimpleNamespace(session_state=self.state))]:
            patcher = patch('src.member_c.forecast_session.'+target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_reuse_rechecks_and_changed_entry_builds_new_reader(self):
        with patch('src.member_c.forecast_session.load_forecast', return_value=self.reader) as load:
            self.assertIs(session_forecast(), self.reader)
            self.assertIs(session_forecast(), self.reader)
            self.assertEqual(load.call_count, 1)
            self.reader.verify_version.assert_called_once()
            self.entry.write_text('version-two')
            session_forecast()
            self.assertEqual(load.call_count, 2)

    def test_changed_manifest_evicts_cached_reader_and_fails(self):
        with patch('src.member_c.forecast_session.load_forecast', return_value=self.reader):
            session_forecast()
            self.reader.verify_version.side_effect = ValueError('manifest changed')
            with self.assertRaises(ValueError):
                session_forecast()
            self.assertNotIn('_verified_forecast_reader', self.state)

    def test_mid_load_entry_change_does_not_cache_partial_version(self):
        def load():
            self.entry.write_text('changed-during-load')
            return self.reader
        with patch('src.member_c.forecast_session.load_forecast', side_effect=load):
            with self.assertRaises(ValueError):
                session_forecast()
            self.assertNotIn('_verified_forecast_reader', self.state)


if __name__ == '__main__':
    main()

"""成员C读取层与页面烟雾测试。"""
from pathlib import Path
import shutil
import tempfile
import unittest

from streamlit.testing.v1 import AppTest

from src.member_c.page_reader import BundleError, DEFAULT_OUTPUT_ROOT, event_edges, event_features, event_nodes, load_latest, load_bundle


ROOT = Path(__file__).resolve().parents[1]


class MemberCReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = load_latest()

    def test_current_bundle_and_event_filters(self):
        self.assertEqual(self.data.run_id, "b-d90e5fab25aa5c7c6d22f8df")
        self.assertEqual(len(self.data.events), 1)
        event_id = self.data.events[0]["event_id"]
        nodes = event_nodes(self.data, event_id)
        self.assertEqual(len(nodes), 33)
        self.assertEqual(len(event_edges(self.data, event_id)), 32)
        one = event_features(self.data, event_id, nodes.iloc[0].time_utc)
        self.assertEqual(len(one["features"]), 1)
        self.assertEqual(one["features"][0]["properties"]["event_id"], event_id)

    def test_tampered_bundle_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / self.data.run_dir.name
            shutil.copytree(self.data.run_dir, target)
            path = target / "region" / "events.json"
            path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(BundleError, "哈希"):
                load_bundle(target)

    def test_track_is_only_loaded_when_source_hash_matches(self):
        self.assertIsNone(self.data.track_warning)
        self.assertFalse(self.data.track.empty)


class MemberCAppTests(unittest.TestCase):
    def test_streamlit_page_smoke(self):
        app = AppTest.from_file(str(ROOT / "src" / "member_c" / "app_v1.py"), default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertGreaterEqual(len(app.tabs), 3)
        self.assertTrue(any("台风驱动极端风" in title.value for title in app.title) or len(app.markdown) > 0)
        self.assertGreaterEqual(len(app.metric), 9)


if __name__ == "__main__":
    unittest.main(verbosity=2)

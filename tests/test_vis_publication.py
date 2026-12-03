"""Publication-boundary checks, independent of VIS scientific-array tests.

Every test uses its own temporary project root. No production pointer, baseline
or release is written. Scientific computation/reader internals are replaced
only when isolating filesystem immutability or adoption failure behaviour.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import xarray as xr

from src.member_b import vis_publish as pub


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="vis-publication-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.output = self.root / "outputs/member_B_vis_v1"
        self.root_patch = patch.object(pub, "ROOT", self.root)
        self.output_patch = patch.object(pub, "OUTPUT", self.output)
        self.root_patch.start()
        self.output_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.addCleanup(self.output_patch.stop)

    def release(self):
        identity = {"builder_version": "independent_publication_fixture"}
        run_id = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                           ensure_ascii=False).encode()).hexdigest()
        directory = self.output / "releases" / run_id
        directory.mkdir(parents=True)
        artifact = directory / "payload.json"
        pub.write(artifact, {"fixture": "publication_integrity_only"})
        manifest = {"schema_version": pub.SCHEMA, "status": "complete", "run_id": run_id,
                    "identity": identity, "files": {"payload.json": pub.digest(artifact)},
                    "contexts": {"demo": {"path": "contexts/demo"}}}
        path = directory / "manifest.json"
        pub.write(path, manifest)
        return path, manifest

    def receipt(self, manifest_path, manifest, **overrides):
        result = {"status": "passed", "run_id": manifest["run_id"],
                  "manifest_sha256": pub.digest(manifest_path),
                  "context_count": len(manifest["contexts"])}
        result.update(overrides)
        path = self.root / "validation.json"
        pub.write(path, result)
        return path

    def old_pointer(self):
        path = self.output / "latest.json"
        pub.write(path, {"run_id": "existing_verified_release", "status": "verified"})
        return path, path.read_bytes()

    def test_path_escape_rejected(self):
        for relative in ("../outside.json", self.root.parent / "outside.json"):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                pub.safe(self.root, relative)

    def test_verify_rejects_changed_or_unlisted_artifact(self):
        path, _ = self.release()
        pub.verify_release(path)
        artifact = path.parent / "payload.json"
        original = artifact.read_bytes()
        artifact.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            pub.verify_release(path)
        artifact.write_bytes(original)
        (path.parent / "extra.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "file set mismatch"):
            pub.verify_release(path)

    def test_verify_rejects_wrong_run_identity(self):
        path, manifest = self.release()
        manifest["run_id"] = "0" * 64
        pub.write(path, manifest)
        with self.assertRaisesRegex(ValueError, "identity hash mismatch"):
            pub.verify_release(path)

    def test_validation_receipt_must_bind_status_run_hash_and_context_count(self):
        path, manifest = self.release()
        pointer, previous = self.old_pointer()
        wrong = [{"status": "failed"}, {"run_id": "wrong"},
                 {"manifest_sha256": "0" * 64}, {"context_count": 0}]
        for fields in wrong:
            with self.subTest(fields=fields):
                receipt = self.receipt(path, manifest, **fields)
                with self.assertRaisesRegex(ValueError, "validation receipt"):
                    pub.adopt(path, receipt)
                self.assertEqual(pointer.read_bytes(), previous)

    def test_reader_failure_retains_previous_diagnostic_pointer(self):
        path, manifest = self.release()
        receipt = self.receipt(path, manifest)
        pointer, previous = self.old_pointer()
        with patch("src.member_c.vis_reader.VisData", side_effect=ValueError("reader rejected payload")):
            with self.assertRaisesRegex(ValueError, "reader rejected"):
                pub.adopt(path, receipt)
        self.assertEqual(pointer.read_bytes(), previous)

    def test_atomic_replace_failure_retains_previous_pointer(self):
        path, manifest = self.release()
        receipt = self.receipt(path, manifest)
        pointer, previous = self.old_pointer()
        original_replace = Path.replace

        def fail_latest(source, destination):
            if Path(destination) == pointer:
                raise OSError("simulated final pointer replacement failure")
            return original_replace(source, destination)

        with patch("src.member_c.vis_reader.VisData"), patch.object(Path, "replace", fail_latest):
            with self.assertRaisesRegex(OSError, "replacement failure"):
                pub.adopt(path, receipt)
        self.assertEqual(pointer.read_bytes(), previous)

    def test_adoption_binds_receipt_and_preserves_existing_forecast_pointer(self):
        path, manifest = self.release()
        receipt = self.receipt(path, manifest)
        self.old_pointer()
        production = self.root / "config/forecast_active_source.json"
        pub.write(production, {"contract_path": "existing-production-contract"})
        previous = production.read_bytes()
        with patch("src.member_c.vis_reader.VisData") as reader:
            result = pub.adopt(path, receipt)
            reader.return_value.context.assert_called_once_with("demo")
            reader.return_value.point.assert_called_once_with("demo", 0, 0)
        self.assertEqual(production.read_bytes(), previous)
        self.assertEqual(result, pub.read(self.output / "latest.json"))
        self.assertEqual(result["validation"]["sha256"], pub.digest(receipt))
        self.assertEqual(result["manifest_sha256"], pub.digest(path))

    def test_pinned_input_rejects_hash_mismatch_and_later_change(self):
        fixture = self.root / "source.bin"
        fixture.write_bytes(b"original")
        pinned = object.__new__(pub.PinnedInputs)
        pinned.expected = {"source.bin": pub.digest(fixture)}
        pinned.used = {}
        pinned.add(fixture)
        fixture.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Pinned input changed"):
            pinned.add(fixture)
        pinned.expected = {}
        with self.assertRaisesRegex(ValueError, "Input changed during publication"):
            pinned.add(fixture)

    def build_fixture(self):
        root = self.root
        for name in ("src/member_b/vis_publish.py", "src/member_b/vis_diagnostics.py",
                     "src/member_b/forecast_adapter.py", "src/member_b/forecast_events.py",
                     "src/member_b/identify_events.py"):
            file = root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("# isolated publication fixture\n", encoding="utf-8")
        contract = root / "contract-source.json"
        pub.write(contract, {"fixture": "publication-only"})

        class FixtureInputs(pub.PinnedInputs):
            def __init__(self):
                self.expected, self.used = {}, {}
                self.contract_path = contract
                self.contract = pub.read(contract)
                self.add(contract)

        ds = xr.Dataset(coords={"valid_time": np.array(["2026-09-01"], dtype="datetime64[ns]"),
                                "latitude": [27., 26.5], "longitude": [125., 125.5]})
        case = {"context": {"context_id": "fixture", "mode": "history", "case_id": "fixture", "cycle_id": None},
                "ds": ds, "masks": {}, "events": [],
                "track": {"type": "FeatureCollection", "features": []},
                "objects": {"type": "FeatureCollection", "features": []}}
        result = {"frames": ds.copy(deep=True), "membership": xr.Dataset(),
                  "points": {}, "regional_series": [], "summary": {}}
        return FixtureInputs, case, result

    def test_same_input_release_is_reused_and_corruption_is_not_overwritten(self):
        inputs, case, result = self.build_fixture()

        def dummy_netcdf(path, dataset):
            path.write_bytes(b"isolated serializer fixture")

        with patch.object(pub, "PinnedInputs", inputs), patch.object(pub, "load_history", return_value=[]), \
             patch.object(pub, "load_forecast", return_value=case), \
             patch("src.member_b.vis_diagnostics.build_diagnostics", return_value=result), \
             patch.object(pub, "netcdf", side_effect=dummy_netcdf) as serializer:
            first = pub.build()
            original_manifest = first.read_bytes()
            original_files = {p.relative_to(first.parent).as_posix(): p.read_bytes()
                              for p in first.parent.rglob("*") if p.is_file()}
            second = pub.build()
            self.assertEqual(first, second)
            self.assertEqual(serializer.call_count, 2)
            self.assertEqual(first.read_bytes(), original_manifest)
            self.assertEqual({p.relative_to(first.parent).as_posix(): p.read_bytes()
                              for p in first.parent.rglob("*") if p.is_file()}, original_files)
            frames = first.parent / "contexts/fixture/frames.nc"
            frames.write_bytes(b"damaged-existing-release")
            with self.assertRaisesRegex(ValueError, "artifact changed"):
                pub.build()
            self.assertEqual(frames.read_bytes(), b"damaged-existing-release")
            self.assertEqual(serializer.call_count, 2)


if __name__ == "__main__":
    unittest.main()

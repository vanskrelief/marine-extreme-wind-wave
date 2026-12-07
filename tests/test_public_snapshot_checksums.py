import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.public_snapshot_checksums import matches_frozen_manifest_sha256


class PublicSnapshotChecksumTests(unittest.TestCase):
    manifest = "outputs/member_B_stage2_v2/runs/BEBINCA202413/climatology_p95/b-aaaaaaaaaaaaaaaaaaaaaaaa/manifest.json"
    original = hashlib.sha256(b"original").hexdigest()
    public = hashlib.sha256(b"public").hexdigest()
    tampered = hashlib.sha256(b"tampered").hexdigest()

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.receipt = self.root / "config/public_snapshot_checksums.json"
        self.receipt.parent.mkdir()

    def entry(self, **overrides):
        return {
            "path": self.manifest,
            "original_sha256": self.original,
            "public_sha256": self.public,
            **overrides,
        }

    def write_receipt(self, *entries):
        self.receipt.write_text(json.dumps(entries), encoding="utf-8")

    def matches(self, path, expected, actual):
        return matches_frozen_manifest_sha256(self.root / path, expected, actual, root=self.root)

    def test_without_receipt_only_exact_hash_can_match(self):
        self.assertTrue(self.matches(self.manifest, self.original, self.original))
        self.assertFalse(self.matches(self.manifest, self.original, self.public))

    def test_receipt_only_accepts_the_exact_path_and_hash_pair(self):
        self.write_receipt(self.entry())
        self.assertTrue(self.matches(self.manifest, self.original, self.public))
        self.assertFalse(self.matches(self.manifest, self.original, self.tampered))
        self.assertFalse(self.matches(self.manifest, self.tampered, self.public))
        other = self.manifest.replace("BEBINCA202413", "GAEMI202403")
        self.assertFalse(self.matches(other, self.original, self.public))
        self.assertFalse(self.matches("../" + self.manifest, self.original, self.public))
        self.assertFalse(self.matches("config/forecast_active_source.json", self.original, self.public))

    def test_rejects_receipt_for_unrelated_file(self):
        self.write_receipt(self.entry(path="config/forecast_active_source.json"))
        with self.assertRaises(ValueError):
            self.matches(self.manifest, self.original, self.public)

    def test_rejects_duplicate_manifest_entries(self):
        self.write_receipt(self.entry(), self.entry())
        with self.assertRaises(ValueError):
            self.matches(self.manifest, self.original, self.public)

    def test_targeted_review_receipt_only_applies_to_redacted_historical_payloads(self):
        release = "outputs/member_D_p4_02/targeted_review/releases/" + "b" * 64
        public_data = release + "/data.js"
        self.write_receipt(self.entry(path=public_data))
        self.assertTrue(self.matches(public_data, self.original, self.public))
        self.assertFalse(self.matches(public_data, self.original, self.tampered))
        self.assertFalse(self.matches(release + "/p4_targeted_review.js", self.original, self.public))

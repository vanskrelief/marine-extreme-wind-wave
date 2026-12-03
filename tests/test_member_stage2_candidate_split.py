"""Freeze checks for the Stage 2 development/holdout candidate assignment."""

import hashlib
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def read_json(relative_path):
    return json.loads((ROOT / relative_path).read_text(encoding="utf-8"))


class CandidateSplitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.split = read_json("config/member_stage2_candidate_split_v1.json")
        cls.cases = {case["case_id"]: case for case in cls.split["cases"]}

    def test_frozen_disjoint_assignment_and_data_states(self):
        self.assertEqual(len(self.cases), 10)
        self.assertEqual(len({case["storm_id"] for case in self.cases.values()}), 10)
        self.assertEqual(sum(case["role"] == "development" for case in self.cases.values()), 6)
        self.assertEqual(sum(case["role"] == "holdout" for case in self.cases.values()), 4)
        self.assertEqual(self.split["status"], "assignment_frozen_data_qc_pending")
        for case in self.cases.values():
            self.assertTrue(case["months_utc"])
            self.assertTrue(case["track_quality"])
            self.assertTrue(case["era5_status"])
            self.assertTrue(case["baseline_status"])
            self.assertTrue(case["use"])

    def test_existing_delivered_cases_are_development_only(self):
        delivered = read_json("data/processed/era5/candidate_cases/delivery_catalog.json")
        self.assertEqual(delivered["status"], "ready_verified")
        for case in delivered["cases"]:
            assigned = self.cases[case["case_id"]]
            self.assertEqual(assigned["role"], "development")
            self.assertEqual(assigned["era5_status"], "case_cube_verified")
            self.assertEqual(assigned["storm_id"], case["storm_id"])
            self.assertTrue((ROOT / case["case_cube"]).is_file())

    def test_current_similarity_fit_does_not_use_holdout_event(self):
        similarity = read_json("config/member_b_similarity_v1.json")
        catalog_path = ROOT / "outputs/member_B_stage2/event_catalog/v1_r02/catalog.json"
        self.assertEqual(hashlib.sha256(catalog_path.read_bytes()).hexdigest(), similarity["catalog_json_sha256"])
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        event_case = {event["catalog_id"]: event["canonical_case_id"] for event in catalog["events"]}
        fitted = similarity["development_catalog_ids"]
        self.assertEqual(len(fitted), similarity["development_event_count"])
        for catalog_id in fitted:
            self.assertEqual(self.cases[event_case[catalog_id]]["role"], "development")
        self.assertFalse({event_case[catalog_id] for catalog_id in fitted} & {
            case_id for case_id, case in self.cases.items() if case["role"] == "holdout"
        })

    def test_diagnostics_cannot_enter_calibration_by_default(self):
        self.assertEqual(len(self.split["diagnostics"]), 4)
        for item in self.split["diagnostics"]:
            self.assertEqual(item["role"], "development_diagnostic_only")
            self.assertIs(item["calibration_allowed"], False)


if __name__ == "__main__":
    unittest.main()

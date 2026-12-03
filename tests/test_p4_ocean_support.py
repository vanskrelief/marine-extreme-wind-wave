"""Conservative static candidates retain unknown ice and explicit denominators."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import unittest

import numpy as np

from src.member_b.verification_ocean_support import classify_static,strict_ice_free_diagnostic
from src.member_b.stage3_handoff_reader import read_json,digest


class OceanSupportTests(unittest.TestCase):
    def fields(self):
        return (np.array([[np.nan,.2,0],[0,0,0]]),
                np.array([[0,0,.2],[0,0,0]]),
                np.array([[5,5,5],[np.nan,0,5]]))

    def test_reason_priority_and_missing_static_fields(self):
        codes=classify_static(*self.fields(),.01,.01)
        np.testing.assert_array_equal(codes,np.arange(6).reshape(2,3))

    def test_cutoff_equality_is_included(self):
        codes=classify_static(np.array([[.01]]),np.array([[.01]]),np.array([[5.]]),.01,.01)
        self.assertEqual(codes[0,0],5)
        self.assertEqual(classify_static(np.array([[.01001]]),np.zeros((1,1)),np.ones((1,1)),.01,.01)[0,0],1)

    def test_unknown_ice_never_becomes_ice_free(self):
        codes=classify_static(*self.fields(),.01,.01)
        ice=np.full((2,2,3),np.nan)
        values=strict_ice_free_diagnostic(codes,ice)
        self.assertTrue((values[:,0,0]==-1).all())
        self.assertTrue((values[:,1,2]==-1).all())
        self.assertEqual(int((values==1).sum()),0)
        self.assertTrue((values[:,0,1]==0).all())

    def test_zero_positive_and_missing_ice_are_distinct(self):
        codes=np.full((1,3),5)
        values=strict_ice_free_diagnostic(codes,np.array([[[0.,.000001,np.nan]]]))
        self.assertEqual(values.tolist(),[[[1,0,-1]]])

    def test_static_unknown_does_not_pass_even_when_ice_is_known(self):
        codes=classify_static(*self.fields(),.01,.01)
        values=strict_ice_free_diagnostic(codes,np.zeros((1,2,3)))
        self.assertEqual(values[0,0,0],-1)
        self.assertEqual(values[0,1,0],-1)
        self.assertEqual(values[0,1,2],1)

    def test_invalid_fractions_shapes_and_reason_codes_rejected(self):
        fields=list(self.fields())
        fields[0][1,2]=1.1
        with self.assertRaises(ValueError):classify_static(*fields,.01,.01)
        with self.assertRaises(ValueError):classify_static(np.zeros((2,2)),np.zeros((2,3)),np.ones((2,2)),.01,.01)
        with self.assertRaises(ValueError):strict_ice_free_diagnostic(np.ones((1,1))*6,np.zeros((1,1,1)))
        with self.assertRaises(ValueError):strict_ice_free_diagnostic(np.ones((1,1))*5,np.ones((1,1,1))*1.1)


class MarineArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root=Path(__file__).resolve().parents[1]
        pointer=root/'outputs/p4_03d_marine_candidates/latest.json'
        if not pointer.exists():raise unittest.SkipTest('Real static profile audit required')
        cls.source=(root/read_json(pointer)['manifest']['path']).parent

    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)/'copy'
        shutil.copytree(self.source,self.root)

    def alter(self,change):
        path=self.root/'coverage.json'
        value=read_json(path)
        change(value)
        path.write_text(json.dumps(value),encoding='utf-8')
        manifest=read_json(self.root/'manifest.json')
        manifest['files']['coverage.json']=digest(path)
        (self.root/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')

    def test_corrupt_payload_rejected(self):
        from scripts.check_p4_03d_marine_candidates import check
        (self.root/'coverage.json').write_text('{}',encoding='utf-8')
        with self.assertRaises(AssertionError):check(self.root/'manifest.json')

    def test_forged_coverage_denominator_rejected_even_with_updated_hash(self):
        from scripts.check_p4_03d_marine_candidates import check
        self.alter(lambda d:d['rows'][0].update(static_candidate_area_km2=1.))
        with self.assertRaises(AssertionError):check(self.root/'manifest.json')

    def test_unknown_ice_cannot_be_promoted_to_eligible_by_editing_artifact(self):
        from scripts.check_p4_03d_marine_candidates import check
        self.alter(lambda d:d['rows'][0].update(known_ice_eligible_cells=615))
        with self.assertRaises(AssertionError):check(self.root/'manifest.json')


if __name__=='__main__':unittest.main()

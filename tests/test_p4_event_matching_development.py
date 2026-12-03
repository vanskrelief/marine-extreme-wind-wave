"""Hand-computable matching cases and tamper checks of copied real evidence."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import unittest
from unittest.mock import patch

import numpy as np

from src.member_b.verification_event_matching import assign,match,overlaps
from src.member_b.stage3_handoff_reader import read_json,digest


def rows(scores):
    return [{'forecast_event_id':a,'reference_event_id':b,'spacetime_iou':v} for (a,b),v in scores.items()]


class MatchingTests(unittest.TestCase):
    def test_exact_threshold_is_included_and_empty_sets_are_valid(self):
        self.assertEqual(assign(['a'],['b'],{('a','b'):.2},.2)[0],[('a','b')])
        self.assertEqual(assign([],['b'],{},.2),([],(0,0.)))
        self.assertEqual(assign(['a'],[],{},.2),([],(0,0.)))
        result=match([],[],[],.2,.02)
        self.assertEqual(result['selected_pairs'],[])
        self.assertIsNone(result['pod'])

    def test_maximum_pair_count_precedes_larger_single_iou(self):
        scores={('a','x'):.99,('a','y'):.4,('b','x'):.4}
        selected,objective=assign(['a','b'],['x','y'],scores,.2)
        self.assertEqual(selected,[('a','y'),('b','x')])
        self.assertEqual(objective,(2,.8))

    def test_order_and_equal_objective_ambiguity(self):
        scores={(a,b):.5 for a in ('a','b') for b in ('x','y')}
        expected=assign(['a','b'],['x','y'],scores,.2)
        self.assertEqual(expected,assign(['b','a'],['y','x'],scores,.2))
        result=match(rows(scores),['b','a'],['y','x'],.2,.02)
        selected=[e for e in result['eligible_edges'] if e['selected_development_pair']]
        self.assertTrue(all('alternative_assignment_within_margin' in e['review_reasons'] for e in selected))
        self.assertTrue(all(e['same_cardinality_exclusion_iou_gap']==0 for e in selected))

    def test_split_merge_edges_retained_but_scores_stay_null(self):
        scores={('a','x'):.8,('a','y'):.6,('b','x'):.5,('b','y'):.1}
        result=match(rows(scores),['a','b'],['x','y'],.2,.02)
        self.assertEqual(len(result['eligible_edges']),3)
        self.assertEqual(len(result['selected_pairs']),2)
        middle=next(e for e in result['eligible_edges'] if (e['forecast_event_id'],e['reference_event_id'])==('a','x'))
        self.assertEqual(len(middle['review_reasons']),2)
        self.assertFalse(result['event_scores_generated'])
        self.assertTrue(all(result[key] is None for key in ('hits','misses','false_alarms','pod','far','csi')))

    def test_spacetime_weighted_overlap_and_support_exclusions(self):
        fe=[{'event_version_id':'a','event_number':1}]
        re=[{'event_version_id':'b','event_number':2}]
        f=np.array([[[1,0]],[[1,0]]])
        r=np.array([[[0,0]],[[2,2]]])
        common=np.ones(f.shape,bool)
        areas=np.array([[2.,1.]])
        value=overlaps(fe,re,f,r,common,areas)[0]
        self.assertEqual(value['intersection_grid_times'],1)
        self.assertEqual(value['union_grid_times'],3)
        self.assertEqual(value['intersection_area_km2_samples'],2)
        self.assertEqual(value['union_area_km2_samples'],5)
        self.assertEqual(value['spacetime_iou'],.4)
        common[1,0,1]=False
        self.assertEqual(overlaps(fe,re,f,r,common,areas)[0]['spacetime_iou'],.5)

    def test_same_footprint_at_different_times_does_not_overlap(self):
        f=np.array([[[1]],[[0]]])
        r=np.array([[[0]],[[2]]])
        value=overlaps([{'event_version_id':'a','event_number':1}],
                       [{'event_version_id':'b','event_number':2}],f,r,np.ones(f.shape,bool),np.ones((1,1)))[0]
        self.assertEqual(value['spacetime_iou'],0.)
        self.assertEqual(value['common_event_time_count'],0)

    def test_empty_common_support_is_unknown_not_perfect_agreement(self):
        a=np.ones((1,1,1),dtype='int32')
        value=overlaps([{'event_version_id':'a','event_number':1}],
                      [{'event_version_id':'b','event_number':1}],a,a,np.zeros(a.shape,bool),np.ones((1,1)))[0]
        self.assertIsNone(value['spacetime_iou'])
        result=match([value],['a'],['b'],.2,.02)
        self.assertEqual(result['selected_pairs'],[])
        self.assertIsNone(result['hits'])

    def test_invalid_scores_duplicate_ids_and_incomplete_matrix_rejected(self):
        for scores in ({('a','b'):float('nan')},{('a','b'):1.1},{('other','b'):.5}):
            with self.assertRaises(ValueError):assign(['a'],['b'],scores,.2)
        with self.assertRaises(ValueError):assign(['a','a'],['b'],{},.2)
        with self.assertRaises(ValueError):assign(['a'],['b'],{},0)
        with self.assertRaises(ValueError):match([],['a'],['b'],.2,.02)

    def test_live_implementation_changes_reject_publication(self):
        from scripts import build_p4_03d_development as builder
        with patch.object(builder,'LOADED',{name:'wrong' for name in builder.CODE}):
            with self.assertRaisesRegex(ValueError,'changed; restart'):builder.publish()


class RealDevelopmentArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project=Path(__file__).resolve().parents[1]
        pointer=cls.project/'outputs/p4_03d_development/latest.json'
        if not pointer.exists():raise unittest.SkipTest('Real development evidence required')
        cls.source=(cls.project/read_json(pointer)['manifest']['path']).parent

    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)/'copied-development'
        shutil.copytree(self.source,self.root)
        self.cycle=read_json(self.root/'summary.json')['cycles'][0]['cycle_id']

    def rewrite(self,name,change):
        path=self.root/name
        value=read_json(path)
        change(value)
        path.write_text(json.dumps(value),encoding='utf-8')
        manifest=read_json(self.root/'manifest.json')
        manifest['files'][name]=digest(path)
        (self.root/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')

    def test_file_corruption_rejected(self):
        from scripts.check_p4_03d_development import check
        (self.root/'summary.json').write_text('{}',encoding='utf-8')
        with self.assertRaises(AssertionError):check(self.root/'manifest.json')

    def test_forged_iou_even_with_updated_file_hash_rejected(self):
        from scripts.check_p4_03d_development import check
        self.rewrite(self.cycle+'/matching.json',lambda d:d['pair_candidates'][0].update(spacetime_iou=.999))
        with self.assertRaises(AssertionError):check(self.root/'manifest.json')

    def test_forged_reference_component_detected_by_independent_graph_check(self):
        from scripts.check_p4_03d_development import check
        self.rewrite(self.cycle+'/reference/objects.json',lambda d:d['nodes'][0].update(cell_count=d['nodes'][0]['cell_count']+1))
        with self.assertRaises((ValueError,AssertionError)):check(self.root/'manifest.json')

    def test_unadmitted_scores_cannot_be_enabled_in_artifact(self):
        from scripts.check_p4_03d_development import check
        self.rewrite(self.cycle+'/matching.json',lambda d:d.update(event_scores_generated=True))
        with self.assertRaises(AssertionError):check(self.root/'manifest.json')

    def test_missing_provenance_reference_rejected_after_manifest_entry_removed(self):
        from scripts.check_p4_03d_development import check
        name=self.cycle+'/reference/input_context.json'
        (self.root/name).unlink()
        manifest=read_json(self.root/'manifest.json')
        manifest['files'].pop(name)
        (self.root/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
        with self.assertRaises((AssertionError,OSError)):check(self.root/'manifest.json')


if __name__=='__main__':unittest.main()

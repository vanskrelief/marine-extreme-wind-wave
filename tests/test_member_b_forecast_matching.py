"""跨轮主匹配、分支与家族测试；人工评分矩阵只用于算法验证。"""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from src.member_b.forecast_adapter import ROOT,read_json
from src.member_b.forecast_matching import assignment,match_pair,build_families,reappearance_candidates
from src.member_b import run_stage3_matching as run


def report(old_ids,new_ids,scores,old_cycle='c0',new_cycle='c1'):
    return {'window':{'old_cycle_id':old_cycle,'new_cycle_id':new_cycle,'status':'comparable'},
            'event_visibility':[{'side':side,'event_version_id':i,'status':'visible'} for side,ids in [('old',old_ids),('new',new_ids)] for i in ids],
            'pairs':[{'old_event_version_id':a,'new_event_version_id':b,'status':'candidate' if (a,b) in scores else 'not_comparable',
                      'score':scores.get((a,b)),'score_components':{},'inherited_quality_flags':{}} for a in old_ids for b in new_ids]}


def events(ids,cycle,storm=None):
    return [{'event_version_id':i,'cycle_id':cycle,'storm_id':storm} for i in ids]


class MatchingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.p=read_json(ROOT/run.CONFIG)

    def matched(self,old,new,scores):
        r=report(old,new,scores);m=match_pair(r,old,new,self.p)
        run.verify_assignment(r,m,old,new,self.p)
        return m

    def test_empty_both_sides(self):
        m=self.matched([],[],{});self.assertEqual(m['edges'],[]);self.assertEqual(m['unmatched'],[])

    def test_empty_one_side(self):
        self.assertEqual(len(self.matched(['a'],[],{})['unmatched']),1)
        self.assertEqual(len(self.matched([],['b'],{})['unmatched']),1)

    def test_below_and_equal_threshold_remain_unmatched(self):
        for score in (.3,.55):
            m=self.matched(['a'],['b'],{('a','b'):score})
            self.assertFalse(any(e['primary'] for e in m['edges']))
            self.assertEqual(len(m['unmatched']),2)

    def test_just_above_threshold_is_reviewed(self):
        m=self.matched(['a'],['b'],{('a','b'):.56})
        self.assertTrue(m['edges'][0]['primary'])
        self.assertTrue(m['edges'][0]['needs_review'])
        self.assertFalse(m['edges'][0]['family_continuation_accepted'])

    def test_global_optimum_not_greedy(self):
        scores={('a','x'):.9,('a','y'):.8,('b','x'):.85,('b','y'):.1}
        m=self.matched(['a','b'],['x','y'],scores)
        self.assertEqual({(e['old_event_version_id'],e['new_event_version_id']) for e in m['edges'] if e['primary']},{('a','y'),('b','x')})

    def test_split_retains_secondary_and_seeds_reviewed_children(self):
        m=self.matched(['a'],['b','c'],{('a','b'):.9,('a','c'):.7})
        self.assertEqual(len(m['edges']),2)
        self.assertTrue(all(e['relation_type']=='split_candidate' and e['needs_review'] for e in m['edges']))
        f=build_families([events(['a'],'0'),events(['b','c'],'1')],[m],'v')
        self.assertEqual(len(f['families']),3)

    def test_merge_does_not_union_previous_families(self):
        m=self.matched(['a','b'],['c'],{('a','c'):.9,('b','c'):.7})
        self.assertTrue(all(e['relation_type']=='merge_candidate' for e in m['edges']))
        f=build_families([events(['a','b'],'0'),events(['c'],'1')],[m],'v')
        self.assertEqual(len(f['families']),3)

    def test_many_to_many_and_close_ties_require_review(self):
        m=self.matched(['a','b'],['x','y'],{('a','x'):.9,('a','y'):.89,('b','x'):.89,('b','y'):.9})
        self.assertTrue(all(e['relation_type']=='split_merge_candidate' for e in m['edges']))
        self.assertTrue(all('close_local_candidate_scores' in e['review_reasons'] for e in m['edges']))
        self.assertTrue(all(e['needs_review'] for e in m['edges']))

    def test_tie_results_invariant_to_input_order(self):
        scores={(a,b):.8 for a in ['a','b'] for b in ['x','y']}
        self.assertEqual(assignment(['a','b'],['x','y'],scores,.55),assignment(['b','a'],['y','x'],scores,.55))

    def test_exhaustive_random_small_matrices(self):
        rng=np.random.default_rng(123)
        for _ in range(30):
            scores={(str(a),str(b)):float(rng.random()) for a in range(4) for b in range(3)}
            _,value=assignment(['0','1','2','3'],['0','1','2'],scores,.55)
            self.assertAlmostEqual(value,run.exhaustive_objective(['0','1','2','3'],['0','1','2'],scores,.55))

    def test_missing_support_and_window_loss_not_disappearance(self):
        r=report(['a'],['b'],{});r['window']['status']='not_comparable'
        m=match_pair(r,['a'],['b'],self.p)
        self.assertTrue(all(u['reason']=='data_or_comparison_unavailable' for u in m['unmatched']))
        r['window']['status']='comparable';r['event_visibility'][0]['status']='outside_common_window'
        m=match_pair(r,['a'],['b'],self.p)
        self.assertEqual(m['unmatched'][0]['reason'],'outside_common_window')
        self.assertFalse(any(u['weather_disappearance_claim'] for u in m['unmatched']))

    def test_reappearance_candidate_never_restores_family(self):
        first=self.matched(['a'],[],{});second=self.matched([],['c'],{})
        rows=reappearance_candidates([report(['a'],['c'],{('a','c'):.9},'0','2')],[first,second],self.p)
        self.assertEqual(len(rows),1);self.assertFalse(rows[0]['family_restored']);self.assertTrue(rows[0]['needs_review'])
        direct=self.matched(['a'],['b'],{('a','b'):.9})
        self.assertEqual(reappearance_candidates([report(['a'],['c'],{('a','c'):.9})],[direct],self.p),[])

    def test_family_chain_stable_seed_with_separate_mapping_versions(self):
        a=self.matched(['a'],['b'],{('a','b'):.9});b=self.matched(['b'],['c'],{('b','c'):.9})
        cycles=[events(['a'],'0'),events(['b'],'1'),events(['c'],'2')]
        first=build_families(cycles,[a,b],'v1');second=build_families(cycles,[a,b],'v2')
        self.assertEqual(len(first['families']),1)
        self.assertEqual(first['families'][0]['forecast_family_id'],second['families'][0]['forecast_family_id'])
        self.assertEqual(first['families'][0]['seed_event_version_id'],'a')

    def test_unknown_bridge_cannot_merge_conflicting_storms(self):
        a=self.matched(['a'],['b'],{('a','b'):.9});b=self.matched(['b'],['c'],{('b','c'):.9})
        f=build_families([events(['a'],'0','A'),events(['b'],'1'),events(['c'],'2','B')],[a,b],'v')
        self.assertEqual(len(f['families']),2)
        self.assertIn('family_storm_conflict',b['edges'][0]['review_reasons'])
        self.assertEqual(len(b['review_queue']),1)

    def test_invalid_scores_and_duplicate_matrix_rejected(self):
        with self.assertRaises(ValueError):assignment(['a'],['b'],{('a','b'):float('nan')},.55)
        r=report(['a'],['b'],{('a','b'):.9});r['pairs'].append(copy.deepcopy(r['pairs'][0]))
        with self.assertRaises(ValueError):match_pair(r,['a'],['b'],self.p)

    def test_failure_does_not_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'latest.json';path.write_text('old')
            fake=(None,None,None,None,None,None,{'fake':'identity'})
            with patch.object(run,'load_inputs',return_value=fake),patch.object(run,'calculate',side_effect=ValueError('injected')):
                with self.assertRaises(ValueError):run.publish(tmp)
            self.assertEqual(path.read_text(),'old')

    def test_real_four_cycle_family_and_anchor(self):
        r=run.calculate(run.load_inputs())
        self.assertEqual(r['summary']['primary_matches'],3)
        self.assertEqual(r['summary']['family_count'],1)
        self.assertEqual(r['summary']['event_count'],4)
        self.assertEqual(r['review_queue'],[])
        self.assertTrue(r['validation']['step5_anchor_unchanged'])
        self.assertTrue(all(x['assignment']['objective_exhaustively_verified'] for x in r['validation']['pair_checks'].values() if 'assignment' in x))


if __name__=='__main__':unittest.main()

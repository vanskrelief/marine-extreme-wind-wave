"""空间覆盖层须与被审计三组同版，事件身份和有向连续性不得继承旧标签。"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import xarray as xr

from src.member_d.p4_spatial_association_v1 import (
    ARMS, CASES, POLICY, SCHEMA, _associate_arm, canonical_id, collect_refs, digest, encoded, event_identity,
    original_mapping, policy_source_refs, ref, validate_audited_input, validate_controlled_arms, verify_release,
)


def masks(values, mapping):
    values=np.asarray(values,dtype='int32')
    times=pd.date_range('2024-09-01',periods=values.shape[0],freq='3h')
    return xr.Dataset({'event_number':(('valid_time','latitude','longitude'),values)},
        coords={'valid_time':times,'latitude':np.arange(values.shape[1])*.5+25,
                'longitude':np.arange(values.shape[2])*.5+125},
        attrs={'event_number_mapping':json.dumps(mapping)})


class SpatialAssociationTests(unittest.TestCase):
    def policy_fixture(self, root):
        proof_dir=root/'decision';proof_dir.mkdir()
        (proof_dir/'source.csv').write_bytes(b'frozen development input')
        development={'schema_version':'p4-01-development-method-comparison-v1',
                     'source_refs':[ref(root,proof_dir/'source.csv')]}
        (proof_dir/'development.json').write_bytes(encoded(development))
        # This is a historical contextual pointer, not this diagnostic's current input.
        audit={'audit_schema_version':'p4-01-source-audit-v1',
               'active_source':{'path':'old-active-pointer.json','sha256':'historical'}}
        (proof_dir/'audit.json').write_bytes(encoded(audit))
        decision={'schema_version':'p4-01-method-decision-v1','status':'frozen','frozen_utc':'2026-10-21T13:27:07Z',
                  'default_method':'bounded_interpolation','maximum_source_gap_hours':6,
                  'development_report':ref(root,proof_dir/'development.json'),
                  'independent_audit':ref(root,proof_dir/'audit.json')}
        (proof_dir/'decision.json').write_bytes(encoded(decision))
        policy={'default_method':'bounded_interpolation','max_source_gap_hours':6,
                'development_decision':ref(root,proof_dir/'decision.json')}
        (root/POLICY).parent.mkdir(parents=True,exist_ok=True)
        (root/POLICY).write_bytes(encoded(policy))
        return ref(root,root/POLICY)

    def test_policy_decision_and_real_proofs_are_bound_without_reinterpreting_historical_pointer(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.policy_fixture(root)
            with patch('src.member_d.p4_spatial_association_v1.POLICY_SHA256',source['sha256']):
                _,refs=policy_source_refs(root,source)
                paths={r['path'] for r in refs}
                self.assertEqual(paths,{POLICY,'decision/decision.json','decision/development.json',
                                        'decision/audit.json','decision/source.csv'})
                for omitted in ('decision/decision.json','decision/development.json','decision/audit.json','decision/source.csv'):
                    with self.subTest(omitted=omitted),self.assertRaisesRegex(ValueError,'omitted P4-01 decision/proof'):
                        policy_source_refs(root,source,{r['path']:r for r in refs if r['path']!=omitted})
                (root/'decision/audit.json').write_bytes(b'changed proof')
                with self.assertRaisesRegex(ValueError,'source changed'):
                    policy_source_refs(root,source)

    def test_release_reader_rejects_deleted_decision_reference_before_reading_any_arm(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.policy_fixture(root)
            with patch('src.member_d.p4_spatial_association_v1.POLICY_SHA256',source['sha256']):
                _,refs=policy_source_refs(root,source)
                refs=[r for r in refs if r['path']!='decision/decision.json']
                for name in ('controlled.json','audit.json'):(root/name).write_bytes(b'{}')
                refs += [ref(root,root/'controlled.json'),ref(root,root/'audit.json')]
                identity={'policy_ref':source,'controlled_manifest_ref':ref(root,root/'controlled.json'),
                          'independent_audit_ref':ref(root,root/'audit.json'),'source_refs':refs,'implementation_sha256':{}}
                folder=root/'release';folder.mkdir()
                (folder/'diagnostic.json').write_bytes(b'{}')
                manifest={'schema_version':SCHEMA,'status':'complete','identity':identity,
                          'run_id':canonical_id(identity),'files':{'diagnostic.json':digest(folder/'diagnostic.json')}}
                (folder/'manifest.json').write_bytes(encoded(manifest))
                with self.assertRaisesRegex(ValueError,'omitted P4-01 decision/proof'):
                    verify_release(folder/'manifest.json',root=root)

    def six_arm_fixture(self):
        report={'case_results':[]};document={'case_results':[]}
        for case_id,count in zip(CASES,(5,3)):
            rc={'case_id':case_id,'arms':{}};dc={'case_id':case_id,'base_case_id':case_id,'arms':{}}
            for name in ARMS:
                n=count+(name=='C');manifest_ref={'path':case_id+'/'+name+'/manifest.json','sha256':case_id+name}
                sources=[case_id+f'-C{i+1:03d}' for i in range(n)]
                rc['arms'][name]={'manifest_ref':manifest_ref,'source_run_id':case_id+name,
                                  'event_record_count':n,'events':[{'event_id':s} for s in sources]}
                ids=[event_identity(manifest_ref['sha256'],s) for s in sources]
                dc['arms'][name]={'base_case_id':case_id,'arm':name,'source_run_manifest_ref':manifest_ref,
                    'source_run_id':case_id+name,'source_event_mapping':[{'event_id':i,'source_event_id':s,
                        'human_reference_transferred':False} for i,s in zip(ids,sources)],
                    'result':{'events':[{'event_id':i} for i in ids]},'candidate_registry_complete':False,
                    'human_reference_transferred':False,'physical_causal_attribution':False}
            report['case_results'].append(rc);document['case_results'].append(dc)
        return document,report

    def test_six_actual_controlled_arms_and_all_26_event_identities_cannot_be_substituted(self):
        document,report=self.six_arm_fixture()
        self.assertEqual(validate_controlled_arms(document,report),26)
        variants=[]
        crossed=deepcopy(document)
        crossed['case_results'][0]['arms']['B']['source_run_manifest_ref']=deepcopy(document['case_results'][1]['arms']['B']['source_run_manifest_ref'])
        variants.append(crossed)
        swapped=deepcopy(document)
        swapped['case_results'][0]['arms']['B']['source_run_manifest_ref']=deepcopy(document['case_results'][0]['arms']['C']['source_run_manifest_ref'])
        variants.append(swapped)
        for action in ('missing','duplicate','extra_result','human_transfer'):
            bad=deepcopy(document);arm=bad['case_results'][0]['arms']['C']
            if action=='missing':arm['source_event_mapping'].pop()
            if action=='duplicate':arm['source_event_mapping'][-1]=deepcopy(arm['source_event_mapping'][0])
            if action=='extra_result':arm['result']['events'].append({'event_id':'outside-control'})
            if action=='human_transfer':arm['source_event_mapping'][0]['human_reference_transferred']=True
            variants.append(bad)
        for bad in variants:
            with self.assertRaisesRegex(ValueError,'not the audited|inventory differs|scope differs|inherited human'):
                validate_controlled_arms(bad,report)

    def test_run_manifest_is_part_of_event_identity(self):
        self.assertEqual(event_identity('a'*64,'C001'),event_identity('a'*64,'C001'))
        self.assertNotEqual(event_identity('a'*64,'C001'),event_identity('b'*64,'C001'))
        self.assertNotEqual(event_identity('a'*64,'C001'),event_identity('a'*64,'C002'))

    def test_mapping_is_direct_many_to_many_with_unmatched_and_new(self):
        old=masks([[[1,1,2,2,3,0]]],{'1':'old-1','2':'old-2','3':'old-3'})
        new=masks([[[1,2,2,2,0,3]]],{'1':'new-1','2':'new-2','3':'new-3'})
        r=original_mapping(old,new)
        self.assertEqual(r['rows'][0]['matched_source_event_ids'],['new-1','new-2'])
        self.assertEqual(r['unmatched_original_source_event_ids'],['old-3'])
        self.assertEqual(r['source_event_ids_without_original_overlap'],['new-3'])
        merged=[p['original_source_event_id'] for p in r['pairs'] if p['source_event_id']=='new-2']
        self.assertEqual(merged,['old-1','old-2'])
        self.assertEqual(sum(p['shared_cell_times'] for p in r['pairs']),4)

    def test_mapping_rejects_empty_or_ghost_family(self):
        a=masks([[[1]]],{'1':'one'})
        b=masks([[[1]]],{'1':'one','2':'ghost'})
        with self.assertRaisesRegex(ValueError,'mask identity'):
            original_mapping(a,b)

    def audited_inputs(self):
        identity={'source_refs':[]}
        manifest={'schema_version':'p4-spatial-controlled-diagnostic-v1.0','status':'complete',
                  'identity':identity,'run_id':canonical_id(identity)}
        report={'case_results':[{'case_id':c,'role':'development','arms':dict.fromkeys(ARMS,{})} for c in CASES],
                'human_reference_transferred':False,'independent_scoring_enabled':False}
        mref={'path':'m.json','sha256':'a'*64};rref={'path':'r.json','sha256':'b'*64}
        audit={'status':'passed','schema_version':'p4-independent-spatial-controls-audit-v1.0',
               'manifest_ref':mref,'report_ref':rref}
        audit['audit_run_id']=canonical_id(audit)
        return manifest,report,audit,mref,rref

    def test_audited_input_binds_exact_manifest_report_and_six_arms(self):
        args=self.audited_inputs();validate_audited_input(*args)
        for mode in ('failed','wrong_manifest','missing_case','missing_arm','human_transfer'):
            manifest,report,audit,mref,rref=deepcopy(args)
            if mode=='failed':audit['status']='failed'
            if mode=='wrong_manifest':audit['manifest_ref']={**audit['manifest_ref'],'sha256':'c'*64}
            if mode=='missing_case':report['case_results'].pop()
            if mode=='missing_arm':report['case_results'][0]['arms'].pop('C')
            if mode=='human_transfer':report['human_reference_transferred']=True
            audit.pop('audit_run_id');audit['audit_run_id']=canonical_id(audit)
            with self.subTest(mode=mode),self.assertRaises(ValueError):
                validate_audited_input(manifest,report,audit,mref,rref)

    def test_reference_collection_rejects_mixed_source_versions(self):
        with self.assertRaisesRegex(ValueError,'mixed'):
            collect_refs([{'path':'source','sha256':'a'*64},{'source_path':'source','source_sha256':'b'*64}])

    def associate(self, folder, *, edges):
        source='BEBINCA202413-C001'
        ds=masks(np.ones((3,2,2),dtype=int),{'1':source})
        ds['component_id']=(('valid_time','latitude','longitude'),
                            np.broadcast_to(np.arange(1,4)[:,None,None],(3,2,2)))
        nodes=[{'node_id':i+1,'t':i,'event_id':source,'time_utc':pd.Timestamp(t).isoformat()+'Z'}
               for i,t in enumerate(ds.valid_time.values)]
        (folder/'region').mkdir()
        pd.DataFrame(nodes).to_csv(folder/'region/nodes.csv',index=False)
        pd.DataFrame(edges,columns=['source','target']).to_csv(folder/'region/edges.csv',index=False)
        run={'folder':folder,'manifest':{'run_id':'new-run'},'masks':ds,'events':[{'event_id':source}]}
        mapping={'pairs':[{'original_source_event_id':'old-C002','source_event_id':source,'shared_cell_times':12}]}
        alignment=[{'valid_time_utc':n['time_utc'],'status':'exact','point':{'latitude':25.25,'longitude':125.25}} for n in nodes]
        tracks=[{'storm_id':'202413','track_id':'test-track','alignment':alignment}]
        return _associate_arm(folder,'BEBINCA202413','C',run,{'path':'manifest.json','sha256':'a'*64},
            mapping,{'old-C002':['WWF-old']},{'version':'typhoon-association-v2.0','radius_km':800,
            'minimum_area_fraction':.5,'minimum_consecutive_nodes':3,'max_source_gap_hours':6},
            {'diagnostics':[]},tracks)

    def test_actual_directed_graph_support_is_six_hours_and_manual_not_inherited(self):
        with tempfile.TemporaryDirectory() as tmp:
            arm=self.associate(Path(tmp),edges=[(1,2),(2,3)])
        self.assertEqual(arm['result']['events'][0]['supported_storm_ids'],['202413'])
        self.assertEqual(arm['result']['links'][0]['support_duration_hours'],6)
        self.assertFalse(arm['candidate_registry_complete'])
        self.assertFalse(arm['human_reference_transferred'])
        self.assertEqual(arm['source_event_mapping'][0]['original_catalog_ids'],['WWF-old'])

    def test_three_nearby_times_without_directed_edges_do_not_support(self):
        with tempfile.TemporaryDirectory() as tmp:
            arm=self.associate(Path(tmp),edges=[])
        self.assertEqual(arm['result']['events'][0]['supported_storm_ids'],[])
        self.assertEqual(arm['result']['links'][0]['max_associated_path_nodes'],1)


if __name__=='__main__':unittest.main()

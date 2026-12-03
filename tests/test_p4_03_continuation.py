import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.advance_p4_03 import advance, guard


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        target = Path(self.tmp.name)/'reference.nc'
        target.with_name('download_status.json').write_text(json.dumps({'status':'verified','sha256':'abc'}))
        self.records = [{'target':target,'request_id':'wind'}]

    def test_unchanged_verified_inputs_do_not_rebuild_or_rescore(self):
        with patch('scripts.advance_p4_03.download.step',return_value={'verified':1}), \
             patch('scripts.advance_p4_03.pairing.publish',return_value={'run_id':'pair','ready_cycles':['c']}) as pairs, \
             patch('scripts.advance_p4_03.scoring.publish',return_value={'status':'published'}) as scores:
            first = advance(None,self.records,False,{}, {})
            second = advance(None,self.records,False,{}, {**first,'error':'old failure','error_type':'ValueError'})
            self.assertEqual(first['completed_signature'],second['completed_signature'])
            self.assertEqual((pairs.call_count,scores.call_count),(1,1))
            self.assertNotIn('error',second)
            self.assertNotIn('error_type',second)

    def test_failed_scoring_does_not_mark_new_signature_complete(self):
        previous = {'completed_signature':'old'}
        with patch('scripts.advance_p4_03.download.step',return_value={'verified':1}), \
             patch('scripts.advance_p4_03.pairing.publish',return_value={'run_id':'pair','ready_cycles':['c']}), \
             patch('scripts.advance_p4_03.scoring.publish',side_effect=ValueError('validation failed')):
            with self.assertRaises(ValueError):
                advance(None,self.records,False,{},previous)
        self.assertEqual(previous,{'completed_signature':'old'})

    def test_reference_failure_and_changed_code_stop_continuation(self):
        with patch('scripts.advance_p4_03.download.step',return_value={'blocked':1}), \
             patch('scripts.advance_p4_03.pairing.publish') as pairs:
            result = advance(None,self.records,False,{}, {})
            self.assertEqual(result['status'],'reference_requires_attention')
            pairs.assert_not_called()
            self.assertNotIn('completed_signature',result)
        with patch('scripts.advance_p4_03.digest',return_value='new'):
            with self.assertRaisesRegex(ValueError,'restart'):
                guard({'implementation.py':'old'})


if __name__ == '__main__':
    unittest.main()

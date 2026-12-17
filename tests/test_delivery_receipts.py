import io
import json
import os
import unittest
import zipfile
from datetime import date
from unittest.mock import patch

from metrics_lib.core import StructureError
from reports.run import previous_delivery


class DeliveryGuard(unittest.TestCase):
    def previous(self, receipt=None, *, status='completed', started=True, attempt='1'):
        archive=io.BytesIO()
        if receipt is not None:
            with zipfile.ZipFile(archive,'w') as z:
                z.writestr('report-result.json',json.dumps({'date':'2026-12-16','errors':[],**receipt}))
        def api(path):
            if '/workflows/' in path:
                assert 'created=' in path
                return json.dumps({'total_count':2,'workflow_runs':[
                    {'id':2,'status':'in_progress'},
                    {'id':1,'status':status,'conclusion':'cancelled'},
                ]}).encode()
            if path.endswith('/1/artifacts'):
                return json.dumps({'artifacts':[] if receipt is None else [
                    {'name':'delivery-receipt-1','id':10,'expired':False}
                ]}).encode()
            if path.endswith('/1/jobs'):
                return json.dumps({'jobs':[{'steps':[{
                    'name':'Assemble complete reports','started_at':'now' if started else None,
                    'conclusion':'cancelled' if started else 'skipped',
                }]}]}).encode()
            if path.endswith('/10/zip'):return archive.getvalue()
            raise AssertionError(path)
        with patch.dict(os.environ,{'GITHUB_RUN_ID':'2','GITHUB_RUN_ATTEMPT':attempt}):
            return previous_delivery(date(2026,12,16),api)

    def test_completed_and_partial(self):
        self.assertEqual(self.previous({'accepted':['ПиС5','Р141']}),{'ПиС5','Р141'})
        self.assertEqual(self.previous({'accepted':['ПиС5']}),{'ПиС5'})

    def test_pending_or_unrecorded_send_blocks(self):
        with self.assertRaises(StructureError):
            self.previous({'accepted':['ПиС5'],'pending':'Р141'})
        with self.assertRaises(StructureError):
            self.previous()
        with self.assertRaises(StructureError):
            self.previous({'accepted':['ПиС5'],'errors':[{'stage':'Р141 — отправка'}]})

    def test_prior_notice_failure_does_not_repeat_deliveries(self):
        self.assertEqual(self.previous({'accepted':['ПиС5','Р141'],'errors':[
            {'stage':'Р141 — отправка'}]}),{'ПиС5','Р141'})

    def test_queue_and_cancel_before_send_do_not_block(self):
        self.assertEqual(self.previous(status='queued'),set())
        self.assertEqual(self.previous(started=False),set())

    def test_same_run_rerun_is_not_safe(self):
        with self.assertRaises(StructureError):
            self.previous(attempt='2')

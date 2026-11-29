import json
import sqlite3
import time
import unittest
from flask import Flask, g
import interop_monitor

class TestInteropMonitor(unittest.TestCase):
    def test_safe_trace_and_persistence(self):
        app=Flask(__name__)
        conn=sqlite3.connect(':memory:')
        conn.row_factory=sqlite3.Row
        interop_monitor.install(conn)
        # Keep the test connection open when the flush wrapper closes it.
        class Connection:
            def __getattr__(self,k): return getattr(conn,k)
            def close(self): pass
        with app.test_request_context('/api/v1/bookings/PRIVATE-BOOKING/checkout',headers={'X-Trace-ID':'secret-not-a-uuid'}):
            g.request_id='local-request'
            interop_monitor.begin()
            interop_monitor.record('out','hotel','hold',201,time.monotonic(),
                body={'quantity':1,'offerId':'SECRET-OFFER','customer':{'name':'Private Name','phone':'PRIVATE-PHONE'},'externalRef':'PRIVATE-REF'},
                data={'holdId':'PRIVATE-HOLD','reservationState':'awaiting_payment','paymentState':'unpaid','totalPrice':100,'voucher':{'code':'PRIVATE-VOUCHER'}})
            interop_monitor.flush(lambda: Connection())
        d=interop_monitor.snapshot(conn)
        self.assertEqual(d['counts'],{'success':1})
        t=d['traces'][0]
        self.assertEqual(t['request_summary']['quantity'],1)
        self.assertEqual(t['response_summary']['reservationState'],'awaiting_payment')
        self.assertEqual(t['response_summary']['totalPrice'],100)
        for s in ('PRIVATE-','Private Name','SECRET-OFFER','secret-not-a-uuid'):
            self.assertNotIn(s,json.dumps(d))
        conn.close()

    def test_operation_allowlist(self):
        self.assertEqual(interop_monitor.operation('POST','/holds/H-1/confirm'),'confirm')
        self.assertIsNone(interop_monitor.operation('GET','/anything'))

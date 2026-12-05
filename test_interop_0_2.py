"""Contract 0.2 provider tests for Wisata Jogja. Run: python -m unittest test_interop_0_2 -v"""
import os, tempfile, unittest, uuid, sqlite3
from datetime import date, timedelta

_tmp = tempfile.mkdtemp()
os.environ['DB_PATH'] = os.path.join(_tmp, 'wisata_interop_test.db')
os.environ['PARTNER_KEYS'] = 'hotel:hotel-test-key-0123456789abcdef,transport:transport-test-key-0123456789'
os.environ['INTEROP_OFFER_SIGNING_KEY'] = 'x' * 40
os.environ['SECRET_KEY'] = 'test-secret'
import app as wisata  # noqa: E402

wisata.app.config['TESTING'] = True
C = wisata.app.test_client()
H = {'Authorization': 'Bearer hotel-test-key-0123456789abcdef'}
T = {'Authorization': 'Bearer transport-test-key-0123456789'}
P = '/api/v1/interop'
DAY = (date.today() + timedelta(days=10)).isoformat()


def key(): return uuid.uuid4().hex


def offers(h=H, **q):
    q.setdefault('startDate', DAY)
    return C.get(P + '/offers', query_string=q, headers=h)


def hold(offer, ref=None, k=None, h=H, **over):
    body = {'offerId': offer['offerId'], 'externalRef': ref or 'JT-' + uuid.uuid4().hex[:10], 'consent': True,
            'customer': {'name': 'Dummy QA', 'email': 'qa@example.test', 'phone': '081234567890'}}
    body.update(over)
    return C.post(P + '/holds', json=body, headers={**h, 'Idempotency-Key': k or key()})


def act(hid, verb, h=H, k=None):
    return C.post(f'{P}/holds/{hid}/{verb}', headers={**h, 'Idempotency-Key': k or key()})


class Wisata02(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp()
        cls.db_path = os.path.join(cls._tmp, 'wisata_interop_test.db')
        os.environ['DB_PATH'] = cls.db_path
        os.environ['PARTNER_KEYS'] = 'hotel:hotel-test-key-0123456789abcdef,transport:transport-test-key-0123456789'
        os.environ['INTEROP_OFFER_SIGNING_KEY'] = 'x' * 40
        os.environ['SECRET_KEY'] = 'test-secret'
        wisata.DB = cls.db_path
        wisata.init()
        wisata.app.config['TESTING'] = True

    @classmethod
    def tearDownClass(cls):
        os.environ.pop('DB_PATH', None)
        os.environ.pop('INTEROP_OFFER_SIGNING_KEY', None)
        os.environ.pop('INTEROP_DURABLE_STORAGE', None)
        wisata.DB = 'wisata.db'
        wisata.init()
        try:
            import shutil
            shutil.rmtree(cls._tmp, ignore_errors=True)
        except Exception:
            pass

    def first(self, **q):
        r = offers(**q)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertTrue(r.json['offers'])
        return r.json['offers'][0]

    def rows(self, hid):
        c = sqlite3.connect(os.environ['DB_PATH']); c.row_factory = sqlite3.Row
        try: return c.execute('SELECT * FROM bookings WHERE code=?', (hid,)).fetchone()
        finally: c.close()

    def test_offers_bulk_stock_matches_authoritative_sold_and_hold_release(self):
        initial = offers(limit=20)
        self.assertEqual(initial.status_code, 200)
        items = initial.json['offers']
        self.assertTrue(items)
        with wisata.app.app_context():
            for item in items:
                d = wisata.db().execute('SELECT daily_quota FROM destinations WHERE id=?',
                                        (int(item['resourceId']),)).fetchone()
                self.assertEqual(item['remaining'], d[0] - wisata.sold(int(item['resourceId']), DAY))
        item = items[0]
        region = item['regionId']
        held = hold(item)
        self.assertEqual(held.status_code, 201)
        hid = held.json['holdId']
        try:
            def remaining():
                r = offers(regionId=region, limit=100)
                self.assertEqual(r.status_code, 200)
                self.assertTrue(all(x['regionId'] == region for x in r.json['offers']))
                return next((x['remaining'] for x in r.json['offers']
                             if x['resourceId'] == item['resourceId']), 0)
            self.assertEqual(remaining(), item['remaining'] - 1)
            self.assertEqual(act(hid, 'release').status_code, 200)
            self.assertEqual(remaining(), item['remaining'])
        finally:
            act(hid, 'release')

    def test_offer_fields_the_itinerary_client_requires(self):
        """Contract 0.2: description, imageUrl (absolute https or null), regionId, attributes, generatedAt."""
        data = offers().get_json()
        self.assertIn('generatedAt', data)
        self.assertTrue(data['offers'])
        for o in data['offers']:
            for k in ('regionId', 'description', 'imageUrl', 'attributes'):
                self.assertIn(k, o)
            self.assertIsInstance(o['description'], str)
            self.assertTrue(o['imageUrl'] is None or o['imageUrl'].startswith('https://'), o['imageUrl'])

    def test_canonical_monitor_http_permissions_csv_and_cancellation(self):
        from unittest.mock import patch
        secret='monitor-read-only-'+key()
        correlation='STY-HB-'+key()[:16]
        auth={'Authorization':'Bearer '+secret}
        rate_window=patch.dict(wisata._partner_reqs,{},clear=True)
        rate_window.start();self.addCleanup(rate_window.stop)
        with patch.dict(os.environ,{'INTEROP_LOG_READ_TOKEN':secret,'INTEROP_CANCEL_ENABLED':'true'}):
            o=self.first()
            h=hold(o,ref=correlation+'-L1').json
            self.assertEqual(act(h['holdId'],'confirm').status_code,200)
            cancel=C.post(P+'/holds/'+h['holdId']+'/cancel',headers={**H,'Idempotency-Key':key()},json={'reason':'customer_request','refund':{'method':'simulated','reference':'REF-'+key()}})
            self.assertEqual(cancel.status_code,200,cancel.get_data(as_text=True))
            self.assertEqual(C.get(P+'/log',headers=H).status_code,403)
            result=C.get(P+'/log',query_string={'correlationId':correlation,'limit':1},headers=auth)
            self.assertEqual(result.status_code,200,result.get_data(as_text=True))
            self.assertTrue(result.json['hasMore'])
            self.assertEqual(result.json['logs'][0]['correlation_id'],correlation)
            full=C.get(P+'/log',query_string={'correlationId':correlation},headers=auth).json
            self.assertTrue(any(x['operation']=='CANCEL' and x['after_json']['refundAmount']==0 for x in full['logs']))
            self.assertNotIn('qa@example.test',str(full))
            csv=C.get(P+'/log',query_string={'correlationId':correlation},headers={**auth,'Accept':'text/csv'})
            self.assertEqual(csv.status_code,200)
            self.assertIn('log_id,correlation_id',csv.get_data(as_text=True))
            self.assertEqual(C.get(P+'/log?limit=1001',headers=auth).status_code,400)
        with patch.dict(os.environ,{'INTEROP_LOG_READ_TOKEN':H['Authorization'][7:]}):
            self.assertEqual(C.get(P+'/log',headers=H).status_code,403)

    def test_01_auth_and_capabilities(self):
        self.assertEqual(C.get(P + '/capabilities').status_code, 401)
        self.assertEqual(C.get(P + '/capabilities', headers={'Authorization': 'Bearer nope'}).status_code, 401)
        r = C.get(P + '/capabilities', headers=H)
        self.assertEqual(r.status_code, 200)
        j = r.json
        self.assertEqual((j['contract'], j['provider'], j['holds'], j['holdTtlMinutes']), ('0.2.0', 'wisata', True, 15))
        self.assertEqual(j['entityTypes'], ['tourist_attraction'])
        self.assertIn('email', j['requiredCustomerFields'])
        self.assertIs(j['durableStorage'], False)  # the test DB lives in /tmp: capabilities must not overclaim
        # Negative test: flag set to true but storage is ephemeral in /tmp -> must stay False (fail-closed)
        os.environ['INTEROP_DURABLE_STORAGE'] = 'true'
        try:
            self.assertIs(C.get(P + '/capabilities', headers=H).json['durableStorage'], False)
        finally:
            del os.environ['INTEROP_DURABLE_STORAGE']

        # Probe test: Turso configured and probe succeeds -> durableStorage is True
        from unittest.mock import patch
        with patch('db_turso.is_turso_configured', return_value=True), \
             patch('db_turso.is_durable', return_value=True):
            self.assertIs(C.get(P + '/capabilities', headers=H).json['durableStorage'], True)

        # Fail-closed test: Turso configured but probe fails -> durableStorage is False
        with patch('db_turso.is_turso_configured', return_value=True), \
             patch('db_turso.is_durable', return_value=False):
            self.assertIs(C.get(P + '/capabilities', headers=H).json['durableStorage'], False)

    def test_canonical_event_capability_requires_durability_and_distinct_reader(self):
        from unittest.mock import patch
        reader = 'fixture-event-reader-only-0123456789'
        with patch.dict(os.environ, {'BOOKING_EVENT_CANONICAL_ENABLED':'true',
                                     'BOOKING_EVENT_FEED_KEYS':'hotel:'+reader}):
            self.assertFalse(C.get(P+'/capabilities', headers=H).json.get('bookingEvents',False))
            with patch('db_turso.is_turso_configured', return_value=True), patch('db_turso.is_durable', return_value=True):
                caps = C.get(P+'/capabilities', headers=H).json
                self.assertEqual(caps['contract'],'0.2.0')
                self.assertIs(caps['bookingEvents'],True)
                self.assertEqual(C.get(P+'/booking-events',headers=H).status_code,401)
                self.assertEqual(C.get(P+'/capabilities',headers={'Authorization':'Bearer '+reader}).status_code,401)
                self.assertEqual(C.get(P+'/booking-events',headers={'Authorization':'Bearer '+reader}).status_code,200)
                for bad in ('', 'hotel:'+H['Authorization'][7:], 'hotel:'+reader+',transport:'+reader):
                    with patch.dict(os.environ, {'BOOKING_EVENT_FEED_KEYS':bad}):
                        self.assertFalse(C.get(P+'/capabilities',headers=H).json.get('bookingEvents',False))
                with patch.dict(os.environ, {'BOOKING_EVENT_CANONICAL_ENABLED':'false'}):
                    self.assertFalse(C.get(P+'/capabilities',headers=H).json.get('bookingEvents',False))

    def test_02_offers_shape_filters_and_region_form(self):
        o = self.first(regionId='diy:kabupaten-sleman', quantity=2, limit=3)
        self.assertEqual((o['provider'], o['entityType'], o['priceUnit'], o['regionId']), ('wisata', 'tourist_attraction', 'ticket', 'diy:kabupaten-sleman'))
        self.assertEqual(o['totalPrice'], o['price'] * 2)
        self.assertEqual(o['period']['startDate'], DAY)
        self.assertIsNone(o['location']['lat'])
        self.assertLessEqual(len(offers(regionId='kabupaten-sleman', limit=3).json['offers']), 3)
        self.assertEqual(offers(regionId='diy:mars').status_code, 400)
        self.assertEqual(offers(startDate='2001-01-01').status_code, 400)
        self.assertEqual(offers(quantity=0).status_code, 400)

    def test_03_hold_is_idempotent_and_conflicts(self):
        o, k, ref = self.first(), key(), 'JT-' + uuid.uuid4().hex[:8]
        a = hold(o, ref=ref, k=k)
        self.assertEqual(a.status_code, 201, a.get_data(as_text=True))
        self.assertEqual((a.json['reservationState'], a.json['paymentState']), ('awaiting_payment', 'unpaid'))
        self.assertTrue(a.json['expiresAt'].endswith('Z'))
        b = hold(o, ref=ref, k=k)
        self.assertEqual((b.status_code, b.json['holdId']), (200, a.json['holdId']))
        self.assertEqual(hold(o, ref=ref, k=k, customer={'name': 'Other', 'email': 'o@example.test'}).json['code'], 'IDEMPOTENCY_CONFLICT')
        self.assertEqual(hold(o, ref=ref, k=key()).status_code, 409)  # same externalRef, new key
        act(a.json['holdId'], 'release')

    def test_04_validation_codes(self):
        o = self.first()
        self.assertEqual(hold(o, consent=False).json['code'], 'CONSENT_REQUIRED')
        self.assertEqual(hold(o, ref='x' * 65).json['code'], 'INVALID_HOLD')
        self.assertEqual(hold(o, extra=1).json['code'], 'BAD_JSON')
        self.assertEqual(hold(o, customer={'name': 'A', 'email': 'bad'}).json['code'], 'INVALID_CUSTOMER')
        self.assertEqual(hold(o, customer={'name': 'Ok Name', 'phone': '0812345678901'}).json['code'], 'INVALID_CUSTOMER')  # email required
        r = hold({'offerId': o['offerId'][:-1] + ('0' if o['offerId'][-1] != '0' else '1')})
        self.assertEqual((r.status_code, r.json['code']), (422, 'INVALID_OFFER'))
        self.assertEqual(hold(o, h=T).json['code'], 'INVALID_OFFER')  # offer is bound to the partner that asked for it
        self.assertEqual(C.post(P + '/holds', json={}, headers=H).json['code'], 'IDEMPOTENCY_REQUIRED')
        self.assertEqual(hold(o, quantity=5).json['code'], 'INVALID_OFFER')

    def test_05_hold_counts_against_quota_and_release_returns_it(self):
        conn = sqlite3.connect(os.environ['DB_PATH'])
        orig_quota = conn.execute('SELECT daily_quota FROM destinations WHERE id=(SELECT MIN(id) FROM destinations)').fetchone()[0]
        conn.execute('UPDATE destinations SET daily_quota=1 WHERE id=(SELECT MIN(id) FROM destinations)'); conn.commit(); conn.close()
        try:
            first_id = str(sqlite3.connect(os.environ['DB_PATH']).execute('SELECT MIN(id) FROM destinations').fetchone()[0])
            o = next(x for x in offers(limit=100).json['offers'] if x['resourceId'] == first_id)
            a = hold(o)
            self.assertEqual(a.status_code, 201)
            self.assertNotIn(first_id, [x['resourceId'] for x in offers(limit=100).json['offers']])  # held ticket is out of stock
            self.assertEqual(hold(o, h=H).json['code'], 'NOT_AVAILABLE')
            self.assertEqual(act(a.json['holdId'], 'release').json['reservationState'], 'cancelled')
            self.assertIn(first_id, [x['resourceId'] for x in offers(limit=100).json['offers']])  # stock is back
            row = self.rows(a.json['holdId'])
            self.assertEqual((row['name'], row['email'], row['phone']), ('', '', ''))  # no PII kept for a released hold
            self.assertEqual(act(a.json['holdId'], 'release').status_code, 200)  # release is idempotent
        finally:
            conn = sqlite3.connect(os.environ['DB_PATH'])
            conn.execute('UPDATE destinations SET daily_quota=? WHERE id=(SELECT MIN(id) FROM destinations)', (orig_quota,))
            conn.commit(); conn.close()

    def test_05b_thirty_concurrent_holds_for_last_ticket(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from unittest.mock import patch
        day=(date.today()+timedelta(days=60)).isoformat()
        with sqlite3.connect(os.environ['DB_PATH']) as conn:
            resource,quota=conn.execute('SELECT id,daily_quota FROM destinations ORDER BY id LIMIT 1').fetchone()
            conn.execute('UPDATE destinations SET daily_quota=1 WHERE id=?',(resource,))
        try:
            with patch.dict(wisata._partner_reqs,{},clear=True):
                offer=next(o for o in offers(startDate=day,limit=100).json['offers'] if o['resourceId']==str(resource))
                self.assertEqual(offer['remaining'],1)
                barrier=Barrier(30,timeout=20)
                def attempt(n):
                    body={'offerId':offer['offerId'],'externalRef':'RACE-'+uuid.uuid4().hex,
                          'consent':True,'customer':{'name':'Fixture QA','email':'qa@example.test'}}
                    barrier.wait()
                    with wisata.app.test_client() as client:
                        reply=client.post(P+'/holds',json=body,headers={**H,'Idempotency-Key':key()})
                        return reply.status_code,reply.json
                with ThreadPoolExecutor(max_workers=30) as pool:
                    replies=list(pool.map(attempt,range(30)))
                winners=[data for status,data in replies if status==201]
                self.assertEqual(len(winners),1,replies)
                self.assertEqual(sum(status==409 and data['code']=='NOT_AVAILABLE' for status,data in replies),29)
                self.assertNotIn(str(resource),[o['resourceId'] for o in offers(startDate=day,limit=100).json['offers']])
                self.assertEqual(act(winners[0]['holdId'],'release').status_code,200)
                self.assertIn(str(resource),[o['resourceId'] for o in offers(startDate=day,limit=100).json['offers']])
        finally:
            with sqlite3.connect(os.environ['DB_PATH']) as conn:
                conn.execute('UPDATE destinations SET daily_quota=? WHERE id=?',(quota,resource))

    def test_05c_direct_booking_and_partner_hold_share_last_ticket(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from unittest.mock import patch
        day=(date.today()+timedelta(days=75)).isoformat()
        email='race-'+uuid.uuid4().hex+'@example.test'
        C.post('/api/auth/register',json={'name':'Fixture QA','email':email,'password':'fixture-pass-123'})
        user=C.post('/api/auth/login',json={'email':email,'password':'fixture-pass-123'}).json['token']
        with sqlite3.connect(os.environ['DB_PATH']) as conn:
            resource,quota=conn.execute('SELECT id,daily_quota FROM destinations ORDER BY id LIMIT 1').fetchone()
            conn.execute('UPDATE destinations SET daily_quota=1 WHERE id=?',(resource,))
        try:
            with patch.dict(wisata._partner_reqs,{},clear=True), patch('webhooks.emit_event'):
                offer=next(o for o in offers(startDate=day,limit=100).json['offers'] if o['resourceId']==str(resource))
                barrier=Barrier(2,timeout=10)
                def attempt(direct):
                    barrier.wait()
                    with wisata.app.test_client() as client:
                        if direct:
                            res=client.post('/api/v1/bookings',json={'destination_id':resource,'visit_date':day,'qty':1,'name':'Fixture QA','email':email},headers={'Authorization':'Bearer '+user})
                        else:
                            res=client.post(P+'/holds',json={'offerId':offer['offerId'],'externalRef':'MIXED-'+uuid.uuid4().hex,'consent':True,'customer':{'name':'Fixture QA','email':email}},headers={**H,'Idempotency-Key':key()})
                        return res.status_code,res.json
                with ThreadPoolExecutor(max_workers=2) as pool:
                    replies=list(pool.map(attempt,(True,False)))
                self.assertEqual(sorted(status for status,data in replies),[201,409],replies)
                self.assertNotIn(str(resource),[o['resourceId'] for o in offers(startDate=day,limit=100).json['offers']])
                with sqlite3.connect(os.environ['DB_PATH']) as conn:
                    self.assertEqual(conn.execute("SELECT SUM(qty) FROM bookings WHERE destination_id=? AND visit_date=? AND status='PENDING'",(resource,day)).fetchone()[0],1)
                if replies[0][0]==201:
                    self.assertEqual(C.post('/api/v1/bookings/'+replies[0][1]['code']+'/cancel',headers={'Authorization':'Bearer '+user}).status_code,200)
                else:
                    self.assertEqual(act(replies[1][1]['holdId'],'release').status_code,200)
                self.assertIn(str(resource),[o['resourceId'] for o in offers(startDate=day,limit=100).json['offers']])
        finally:
            with sqlite3.connect(os.environ['DB_PATH']) as conn:
                conn.execute('UPDATE destinations SET daily_quota=? WHERE id=?',(quota,resource))

    def test_06b_simulated_payment_on_confirm(self):
        self.assertTrue(C.get(P + '/capabilities', headers=H).json['paymentSupported'])
        o = offers().json['offers'][0]
        h = hold(o).json; hid = h['holdId']
        pay = {'payment': {'method': 'simulated', 'reference': 'PAY-' + key()[:10], 'amount': h['totalPrice']}}

        def confirm(body=None, k=None):
            return C.post(f'{P}/holds/{hid}/confirm', json=body, headers={**H, 'Idempotency-Key': k or key()})

        for bad in ({'payment': {**pay['payment'], 'amount': h['totalPrice'] + 1}}, {'payment': {**pay['payment'], 'method': 'card'}},
                    {'payment': {'method': 'simulated', 'reference': pay['payment']['reference']}}, {'extra': 1}):
            r = confirm(bad)
            self.assertEqual((r.status_code, r.json['code']), (400, 'INVALID_PAYMENT'))
        self.assertEqual(C.get(f'{P}/holds/{hid}', headers=H).json['reservationState'], 'awaiting_payment')
        k = key(); first = confirm(pay, k)
        self.assertEqual(first.status_code, 200)
        self.assertEqual((first.json['reservationState'], first.json['paymentState']), ('reserved', 'paid'))
        self.assertEqual(first.json['payment']['reference'], pay['payment']['reference'])
        self.assertTrue(first.json['payment']['paidAt']); self.assertTrue(first.json['voucher']['code'])
        self.assertEqual(confirm(pay, k).json, first.json)
        clash = confirm({'payment': {**pay['payment'], 'reference': 'PAY-other0001'}}, k)
        self.assertEqual((clash.status_code, clash.json['code']), (409, 'IDEMPOTENCY_CONFLICT'))
        self.assertEqual(confirm(None).json['payment']['reference'], pay['payment']['reference'])
        self.assertEqual(C.get(f'{P}/holds/{hid}', headers=H).json['payment']['reference'], pay['payment']['reference'])

    def test_06c_confirm_without_payment_still_paid_and_has_no_payment_object(self):
        o = offers().json['offers'][0]
        hid = hold(o).json['holdId']; k = key()
        c = C.post(f'{P}/holds/{hid}/confirm', headers={**H, 'Idempotency-Key': k})
        self.assertEqual((c.status_code, c.json['paymentState']), (200, 'paid'))
        self.assertNotIn('payment', c.json)

    def test_pm_cancel_paid_refund_and_idempotency(self):
        from unittest.mock import patch
        # Isolate this test's rate window without changing production limits.
        rate_window=patch.dict(wisata._partner_reqs,{},clear=True)
        rate_window.start(); self.addCleanup(rate_window.stop)
        body={'reason':'customer_request','refund':{'method':'simulated','reference':'REF-'+key()}}
        for days,pct in ((10,100),(1,50)):
            with self.subTest(days=days), patch.dict(os.environ,{'INTEROP_CANCEL_ENABLED':'true'}):
                visit=(date.today()+timedelta(days=days)).isoformat()
                o=next(x for x in offers(startDate=visit,limit=100).json['offers'] if x['totalPrice']>=2)
                h=hold(o).json; hid=h['holdId']
                route=f'{P}/holds/{hid}/cancel'
                idem=key(); headers={**H,'Idempotency-Key':idem}
                self.assertEqual(C.post(route,json=body,headers=headers).json['code'],'CANCEL_NOT_ALLOWED')
                pay={'payment':{'method':'simulated','reference':'PAY-'+key(),'amount':h['totalPrice']}}
                paid=C.post(f'{P}/holds/{hid}/confirm',json=pay,headers={**H,'Idempotency-Key':key()})
                self.assertEqual(paid.status_code,200)
                self.assertTrue(paid.json['payment']['paidAt'])
                self.assertEqual(C.post(route,json=body,headers={**T,'Idempotency-Key':key()}).status_code,404)
                before=next((x['remaining'] for x in offers(startDate=visit,limit=100).json['offers'] if x['resourceId']==o['resourceId']),0)
                r=C.post(route,json=body,headers=headers)
                self.assertEqual(r.status_code,200,r.get_data(as_text=True))
                amount=h['totalPrice']*pct//100
                expected={'reservationState':'cancelled','paymentState':'refunded' if pct==100 else 'partially_refunded','refundAmount':amount}
                self.assertEqual(r.json,expected)
                self.assertEqual(self.rows(hid)['refund_amount'],amount)
                after=next(x['remaining'] for x in offers(startDate=visit,limit=100).json['offers'] if x['resourceId']==o['resourceId'])
                self.assertEqual(after,before+h['quantity'])
                snapshot=C.get(f'{P}/holds/{hid}',headers=H).json
                self.assertEqual(snapshot['paymentState'],expected['paymentState'])
                self.assertEqual(snapshot['refundAmount'],amount)
                self.assertEqual(snapshot['payment'],paid.json['payment'])
                self.assertNotIn('voucher',snapshot)
                self.assertEqual(C.post(route,json=body,headers=headers).json,expected)
                changed={**body,'refund':{**body['refund'],'reference':'REF-other'}}
                self.assertEqual(C.post(route,json=changed,headers=headers).json['code'],'IDEMPOTENCY_CONFLICT')
                self.assertEqual(C.post(route,json=body,headers={**H,'Idempotency-Key':key()}).json['code'],'CANCEL_NOT_ALLOWED')
                self.assertEqual(act(hid,'confirm').status_code,409)
                with patch.dict(os.environ,{'INTEROP_CANCEL_ENABLED':'false'}):
                    self.assertEqual(C.post(route,json=body,headers=headers).json,expected)
                    self.assertFalse(C.get(P+'/capabilities',headers=H).json.get('cancelSupported',False))

    def test_pm_cancel_disabled_and_legacy_no_payment(self):
        from unittest.mock import patch
        # Isolate this test's rate window without changing production limits.
        rate_window=patch.dict(wisata._partner_reqs,{},clear=True)
        rate_window.start(); self.addCleanup(rate_window.stop)
        o=self.first()
        h=hold(o).json; hid=h['holdId']
        confirmed=act(hid,'confirm')
        self.assertEqual(confirmed.status_code,200)
        self.assertEqual(confirmed.json['paymentState'],'paid')  # unchanged 0.2 wire
        self.assertNotIn('payment',confirmed.json)
        self.assertEqual(act(hid,'release').json['code'],'ALREADY_CONFIRMED')
        body={'reason':'customer_request','refund':{'method':'simulated','reference':'REF-'+key()}}
        route=f'{P}/holds/{hid}/cancel'
        headers={**H,'Idempotency-Key':key()}
        with patch.dict(os.environ,{'INTEROP_CANCEL_ENABLED':'false'}):
            self.assertEqual(C.post(route,json=body,headers=headers).status_code,503)
        self.assertEqual(self.rows(hid)['status'],'PAID')
        before=next((x['remaining'] for x in offers(limit=100).json['offers'] if x['resourceId']==o['resourceId']),0)
        expected={'reservationState':'cancelled','paymentState':'not_applicable','refundAmount':0}
        with patch.dict(os.environ,{'INTEROP_CANCEL_ENABLED':'true'}):
            before_cancel=C.get(f'{P}/holds/{hid}',headers=H).json
            self.assertEqual(before_cancel['paymentState'],'not_applicable')
            self.assertNotIn('payment',before_cancel)
            response=C.post(route,json=body,headers=headers)
            self.assertEqual(response.status_code,200,response.get_data(as_text=True))
            self.assertEqual(response.json,expected)
            self.assertEqual(C.post(route,json=body,headers=headers).json,expected)
            self.assertEqual(C.post(route,json=body,headers={**H,'Idempotency-Key':key()}).json['code'],'CANCEL_NOT_ALLOWED')
        result=C.get(f'{P}/holds/{hid}',headers=H).json
        self.assertEqual((result['reservationState'],result['paymentState']),('cancelled','not_applicable'))
        self.assertEqual(result['refundAmount'],0)
        self.assertNotIn('payment',result)
        self.assertNotIn('voucher',result)
        after=next(x['remaining'] for x in offers(limit=100).json['offers'] if x['resourceId']==o['resourceId'])
        self.assertEqual(after,before+h['quantity'])
        self.assertEqual(self.rows(hid)['status'],'CANCELLED')
        self.assertEqual(self.rows(hid)['refund_amount'],0)

    def test_06_confirm_release_after_confirm_and_ownership(self):
        o = self.first(); hid = hold(o).json['holdId']
        self.assertEqual(C.get(f'{P}/holds/{hid}', headers=T).status_code, 404)  # another partner cannot read it
        self.assertEqual(act(hid, 'confirm', h=T).status_code, 404)
        c = act(hid, 'confirm')
        self.assertEqual(c.status_code, 200, c.get_data(as_text=True))
        self.assertEqual((c.json['reservationState'], c.json['paymentState']), ('reserved', 'paid'))
        self.assertTrue(c.json['simulation']); self.assertEqual(c.json['voucher']['code'], hid)
        self.assertEqual(act(hid, 'confirm').json['voucher']['code'], hid)  # confirm twice = same answer
        r = act(hid, 'release')
        self.assertEqual((r.status_code, r.json['code']), (409, 'ALREADY_CONFIRMED'))
        self.assertEqual(C.get(f'{P}/holds/{hid}', headers=H).json['reservationState'], 'reserved')
        self.assertEqual(self.rows(hid)['email'], 'qa@example.test')  # the owner keeps the ticket record

    def test_07_expiry_is_computed_on_read(self):
        o = self.first(); hid = hold(o).json['holdId']
        conn = sqlite3.connect(os.environ['DB_PATH'])
        conn.execute("UPDATE bookings SET expires_at='2000-01-01T00:00:00' WHERE code=?", (hid,)); conn.commit(); conn.close()
        self.assertEqual(C.get(f'{P}/holds/{hid}', headers=H).json['reservationState'], 'expired')
        c = act(hid, 'confirm'); self.assertEqual((c.status_code, c.json['code']), (409, 'HOLD_EXPIRED'))
        self.assertEqual(self.rows(hid)['email'], '')
        o2 = self.first(); h2 = hold(o2).json['holdId']; act(h2, 'release')
        c2 = act(h2, 'confirm'); self.assertEqual((c2.status_code, c2.json['code']), (409, 'HOLD_RELEASED'))

    def test_08_legacy_routes_are_untouched(self):
        self.assertEqual(C.get('/api/v1/health').status_code, 200)
        self.assertEqual(C.get('/api/v1/destinations').status_code, 200)

    def test_09_partner_booking_qty_validation(self):
        # Non-numeric or boolean qty must return 400 (not 500)
        body = {
            'destination_id': 1, 'visit_date': DAY, 'qty': 'non-integer',
            'external_ref': 'LEGACY-' + uuid.uuid4().hex[:8],
            'customer': {'name': 'Budi', 'email': 'budi@example.test', 'phone': '08123456789'}
        }
        r = C.post('/api/v1/partner/bookings', json=body, headers=H)
        self.assertEqual(r.status_code, 400)
        body['qty'] = True
        r = C.post('/api/v1/partner/bookings', json=body, headers=H)
        self.assertEqual(r.status_code, 400)
        body['qty'] = -1
        r = C.post('/api/v1/partner/bookings', json=body, headers=H)
        self.assertEqual(r.status_code, 400)

    def test_10_partner_booking_request_fingerprint_idempotency(self):
        ref = 'LEGACY-' + uuid.uuid4().hex[:8]
        idem = 'IDEM-' + uuid.uuid4().hex[:8]
        body = {
            'destination_id': 1, 'visit_date': DAY, 'qty': 1,
            'external_ref': ref,
            'customer': {'name': 'Budi', 'email': 'budi@example.test', 'phone': '08123456789'}
        }
        r1 = C.post('/api/v1/partner/bookings', json=body, headers={**H, 'Idempotency-Key': idem})
        self.assertEqual(r1.status_code, 201)
        # Replay same payload and key -> 200 OK same booking
        r2 = C.post('/api/v1/partner/bookings', json=body, headers={**H, 'Idempotency-Key': idem})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json['code'], r1.json['code'])
        # Replay same key but different payload -> 409 Conflict
        body_diff = {**body, 'qty': 2}
        r3 = C.post('/api/v1/partner/bookings', json=body_diff, headers={**H, 'Idempotency-Key': idem})
        self.assertEqual(r3.status_code, 409)

    def test_11_admin_default_credentials_hardened_in_prod(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {'VERCEL': '1'}):
            import app as w
            prev_is_vercel = w.IS_VERCEL
            w.IS_VERCEL = True
            try:
                # In production, default admin token 'admin123' must be rejected
                r = C.post('/api/v1/destinations', headers={'X-Admin-Token': 'admin123'}, json={'name': 'test'})
                self.assertEqual(r.status_code, 403)
            finally:
                w.IS_VERCEL = prev_is_vercel

    @classmethod
    def tearDownClass(cls):
        if 'DB_PATH' in os.environ:
            del os.environ['DB_PATH']
        wisata.DB = 'wisata.db'
        wisata.init()


if __name__ == '__main__':
    unittest.main()



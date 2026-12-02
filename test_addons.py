"""Wisata add-on checkout: one basket, one simulated payment. Run: python -m unittest test_addons -v"""
import os, sqlite3, tempfile, unittest, uuid
from datetime import date, datetime, timedelta, timezone
from unittest import mock

os.environ.setdefault('DB_PATH', os.path.join(tempfile.mkdtemp(), 'wisata_addons_import.db'))
os.environ.setdefault('SECRET_KEY', 'test-secret')
ADDON_ENV = {'ADDON_ENABLED': 'true', 'ADDON_HOTEL_URL': 'https://hotel.invalid', 'ADDON_HOTEL_TOKEN': 'h' * 30,
             'ADDON_TRANSPORT_URL': 'https://trans.invalid', 'ADDON_TRANSPORT_TOKEN': 't' * 30}
import app as wisata  # noqa: E402
import addons  # noqa: E402
import basket_checkout

wisata.app.config['TESTING'] = True
C = wisata.app.test_client()
VISIT = (date.today() + timedelta(days=14)).isoformat()


class Fake:
    """Two fake providers speaking Contract 0.2 (hold / confirm with simulated payment / release / GET)."""
    def __init__(self):
        self.calls, self.holds, self.keys = [], {}, {}
        self.hold_fail = {}      # provider -> (status, code) | 'timeout'
        self.confirm_fail = {}   # provider -> (status, code) | 'timeout' | 'unrecorded'
        self.price = {'hotel': 900000, 'transport': 300000}
        self.no_payment = set()
        self.contract = '0.2.0'

    def http(self, method, url, headers, body, timeout):
        provider = 'hotel' if 'hotel.invalid' in url else 'transport'
        path = url.split('/api/v1/interop')[1]
        key = headers.get('Idempotency-Key')
        self.calls.append((provider, method, path.split('?')[0], key, body))
        assert headers['Authorization'].startswith('Bearer ')
        ent = 'lodging' if provider == 'hotel' else 'vehicle_rental'
        if path == '/capabilities':
            return 200, {'contract': self.contract, 'provider': provider, 'holds': True, 'durableStorage': True, 'holdTtlMinutes': 15,
                         'entityTypes': [ent], 'paymentSupported': provider not in self.no_payment, 'paymentMode': 'simulated' if provider not in self.no_payment else 'none'}
        if path.startswith('/offers'):
            return 200, {'provider': provider, 'generatedAt': '2026-01-01T00:00:00Z', 'offers': [
                {'offerId': 'off-' + provider, 'provider': provider, 'regionId': 'diy:kabupaten-sleman', 'available': True, 'remaining': 3,
                 'totalPrice': self.price[provider], 'name': 'X', 'description': '', 'imageUrl': None, 'period': {}}]}
        if path == '/holds' and method == 'POST':
            f = self.hold_fail.get(provider)
            if f == 'timeout': raise OSError('timeout')
            if f: return f[0], {'code': f[1]}
            if key in self.keys: return 201, self.keys[key]
            h = {'holdId': f'{provider[:1].upper()}H-{len(self.holds)+1}', 'offerId': body['offerId'], 'reservationState': 'awaiting_payment',
                 'paymentState': 'unpaid', 'totalPrice': self.price[provider], 'externalRef': body['externalRef'], 'provider': provider, 'expiresAt': (datetime.now(timezone.utc)+timedelta(minutes=15)).isoformat()}
            self.holds[h['holdId']] = h
            self.keys[key] = h
            return 201, h
        hid = path.split('/')[2] if path.startswith('/holds/') else None
        h = self.holds.get(hid)
        if not h: return 404, {'code': 'NOT_FOUND'}
        if method == 'GET': return 200, h
        if path.endswith('/release'):
            if h['reservationState'] == 'reserved': return 409, {'code': 'ALREADY_CONFIRMED'}
            h['reservationState'] = 'cancelled'
            return 200, {'holdId': hid, 'reservationState': 'cancelled'}
        if path.endswith('/confirm'):
            f = self.confirm_fail.get(provider)
            if f == 'timeout': raise OSError('timeout')
            if isinstance(f, tuple): return f[0], {'code': f[1]}
            pay = (body or {}).get('payment')
            if pay and pay['amount'] != h['totalPrice']: return 400, {'code': 'INVALID_PAYMENT'}
            h['reservationState'] = 'reserved'
            h['voucher'] = {'code': 'V-' + hid, 'note': 'x'}
            if pay and f != 'unrecorded':
                h['paymentState'] = 'paid'; h['payment'] = {'method': 'simulated', 'reference': pay['reference'], 'amount':pay['amount']+(1 if f=='wrong_amount' else 0)}
            return 200, dict(h)
        return 404, {'code': 'NOT_FOUND'}


class AddonCheckout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Own database and env so the suite also runs after the other suites in one process (unittest discover).
        cls._old_db = wisata.DB
        cls.db_path = os.path.join(tempfile.mkdtemp(), 'wisata_addons_test.db')
        wisata.DB = cls.db_path
        cls._old_env = {k: os.environ.get(k) for k in ADDON_ENV}
        os.environ.update(ADDON_ENV)
        wisata.init()
        r = C.post('/api/auth/register', json={'name': 'Add On', 'email': 'addon@example.test', 'password': 'password123'})
        cls.auth = {'Authorization': 'Bearer ' + (r.get_json() or {}).get('token', '')}
        con = sqlite3.connect(cls.db_path)
        cls.dest = con.execute("SELECT id FROM destinations WHERE region='kabupaten-sleman' LIMIT 1").fetchone()[0]
        con.close()

    @classmethod
    def tearDownClass(cls):
        wisata.DB = cls._old_db
        for k, v in cls._old_env.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v

    def setUp(self):
        self.fake = Fake()
        self._orig = addons._http
        addons._http = self.fake.http

    def tearDown(self):
        addons._http = self._orig

    def booking(self):
        r = C.post('/api/v1/bookings', json={'destination_id': self.dest, 'visit_date': VISIT, 'qty': 1}, headers=self.auth)
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        return r.get_json()['code']

    def checkout(self, code, providers=('hotel', 'transport'), **over):
        body = {'payment': {'method': 'qris'}, 'consent': True, 'customer': {'phone': '081234567890'},
                'addons': [{'provider': p, 'offerId': 'off-' + p, 'expectedTotalPrice': self.fake.price[p]} for p in providers]}
        body.update(over)
        return C.post(f'/api/v1/bookings/{code}/checkout', json=body, headers=self.auth)

    def status(self, code):
        return C.get(f'/api/v1/bookings/{code}', headers=self.auth).get_json()['status']

    def test_partner_contract_rollout(self):
        for provider in ('hotel', 'transport'):
            for version in ('0.2.0', '0.3.0'):
                with self.subTest(provider=provider, version=version):
                    self.fake.contract = version
                    self.assertTrue(addons.check_ready(provider))
                    self.fake.no_payment.add(provider)
                    self.assertFalse(addons.check_ready(provider))
                    self.fake.no_payment.remove(provider)
            self.fake.contract = '0.4.0'
            with self.assertRaises(addons.Rejected) as rejection:
                addons.check_ready(provider)
            self.assertEqual(rejection.exception.code, 'NOT_READY')

    def test_primary_payment_failure_rolls_back_both_receipts_and_releases(self):
        code=self.booking()
        c=sqlite3.connect(self.db_path)
        c.execute("""CREATE TRIGGER qa_reject_paid AFTER UPDATE OF payment_state ON basket_orders
            WHEN NEW.payment_state='paid' BEGIN SELECT RAISE(ABORT,'fixture failure'); END""")
        c.commit();c.close()
        try:
            out=self.checkout(code)
            self.assertEqual(out.status_code,409,out.get_data(as_text=True))
            self.assertEqual(out.json['status'],'REVIEW_REQUIRED')
            self.assertEqual(out.json['order']['paymentState'],'unpaid')
            self.assertTrue(all(i['state']=='RELEASED' for i in out.json['addons']))
            self.assertFalse(any(x[2].endswith('/confirm') for x in self.fake.calls))
            self.assertEqual(self.status(code),'PENDING')
            c=sqlite3.connect(self.db_path)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM basket_recovery WHERE booking_code=?',(code,)).fetchone()[0],0)
            c.close()
        finally:
            c=sqlite3.connect(self.db_path);c.execute('DROP TRIGGER IF EXISTS qa_reject_paid');c.commit();c.close()


    def test_staging_e46_disabled_and_local_or_production_rejected(self):
        code=self.booking()
        with mock.patch.dict(os.environ,{'WISATA_STAGING_E46_ENABLED':'true',
                'WISATA_STAGING_ONLY':'true','BOOKING_EVENT_SCOPE':'staging',
                'VERCEL_ENV':'production','WISATA_STAGING_E46_RUN_TAG':'123'}):
            con=sqlite3.connect(self.db_path)
            try:
                for host in ('jogjawisata-service.vercel.app','jogjawisata-interop-staging.vercel.app'):
                    with wisata.app.test_request_context('/api/v1/bookings/'+code+'/checkout',base_url='https://'+host,method='POST'):
                        self.assertFalse(basket_checkout.staging_e46_fixture(con,code,'E4'))
                        self.assertFalse(basket_checkout.staging_e46_fixture(con,code,'E6'))
            finally:con.close()

    def test_controlled_e4_rollback_after_primary_write_releases_real_model_hold(self):
        code=self.booking()
        with mock.patch.object(basket_checkout,'staging_e46_fixture',side_effect=lambda conn,code,scenario: scenario=='E4'):
            r=self.checkout(code,providers=('hotel',))
        self.assertEqual(r.status_code,409,r.get_data(as_text=True))
        self.assertEqual(r.json['status'],'REVIEW_REQUIRED')
        self.assertEqual(r.json['order']['paymentState'],'unpaid')
        self.assertEqual(r.json['addons'][0]['state'],'RELEASED')
        self.assertEqual(self.status(code),'PENDING')
        con=sqlite3.connect(self.db_path)
        try:
            self.assertEqual(con.execute('SELECT paid_at,payment_reference FROM bookings WHERE code=?',(code,)).fetchone(),(None,None))
        finally:con.close()
        self.assertFalse(any(c[2].endswith('/confirm') for c in self.fake.calls))

    def test_01_one_basket_one_payment_paid_vouchers(self):
        code = self.booking()
        r = self.checkout(code)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        j = r.get_json()
        self.assertEqual(j['status'], 'CONFIRMED')
        self.assertEqual(self.status(code), 'PAID')
        refs = {c[4]['payment']['reference'] for c in self.fake.calls if c[2].endswith('/confirm')}
        self.assertEqual(len(refs), 1, 'one payment reference for the whole basket')
        self.assertTrue(all(a['state'] == 'CONFIRMED' and a['paymentState'] == 'paid' and a['voucher'] for a in j['addons']))
        # holds come before the payment: every hold call precedes every confirm call
        order = [c[2].split('/')[-1] if c[2] != '/holds' else 'hold' for c in self.fake.calls if c[1] == 'POST']
        self.assertEqual(order, ['hold', 'hold', 'confirm', 'confirm'])

    def test_canonical_correlation_and_keys_replay_without_new_payment(self):
        code=self.booking()
        with mock.patch.dict(os.environ,{'INTEROP_CORRELATION_ENABLED':'true'}):
            first=self.checkout(code)
        self.assertEqual(first.status_code,200,first.get_data(as_text=True))
        data=first.json
        correlation='WIS-'+code
        self.assertEqual(data['order']['correlationId'],correlation)
        self.assertEqual(data['order']['paymentReference'],'PAY-'+correlation)
        holds=[x for x in self.fake.calls if x[2]=='/holds']
        self.assertEqual([x[4]['externalRef'] for x in holds],[correlation+'-L1',correlation+'-L2'])
        self.assertEqual([x[3] for x in holds],[correlation+'-L1-HOLD',correlation+'-L2-HOLD'])
        self.assertEqual([x[3] for x in self.fake.calls if x[2].endswith('/confirm')],[correlation+'-L1-CONF',correlation+'-L2-CONF'])
        count=len(self.fake.calls)
        with mock.patch.dict(os.environ,{'INTEROP_CORRELATION_ENABLED':'false'}):
            replay=self.checkout(code)
        self.assertEqual(replay.json['order'],data['order'])
        self.assertEqual(len(self.fake.calls),count)

    def test_02_replay_sends_nothing(self):
        code = self.booking()
        self.checkout(code)
        n = len(self.fake.calls)
        r = self.checkout(code)
        self.assertEqual(r.get_json()['status'], 'CONFIRMED')
        self.assertEqual(len(self.fake.calls), n)

    def test_03_definite_hold_refusal_requires_review_without_payment(self):
        self.fake.hold_fail['transport'] = (409, 'NOT_AVAILABLE')
        code = self.booking()
        r=self.checkout(code)
        self.assertEqual(r.status_code,409)
        j=r.get_json()
        self.assertEqual(j['status'],'REVIEW_REQUIRED')
        self.assertEqual(self.status(code),'PENDING')
        self.assertEqual(j['order']['paymentState'],'unpaid')
        self.assertEqual({a['provider']:a['state'] for a in j['addons']},{'hotel':'RELEASED','transport':'HOLD_FAILED'})
        self.assertFalse([c for c in self.fake.calls if c[2].endswith('/confirm')])
        self.assertEqual(C.post(f'/api/v1/bookings/{code}/pay',json={'method':'qris'},headers=self.auth).status_code,409)
        self.assertEqual(C.post(f'/api/v1/bookings/{code}/cancel',headers=self.auth).status_code,200)

    def test_review_retry_preserves_history_and_requires_explicit_consent(self):
        with mock.patch.dict(os.environ,{'BASKET_REVIEW_RETRY_ENABLED':'true','INTEROP_CORRELATION_ENABLED':'true'}):
            self.fake.hold_fail['transport']=(409,'NOT_AVAILABLE')
            code=self.booking()
            first=self.checkout(code)
            self.assertEqual(first.status_code,409)
            review=first.json['order']['reviewToken']
            count=len(self.fake.calls)
            self.assertEqual(self.checkout(code,providers=('hotel',),retryFrom=review).status_code,400)
            self.assertEqual(len(self.fake.calls),count)
            updated=self.checkout(code,providers=('hotel',),retryFrom=review,reviewConsent=True)
            self.assertEqual(updated.status_code,200,updated.get_data(as_text=True))
            self.assertEqual(updated.json['status'],'CONFIRMED')
            self.assertEqual(updated.json['order']['correlationId'],'WIS-'+code+'-R2')
            self.assertEqual(len(updated.json['addons']),1)
            count=len(self.fake.calls)
            replay=self.checkout(code,providers=('hotel',),retryFrom=review,reviewConsent=True)
            self.assertEqual(replay.json['order'],updated.json['order'])
            self.assertEqual(len(self.fake.calls),count)
            self.assertEqual(self.checkout(code,providers=(),retryFrom=review,reviewConsent=True).status_code,409)
            c=sqlite3.connect(self.db_path)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM basket_review_history WHERE booking_code=?',(code,)).fetchone()[0],1)
            c.close()

    def test_review_primary_only_and_unknown_cannot_restart(self):
        with mock.patch.dict(os.environ,{'BASKET_REVIEW_RETRY_ENABLED':'true','INTEROP_CORRELATION_ENABLED':'true'}):
            self.fake.hold_fail['hotel']=(409,'NOT_AVAILABLE')
            code=self.booking()
            review=self.checkout(code,providers=('hotel',)).json['order']['reviewToken']
            final=self.checkout(code,providers=(),retryFrom=review,reviewConsent=True)
            self.assertEqual(final.status_code,200,final.get_data(as_text=True))
            self.assertEqual(final.json['status'],'CONFIRMED')
            self.assertEqual(final.json['addons'],[])
            self.assertEqual(final.json['order']['totalPrice'],final.json['order']['ticketTotal'])
            self.fake.hold_fail['hotel']='timeout'
            unknown=self.booking()
            out=self.checkout(unknown,providers=('hotel',))
            self.assertEqual(out.status_code,503)
            self.assertNotIn('reviewToken',out.json['order'])
            count=len(self.fake.calls)
            self.assertEqual(self.checkout(unknown,providers=(),retryFrom='PAY-WIS-'+unknown,reviewConsent=True).status_code,409)
            self.assertEqual(len(self.fake.calls),count)

    def test_04_unknown_hold_pays_nothing_and_releases_the_rest(self):
        self.fake.hold_fail['transport']='timeout'
        code=self.booking()
        r=self.checkout(code)
        self.assertEqual(r.status_code,503)
        self.assertEqual(self.status(code),'PENDING')
        self.assertTrue(all(h['reservationState']=='cancelled' for h in self.fake.holds.values()))
        self.assertFalse([c for c in self.fake.calls if c[2].endswith('/confirm')])
        count=len(self.fake.calls)
        self.fake.hold_fail.clear()
        self.assertEqual(self.checkout(code).status_code,503)
        self.assertEqual(len(self.fake.calls),count)
        self.assertEqual(C.post(f'/api/v1/bookings/{code}/cancel',headers=self.auth).status_code,409)

    def test_05_wrong_price_releases_and_requires_review(self):
        code=self.booking()
        r=self.checkout(code,providers=('transport',),addons=[{'provider':'transport','offerId':'off-transport','expectedTotalPrice':1}])
        self.assertEqual(r.status_code,409)
        j=r.get_json()
        self.assertEqual(j['status'],'REVIEW_REQUIRED')
        self.assertEqual(j['addons'][0]['errorCode'],'OFFER_CHANGED')
        self.assertEqual(self.status(code),'PENDING')

    def test_06_payment_failure_releases_every_hold(self):
        from unittest import mock
        code = self.booking()
        # The ticket payment fails AFTER both add-ons are held (e.g. the booking window ran out in between).
        with mock.patch.object(basket_checkout, '_pay', return_value=False):
            r = self.checkout(code)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(len(self.fake.holds), 2)
        self.assertTrue(all(h['reservationState'] == 'cancelled' for h in self.fake.holds.values()))
        self.assertFalse([c for c in self.fake.calls if c[2].endswith('/confirm')])
        self.assertEqual(self.status(code), 'PENDING')

    def test_06a_release_requires_authoritative_terminal_proof(self):
        from unittest import mock
        self.fake.hold_fail['transport']=(409,'NOT_AVAILABLE')
        original=self.fake.http
        def forged(method,url,headers,body,timeout):
            status,data=original(method,url,headers,body,timeout)
            if method=='GET' and '/holds/' in url and data and data.get('reservationState')=='cancelled':
                return status,{**data,'externalRef':'wrong-basket'}
            return status,data
        code=self.booking()
        with mock.patch.object(addons,'_http',side_effect=forged):
            out=self.checkout(code)
        self.assertEqual(out.status_code,503)
        self.assertEqual(out.json['status'],'UNKNOWN_BEFORE_PAYMENT')
        hotel=next(x for x in out.json['addons'] if x['provider']=='hotel')
        self.assertEqual(hotel['state'],'RELEASE_UNKNOWN')
        self.assertEqual(self.status(code),'PENDING')
        base=f'/api/v1/bookings/{code}'
        self.assertEqual(C.post(base+'/cancel',headers=self.auth).status_code,409)
        count=len(self.fake.calls)
        proof=C.post(base+'/addons/reconcile',headers=self.auth)
        self.assertEqual(proof.json['status'],'REVIEW_REQUIRED')
        self.assertTrue(all(x[1]=='GET' for x in self.fake.calls[count:]))
        self.assertEqual(C.post(base+'/cancel',headers=self.auth).status_code,200)

    def test_06b_expired_ticket_makes_no_provider_call(self):
        code = self.booking()
        con = sqlite3.connect(self.db_path)
        con.execute("UPDATE bookings SET expires_at='2000-01-01T00:00:00' WHERE code=?", (code,)); con.commit(); con.close()
        r = self.checkout(code)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.fake.calls, [])

    def test_07_confirm_refused_without_terminal_proof_remains_unknown_never_cancelled(self):
        self.fake.confirm_fail['transport'] = (409, 'HOLD_EXPIRED')
        code = self.booking()
        j = self.checkout(code).get_json()
        self.assertEqual(j['status'], 'UNKNOWN')
        self.assertEqual(self.status(code), 'PAID')
        self.assertFalse([c for c in self.fake.calls if c[2].endswith('/release') and c[0] == 'hotel'], 'confirmed hotel is not released')

    def test_07b_first_failed_confirmation_does_not_abandon_other_paid_hold(self):
        self.fake.confirm_fail['hotel']='timeout'
        code=self.booking()
        j=self.checkout(code).json
        self.assertEqual(j['status'],'UNKNOWN')
        self.assertEqual(j['orderStatus'],'pending_confirmation')
        self.assertEqual(next(x for x in j['addons'] if x['provider']=='hotel')['state'],'CONFIRM_UNKNOWN')
        self.assertEqual(next(x for x in j['addons'] if x['provider']=='transport')['state'],'CONFIRMED')
        self.assertEqual(len([x for x in self.fake.calls if x[2].endswith('/confirm')]),2)

    def test_wrong_receipt_amount_never_confirms_or_refunds_without_proof(self):
        code=self.booking()
        self.fake.confirm_fail['hotel']='wrong_amount'
        r=self.checkout(code)
        self.assertEqual(r.status_code,200,r.get_data(as_text=True))
        j=r.json
        self.assertEqual(j['status'],'UNKNOWN')
        h=next(x for x in j['addons'] if x['provider']=='hotel')
        self.assertEqual(h['state'],'CONFIRM_UNKNOWN')
        self.assertFalse(h.get('voucher'))
        self.assertFalse(h.get('refundEligible'))
        self.assertEqual(next(x for x in j['addons'] if x['provider']=='transport')['state'],'CONFIRMED')

    def test_08_unrecorded_payment_is_not_trusted(self):
        self.fake.confirm_fail['hotel'] = 'unrecorded'
        code = self.booking()
        j = self.checkout(code, providers=('hotel',)).get_json()
        self.assertIn(j['status'], ('PARTIAL', 'UNKNOWN'))
        self.assertEqual(len([c for c in self.fake.calls if c[2].endswith('/confirm')]), 1, 'no resend with a new key')

    def test_09_unknown_confirm_get_only_reconciliation(self):
        self.fake.confirm_fail['hotel']='timeout'
        code=self.booking()
        j=self.checkout(code,providers=('hotel',)).get_json()
        self.assertEqual(j['status'],'UNKNOWN')
        self.assertTrue([c for c in self.fake.calls if c[1]=='GET' and c[2].startswith('/holds/')])
        count=len(self.fake.calls)
        self.assertEqual(self.checkout(code,providers=('hotel',)).get_json()['status'],'UNKNOWN')
        self.assertEqual(len(self.fake.calls),count)
        # An independently completed provider operation is discoverable with GET.
        h=next(iter(self.fake.holds.values()))
        h.update(reservationState='reserved',paymentState='paid',payment={'method':'simulated','reference':j['order']['paymentReference'],'amount':h['totalPrice']},voucher={'code':'V-RECOVERED'})
        r=C.post(f'/api/v1/bookings/{code}/addons/reconcile',headers=self.auth)
        self.assertEqual(r.get_json()['status'],'CONFIRMED')
        self.assertEqual(len([c for c in self.fake.calls if c[2].endswith('/confirm')]),1)
        self.assertFalse([c for c in self.fake.calls if c[2].endswith('/release')])

    def test_e6_scheduled_recovery_retries_after_peer_outage(self):
        state = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(wisata, 'DB', os.path.join(state, 'recovery.sqlite')))
        wisata.init()
        account = C.post('/api/auth/register', json={
            'name': 'Synthetic Recovery', 'email': 'e6@example.test', 'password': 'fixture-password-qa',
        })
        self.assertIn(account.status_code, (200, 201))
        self.auth = {'Authorization': 'Bearer ' + account.get_json()['token']}
        code = self.booking()
        original = self.fake.http
        outage = True
        attempts = []

        def unreliable(method, url, headers, body, timeout):
            if method == 'GET' and '/holds/' in url:
                attempts.append(method)
                if outage:
                    raise OSError('peer unreachable')
            status, data = original(method, url, headers, body, timeout)
            if method == 'POST' and url.endswith('/confirm'):
                raise OSError('confirmation response lost after provider commit')
            return status, data

        with mock.patch.object(addons, '_http', side_effect=unreliable):
            first = self.checkout(code, providers=('hotel',)).get_json()
            self.assertEqual(first['status'], 'UNKNOWN')
            self.assertEqual(first['order']['paymentState'], 'paid')
            writes = [call for call in self.fake.calls if call[1] == 'POST']
            self.assertEqual(sum(call[2].endswith('/confirm') for call in writes), 1)
            before = len(attempts)
            with wisata.app.app_context():
                c = wisata.db()
                def job():
                    return c.execute('SELECT * FROM basket_recovery WHERE booking_code=?', (code,)).fetchone()

                with mock.patch.dict(os.environ, {'BASKET_RECOVERY_ENABLED': 'true', 'BOOKING_EVENT_SCOPE': 'staging'}):
                    clock = lambda: job()['next_attempt_ms']
                    now = lambda: '2026-11-30'
                    self.assertEqual(basket_checkout.scheduled_recovery(c, now, clock=clock)['processed'], 1)
                    self.assertEqual((job()['state'], job()['attempts']), ('pending', 1))
                    self.assertGreater(len(attempts), before)
                    self.assertEqual(c.execute('SELECT COUNT(*) FROM basket_refunds WHERE booking_code=?', (code,)).fetchone()[0], 0)
                    outage = False
                    self.assertEqual(basket_checkout.scheduled_recovery(c, now, clock=clock)['processed'], 1)
                    self.assertEqual((job()['state'], job()['attempts']), ('done', 2))

            recovered = self.checkout(code, providers=('hotel',)).get_json()
            self.assertEqual(recovered['status'], 'CONFIRMED')
            self.assertEqual(recovered['order']['paymentReference'], first['order']['paymentReference'])
            self.assertEqual(recovered['order']['allocatedTotal'], recovered['order']['totalPrice'])
            self.assertEqual([call for call in self.fake.calls if call[1] == 'POST'], writes)

    def test_09a_timeout_recovery_requires_provider_identity_and_integer_amount(self):
        for field in ('provider','externalRef','totalPrice'):
            with self.subTest(field=field):
                code=self.booking()
                original=self.fake.http

                def ambiguous(method,url,headers,body,timeout):
                    status,data=original(method,url,headers,body,timeout)
                    if method=='POST' and url.endswith('/confirm'):
                        # Provider committed, but the confirmation reply was lost.
                        raise OSError('timeout after commit')
                    if method=='GET' and '/holds/' in url:
                        data=dict(data)
                        data[field]=float(data[field]) if field=='totalPrice' else 'wrong-identity'
                    return status,data

                addons._http=ambiguous
                try:
                    out=self.checkout(code,providers=('hotel',)).get_json()
                    self.assertEqual(out['status'],'UNKNOWN',out)
                    self.assertEqual(out['order']['paymentState'],'paid')
                    self.assertIsNone(out['addons'][0]['voucher'])
                    self.assertEqual(out['addons'][0]['state'],'CONFIRM_UNKNOWN')
                finally:
                    addons._http=original
                writes=sum(c[1]=='POST' for c in self.fake.calls)
                recovered=C.post(f'/api/v1/bookings/{code}/addons/reconcile',headers=self.auth).get_json()
                self.assertEqual(recovered['status'],'CONFIRMED',recovered)
                self.assertTrue(recovered['addons'][0]['voucher'])
                self.assertEqual(sum(c[1]=='POST' for c in self.fake.calls),writes)

    def test_10_no_consent_no_addon_call(self):
        code = self.booking()
        r = self.checkout(code, consent=False)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.fake.calls, [])

    def test_11_recommendations_are_scoped_to_region_and_dates(self):
        code = self.booking()
        r = C.get(f'/api/v1/bookings/{code}/addon-offers?provider=hotel', headers=self.auth)
        j = r.get_json()
        self.assertEqual(j['regionId'], 'diy:kabupaten-sleman')
        q = [c for c in self.fake.calls if c[2] == '/offers']
        self.assertEqual(len(q), 1)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(all(o['regionId'] == 'diy:kabupaten-sleman' for o in j['offers']))

    def test_11b_addon_status_is_readable_after_checkout_without_provider_calls(self):
        code = self.booking()
        self.checkout(code)
        n = len(self.fake.calls)
        j = C.get(f'/api/v1/bookings/{code}/addons', headers=self.auth).get_json()
        self.assertEqual(sorted(a['provider'] for a in j['addons']), ['hotel', 'transport'])
        self.assertTrue(all(a['state'] == 'CONFIRMED' and a['voucher'] for a in j['addons']))
        self.assertEqual(len(self.fake.calls), n)
        self.assertEqual(C.get(f'/api/v1/bookings/{code}/addons').status_code in (401, 403), True)

    def test_13_multiple_items_same_provider_and_immutable_replay(self):
        code=self.booking()
        picks=[{'provider':'hotel','offerId':'off-hotel-A','expectedTotalPrice':900000},{'provider':'hotel','offerId':'off-hotel-B','expectedTotalPrice':900000}]
        r=self.checkout(code,addons=picks)
        self.assertEqual(r.status_code,200,r.get_data(as_text=True))
        j=r.get_json()
        self.assertEqual(j['status'],'CONFIRMED')
        self.assertEqual(len(j['addons']),2)
        self.assertEqual(j['order']['totalPrice'],j['booking']['total']+1800000)
        self.assertEqual(j['order']['allocatedTotal'],j['order']['totalPrice'])
        self.assertEqual(j['order']['pendingAllocation'],0)
        self.assertEqual(len(set(h['externalRef'] for h in self.fake.holds.values())),2)
        n=len(self.fake.calls)
        self.assertEqual(self.checkout(code,addons=list(reversed(picks))).get_json()['status'],'CONFIRMED')
        self.assertEqual(self.checkout(code,addons=picks[:1]).status_code,409)
        self.assertEqual(len(self.fake.calls),n)
        self.assertEqual(C.post(f'/api/v1/bookings/{code}/refund',json={},headers=self.auth).status_code,409)

    def test_pm_line_limit_rejects_four_rows_without_provider_calls(self):
        code=self.booking()
        for provider in ('hotel','transport'):
            with self.subTest(provider=provider):
                picks=[{'provider':provider,'offerId':f'offer-{i}','expectedTotalPrice':self.fake.price[provider]} for i in range(4)]
                r=self.checkout(code,addons=picks)
                self.assertEqual(r.status_code,400,r.get_data(as_text=True))
                self.assertEqual(r.get_json()['code'],'ADDON_LINE_LIMIT')
        self.assertEqual(self.fake.calls,[])
        self.assertEqual(self.status(code),'PENDING')

    def test_pm_line_limit_allows_three_each_and_replay(self):
        code=self.booking()
        picks=[{'provider':p,'offerId':f'{p}-offer-{i}','expectedTotalPrice':self.fake.price[p]} for p in ('hotel','transport') for i in range(3)]
        r=self.checkout(code,addons=picks)
        self.assertEqual(r.status_code,200,r.get_data(as_text=True))
        j=r.get_json()
        self.assertEqual(j['status'],'CONFIRMED')
        self.assertEqual(len(j['addons']),6)
        self.assertEqual(j['order']['allocatedTotal'],j['order']['totalPrice'])
        n=len(self.fake.calls)
        self.assertEqual(self.checkout(code,addons=list(reversed(picks))).get_json()['status'],'CONFIRMED')
        self.assertEqual(len(self.fake.calls),n)

    def test_14_unpaid_provider_is_not_offered_or_held(self):
        self.fake.no_payment.add('hotel')
        code=self.booking()
        r=C.get(f'/api/v1/bookings/{code}/addon-offers?provider=hotel',headers=self.auth)
        self.assertFalse(r.get_json()['available'])
        r=self.checkout(code)
        self.assertEqual(r.status_code,409)
        self.assertEqual(self.status(code),'PENDING')
        self.assertFalse([c for c in self.fake.calls if c[1]=='POST'])

    def test_15_invalid_payload_and_duplicate_offer_no_writes(self):
        code=self.booking()
        item={'provider':'hotel','offerId':'off-hotel','expectedTotalPrice':900000}
        self.assertEqual(self.checkout(code,addons=[item,item]).status_code,400)
        self.assertEqual(self.checkout(code,payment=[]).status_code,400)
        self.assertEqual(self.fake.calls,[])

    def test_16_durable_claim_excludes_second_checkout_and_ticket_pay(self):
        code=self.booking()
        # Simulate a second instance arriving while the first owns the persisted claim.
        from unittest.mock import patch
        original=self.fake.http
        seen=[]
        def nested(method,url,headers,body,timeout):
            if not seen and method=='POST' and url.endswith('/holds'):
                seen.append(True)
                other=wisata.app.test_client()
                replay=other.post(f'/api/v1/bookings/{code}/checkout',json={
                    'payment':{'method':'qris'},'consent':True,'customer':{'phone':'081234567890'},
                    'addons':[{'provider':p,'offerId':'off-'+p,'expectedTotalPrice':self.fake.price[p]} for p in ('hotel','transport')]},headers=self.auth)
                self.assertEqual(replay.status_code,503)
                self.assertEqual(other.post(f'/api/v1/bookings/{code}/pay',json={'method':'qris'},headers=self.auth).status_code,409)
            return original(method,url,headers,body,timeout)
        with patch.object(addons,'_http',nested):
            out=self.checkout(code)
        self.assertEqual(out.status_code,200,out.get_data(as_text=True))
        self.assertEqual(len(self.fake.holds),2)
        self.assertEqual(len([x for x in self.fake.calls if x[2].endswith('/confirm')]),2)
        # Read the durable record through an independent connection.
        con=sqlite3.connect(self.db_path);con.row_factory=sqlite3.Row
        try:
            persisted=con.execute('SELECT * FROM basket_orders WHERE booking_code=?',(code,)).fetchone()
            self.assertEqual(persisted['payment_state'],'paid')
            self.assertIsNone(persisted['owner'])
            self.assertEqual(persisted['payment_reference'],out.get_json()['order']['paymentReference'])
        finally:
            con.close()

    def test_17_received_event_revision_forces_owner_offer_read_without_ticket_mutation(self):
        import booking_events
        from unittest.mock import patch
        code=self.booking()
        url=f'/api/v1/bookings/{code}/addon-offers?provider=hotel'
        event={'eventId':'hotel:1','sequence':1,'provider':'hotel','type':'booking.changed','resourceId':'R-1',
            'visitDate':VISIT,'quantity':1,'status':'confirmed','occurredAt':'2026-11-29T06:00:00.000Z'}
        with patch.dict(os.environ,{'BOOKING_EVENT_SCOPE':'staging','BOOKING_EVENT_HOTEL_TOKEN':'test-event-peer-credential-123456789'}):
            before=C.get(url,headers=self.auth).json
            self.assertEqual(before['revision'],0)
            self.assertTrue(before['available'])
            with sqlite3.connect(self.db_path) as con:
                con.row_factory=sqlite3.Row
                with patch.object(booking_events,'_read_page',return_value={'events':[event],'nextCursor':1,'hasMore':False}):
                    self.assertEqual(booking_events.sync_peer(con,'hotel')['received'],1)
            self.assertEqual(C.get(f'/api/v1/bookings/{code}/addon-revisions',headers=self.auth).json['revisions']['hotel'],1)
            original=self.fake.http
            def sold_out(method,url,headers,body,timeout):
                if '/offers?' in url and 'hotel.invalid' in url:
                    return 200,{'provider':'hotel','offers':[]}
                return original(method,url,headers,body,timeout)
            with patch.object(addons,'_http',sold_out):
                after=C.get(url,headers=self.auth).json
            self.assertEqual(after['revision'],1)
            self.assertFalse(after['available'])
            self.assertEqual(after['offers'],[])
            self.assertEqual(self.status(code),'PENDING')
            with sqlite3.connect(self.db_path) as con:
                traces=con.execute("SELECT response_summary FROM interop_trace WHERE operation='availability_refresh' AND target='hotel' ORDER BY sequence DESC LIMIT 2").fetchall()
                self.assertEqual(len(traces),2)
                import json
                self.assertEqual([json.loads(x[0])['offerCount'] for x in traces],[0,1])
            self.assertIn(C.get(f'/api/v1/bookings/{code}/addon-revisions').status_code,(401,403))

    def test_17b_availability_failure_is_not_verified_empty_catalogue(self):
        import json
        code=self.booking()
        url=f'/api/v1/bookings/{code}/addon-offers?provider=hotel'
        original=self.fake.http
        def sold_out(method,url,headers,body,timeout):
            if '/offers?' in url and 'hotel.invalid' in url:
                return 200,{'provider':'hotel','offers':[]}
            return original(method,url,headers,body,timeout)
        def unavailable(method,url,headers,body,timeout):
            if '/offers?' in url and 'hotel.invalid' in url:
                raise TimeoutError('synthetic timeout')
            return original(method,url,headers,body,timeout)
        for http in (sold_out,unavailable):
            with mock.patch.object(addons,'_http',http):
                response=C.get(url,headers=self.auth)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers.get('Cache-Control'),'no-store')
            self.assertFalse(response.json['available'])
            self.assertEqual(response.json['offers'],[])
        with mock.patch.object(addons,'configured',return_value=[]):
            disabled=C.get(url,headers=self.auth)
        self.assertEqual(disabled.headers.get('Cache-Control'),'no-store')
        with sqlite3.connect(self.db_path) as con:
            rows=con.execute("SELECT outcome,http_status,response_summary FROM interop_trace WHERE operation='availability_refresh' AND target='hotel' ORDER BY sequence DESC LIMIT 3").fetchall()
        self.assertEqual([(r[0],r[1]) for r in rows],[('disabled',None),('unavailable',None),('success',200)])
        self.assertTrue(all(json.loads(r[2])['offerCount']==0 for r in rows))
        self.assertEqual(self.status(code),'PENDING')

    def test_18_stale_paid_claim_recovers_without_repeating_provider_writes(self):
        code=self.booking()
        # Crash after provider confirms but before the local journal records proof.
        with mock.patch.object(basket_checkout,'_record_confirm',side_effect=RuntimeError('simulated crash')):
            self.assertEqual(self.checkout(code,providers=('hotel',)).status_code,500)
        self.assertEqual(self.status(code),'PAID')
        with sqlite3.connect(self.db_path) as con:
            original=con.execute('SELECT owner FROM basket_orders WHERE booking_code=?',(code,)).fetchone()[0]
            self.assertTrue(original)
        path=f'/api/v1/bookings/{code}/addons/reconcile'
        count=len(self.fake.calls)
        self.assertEqual(C.post(path,headers=self.auth).json['status'],'PAID_CONFIRMING')
        self.assertEqual(len(self.fake.calls),count)
        with sqlite3.connect(self.db_path) as con:
            con.execute("UPDATE basket_orders SET updated_at='2000-01-01T00:00:00' WHERE booking_code=?",(code,))
        recovered=C.post(path,headers=self.auth).json
        self.assertEqual(recovered['status'],'CONFIRMED')
        self.assertEqual(recovered['order']['pendingAllocation'],0)
        self.assertTrue(all(x[1]=='GET' for x in self.fake.calls[count:]))
        with sqlite3.connect(self.db_path) as con:
            con.row_factory=sqlite3.Row
            line=basket_checkout.items(con,code)[0]
            with self.assertRaises(basket_checkout.ClaimLost):
                basket_checkout._item_update(con,code,line['item_id'],original,state='CONFIRM_FAILED')
            self.assertEqual(basket_checkout.items(con,code)[0]['state'],'CONFIRMED')

    def test_19_crash_after_hold_send_without_id_stays_unknown_no_retry(self):
        code=self.booking()
        original=self.fake.http
        def lost_response(method,url,headers,body,timeout):
            out=original(method,url,headers,body,timeout)
            if method=='POST' and url.endswith('/holds'): raise SystemExit('simulated process loss')
            return out
        with mock.patch.object(addons,'_http',lost_response):
            with self.assertRaises(SystemExit): self.checkout(code,providers=('hotel',))
        with sqlite3.connect(self.db_path) as con:
            con.execute("UPDATE basket_orders SET updated_at='2000-01-01T00:00:00' WHERE booking_code=?",(code,))
        count=len(self.fake.calls)
        out=C.post(f'/api/v1/bookings/{code}/addons/reconcile',headers=self.auth).json
        self.assertEqual(out['status'],'UNKNOWN_BEFORE_PAYMENT')
        self.assertEqual(out['order']['paymentState'],'unpaid')
        self.assertEqual(out['addons'][0]['state'],'HOLD_UNKNOWN')
        self.assertEqual(len(self.fake.calls),count)
        self.assertEqual(self.checkout(code,providers=('hotel',)).status_code,503)
        self.assertEqual(len(self.fake.holds),1)

    def test_20_unpaid_known_hold_reconciles_after_verified_expiry(self):
        code=self.booking()
        with mock.patch.object(basket_checkout,'_pay',side_effect=RuntimeError('simulated crash')):
            self.assertEqual(self.checkout(code,providers=('hotel',)).status_code,500)
        with sqlite3.connect(self.db_path) as con:
            con.execute("UPDATE basket_orders SET updated_at='2000-01-01T00:00:00' WHERE booking_code=?",(code,))
        h=next(iter(self.fake.holds.values()))
        count=len(self.fake.calls)
        first=C.post(f'/api/v1/bookings/{code}/addons/reconcile',headers=self.auth).json
        self.assertEqual(first['status'],'UNKNOWN_BEFORE_PAYMENT')
        h['reservationState']='expired'
        recovered=C.post(f'/api/v1/bookings/{code}/addons/reconcile',headers=self.auth).json
        self.assertEqual(recovered['status'],'REVIEW_REQUIRED')
        self.assertEqual(recovered['addons'][0]['state'],'RELEASED')
        self.assertTrue(all(x[1]=='GET' for x in self.fake.calls[count:]))
        self.assertEqual(self.status(code),'PENDING')
        self.assertEqual(C.post(f'/api/v1/bookings/{code}/cancel',headers=self.auth).status_code,200)

    def test_21_refund_only_verified_unfulfilled_line_and_preserve_other_vouchers(self):
        self.fake.confirm_fail['transport']=(409,'HOLD_EXPIRED')
        code=self.booking()
        first=self.checkout(code).json
        self.assertEqual(first['status'],'UNKNOWN')
        line=next(x for x in first['addons'] if x['provider']=='transport')
        hotel=next(x for x in first['addons'] if x['provider']=='hotel')
        path=f'/api/v1/bookings/{code}/addons/refund'
        payload={'itemIds':[line['itemId']],'consent':True}
        self.assertEqual(C.post(path,json=payload,headers=self.auth).status_code,409)
        self.fake.holds[line['holdId']]['reservationState']='expired'
        proof=C.post(f'/api/v1/bookings/{code}/addons/reconcile',headers=self.auth).json
        self.assertTrue(next(x for x in proof['addons'] if x['provider']=='transport')['refundEligible'])
        self.assertEqual(C.post(path,json={'itemIds':[hotel['itemId']],'consent':True},headers=self.auth).status_code,409)
        count=len(self.fake.calls)
        out=C.post(path,json=payload,headers=self.auth)
        self.assertEqual(out.status_code,200,out.get_data(as_text=True))
        order=out.json['order']
        self.assertEqual(order['refundState'],'partially_refunded')
        self.assertEqual(order['refundedTotal'],self.fake.price['transport'])
        self.assertEqual(order['totalPrice'],order['allocatedTotal']+order['pendingAllocation']+order['refundedTotal'])
        self.assertEqual(order['netPaidTotal'],order['allocatedTotal'])
        self.assertTrue(next(x for x in out.json['addons'] if x['provider']=='hotel')['voucher'])
        self.assertEqual(self.status(code),'PAID')
        self.assertTrue(all(x[1]=='GET' for x in self.fake.calls[count:]))
        count=len(self.fake.calls)
        self.assertEqual(C.post(path,json=payload,headers=self.auth).json,out.json)
        self.assertEqual(len(self.fake.calls),count)
        self.assertEqual(C.post(f'/api/v1/bookings/{code}/refund',json={},headers=self.auth).status_code,409)
        self.assertEqual(C.get(f'/api/v1/bookings/{code}',headers=self.auth).json['refundable_percent'],0)

    def test_22_refund_requires_fresh_proof_and_never_changes_provider(self):
        self.fake.confirm_fail['hotel']=(409,'HOLD_EXPIRED')
        code=self.booking()
        first=self.checkout(code,providers=('hotel',)).json
        line=first['addons'][0]
        h=self.fake.holds[line['holdId']]
        h['reservationState']='expired'
        C.post(f'/api/v1/bookings/{code}/addons/reconcile',headers=self.auth)
        h['paymentState']='paid'
        path=f'/api/v1/bookings/{code}/addons/refund'
        count=len(self.fake.calls)
        denied=C.post(path,json={'itemIds':[line['itemId']],'consent':True},headers=self.auth)
        self.assertEqual(denied.status_code,409)
        self.assertEqual(denied.json['order']['refundedTotal'],0)
        self.assertTrue(all(x[1]=='GET' for x in self.fake.calls[count:]))
        self.assertEqual(C.post(path,json={'itemIds':[line['itemId']],'consent':False},headers=self.auth).status_code,400)
        self.assertEqual(C.post(path,json={'itemIds':['x']*2,'consent':True},headers=self.auth).status_code,400)

    def test_22a_refund_claim_rejects_concurrent_order_state_change(self):
        self.fake.confirm_fail['hotel']=(409,'HOLD_EXPIRED')
        code=self.booking()
        first=self.checkout(code,providers=('hotel',)).json
        line=first['addons'][0]
        self.fake.holds[line['holdId']]['reservationState']='expired'
        C.post(f'/api/v1/bookings/{code}/addons/reconcile',headers=self.auth)
        real_claim=basket_checkout._recover_claim

        def concurrent_reconcile(conn, booking_code, **kwargs):
            # Simulate a committed reconciliation between the refund precheck
            # and its claim: fresh proof is temporarily unavailable.
            self.assertEqual(kwargs.get('refund_expected_state'),'PARTIAL')
            conn.execute("UPDATE basket_orders SET state='UNKNOWN' WHERE booking_code=?",(booking_code,))
            conn.execute("UPDATE basket_items SET state='CONFIRM_UNKNOWN' WHERE booking_code=?",(booking_code,))
            conn.commit()
            return real_claim(conn,booking_code,**kwargs)

        count=len(self.fake.calls)
        with mock.patch.object(basket_checkout,'_recover_claim',side_effect=concurrent_reconcile):
            out=C.post(f'/api/v1/bookings/{code}/addons/refund',
                json={'itemIds':[line['itemId']],'consent':True},headers=self.auth)
        self.assertEqual(out.status_code,409,out.get_data(as_text=True))
        self.assertEqual(out.json['status'],'UNKNOWN')
        self.assertFalse(out.json['order']['processing'])
        self.assertEqual(out.json['order']['refundedTotal'],0)
        self.assertEqual(len(self.fake.calls),count)
        # A later authoritative reconciliation permits exactly one refund.
        C.post(f'/api/v1/bookings/{code}/addons/reconcile',headers=self.auth)
        payload={'itemIds':[line['itemId']],'consent':True}
        path=f'/api/v1/bookings/{code}/addons/refund'
        accepted=C.post(path,json=payload,headers=self.auth)
        self.assertEqual(accepted.status_code,200,accepted.get_data(as_text=True))
        self.assertEqual(accepted.json['order']['refundedTotal'],self.fake.price['hotel'])
        count=len(self.fake.calls)
        self.assertEqual(C.post(path,json=payload,headers=self.auth).json,accepted.json)
        self.assertEqual(len(self.fake.calls),count)

    def test_23_transport_regionless_offer_is_labeled_not_geographically_verified(self):
        original=self.fake.http
        def regionless(method,url,headers,body,timeout):
            status,data=original(method,url,headers,body,timeout)
            if '/offers?' in url:
                data['offers'][0]['regionId']=None
            return status,data
        with mock.patch.object(addons,'_http',regionless):
            transport=addons.recommend(VISIT,'kabupaten-sleman','transport')
            self.assertEqual(len(transport),1)
            self.assertFalse(transport[0]['locationVerified'])
            self.assertEqual(addons.recommend(VISIT,'kabupaten-sleman','hotel'),[])

    def test_12_other_users_cannot_checkout(self):
        code = self.booking()
        r = C.post(f'/api/v1/bookings/{code}/checkout', json={'payment': {'method': 'qris'}, 'addons': []})
        self.assertIn(r.status_code, (401, 403))


if __name__ == '__main__':
    unittest.main()


class TestConfirmedAddonCancellation(unittest.TestCase):
    def test_durable_partial_refund_and_replay_without_second_mutation(self):
        conn=sqlite3.connect(':memory:');conn.row_factory=sqlite3.Row
        self.addCleanup(conn.close)
        basket_checkout.install(conn)
        code='WIS-CANCEL-QA';iid='a'*32
        conn.execute("INSERT INTO basket_orders VALUES(?, 'fp','CONFIRMED','paid','PAY-QA','simulated',100,400,NULL,'now')",(code,))
        conn.execute("INSERT INTO basket_items VALUES(?,?,'hotel','offer',300,'CONFIRMED','H-1',300,NULL,'{\"code\":\"V-1\"}','paid',NULL)",(code,iid))
        conn.commit()
        hold={'holdId':'H-1','provider':'hotel','externalRef':basket_checkout._ref(code,iid),'offerId':'offer',
            'currency':'IDR','simulation':True,'totalPrice':300,'reservationState':'reserved','paymentState':'paid',
            'payment':{'method':'simulated','reference':'PAY-QA','amount':300},'voucher':{'code':'V-1'}}
        calls=[]
        def call(provider,method,path,key=None,body=None):
            if path=='/capabilities':return {'provider':'hotel','contract':'0.2.0','durableStorage':True,'cancelSupported':True}
            if method=='GET':return dict(hold)
            calls.append((key,body))
            hold.update(reservationState='cancelled',paymentState='partially_refunded',refundAmount=150)
            if len(calls)==1:raise addons.Unknown('lost response')
            return {'reservationState':'cancelled','paymentState':'partially_refunded','refundAmount':150}
        now=lambda:'2026-11-30'
        with mock.patch.dict(os.environ,{'BASKET_CANCEL_ENABLED':'false'}):
            self.assertEqual(basket_checkout.cancel_confirmed_addons(conn,code,[iid],now)[1],'CANCEL_DISABLED')
        with mock.patch.dict(os.environ,{'BASKET_CANCEL_ENABLED':'true'}),mock.patch.object(addons,'_call',side_effect=call):
            first,error=basket_checkout.cancel_confirmed_addons(conn,code,[iid],now)
            self.assertIsNone(error);self.assertEqual(first['status'],'CANCEL_PENDING')
            self.assertEqual(first['order']['refundedTotal'],0);self.assertIsNone(first['addons'][0]['voucher'])
            second,error=basket_checkout.cancel_confirmed_addons(conn,code,[iid],now)
            self.assertIsNone(error);self.assertEqual(calls[0],calls[1])
            self.assertEqual(second['status'],'PARTIALLY_FULFILLED')
            self.assertEqual(second['order']['refundedTotal'],150)
            self.assertEqual(second['order']['allocatedTotal'],250)
            self.assertEqual(second['order']['netPaidTotal'],250)
            self.assertEqual(second['order']['pendingAllocation'],0)
            self.assertEqual(second['addons'][0]['settlementReversedAmount'],150)
            basket_checkout.cancel_confirmed_addons(conn,code,[iid],now)
            self.assertEqual(len(calls),2)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM basket_cancellations').fetchone()[0],1)


    def test_whole_basket_only_cancels_primary_after_all_remote_proof(self):
        c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row;self.addCleanup(c.close)
        c.execute("CREATE TABLE bookings(code TEXT PRIMARY KEY,status TEXT,source TEXT,total INTEGER,refund_amount INTEGER,refund_reason TEXT,updated_at TEXT)")
        basket_checkout.install(c)
        code='WIS-WHOLE';i='b'*32
        c.execute("INSERT INTO bookings VALUES(?,'PAID','web',100,0,NULL,'now')",(code,))
        c.execute("INSERT INTO basket_orders VALUES(?,'fp','CONFIRMED','paid','PAY-QA','simulated',100,400,NULL,'now')",(code,))
        c.execute("INSERT INTO basket_items VALUES(?,?,'hotel','offer',300,'CONFIRMED','H-1',300,NULL,'{\"code\":\"V-1\"}','paid',NULL)",(code,i))
        c.commit()
        d={'holdId':'H-1','provider':'hotel','externalRef':basket_checkout._ref(code,i),'offerId':'offer','currency':'IDR','simulation':True,'totalPrice':300,'reservationState':'reserved','paymentState':'paid','payment':{'method':'simulated','reference':'PAY-QA','amount':300},'voucher':{'code':'V-1'}}
        supported=False;posts=[]
        def call(provider,method,path,key=None,body=None):
            if path=='/capabilities':return {'provider':'hotel','contract':'0.2.0','durableStorage':True,'cancelSupported':supported}
            if method=='GET':return dict(d)
            posts.append(key);d.update(reservationState='cancelled',paymentState='partially_refunded',refundAmount=150)
            return {'reservationState':'cancelled','paymentState':'partially_refunded','refundAmount':150}
        now=lambda:'2026-11-30'
        policy=lambda ticket,order:50 if ticket['status']=='PAID' else None
        with mock.patch.dict(os.environ,{'BASKET_CANCEL_ENABLED':'true'}),mock.patch.object(addons,'_call',side_effect=call):
            _,error=basket_checkout.cancel_whole_basket(c,code,now,lambda *_:None)
            self.assertEqual(error,'PRIMARY_CANCEL_NOT_ALLOWED');self.assertEqual(posts,[])
            _,error=basket_checkout.cancel_whole_basket(c,code,now,policy)
            self.assertEqual(error,'ADDON_CANCEL_INCOMPLETE')
            self.assertEqual(c.execute('SELECT status FROM bookings').fetchone()[0],'PAID')
            supported=True
            out,error=basket_checkout.cancel_whole_basket(c,code,now,policy)
            self.assertIsNone(error);self.assertEqual(out['status'],'CANCELLED');self.assertEqual(out['orderStatus'],'cancelled');self.assertEqual(out['order']['canonical']['paymentState'],'partially_refunded');self.assertEqual(out['addons'][0]['canonical']['refundState'],'done')
            self.assertEqual(out['order']['refundedTotal'],200);self.assertEqual(out['order']['allocatedTotal'],200);self.assertEqual(out['order']['pendingAllocation'],0)
            self.assertEqual(c.execute('SELECT refund_amount FROM bookings').fetchone()[0],50)
            replay,error=basket_checkout.cancel_whole_basket(c,code,now,policy)
            self.assertEqual(replay,out);self.assertEqual(len(posts),1)


    def test_whole_partial_basket_requires_refund_before_cancel(self):
        c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row;self.addCleanup(c.close)
        c.execute("CREATE TABLE bookings(code TEXT PRIMARY KEY,status TEXT,source TEXT,total INTEGER,refund_amount INTEGER,refund_reason TEXT,updated_at TEXT)")
        basket_checkout.install(c)
        code='WIS-PARTIAL';failed='a'*32;confirmed='b'*32
        c.execute("INSERT INTO bookings VALUES(?,'PAID','web',100,0,NULL,'now')",(code,))
        c.execute("INSERT INTO basket_orders VALUES(?,'fp','PARTIAL','paid','PAY-QA','simulated',100,450,NULL,'now')",(code,))
        c.execute("INSERT INTO basket_items VALUES(?,?,'hotel','offer',300,'CONFIRMED','H-1',300,NULL,'{\"code\":\"V-1\"}','paid',NULL)",(code,confirmed))
        c.execute("INSERT INTO basket_items VALUES(?,?,'transport','offer2',50,'CONFIRM_FAILED','H-2',50,NULL,NULL,'unpaid',NULL)",(code,failed))
        c.commit()
        d={'holdId':'H-1','provider':'hotel','externalRef':basket_checkout._ref(code,confirmed),'offerId':'offer','currency':'IDR','simulation':True,'totalPrice':300,'reservationState':'reserved','paymentState':'paid','payment':{'method':'simulated','reference':'PAY-QA','amount':300},'voucher':{'code':'V-1'}}
        posts=[]
        def call(provider,method,path,key=None,body=None):
            if path=='/capabilities':return {'provider':'hotel','contract':'0.2.0','durableStorage':True,'cancelSupported':True}
            if method=='GET':return dict(d)
            posts.append(key);d.update(reservationState='cancelled',paymentState='partially_refunded',refundAmount=150)
            return {'reservationState':'cancelled','paymentState':'partially_refunded','refundAmount':150}
        now=lambda:'2026-11-30'
        policy=lambda ticket,order:50 if ticket['status']=='PAID' else None
        with mock.patch.dict(os.environ,{'BASKET_CANCEL_ENABLED':'true'}),mock.patch.object(addons,'_call',side_effect=call):
            _,error=basket_checkout.cancel_whole_basket(c,code,now,policy)
            self.assertEqual(error,'CANCEL_NOT_READY');self.assertEqual(posts,[])
            c.execute("INSERT INTO basket_refunds(booking_code,item_id,amount,refund_reference,verified_state,created_at) VALUES(?,?,50,'REF-FAILED','expired','now')",(code,failed));c.commit()
            done,error=basket_checkout.cancel_whole_basket(c,code,now,policy)
            self.assertIsNone(error);self.assertEqual(done['status'],'CANCELLED')
            self.assertEqual(done['order']['refundedTotal'],250);self.assertEqual(done['order']['pendingAllocation'],0)
            self.assertEqual(len(posts),1)
            self.assertEqual(basket_checkout.cancel_whole_basket(c,code,now,policy)[0],done)
            self.assertEqual(len(posts),1)

    def test_canonical_unknown_is_not_success(self):
        self.assertEqual(basket_checkout.canonical_order_status('PARTIAL',[{'state':'CONFIRM_UNKNOWN'}]),'pending_confirmation')
        self.assertEqual(basket_checkout.canonical_order_status('PARTIAL',[{'state':'CONFIRM_FAILED'}]),'partially_fulfilled')
        line={'state':'CONFIRM_UNKNOWN','paymentState':'unknown','settlementState':'pending'}
        self.assertIsNone(basket_checkout.canonical_line(line,None,None)['reservationState'])
        self.assertIsNone(basket_checkout.canonical_line(line,None,None)['paymentState'])


class TestScheduledBasketRecovery(unittest.TestCase):
    def test_durable_deadline_auto_refund_and_no_duplicate(self):
        c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row;self.addCleanup(c.close)
        basket_checkout.install(c)
        code='RECOVERY-QA';iid='c'*32
        c.execute("INSERT INTO basket_orders VALUES(?,'fp','PREPARING','unpaid','PAY-QA','simulated',100,400,NULL,'now')",(code,))
        c.execute("INSERT INTO basket_items VALUES(?,?,'hotel','offer',300,'CONFIRM_UNKNOWN','H-1',300,NULL,NULL,'unpaid',NULL)",(code,iid))
        c.execute("UPDATE basket_orders SET state='UNKNOWN',payment_state='paid' WHERE booking_code=?",(code,));c.commit()
        j=c.execute('SELECT * FROM basket_recovery').fetchone()
        self.assertEqual(j['deadline_ms']-j['started_ms'],1800000);self.assertEqual(j['next_attempt_ms']-j['started_ms'],120000)
        d={'holdId':'H-1','provider':'hotel','externalRef':basket_checkout._ref(code,iid),'offerId':'offer','reservationState':'expired','paymentState':'unpaid','totalPrice':300}
        now=lambda:'2026-11-30'
        with mock.patch.dict(os.environ,{'BASKET_RECOVERY_ENABLED':'true','BOOKING_EVENT_SCOPE':'staging'}),mock.patch.object(addons,'_call',return_value=d) as provider:
            self.assertEqual(basket_checkout.scheduled_recovery(c,now,clock=lambda:j['next_attempt_ms']-1)['processed'],0)
            self.assertEqual(basket_checkout.scheduled_recovery(c,now,clock=lambda:j['next_attempt_ms'])['processed'],1)
            self.assertEqual(c.execute('SELECT state FROM basket_recovery').fetchone()[0],'done')
            self.assertEqual(c.execute('SELECT amount FROM basket_refunds').fetchone()[0],300)
            self.assertTrue(all(x.args[1]=='GET' for x in provider.call_args_list))
            count=provider.call_count
            self.assertEqual(basket_checkout.scheduled_recovery(c,now,clock=lambda:j['deadline_ms'])['processed'],0)
            self.assertEqual(provider.call_count,count)


    def test_expired_recovery_escalates_without_provider_mutation_or_refund(self):
        c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row;self.addCleanup(c.close)
        basket_checkout.install(c)
        c.execute("INSERT INTO basket_orders VALUES('OVERDUE','fp','PREPARING','unpaid','PAY-OVERDUE','simulated',100,400,NULL,'now')")
        c.execute("UPDATE basket_orders SET state='UNKNOWN',payment_state='paid'");c.commit()
        deadline=c.execute('SELECT deadline_ms FROM basket_recovery').fetchone()[0]
        with mock.patch.dict(os.environ,{'BASKET_RECOVERY_ENABLED':'true','BOOKING_EVENT_SCOPE':'staging'}),mock.patch.object(addons,'_call') as provider:
            self.assertEqual(basket_checkout.scheduled_recovery(c,lambda:'now',clock=lambda:deadline)['processed'],0)
            self.assertEqual(c.execute('SELECT state FROM basket_recovery').fetchone()[0],'manual_required')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM basket_refunds').fetchone()[0],0)
            provider.assert_not_called()


class FinalContractRefundProofTests(unittest.TestCase):
    def test_refund_must_be_a_safe_idr_integer(self):
        limit = 9_007_199_254_740_991
        def proof(amount, total):
            return basket_checkout._cancel_amount({'reservationState': 'cancelled',
                'paymentState': 'refunded', 'refundAmount': amount}, total)
        self.assertEqual(proof(limit, limit), (limit, 'refunded'))
        self.assertIsNone(proof(limit+1, limit+1))
        self.assertIsNone(proof(True, 1))
        self.assertIsNone(proof(1.0, 1))

import unittest
from unittest.mock import patch
import app

class TestProductionSafety(unittest.TestCase):
    def test_no_anonymous_booking_search(self):
        with patch.object(app, 'IS_VERCEL', True):
            r = app.app.test_client().get('/api/v1/bookings?email=someone@example.invalid')
            self.assertEqual(r.status_code, 401)

    def test_no_legacy_partner_write(self):
        with patch.object(app, 'IS_VERCEL', True), patch.object(app.db_turso, 'is_durable', return_value=True):
            r = app.app.test_client().post('/api/v1/partner/bookings', json={})
            self.assertEqual(r.status_code, 503)

    def test_no_mutations_when_database_not_ready(self):
        with patch.object(app, 'IS_VERCEL', True), patch.object(app.db_turso, 'is_durable', return_value=False):
            r = app.app.test_client().post('/api/v1/auth/register', json={})
            self.assertEqual(r.status_code, 503)

    def test_readiness_fails_closed(self):
        with patch.object(app.db_turso, 'is_durable', return_value=False):
            r = app.app.test_client().get('/api/v1/readiness')
            self.assertEqual(r.status_code, 503)
            self.assertFalse(r.get_json()['durableStorage'])

    def test_readiness_reports_only_flags(self):
        with patch.object(app.db_turso, 'is_durable', return_value=True), patch.dict('os.environ', {'PARTNER_KEYS':'hotel:local-test-only-key-000000000','INTEROP_OFFER_SIGNING_KEY':'local-test-only-signing-00000000000'}):
            r = app.app.test_client().get('/api/v1/readiness')
            self.assertEqual(r.status_code, 200)
            self.assertEqual(set(r.get_json()), {'service','contract','durableStorage','hotelPartnerConfigured','ready','simulation'})

    def test_vercel_preview_cannot_initialize_shared_database(self):
        with patch.object(app, 'IS_VERCEL', True), patch.dict('os.environ', {'VERCEL_ENV':'preview'}):
            with self.assertRaisesRegex(RuntimeError,'isolated staging'):
                app.verify_vercel_target()
        with patch.object(app, 'IS_VERCEL', True), patch.dict('os.environ', {'VERCEL_ENV':'production'}):
            app.verify_vercel_target()


    def test_dedicated_staging_target_rejects_cross_environment_settings(self):
        fixture = {'VERCEL_ENV':'production','WISATA_STAGING_ONLY':'true',
                   'SECRET_KEY':'fixture-'+'x'*32,'INTEROP_OFFER_SIGNING_KEY':'fixture-'+'y'*32,
                   'HOTEL_API_URL':'','TRANSPORT_API_URL':''}
        target='libsql://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
        with patch.object(app,'IS_VERCEL',True), patch.object(app.db_turso,'TURSO_DATABASE_URL',target), patch.object(app.db_turso,'is_turso_configured',return_value=True):
            with patch.dict('os.environ',fixture,clear=True):
                app.verify_vercel_target()
                for extra in ({'WISATA_STAGING_ONLY':'false'},
                              {'HOTEL_API_URL':'https://jogjastay-hotel-service.jogjawisata.workers.dev'},
                              {'ADDON_TRANSPORT_URL':'https://jogjatrans-service.jogjawisata.workers.dev'},
                              {'BOOKING_EVENT_SCOPE':'production'},
                              {'BOOKING_EVENT_SYNC_ENABLED':'true'},
                              {'ADDON_ENABLED':'true'},
                              {'WEBHOOK_URLS':'https://example.invalid/hook'}):
                    with self.subTest(extra=extra), patch.dict('os.environ',extra):
                        with self.assertRaises(RuntimeError):
                            app.verify_vercel_target()
                with patch.object(app.db_turso,'TURSO_DATABASE_URL','libsql://other.example.invalid'):
                    with self.assertRaises(RuntimeError):
                        app.verify_vercel_target()
                with patch.dict('os.environ',{'ADDON_ENABLED':'true','BOOKING_EVENT_SCOPE':'staging',
                    'BOOKING_EVENT_SYNC_ENABLED':'true',
                    'ADDON_HOTEL_URL':'https://jogjastay-interop-02.jogjawisata.workers.dev',
                    'ADDON_TRANSPORT_URL':'https://jogjatrans-interop-02.jogjawisata.workers.dev'}):
                    app.verify_vercel_target()


    def test_staging_cold_booking_feed_authenticates_without_initializing_database(self):
        import sqlite3
        from time import time

        now = int(time())
        token = 'a' * 64
        route = '/api/v1/interop/booking-events'
        base = 'https://jogjawisata-interop-staging.vercel.app'
        settings = {
            'BOOKING_EVENT_SCOPE': 'staging',
            'WISATA_STAGING_ONLY': 'true',
            'BOOKING_EVENT_CANONICAL_ENABLED': 'true',
            'BOOKING_EVENT_FEED_KEYS': 'hotel:' + 'b' * 64 + ',transport:' + 'c' * 64,
            'BOOKING_EVENT_ITINERARY_READER_TOKEN': token,
            'BOOKING_EVENT_ITINERARY_READER_START_AT': str(now - 60),
            'BOOKING_EVENT_ITINERARY_READER_EXPIRES_AT': str(now + 60),
        }
        conn = sqlite3.connect(':memory:')
        conn.executescript(
            'CREATE TABLE booking_event_outbox (sequence INTEGER); '
            'CREATE TABLE canonical_booking_event_outbox (sequence INTEGER);'
        )
        with patch.dict('os.environ', settings), patch.object(app, 'STAGING_RUNTIME', True), \
             patch.object(app, '_staging_initialized', False), \
             patch.object(app, '_staging_init_retry_at', 0.0), \
             patch.object(app, 'init', side_effect=AssertionError('unexpected bootstrap')) as init, \
             patch.object(app.db_turso, 'connect', return_value=conn) as connect:
            client = app.app.test_client()
            unauthorized = client.get(route, base_url=base)
            self.assertEqual(unauthorized.status_code, 401)
            connect.assert_not_called()

            headers = {'Authorization': 'Bearer ' + token}
            invalid = client.get(route + '?after=bad', base_url=base, headers=headers)
            self.assertEqual(invalid.status_code, 400)
            connect.assert_not_called()

            page = client.get(route, base_url=base, headers=headers)
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.json, {'events': [], 'hasMore': False, 'nextCursor': 0})
            connect.assert_called_once()

            with patch.dict('os.environ', {'BOOKING_EVENT_ITINERARY_READER_EXPIRES_AT': str(now)}):
                expired = client.get(route, base_url=base, headers=headers)
                self.assertEqual(expired.status_code, 401)
            init.assert_not_called()

            # A warmed worker may otherwise flush read-only GET trace records to DB.
            # Recreate a fresh in-memory database after request teardown closes the first.
            warmed = sqlite3.connect(':memory:')
            warmed.executescript(
                'CREATE TABLE booking_event_outbox (sequence INTEGER); '
                'CREATE TABLE canonical_booking_event_outbox (sequence INTEGER);'
            )
            with patch.object(app, '_staging_initialized', True), \
                 patch.object(app.db_turso, 'connect', return_value=warmed), \
                 patch.object(app.interop_monitor, 'flush', side_effect=AssertionError('read-only trace write')) as flush:
                warm_page = client.get(route, base_url=base, headers=headers)
                self.assertEqual(warm_page.status_code, 200)
                self.assertEqual(warm_page.json, {'events': [], 'hasMore': False, 'nextCursor': 0})
                flush.assert_not_called()
            init.assert_not_called()

    def test_staging_cold_start_outage_is_fail_closed_and_retriable(self):
        with patch.object(app,'STAGING_RUNTIME',True), patch.object(app,'IS_VERCEL',True), \
             patch.object(app,'_staging_initialized',False), patch.object(app,'_staging_init_retry_at',0.0), \
             patch.object(app,'init',side_effect=TimeoutError) as init, \
             patch.object(app.db_turso,'is_durable',return_value=True):
            c=app.app.test_client()
            self.assertEqual(c.get('/api/v1/health').status_code,200)
            self.assertFalse(c.get('/api/v1/health').json['databaseInitialized'])
            self.assertEqual(c.get('/api/v1/interop/capabilities').status_code,401)
            init.assert_not_called()
            self.assertEqual(c.get('/api/v1/readiness').status_code,503)
            self.assertEqual(c.get('/api/v1/destinations').status_code,503)
            self.assertEqual(c.post('/api/v1/auth/register',json={}).status_code,503)
            init.assert_called_once()
            init.side_effect=None
            with patch.object(app,'_staging_init_retry_at',0.0):
                self.assertTrue(app._ensure_staging_database())
                self.assertTrue(app._ensure_staging_database())
                self.assertTrue(c.get('/api/v1/health').json['databaseInitialized'])
            self.assertEqual(init.call_count,2)


    def test_new_staging_credentials_preserve_legacy_and_never_authorize_production(self):
        target='libsql://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
        hotel='fixture-hotel-'+'h'*32
        trans='fixture-trans-'+'t'*32
        legacy='fixture-legacy-'+'l'*32
        fixture={'VERCEL_ENV':'production','WISATA_STAGING_ONLY':'true',
                 'PARTNER_KEYS':'hotel:'+legacy,
                 'WISATA_STAGING_HOTEL_PARTNER_TOKEN':hotel,
                 'WISATA_STAGING_TRANSPORT_PARTNER_TOKEN':trans}
        def identity(key):
            with app.app.test_request_context('/api/v1/interop/capabilities',
                    headers={'Authorization':'Bearer '+key}):
                return app.current_partner()
        with patch.object(app,'IS_VERCEL',True), patch.object(app,'STAGING_RUNTIME',True), \
             patch.object(app.db_turso,'TURSO_DATABASE_URL',target), \
             patch.object(app.db_turso,'is_turso_configured',return_value=True), \
             patch.dict('os.environ',fixture,clear=True):
            self.assertEqual(identity(hotel),'hotel')
            self.assertEqual(identity(trans),'transport')
            self.assertEqual(identity(legacy),'hotel')
            self.assertIsNone(identity('unknown-key'))
            for extra in ({'WISATA_STAGING_ONLY':'false'},{'VERCEL_ENV':'preview'},
                          {'WISATA_STAGING_HOTEL_PARTNER_TOKEN':trans},
                          {'WISATA_STAGING_HOTEL_PARTNER_TOKEN':legacy},
                          {'BOOKING_EVENT_FEED_KEYS':'hotel:'+hotel},
                          {'INTEROP_LOG_READ_TOKEN':hotel}):
                with self.subTest(extra=tuple(extra)), patch.dict('os.environ',extra):
                    self.assertIsNone(identity(trans))
                    self.assertEqual(identity(legacy),'hotel')
            with patch.object(app.db_turso,'TURSO_DATABASE_URL','libsql://other.example.invalid'):
                self.assertIsNone(identity(hotel))
            with patch.object(app,'STAGING_RUNTIME',False):
                self.assertIsNone(identity(hotel))
                self.assertEqual(identity(legacy),'hotel')


    def test_expiring_staging_qa_is_read_only_and_isolated(self):
        token='Q'*48
        target='libsql://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
        host='https://jogjawisata-interop-staging.vercel.app'
        fixture={'VERCEL_ENV':'production','WISATA_STAGING_ONLY':'true','BOOKING_EVENT_SCOPE':'staging',
                 'WISATA_STAGING_READONLY_QA_SHA256':app.hashlib.sha256(token.encode()).hexdigest(),
                 'WISATA_STAGING_READONLY_QA_EXPIRES_AT':'1800000600',
                 'PARTNER_KEYS':'hotel:legacy-fixture-'+'x'*32}
        def identity(path='/api/v1/interop/capabilities', method='GET', base=host, key=token):
            with app.app.test_request_context(path, method=method, base_url=base,
                    headers={'Authorization':'Bearer '+key}):
                return app.current_partner()
        with patch.object(app,'IS_VERCEL',True), patch.object(app,'STAGING_RUNTIME',True), \
             patch.object(app.db_turso,'TURSO_DATABASE_URL',target), \
             patch.object(app.db_turso,'is_turso_configured',return_value=True), \
             patch.object(app.time,'time',return_value=1800000000), patch.dict('os.environ',fixture,clear=True):
            self.assertEqual(identity(),'qa-readonly')
            self.assertEqual(identity('/api/v1/interop/offers'),'qa-readonly')
            self.assertEqual(identity(key='legacy-fixture-'+'x'*32),'hotel')
            self.assertIsNone(identity(key='X'*48))
            for path,method in [('/api/v1/interop/offers','POST'),('/api/v1/interop/holds','POST'),
                    ('/api/v1/interop/holds/QA','GET'),('/api/v1/interop/booking-events','GET'),
                    ('/api/v1/partner/bookings','GET'),('/api/v1/interop/log','GET')]:
                with self.subTest(path=path,method=method):
                    self.assertIsNone(identity(path,method))
            self.assertIsNone(identity(base='https://example.invalid'))
            for extra in ({'WISATA_STAGING_READONLY_QA_EXPIRES_AT':'1799999999'},
                          {'WISATA_STAGING_READONLY_QA_EXPIRES_AT':'1800001801'},
                          {'WISATA_STAGING_READONLY_QA_SHA256':''},
                          {'BOOKING_EVENT_SCOPE':'production'},{'VERCEL_ENV':'preview'},
                          {'WISATA_STAGING_ONLY':'false'}):
                with self.subTest(extra=extra),patch.dict('os.environ',extra):
                    self.assertIsNone(identity())
            with patch.object(app.db_turso,'TURSO_DATABASE_URL','libsql://other.example.invalid'):
                self.assertIsNone(identity())
            with patch.object(app,'STAGING_RUNTIME',False):
                self.assertIsNone(identity())


    def test_expiring_hold_qa_exact_scope_and_distinct_identity(self):
        a, b = 'A'*48, 'B'*48
        digest = lambda k: app.hashlib.sha256(k.encode()).hexdigest()
        target = 'libsql://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
        host = 'https://jogjawisata-interop-staging.vercel.app'
        fixture = {'VERCEL_ENV':'production','WISATA_STAGING_ONLY':'true','BOOKING_EVENT_SCOPE':'staging',
                   'INTEROP_CANCEL_ENABLED':'false',
                   'WISATA_STAGING_HOLD_QA_A_SHA256':digest(a),'WISATA_STAGING_HOLD_QA_B_SHA256':digest(b),
                   'WISATA_STAGING_HOLD_QA_EXPIRES_AT':'1800000600'}
        body = {'externalRef':'QA-'+digest(a)[:24], 'quantity':1, 'customer':{
            'name':'Dummy QA','email':'qa-dummy@example.test','phone':'081234567890'}}
        def identity(path='/api/v1/interop/capabilities',method='GET',key=a,data=None,base=host):
            with app.app.test_request_context(path,method=method,base_url=base,
                    headers={'Authorization':'Bearer '+key},json=data):
                return app.current_partner()
        with patch.object(app,'IS_VERCEL',True), patch.object(app,'STAGING_RUNTIME',True), \
             patch.object(app.db_turso,'TURSO_DATABASE_URL',target), \
             patch.object(app.db_turso,'is_turso_configured',return_value=True), \
             patch.object(app.time,'time',return_value=1800000000), patch.dict('os.environ',fixture,clear=True):
            self.assertEqual(identity(),'qa-hold-'+digest(a)[:24])
            self.assertEqual(identity(key=b),'qa-hold-'+digest(b)[:24])
            self.assertEqual(identity('/api/v1/interop/holds','POST',data=body),identity())
            self.assertEqual(identity('/api/v1/interop/holds/WJ-ABCDEFGH/release','POST'),identity())
            self.assertEqual(identity('/api/v1/interop/holds/WJ-ABCDEFGH',key=b),identity(key=b))
            self.assertIsNone(identity('/api/v1/interop/holds','POST',key=b,data=body))
            self.assertIsNone(identity('/api/v1/interop/holds/WJ-ABCDEFGH/release','POST',key=b))
            self.assertIsNone(identity('/api/v1/interop/holds','POST',data=dict(body,externalRef='other')))
            self.assertIsNone(identity('/api/v1/interop/holds','POST',data=dict(body,quantity=2)))
            for path, method in [('/api/v1/interop/holds/WJ-ABCDEFGH/confirm','POST'),
                                  ('/api/v1/interop/holds/WJ-ABCDEFGH/cancel','POST'),
                                  ('/api/v1/interop/booking-events','GET'),('/api/v1/partner/bookings','GET'),
                                  ('/api/v1/interop/log','GET'),('/api/interop/capabilities','GET')]:
                self.assertIsNone(identity(path,method))
            self.assertIsNone(identity(base='https://example.invalid'))
            self.assertIsNone(identity(key='C'*48))
            for extra in ({'WISATA_STAGING_HOLD_QA_EXPIRES_AT':'1799999999'},
                          {'WISATA_STAGING_HOLD_QA_EXPIRES_AT':'1800001801'},
                          {'WISATA_STAGING_HOLD_QA_B_SHA256':digest(a)},
                          {'BOOKING_EVENT_SCOPE':'production'},{'INTEROP_CANCEL_ENABLED':'true'},
                          {'VERCEL_ENV':'preview'},{'WISATA_STAGING_ONLY':'false'}):
                with patch.dict('os.environ',extra):
                    self.assertIsNone(identity())
            with patch.object(app.db_turso,'TURSO_DATABASE_URL','libsql://other.example.invalid'):
                self.assertIsNone(identity())
            with patch.object(app,'STAGING_RUNTIME',False):
                self.assertIsNone(identity())

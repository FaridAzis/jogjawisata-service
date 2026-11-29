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

    def test_staging_only_guard_requires_exact_database_and_distinct_credentials(self):
        env = {'VERCEL_ENV':'production', 'WISATA_STAGING_ONLY':'true',
               'SECRET_KEY':'s'*32, 'INTEROP_OFFER_SIGNING_KEY':'k'*32,
               'PARTNER_KEYS':'itinerary:'+('i'*32)+',hotel:'+('h'*32)+',transport:'+('t'*32),
               'ADDON_ENABLED':'false', 'WEBHOOK_URLS':''}
        with patch.object(app, 'IS_VERCEL', True), patch.dict('os.environ', env, clear=True), \
             patch.object(app.db_turso, 'TURSO_DATABASE_URL', app.STAGING_DATABASE), \
             patch.object(app.db_turso, 'TURSO_AUTH_TOKEN', 'synthetic-test-only'):
            app.verify_vercel_target()
            with patch.object(app.db_turso, 'TURSO_DATABASE_URL', 'libsql://unapproved.example.invalid'):
                with self.assertRaisesRegex(RuntimeError, 'target not approved'):
                    app.verify_vercel_target()
            with patch.object(app.db_turso, 'TURSO_AUTH_TOKEN', ''):
                with self.assertRaisesRegex(RuntimeError, 'credential missing'):
                    app.verify_vercel_target()
            for key,value,match in [('WISATA_STAGING_ONLY','','isolated staging'),
                                    ('SECRET_KEY','','signing and session'),
                                    ('PARTNER_KEYS','itinerary:'+('i'*32),'partner credentials'),
                                    ('PARTNER_KEYS','itinerary:'+('i'*32)+',hotel:'+('i'*32)+',transport:'+('t'*32),'partner credentials'),
                                    ('ADDON_ENABLED','true','Outbound booking'),
                                    ('WEBHOOK_URLS','https://example.invalid','Outbound booking')]:
                with self.subTest(key=key), patch.dict('os.environ',{key:value}):
                    with self.assertRaisesRegex(RuntimeError,match):
                        app.verify_vercel_target()



    def test_staging_outage_reports_503_without_crashing_or_falling_back(self):
        with patch.object(app, 'STAGING_RUNTIME', True), patch.object(app, '_staging_initialized', False), \
             patch.object(app, '_staging_init_retry_at', 0), patch.object(app, 'init', side_effect=TimeoutError) as start, \
             patch.object(app.db_turso, 'is_durable') as probe:
            client = app.app.test_client()
            health = client.get('/api/v1/health')
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json['scope'], 'process_liveness')
            self.assertFalse(health.json['databaseInitialized'])
            self.assertEqual(client.get('/api/v1/interop/capabilities').status_code, 401)
            start.assert_not_called()
            ready = client.get('/api/v1/readiness')
            self.assertEqual(ready.status_code, 503)
            self.assertFalse(ready.json['durableStorage'])
            self.assertEqual(client.get('/api/v1/destinations').status_code, 503)
            start.assert_called_once()
            probe.assert_not_called()

    def test_staging_initialization_once_per_process_on_success(self):
        with patch.object(app, 'STAGING_RUNTIME', True), patch.object(app, '_staging_initialized', False), \
             patch.object(app, '_staging_init_retry_at', 0), patch.object(app, 'init') as start, \
             patch.object(app.db_turso, 'is_durable', return_value=True), \
             patch.dict('os.environ', {'PARTNER_KEYS':'hotel:'+('h'*32),'INTEROP_OFFER_SIGNING_KEY':'s'*32}):
            client = app.app.test_client()
            self.assertEqual(client.get('/api/v1/readiness').status_code, 200)
            self.assertTrue(client.get('/api/v1/health').json['databaseInitialized'])
            self.assertEqual(client.get('/api/v1/readiness').status_code, 200)
            start.assert_called_once()


    def test_staging_provider_acceptance_never_uses_default_production_partner(self):
        import integrations
        env = {'VERCEL':'1', 'WISATA_STAGING_ONLY':'true'}
        with patch.dict('os.environ', env, clear=True):
            self.assertEqual(integrations.get_hotel_config()[:2], ('', ''))
            self.assertEqual(integrations.get_transport_config()[:2], ('', ''))
            with patch.dict('os.environ', {'HOTEL_API_URL':integrations.DEFAULT_HOTEL_API_URL,
                                           'TRANSPORT_API_URL':integrations.DEFAULT_TRANSPORT_API_URL,
                                           'HOTEL_API_KEY':'synthetic', 'TRANSPORT_API_KEY':'synthetic'}):
                self.assertEqual(integrations.get_hotel_config()[:2], ('', ''))
                self.assertEqual(integrations.get_transport_config()[:2], ('', ''))

    def test_staging_guard_rejects_outbound_sync_and_whitespace_flag(self):
        env = {'VERCEL_ENV':'production','WISATA_STAGING_ONLY':'true',
               'SECRET_KEY':'s'*32,'INTEROP_OFFER_SIGNING_KEY':'k'*32,
               'PARTNER_KEYS':'itinerary:'+('i'*32)+',hotel:'+('h'*32)+',transport:'+('t'*32)}
        with patch.object(app,'IS_VERCEL',True), patch.dict('os.environ',env,clear=True), \
             patch.object(app.db_turso,'TURSO_DATABASE_URL',app.STAGING_DATABASE), \
             patch.object(app.db_turso,'TURSO_AUTH_TOKEN','synthetic-test-only'):
            app.verify_vercel_target()
            for flag in ('ADDON_ENABLED','CATALOG_EVENT_SYNC_ENABLED'):
                with self.subTest(flag=flag), patch.dict('os.environ',{flag:' true '}):
                    with self.assertRaisesRegex(RuntimeError,'Outbound booking'):
                        app.verify_vercel_target()


    def test_staging_provider_acceptance_disables_booking_and_catalog_feed_reads(self):
        import booking_events
        from unittest.mock import Mock
        connection = Mock()
        with patch.dict('os.environ', {'VERCEL':'1','WISATA_STAGING_ONLY':'true',
                                       'BOOKING_EVENT_SCOPE':'production',
                                       'BOOKING_EVENT_HOTEL_TOKEN':'t'*32}, clear=True), \
             patch.object(booking_events,'_read_page') as read, \
             patch.object(booking_events,'_read_catalog_page') as catalog:
            self.assertEqual(booking_events.sync_peer(connection,'hotel'), {'status':'disabled'})
            self.assertEqual(booking_events._sync_stream(connection,'hotel',True), {'status':'disabled'})
            read.assert_not_called()
            catalog.assert_not_called()
            connection.execute.assert_not_called()

    def test_staging_guard_rejects_outbound_booking_feed_credentials(self):
        env = {'VERCEL_ENV':'production','WISATA_STAGING_ONLY':'true',
               'SECRET_KEY':'s'*32,'INTEROP_OFFER_SIGNING_KEY':'k'*32,
               'PARTNER_KEYS':'itinerary:'+('i'*32)+',hotel:'+('h'*32)+',transport:'+('t'*32)}
        with patch.object(app,'IS_VERCEL',True), patch.dict('os.environ',env,clear=True), \
             patch.object(app.db_turso,'TURSO_DATABASE_URL',app.STAGING_DATABASE), \
             patch.object(app.db_turso,'TURSO_AUTH_TOKEN','synthetic-test-only'):
            for key in ('BOOKING_EVENT_HOTEL_TOKEN','BOOKING_EVENT_TRANSPORT_TOKEN'):
                with self.subTest(key=key), patch.dict('os.environ',{key:'t'*32}):
                    with self.assertRaisesRegex(RuntimeError,'Outbound booking'):
                        app.verify_vercel_target()

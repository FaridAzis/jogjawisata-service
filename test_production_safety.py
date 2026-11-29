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

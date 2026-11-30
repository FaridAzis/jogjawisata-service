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

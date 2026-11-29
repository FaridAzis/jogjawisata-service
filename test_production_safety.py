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

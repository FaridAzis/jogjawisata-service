import unittest
from pathlib import Path

class ReviewUiWiring(unittest.TestCase):
    def test_customer_review_uses_fresh_offers_explicit_consent_and_same_booking(self):
        source=Path('public/index.html').read_text()
        self.assertIn('current.order.reviewToken===retryFrom',source)
        self.assertIn('retryFrom:basket.retryFrom,reviewConsent:true',source)
        self.assertIn("basketPicks().length || basket.retryFrom",source)
        self.assertIn("Total sebelumnya ",source)
        self.assertIn("Lanjut tanpa add-on, hanya tiket wisata?",source)
        self.assertIn('await loadBasket(_payState.booking)',source)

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

    def test_receipt_proof_requires_confirmed_paid_line_and_terminal_cancel_hides_recovery(self):
        source=Path('public/index.html').read_text()
        self.assertIn("const v = a.state === 'CONFIRMED' && a.paymentState === 'paid' && a.voucher && a.voucher.code ?",source)
        self.assertIn("r.order.recoveryAvailable && !['REVIEW_REQUIRED','CANCELLED'].includes(r.status)",source)
        self.assertIn("bad && r.status!=='CANCELLED' ? '<div class=",source)

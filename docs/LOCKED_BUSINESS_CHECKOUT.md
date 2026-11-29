# Locked business alignment — JogjaWisata checkout candidate

Scope: JogjaWisata origin checkout only. PM master prompt and supplementary flow are fixed requirements. The shared Contract 0.2 provider endpoints are unchanged. No production deployment or provider repository writes are part of this candidate.

## Design and evidence matrix

| ID | Requirement | Previous condition | Candidate acceptance |
| --- | --- | --- | --- |
| W02/P0 | All selected services held before one payment | Definite add-on failure could still charge ticket and report confirmed | No payment on hold rejection, price mismatch, unsupported payment or uncertain pre-payment state; release verified holds in reverse order |
| W06/P0 | Distinguish order, reservation, payment and allocation | Per-provider journal but no authoritative basket payment record | Atomic ticket PAID and basket paid record; stable payment reference; allocation only on verified paid voucher |
| W07/P1 | Multiple add-on selections | One row per provider | Independent line ID per selected offer; up to six distinct offers in this candidate, one unit per offer per provider Contract 0.2 |
| W08/P0 | Replay and ambiguity | Paid checkout could repeat confirms; changed selection could be ignored | Immutable fingerprint, durable exclusive claim, no new provider writes on replay; GET-only reconciliation |
| W11/P1 | Honest UI | Recommendation and reservation language overlapped | Native selection, separate handoff label, simulation only, status per item and invoice summary |

## Internal persistence

New additive tables basket_orders and basket_items. Legacy addon_orders are not migrated, deleted or recharged; legacy baskets remain read-only and need review. No external secrets or customer contact are copied into the journal; a hash binds the request and customer fields. Voucher data is allowlisted. Payment means simulated accounting only.

GET /api/v1/bookings/{code}/addons returns persisted order state and line states; POST /api/v1/bookings/{code}/addons/reconcile reads provider holds, never resends confirm. POST checkout accepts distinct offers, explicit consent and contact. The same basket replay returns the stored result; changed payload receives 409. Ticket-only pay, rescheduling, refund and deletion cannot bypass a linked basket. A safely compensated unpaid basket can be cancelled and replaced; an uncertain basket cannot be automatically cancelled.

States: PREPARING, REVIEW_REQUIRED, UNKNOWN_BEFORE_PAYMENT, PAID_CONFIRMING, CONFIRMED, PARTIAL, UNKNOWN. A persisted owner prevents concurrent writes. An interrupted owner is fenced by compare-and-swap after five minutes of inactivity. Every subsequent local write checks the current claim. Recovery only reads known provider holds; no new provider mutation or payment. A dispatched hold without a returned ID remains unresolved for operator evidence. A paid partial basket retains pending allocation, never pretends all vouchers are issued. Verified unfulfilled and unallocated add-ons now support a separate local simulated refund ledger (see BASKET_REFUND.md); refund of confirmed services and whole-basket refund remain blocked rather than falsely refunding partners.

## Deployment dependencies and limitations

- Current JogjaStay main lodging provider advertises paymentSupported=false in src/lodging-interop.mjs. A native paid hotel add-on must remain unavailable until provider actually supports paid CONFIRM with verifiable reference and amount. JogjaTrans also requires its negotiated capability flag. No redirect is counted as native checkout.
- The existing separate event-feed PR is not included; availability events, UI invalidation, complete Interoperability Monitor and six-direction tests remain separate.
- Existing local ticket hold before add-on selection remains; full UI journey refactoring, flexible quantities for the same offer, cancellation/refund across providers and automated resolution of an unknown hold without its ID remain open.
- Tests use real local Flask/SQLite with provider response fixtures; browser tests with fixture routes are not live partner acceptance. Remote Turso and isolated HTTPS staging reruns are required before merging/deploying. Never use production data for write tests.

# Proposal only — confirmed-service cancellation and refund

Status: NOT APPROVED, NOT IMPLEMENTED, NOT an extension enabled in production.
Baseline: shared Contract 0.2.0. This document does not modify its OpenAPI or
promise an endpoint that exists. The PM business requirements remain fixed.

## Evidence of the gap

Contract 0.2 release is expressly not a rollback of a confirmed reservation;
it returns 409 ALREADY_CONFIRMED. GET /holds/{holdId} can read evidence but
cannot initiate a cancellation or refund. A paid confirmed provider voucher
therefore cannot be cancelled or refunded by an origin via the current shared
API. Origin-only simulated refunds of verified unfulfilled/unallocated lines
are separate and must not be presented as refunds of confirmed provider services.

## Proposed additive contract (future version, names illustrative)

- Capability negotiation per provider: confirmed cancellation, refund
  operation, policy revision, supported modes. Missing flags mean unavailable.
  Old 0.2 clients and all six existing endpoints retain their semantics.
- Provider-owned cancellation quote for the exact confirmed reservation:
  amount, currency, eligibility, fees, policy revision, expiry, service
  consumption and whether inventory may be returned. Origin displays this
  quote before explicit consent. Provider remains authoritative.
- Idempotent confirmed cancellation command bound to reservation, origin,
  quote, payment allocation reference and trace ID. Reject altered replay,
  expired quote, different partner and invalid lifecycle state. Cancellation
  and inventory adjustment are committed atomically with an outbox event.
- Separate idempotent refund operation/status: stable refund ID, immutable
  amount and references, original payment/allocation, outcome and timestamps.
  Origin owns customer payment; provider owns its allocation reversal proof.
  No real money is transferred in simulation; no cross-origin charge.
- Authoritative status GET for each operation, including pending/rejected/
  completed outcomes. Ambiguous network outcomes require reconciliation, not
  a fresh mutation. Cancellation and refund may independently be pending.
- Event IDs, transaction/trace correlation and deduplication for booking
  cancellation, refund completion and allocation reversal. No PII in feed.

Exact endpoint names, schemas, enum vocabulary and capabilities must be
validated through the shared-contract change process, not introduced into
individual providers independently.

## Invariants

1. Confirmed is not paid; cancellation is not refund; refund is not settlement.
2. Return inventory only under provider policy and once per reservation.
   Never call release for a confirmed reservation.
3. The cumulative refund cannot exceed the verified original payment or
   allocated amount. Fees and net amounts are integer IDR journal entries.
4. Keep cancelled vouchers invalid, unaffected vouchers valid, and historical
   invoices immutable; publish separate adjustment/refund records.
5. Whole-basket cancellation is an origin saga of independently eligible
   lines. Partial failure remains visible; do not report all-cancelled or
   all-refunded until authoritative proofs exist. No distributed ACID claim.
6. No automatic rollback through payment or stock mutation on unknown outcome.

## Migration / compatibility

Add tables and unique idempotency constraints without deleting prior
reservation/payment history. Deploy disabled capabilities first to isolated
provider staging, migrate and validate durable storage, then enable only when
provider and origin have matching tested support. Existing 0.2 clients continue
to hold, confirm, read and release unconfirmed holds. Rollback disables new
capabilities and drains/reconciles in-flight operations without deleting ledgers
or reviving cancelled reservations. Production remains unchanged.

## Acceptance matrix (required before GO)

| Test | Required evidence |
| --- | --- |
| Compatible 0.2 client | Existing contract regression unchanged |
| Confirmed cancellation / policy rejection | Provider policy and reservation state; verified stock before/after |
| Partial / whole basket | Exact line eligibility, integer accounting and unaffected vouchers |
| Repeated/concurrent commands | One stock return, one ledger adjustment, immutable replay |
| Timeout before/after commit | Authoritative GET recovers the same operation, no second mutation |
| Unauthorized partner / changed replay | Rejection; no data or stock change |
| Consumed/nonrefundable service | Explicit rejection or policy-defined fees; no fabricated refund |
| Restart / durable DB | Same references and balances after independent process restart |
| Event exchange and utilization | Sender/receiver trace; consumer re-reads owner state |
| HTTPS staging | All relevant origins/providers; isolated synthetic data and real provider responses |

The current acceptance gate for confirmed-service and whole-basket refund
remains NO-GO until actual provider operations and cross-origin evidence exist.
A local refund ledger, this proposal, or green 0.2 CI is not that evidence.

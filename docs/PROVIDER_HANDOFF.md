# Provider handoff to JogjaTrip — 29 November 2026

Scope: three owned providers, not the JogjaTrip release decision. This is a status/evidence manifest, not an I6 approval.

## Origins and source revisions

| Provider | Production origin | Source revision verified |
| --- | --- | --- |
| Hotel | https://jogjastay-hotel-service.jogjawisata.workers.dev | c32c492f1741183d1c50392d344d5de282e51169 (CI; deployed runtime evidence below) |
| Transport | https://jogjatrans-service.jogjawisata.workers.dev | b1f8f2517707e8c134810f3b94930e335c459b34 |
| Wisata | https://jogjawisata-service.vercel.app | 817feeb063d034a0ede904b4c5753913d4b3a622 (W2 and production READY; subsequent docs/CI changes) |

The Wisata origin above is the one configured in current Hotel and Transport source. The team must confirm the selected Wisata repository/origin. The former `wisata-jogja-ten.vercel.app` reference is not the origin asserted by this handoff.

For each origin, `GET /api/v1/health` is the service health endpoint. Contract 0.2 operations are `GET /api/v1/interop/capabilities`, `GET /api/v1/interop/offers`, `POST /api/v1/interop/holds`, `GET /api/v1/interop/holds/{holdId}`, `POST /api/v1/interop/holds/{holdId}/confirm`, and `POST /api/v1/interop/holds/{holdId}/release`. Use the provider-issued partner Bearer credential and an Idempotency-Key for mutations; no credentials are included here. Do not create test holds on production.

## Contract comparison

| File | Verified Git blob SHA |
| --- | --- |
| JogjaTrip canonical `interop-contract.yaml` | 69459891fbc8dce073bc804f982a20149e857094 |
| Hotel and Transport `interop-contract.yaml` (both identical to canonical) | 69459891fbc8dce073bc804f982a20149e857094 |
| Wisata payment-extended `interop-contract.yaml` | 847f8f77765134deaacc153168ab2f59ddb7f6b1 |
| Canonical checker `tools/interop-contract-check.mjs` | cbb64bdc62c731c2058f2123e11ec0a33081af46 |

The Wisata extension documents optional simulated payment on CONFIRM, matching hold totalPrice, an opaque shared payment reference, capability negotiation and strict region filtering (including vehicle pickup regions). No real money moves. Do not silently replace the canonical contract or require optional fields of a provider that has not agreed to them. The canonical and extended checkers are tested independently. Team approval of the payment/operator policy and exact final contract remains required.

## Evidence

| Check | Actual status and scope |
| --- | --- |
| [Hotel canonical checker](https://github.com/FaridAzis/jogjastay-hotel-service/actions/runs/46146616948) | PASS, local disposable D1 |
| [Hotel cross-provider](https://github.com/FaridAzis/jogjastay-hotel-service/actions/runs/46146616956) | PASS, local real provider implementations |
| [Hotel live handoff](https://github.com/FaridAzis/jogjastay-hotel-service/actions/runs/46146616913) | PASS, read-only live checks |
| [Transport CI/CD](https://github.com/FaridAzis/jogjatrans-service/actions/runs/46230471807) | PASS, deploy, CRS read-only checks and browser mock-write tests |
| [Hotel and Transport HTTPS staging](https://github.com/FaridAzis/jogjatrans-service/actions/runs/45810713955) | Historical PASS, 26/26 each on 26 November; not a current-revision rerun |
| [Wisata canonical and extension checker](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46230809643) | 25/26 and 31/32 passed, 0 failed, 1 durability skip each (local SQLite) |
| [Wisata W2 remote Turso](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46230809706) | PASS, remote concurrent last-unit hold, restart, replay, ownership, release, rollback, fail-closed |
| [Actual-provider E8/E9](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46146570968) | PASS, three actual local providers, pinned JogjaTrip saga; no remote HTTPS claim |
| [Simulated three-service checkout](https://github.com/FaridAzis/jogjatrans-service/actions/runs/46129738351) | PASS for one synthetic production basket, total IDR 660000; no real money |

A separate [canonical remote-storage checker](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46231402889) passed all 26 checks, zero failures and zero skips, against an isolated remote Turso database with a loopback Flask provider. It is not deployed HTTPS staging.

## Remaining provider and joint acceptance

- Refresh Hotel/Transport HTTPS staging against approved current runtime revisions, and verify exact staging database identities, not production.
- Deploy a dedicated HTTPS Wisata staging instance using only its staging-scoped credentials. The ordinary Vercel Preview previously shared the production DB and is not an approved write-test target.
- Run the canonical checker on all three approved HTTPS staging origins with two scoped test partners and disposable fixtures. Record exact revisions and all results.
- Run E8 reverse compensation and E9 ambiguous-confirm reconciliation on those approved staging providers; hand evidence to the integrator.
- Agree on exact contract, handoff schema/examples, payment/operator policy and provider origin. The JogjaTrip team owns I6, PR #25 and its production D1 migration/release.

Never move production credentials into a staging environment. Rotate the previously exposed staging DB token via the owner-controlled Turso/GitHub settings and revalidate before final release.

## Additional requested behavior (pending joint acceptance)

- Align the customer-facing JogjaTrans simulated payment flow with JogjaStay, while retaining existing unpaid/onsite options until the team approves the policy for standalone rentals. The optional partner CONFIRM simulated payment extension already exists; the provider must verify the held amount and reuse the reservation on retry.
- Send a booking notification to authorized peer services after a successful committed booking or relevant state change. Define the event contract and receiver ownership before activation. Use minimal non-personal fields (event ID, provider, resource ID, booking reference, dates, state and event time), authenticated delivery, idempotent receipt and retry/reconciliation.
- A booking notification is not a booking instruction. A hotel-only booking must not decrement unrelated transport or attraction stock. For a bundle, each selected provider performs its own HOLD/CONFIRM/RELEASE and updates authoritative inventory atomically. Consumers refresh availability from that owner; notification retries must not duplicate inventory changes.
- Existing Wisata webhook emitter and payment candidate implementations are starting points, not proof of six-direction event delivery. Verify standalone payment, bundle payment, event delivery/replay, and inventory correctness on isolated staging before enabling any new production policy.

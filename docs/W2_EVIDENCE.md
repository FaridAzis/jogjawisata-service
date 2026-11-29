# W2 — Wisata Jogja: verified remote acceptance and remaining gates

Status: 29 November 2026 (WIB). This document supersedes the previous W2 NOT RUN status. It does not authorize production test mutations.

## Implementation

- `db_turso.py` uses one remote transaction stream for BEGIN IMMEDIATE, mutations, commit and rollback. Vercel uses the HTTP Turso adapter. Configured remote errors and incomplete credentials fail closed.
- An explicitly rejected SQLITE_BUSY at BEGIN can be retried only after clean stream closure. Writes, COMMIT, ambiguous transport failures and failed cleanup are never retried.
- Local SQLite is a development option only without remote credentials. The Vercel application requires remote storage and a secure session key.
- `interop.py` serializes quota checks and HOLD insertion, retains a stable idempotency fingerprint, scopes hold visibility by partner and restores stock on release or expiry.

## Verified evidence

| Evidence | Result | Scope |
| --- | --- | --- |
| [API and browser CI](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46230809623) | PASS | Local API/browser and adapter fixtures |
| [Canonical and payment-extended checkers](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46230809643) | 25/26 and 31/32 passed; 0 failures, 1 skip each | Local SQLite; durableStorage false |
| [Remote W2 acceptance](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46230809706) | PASS | Actual dedicated Turso staging database, commit 817feeb063d034a0ede904b4c5753913d4b3a622 |
| [Actual-provider E8/E9](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46146570968) | PASS | Local actual Hotel, Transport, Wisata and pinned JogjaTrip implementation; not deployed HTTPS staging |
| [Three-service simulated payment](https://github.com/FaridAzis/jogjatrans-service/actions/runs/46129738351) | PASS | One specific synthetic production checkout, Rp660,000; not W2 or remote E8/E9 proof |

W2 log evidence at 12:52 WIB:
- Concurrent last-unit HOLD: one 201 winner, one 409 NOT_AVAILABLE.
- Restart, cross-process GET, idempotent replay/conflict and partner isolation.
- RELEASE restores quota; independent remote read proves rollback.
- Invalid remote credential fails closed without SQLite fallback.

## Isolated remote W2 configuration

The existing dedicated staging database is approved through the exact `TURSO_STAGING_APPROVED_HOST` and independently checked `TURSO_PRODUCTION_HOST` environment variables in GitHub environment `interop-staging`. The workflow derives its database origin from the exact approved staging hostname and consumes only the staging-scoped `TURSO_STAGING_AUTH_TOKEN` secret. The redundant URL secret is no longer used by W2. Never print or transmit database tokens.

The workflow runs manually or on relevant main changes. It starts two loopback Flask processes with remote storage, generates disposable partner identities and synthetic records, and retains synthetic records only in the dedicated staging database. The Vercel Preview environment must not be used for write tests: the previous configuration shared its Turso target with Production.

## Release decision

W2 remote database acceptance is **PASS**. Authenticated, independently isolated HTTPS staging of all providers, exact team-approved contract and payment policy, remote E8/E9 and I6 remain open. A local saga PASS is not evidence of remote HTTPS saga acceptance. JogjaTrip's release decision belongs to its owner/team. No approval gate is waived by this document.

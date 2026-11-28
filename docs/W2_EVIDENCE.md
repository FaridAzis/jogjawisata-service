# W2 — Wisata Jogja: current evidence and acceptance gaps

Status 28 November 2026. This document supersedes older claims of remote W2 completion. It does not authorize production mutations.

## Implementation

- `db_turso.py` uses a single remote transaction stream for BEGIN IMMEDIATE, mutations, commit and rollback. Vercel uses the HTTP Turso adapter. Configured remote errors and incomplete credentials fail closed, not fallback to local SQLite.
- Local SQLite is a development option only when remote credentials are absent. The Vercel application refuses startup without configured remote storage and a secure session key.
- `interop.py` serializes quota checks and HOLD insertion, retains a stable idempotency fingerprint, scopes hold visibility by partner and restores stock on release or expiry.
- A readiness probe checks remote transactional storage; it is not evidence of simultaneous last-unit HOLD behavior under actual remote concurrency.

## Verified evidence

| Evidence | Result | Scope |
| --- | --- | --- |
| [API and browser CI](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46145689762) | PASS | Local unit/API/browser, database adapter fixtures |
| [Payment-extended contract checker](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46145689740) | 31 passed, 0 failed, 1 skipped | Local isolated SQLite; durableStorage deliberately false |
| [Three-service simulated payment](https://github.com/FaridAzis/jogjatrans-service/actions/runs/46129738351) | PASS | One specific synthetic production checkout, Rp660,000; not W2 or staging E8/E9 proof |
| [Canonical JogjaTrip checker](../.github/workflows/provider-contract-local.yml) | Newly configured | Team revision b269f1b2e53d032ab3bb4b97796aa2bccb157fe5; runs on local DB, must inspect run results |
| [Remote W2 acceptance](../.github/workflows/w2-remote-staging.yml) | NOT RUN | Requires isolated Turso staging database and explicit owner setup |

The production Vercel project has a Turso configuration, but its database URL/token are also targeted at Preview. Do not use an ordinary preview deployment as an isolated test database. No production customer data or credentials may be used in these tests.

## Isolated remote W2 workflow

Create a separate empty Turso database named `jogjawisata-interop-staging` and a database-scoped token. In this GitHub repository create an environment named `interop-staging` and add:

- Environment secrets `TURSO_STAGING_DATABASE_URL`, `TURSO_STAGING_AUTH_TOKEN`.
- Environment variables `TURSO_STAGING_APPROVED_HOST` and `TURSO_PRODUCTION_HOST` (hostnames only, no scheme). The hosts must differ. The staging hostname must begin with `jogjawisata-interop-staging-` and end with `.turso.io`.

Run **W2 remote Turso staging acceptance** via Actions > Run workflow, after owner approval. The test creates a unique synthetic destination on the isolated DB, starts two independent processes, races for one remaining ticket, verifies restart/replay/ownership/conflict, verifies release and remote rollback, and tests fail-closed invalid credentials. It uses locally generated fixture partner identities. No production target is accepted. Failure remains failure. This is remote DB evidence, not equivalent to a deployed HTTPS sandbox or team E8/E9.

## Release decision

Remote W2 and authenticated HTTPS staging contract, exact team-approved contract version, E8/E9 and operator/payment review remain open. JogjaTrip's I6 release gate must remain blocked until independently verified. Do not infer full cross-provider readiness from these local tests.

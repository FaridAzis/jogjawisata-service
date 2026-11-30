# JogjaWisata — Contract 0.3 staging acceptance runbook

Status: **candidate / NOT accepted**, 2026-11-30. Final reference: [PM decisions](https://github.com/Sapexxx/jogjatrip-itinerary/blob/2b6e8f2f830761bbcf41d06a920dc1f538a052c1/docs/PM_DECISIONS_2026-11-30.md), contract commit `2b6e8f2f830761bbcf41d06a920dc1f538a052c1`. Prepared against candidate `3d1c40cf2b436cd2097f21e74352b5dc31fb39f3`. No deployment, secrets, or acceptance results are implied.

## Environment and evidence gates

- Candidate staging origin from source configuration: `https://jogjawisata-interop-staging.vercel.app` (verify actual deployment and owner-approved isolation before any write). Production: `https://jogjawisata-service.vercel.app`.
- Dedicated Vercel staging project and separately approved staging Turso host, not the production database; refuse SQLite fallback. Verify app.init additive migration, cancellation journals and canonical outbox on a copy. Shared-project previews are deliberately disabled. Existing W2 remote storage workflow is not HTTPS acceptance. Vercel Cron cadence depends on confirmed plan; measure actual lag and preserve pre-checkout recheck.
- Record exact source SHA, deployment ID, database identity (non-secret), flags, scope=staging, peer origins, token separation checks, test time UTC/WIB. Never print credentials, raw customer details or payment secrets.
- Run the final pinned checker in read-only mode first. Run the legacy 0.2 checker in isolated staging and the final checker mutation mode only after verifying the exact approved origin and synthetic fixture inventory. Final checker requires `--staging-ack` equal to the staging origin, `--confirm`, separate partner identities and event reader when advertised. Never target production with a mutating checker.
- Require canonical event schema v1, transitions HOLD/RELEASE/EXPIRE/CONFIRM/CANCEL/payment/direct booking, reception by both peer providers, exclusive cursor, no advance on failure, replay, no PII, authoritative recheck. Measure lag using event occurredAt and persisted receiver timestamp; p95 <=5 min for Workers; record actual Wisata lag. Require 30 simultaneous holds against one unit and a separate direct/partner race, with only one success and no oversell.
- Final local checker 51/51; 30-way hold, direct/partner race, migration replay, API/browser and actual three-provider loopback integration passed on candidate `47c1d31`. Remote HTTPS staging remains pending.

## Acceptance evidence matrix — owner origin JogjaWisata

All rows are **PENDING** until actual isolated HTTPS staging evidence exists. Use unique WIS-prefixed parent correlationId and documented line IDs, timestamp, screenshot, export of all pages of correlated logs, and stock/settlement evidence. Do not promote a local fixture result to PASS.

| Case | Required result | Date / correlationId / screenshot / logs / verdict |
|---|---|---|
| E1 | Main product + two products per peer; one checkout, stock delta, voucher per confirmed line, allocation, two event readers | PENDING |
| E2 | Add-on sold out during hold; remove affected line, changed total, renewed consent, no charge on rejected line | PENDING |
| E3 | Any price change; old/new total, reject stops, accept uses new quote | PENDING |
| E4 | Simulated payment failure; all holds released, stock restored, released events, no charge | PENDING |
| E5 | Policy-approved partial refund after payment; exact refund, same replay, GET original receipt, reversal equals refund | PENDING |
| E6 | Peer unavailable; distinguish unreachable from sold out, no duplicate payment, preserve uncertainty and reconcile | PENDING |
| E1 without Trip | Repeat E1 with JogjaTrip deliberately unavailable only in approved staging; providers remain autonomous | PENDING |

Also retain separate E8/E9 recovery regression evidence. Global PM acceptance is 24 E1–E6 cells across four origins plus three E1 independence repeats, not seven cases alone. UI checklist: native add-on selection before pay, max three per type, no external booking links, one total, hold countdown, separate payment/reservation states, policy and voucher per line.

## Deployment / rollout hold points

1. Verify migration compatibility, isolation and exact deployment SHA; run both checker versions with evidence. No production writes.
2. Verify all four consumers are dual-contract compatible, provider flags off by default. Obtain release gate approval in FLAGS.md.
3. Production code deployment flags off, legacy read-only checker; after dual-consumer gate, progressively enable provider payment/event/cancel and read-only 0.3 checks.
4. Enable readers across four systems and collect 24-hour actual lag evidence; then progressively enable provider origin checkout.
5. Trip booking, Monitor and option B last. Advertise 0.3.0 only after all four production consumers compatible. Keep historical 0.2 wire and journal replay. Disable new work on rollback, retain existing records/cursors and drain recovery, never erase evidence.

This runbook does not authorize production activation. Each step must have owner + PM evidence. No production test transaction without separate explicit PM approval.

## Remote storage checker (manual)

The existing `Canonical checker - dedicated remote Turso staging` workflow offers `contract=legacy` (default, original pin and 26 checks) and `contract=final` (pinned PM final, canonical event and both cancellation reconciliation proofs, zero failures/skips). Run the latter only on reviewed candidate code and the protected `interop-staging` environment with approved isolated database credentials. It exercises a loopback HTTP server backed by remote Turso, **not** deployed HTTPS staging. No automatic final-mode remote run is enabled. Preserve the existing legacy workflow and do not treat the added option as acceptance evidence until it has actually passed.

As of 2026-11-30, `vercel.json` disables automatic previews for `feat/pm-dual-contract`; the separate staging project must be used for intentional approved deployment. Its existing deployment was READY but Git source SHA was unavailable through the deployment metadata; do not infer it is the current candidate. Verify staging DB host and all required flags before deploying. Main project Turso credentials are configured for both preview and production; avoid running any write tests on shared-project previews. No storage cleanup or production setting change is authorized by this runbook.


## Dedicated staging startup isolation

The shared candidate now checks the existing `WISATA_STAGING_ONLY=true` marker before database initialization on Vercel. The exact approved staging Turso URL is required. Explicitly set `HOTEL_API_URL` and `TRANSPORT_API_URL` to empty strings for provider-only acceptance or the two exact staging origins for consumer acceptance; unset values are unsafe because the legacy catalogue has a production fallback. When enabling add-ons, configure both exact staging origins, and use separate authorized credentials. Event scope must be staging when event sync or basket recovery is enabled. Webhooks remain disabled. Do not copy credentials from production. This guard is not a deployment, proof of configured credentials, or authorization to execute transactions. Existing production behavior remains unchanged unless a staging marker or approved staging database is incorrectly applied.


## Reproducible operator deployment package

The candidate `Tests` workflow packages the exact PR head after API/browser regression, validates the ZIP and checks the unpacked runtime plus every JPG route on disposable local SQLite. Download artifact `wisata-staging-source` only from a successful run, verify `source-sha.txt` equals the approved candidate and `sha256sum -c SHA256SUMS`. The archive includes all tracked public assets and required runtime source, excludes spreadsheets, backup files, duplicate root static assets and CI/tests. No credentials or deployment execution in this job. This is a source bundle, not a Vercel build artifact.

Deploy only from a clean extraction linked by the operator to the existing **jogjawisata-interop-staging** project, not the normal project. Verify team/project identity, exact isolated Turso target, staging marker, explicit staging peer URLs, flags off, free quota and rollback before running a single manual deployment. Do not use an ordinary-project preview or link the project to main for automatic deployment. Keep the existing staging deployment until the new one passes health/readiness and asset smoke. Never publish or copy environment credentials. Record the actual deployment ID and source SHA, then perform the authorized staging gates separately. No production release or transaction approval is implied.


## Staging deployment startup incident — 30 November 2026

Deployment `dpl_CMdR4x5xPr9yxcGddbnMqd6cE5WZ`, source `7f26962`, built READY but returned HTTP 500 because import-time `init()` timed out on the approved remote Turso HTTPS transaction. The staging alias was rolled back to `dpl_ALCiQLMXouWycDor5WZXfmWQ61e9`. The dedicated staging marker now restores deferred migration with a lock and 30-second retry backoff; no SQLite fallback, and no DB-dependent request is allowed before successful initialization. Health is process liveness; readiness requires actual initialization plus durable transaction probe. CI and a fresh HTTPS readiness result must pass before activation. This does not prove the remote outage is resolved.

## Create-only staging partner credential extension

The two optional `WISATA_STAGING_HOTEL_PARTNER_TOKEN` and `WISATA_STAGING_TRANSPORT_PARTNER_TOKEN` bindings use the existing hotel and transport ownership identities, exclusively on the exact isolated Vercel staging database with the existing staging marker and serving slot. This avoids retrieving or rewriting the existing `PARTNER_KEYS` secret; old credentials continue to work. Credentials must be independent from each other, legacy partner credentials, reader, log, signing and staff credentials. The variables are not accepted in production, ordinary preview, or local runtime. Provision them only through the owner-reviewed protected environment workflow. Their presence alone is not an activation or acceptance result. No secret values in source, logs, or artifacts.

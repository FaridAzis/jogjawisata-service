# PM 29 Nov 2026 — provider preflight (audit only)

Status: BLOCKED for numbered implementation tasks until the canonical Contract 0.3.0 PR is approved and merged in Sapexxx/jogjatrip-itinerary. This is not a provider contract change, implementation PR, approval, deployment or acceptance result. The canonical main was inspected at 0.2.0; contract/0.3.0 was not found. Do not invent a parallel contract. Proposed values (2-minute schedule and 3 lines/provider) are provisional pending canonical decision.

## Preserve the existing candidates

GitHub compare against main, 29 Nov 2026:

| Provider | Existing draft | Main base | Ahead / behind | Changed files |
|---|---|---|---|---|
| Stay | #26 feat/booking-event-feed | 4bb7a5b07cd3b609db78f6cda76faaabb70ece7f | 15 / 0 | 17 |
| Trans | #25 feat/booking-event-feed | 5a1a64405fb5697cfcef69de7aaeb7cd8449caaa | 21 / 0 | 21 |
| Wisata | #5 feat/locked-business-checkout | 7fc9b1ca30586a3d3774ede9b98b9e7821aaa7f2 | 59 / 0 | 27 |

These are candidate branches, not live websites. No branch is behind main at this snapshot. Recheck before integrating. Wisata #5 is the broader candidate including checkout/catalogue/refund; do not replace it with the narrower event branch or old ZIP. Compare both histories when starting task 1. Keep durable journals, ownership fencing, exact amount verification, stable replay, and existing 0.2 checker.

## Prompt 2 — Stay (ordered implementation gates)

| Task | Reusable evidence | Remaining |
|---|---|---|
| 1 | src/booking-events.mjs, migrations 005–009, src/origin-checkout.mjs | Integrate candidate into new work branch, pin approved 0.3.0, run old/new checker; align event schema and capabilities. |
| 2 | src/lodging-interop.mjs hold/confirm/release | Add separate capability-gated confirmed cancel, policy, atomic stock/refund/event; do not change release semantics. |
| 3 | booking-event inbox and syncPeerEvents | Cron, durable cursor/backoff, syncState, provider-specific tokens, exact duplicate and failure tests. wrangler.jsonc currently has no schedule. |
| 4 | public/app.js candidate basket | Enforce max 3 per provider in backend and UI. normalize() currently permits 1–6 total, not 3 per provider. Both cards visible, contextual offers, remove individual line, distinguish outage/sold out. |
| 5 | origin-checkout single reference and exact proof | Separate review/hold from payment, show changed price/consent, no silent charge. |
| 6 | receipt and originStatus | Standard vocabulary, per-line vouchers and separate reservation/payment, not-charged explanation. |
| 7 | local refund ledger for unfulfilled lines | Confirmed-service cancellation, refund amount from provider, unaffected vouchers, mixed support. |
| 8 | existing event/transaction journals | canonical interop_log, traceparent, correlationId prefix, staff-only filter/export and privacy tests. |
| 9 | existing feature gates | FLAGS.md with safe defaults, owner, prerequisites and disable path. |
| 10 | lodging and browser regressions | Run 30-way last-room race and new tests, desktop/mobile staging evidence, log export. |

## Prompt 3 — Trans (ordered implementation gates)

| Task | Reusable evidence | Remaining |
|---|---|---|
| 1 | src/booking_events.rs, src/origin_checkout.rs, db migrations, latest 71c582b test | Integrate candidate and pin canonical 0.3.0; run all tests. Existing backend and browser CI were green on 71c582b. |
| 2 | src/interop.rs existing hold insert, 15-minute TTL | Confirmed cancel and 30-way last-vehicle atomic race, exact stock before/after, capability gating. |
| 3 | current origin checkout journal and payment reference | Currently requires preexisting rental and aborts all on definite hold rejection; new PM requires hold add-ons before rental and continue without definite rejected line (not charged), with GET-only unknown reconciliation. Design durable draft and hold/pay boundary, preserve fencing. |
| 4 | web/v2.js origin add-ons | Verify production entry route; move to /reservasi before create, 3 per provider (backend currently only 6 total), contextual cards and remove, optional skip. |
| 5 | origin payment simulation | explicit Bayar sekarang (simulasi); avoid pay-on-pickup for add-ons, keep no-addon rule provisional; separate staff status. |
| 6 | receipt and Cek Booking | canonical labels, per-line voucher and failed line explanation. |
| 7 | current secondary upselling | revise internal arrows, footer and Cara Reservasi. |
| 8 | local unfulfilled refund and provider fixture regression | separate confirmed cancel and provider policy refund; actual cross-provider refund evidence remains missing. |
| 9 | inbox and sync | Cron/backoff/syncState; wrangler.toml currently no schedule. |
| 10 | event/journal trace | canonical log, traceparent, correlation prefix, staff CSV and privacy. |
| 11 | existing gates | FLAGS.md and documented activation prerequisites. |

## Prompt 4 — Wisata (ordered implementation gates)

| Task | Reusable evidence | Remaining |
|---|---|---|
| 1 | #5 includes booking_events.py, basket_checkout.py, monitor, actual local and Turso workflows | preserve broader candidate; reconcile event branch, align approved canonical contract, tests. |
| 2 | interop.py confirm/release and existing provider states | separate reserved cancellation with policy, idempotent refund, event, capability. |
| 3 | staff sync + internal scheduler endpoint | staging schedule/backoff/syncState; verify Vercel plan before cron; on-open/pre-checkout refresh fallback. |
| 4 | public/index.html lines 2939 and 3117 still contain external reservation links in candidate | replace with informational previews; retain navigation to itinerary only as appropriate. |
| 5 | basket checkout exists in candidate | move into ticket selection flow; cap per provider and explicit disabled reason; contextual cards and multi-line summary. |
| 6 | payment reference, allocation, exact amount verification | two-phase review/hold/payment, show changed price and ask consent. |
| 7 | existing checkout receipt and Pesanan Saya | canonical status labels per product, vouchers and failed-line reason. |
| 8 | basket refund for verified unfulfilled service | paid-ticket cancellation and optional confirmed partner cancel, exact refund. |
| 9 | interop_monitor.py, booking/catalog feeds | canonical interop_log and correlation/traceparent, staff CSV, privacy and real receiver_action evidence. |
| 10 | addons.py ADDON_ENABLED defaults off; configured origin/token checks | FLAGS.md for all flags including webhook/feeds, staging variable prerequisites. |
| 11 | current official address per PM document; legacy alias exists | README and redirect plan only; no domain/config modification without approval. |

## Shared Prompt 6 and acceptance gate

All three: 5-step journey, contextual two cards, optional skip, 6 displayed offers plus see more, max 3 selected lines per provider, single total, real server hold expiration and countdown, safe re-hold, explicit provider outage, changed price approval, partial result and order-change indicator. Desktop and 390px mobile, 44px touch targets, contrast 4.5:1, aria-live, Indonesian canonical labels. Do not fake inventory, hold or payment in frontend.

Evidence required per numbered PR: legacy and new checker; old/new regressions; default-off flags and documented conditions; staged behavior and screenshots; correlationId trace CSV with no PII/secrets; actual inbox receiver_action; last-unit race; honest unfinished list. No main push, production deploy, production environment changes, live transactions or automatic merge. New numbered PRs start only after the canonical contract gate. This audit itself has no runtime/test changes and no staging evidence.

## Explicit differences to resolve from canonical contract

- Existing release may produce cancelled for unpaid holds; canonical adds released vocabulary. Do not reinterpret legacy 0.2 field; map/version according to agreed schema.
- Existing internal uppercase saga state and provider booking vocabularies are not the seven public PM statuses. Use additive mapping, do not collapse independent payment/reservation/settlement/refund/sync states.
- Existing hashes for externalRef/idempotency keys are not the requested correlationId prefix. Establish safe deterministic format and compatibility with in-flight legacy journals.
- Current local unfulfilled refund is not confirmed-service cancel or provider refund. Use negotiated cancelSupported and agreed policy, no replay of mutation on unknown.
- Do not silently extend cancellation or bookingEvents capabilities before canonical approval; PM values tagged SEPAKATI are proposals.


## Verified baseline CI and canonical review checklist (29 Nov, 23:52 WIB)

All 10 existing candidate workflows completed successfully, before the canonical upgrade:

| Provider | Pinned candidate | Successful runs |
|---|---|---|
| Stay | a7a7ce47a39326fa04a8fc7a19bf89a1d7cbdd2d | 46266123564, 46266123665, 46266123566, 46266123559 |
| Trans | 71c582ba59b1eca3117aca45bd68d5ebec3328f0 | 46267555637, 46267555553 |
| Wisata | ba4d9e6fa45a7576409d2d167f2be905ee3275d7 | 46266047938, 46266047937, 46266047978, 46266047967 |

Trans verify job 141360850445 explicitly reported 65 Node tests passed, 6 addon_interop and 3 booking_event Rust tests passed (filtered suites), and:
- PASS Rust Worker/D1 partial refund: terminal fixture evidence, wrong amount rejected, exact refund, voucher preserved, owner guard and replay.
- PASS actual Rust Worker/D1 origin checkout with provider fixtures: multiple offers, one receipt, lost response GET, replay, owner guard and reverse release.

These are baseline results only; do not describe provider fixture refunds as end-to-end actual provider refunds. Do not describe local or remote-storage tests as HTTPS staging acceptance.

### Concrete review points for the canonical PR

Source inspection of src/booking-events.mjs (Stay), src/booking_events.rs (Trans), and booking_events.py (Wisata) confirms all three emit provider:sequence eventId, nextCursor/hasMore, booking.created/booking.changed, previousStatus and occurredAt, with separate feed credentials. All three currently omit schemaVersion in their booking event payload; all also emit previousDate. Preserve previousDate compatibility (especially reschedules) while aligning the new schema; do not silently remove a legacy field. Existing status values are provider-specific, including uppercase Wisata values. Distinguish event status from the seven standardized public state fields. Catalogue feeds are already separate streams with provider:catalog:sequence IDs; avoid reusing their cursor as booking-event cursor.

Review the canonical contract before any numbered implementation:
- Existing 0.2 six operations and checker remain unchanged for legacy clients; new advertised operations and version checks are additive.
- Test payment amount mismatch with unchanged hold, exact reference replay and 0.2 unpaid confirm semantics.
- Test feed auth separation, monotonic ordering and cursor, schemaVersion, previousDate compatibility, no PII and no cursor advance on malformed or failed page.
- Test cancel only after reserved, capability disabled behavior, partner isolation, stable idempotent response, changed request rejection, policy refund amount, single stock restoration, event exactly once; release remains invalid for a reserved hold.
- Verify canonical interpretation of released vs cancelled without rewriting historical journal data; resolve unknown outcomes without claiming a terminal status.
- Confirm proposed 3 lines/type and 2-minute cadence are the approved values, not assumptions.
- Review correlationId prefix constraints against existing idempotency/reference length limits and W3C traceparent propagation; preserve in-flight legacy keys.
- Check status schema and log/CSV documentation plus flags template actually exist at the approved commit.

As of this review, canonical main still reports 0.2.0; the open PR list has no 0.3.0 contract PR. Numbered provider implementation remains gated. This is evidence and review preparation only; no runtime changes or new tests executed by this audit.

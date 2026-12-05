# FLAGS.md — PM preflight inventory (draft)

Baseline `ba4d9e6fa45a7576409d2d167f2be905ee3275d7`. Contract 0.3 [PR #43](https://github.com/Sapexxx/jogjatrip-itinerary/pull/43) was merged on 30 November 2026; final contract head [`2b6e8f2`](https://github.com/Sapexxx/jogjatrip-itinerary/commit/2b6e8f2f830761bbcf41d06a920dc1f538a052c1). Merge is not authorization to activate. This records source-code defaults, not deployed settings. Authorized repository operator owns each flag; activation requires PM release gates and staging acceptance. No settings or credentials changed. New features default off; preserve legacy 0.2 operations.

| Flag or gate | Observed default | Proposed activation condition | Disable |
| --- | --- | --- | --- |
| `ADDON_ENABLED` | Off unless stripped lowercase true | Both staging peer URLs/tokens and basket/payment/recovery tests | Set false after draining |
| `CATALOG_EVENT_SYNC_ENABLED` | Off unless exact true | Separate reader credentials and cursor tests | Set false |
| `BOOKING_EVENT_SCOPE / BOOKING_EVENT_HOTEL_TOKEN / BOOKING_EVENT_TRANSPORT_TOKEN` | Off without scope and credentials; requires BOOKING_EVENT_SYNC_ENABLED | Verified staging scope, separate tokens, backoff and cursor tests | Stop scheduler and remove outbound reader credentials |
| `BOOKING_EVENT_FEED_KEYS` | Off without reader credentials | Separate reader credentials and event schema | Revoke dedicated reader credentials |
| `BOOKING_EVENT_SYNC_SECRET` | No authenticated scheduler without valid dedicated secret | Tested isolated scheduler | Stop scheduler and revoke scheduler secret |
| `WEBHOOK_SECRET / WEBHOOK_URLS` | Off if either empty | Approved staging URLs, signing secret and privacy review | Unset destination URLs |
| `WEBHOOK_INCLUDE_PII` | Off unless exact 1 | Keep off for interoperability acceptance | Set 0 |
| `Existing provider simulated payment` | Already supported without separate payment flag | Preserve existing 0.2 semantics; review new 0.3 extensions separately | Do not disable legacy confirm |
| `BOOKING_EVENT_SYNC_ENABLED` | Off unless exact true | Scope and separate peer reader tokens; cursor and backoff tests | Stop new pulls; preserve inbox and cursor |
| `BOOKING_EVENT_CANONICAL_ENABLED` | Off unless exact true | Canonical mapping approved; all transitions and reader acceptance proven | Restore legacy projection; preserve outbox |
| `INTEROP_CANCEL_ENABLED` | Off unless exact true | Provider policy, durable cancellation journal, GET/replay proof, consumer compatibility | Disable new cancellations; preserve GET and replay |
| `BASKET_CANCEL_ENABLED` | Off unless exact true | Paid-line identity, provider cancellation proof and settlement tests | Stop new cancellation requests after draining |
| `BASKET_RECOVERY_ENABLED` | Off unless exact true | Valid staging/production scope, scheduler, 2-minute cadence and 30-minute escalation evidence | Drain/reconcile outstanding orders before disabling |
| `BASKET_REVIEW_RETRY_ENABLED` / `INTEROP_CORRELATION_ENABLED` | Off unless both exact true for review retry | Stable order/line IDs, consent, retry and price change tests | Disable new retry attempts after draining |

## Pending

Reconcile with the approved canonical template. Explicit opt-in gates for booking sync and cancellation are now implemented; verify scope, dependencies and rollback in staging. Test missing/false/true values, credential separation, and safe drain/reconciliation before activation. Never turn off recovery for outstanding transactions. Verify staging settings without printing secrets. Production remains unchanged. This inventory does not complete the PM flag implementation task.

## Candidate cancellation implementation

`INTEROP_CANCEL_ENABLED` defaults off; exact string `true` enables new cancellation requests. Existing successful cancellation replay remains accessible after flag off. Owner: Wisata developer/operator. Do not enable on staging or production until canonical event/status mapping, capability acceptance, durable journal tests and the PM gates are complete. Cancellation follows existing ticket policy (100% at >=3 days, 50% at 1–2 days, not allowed same day or after), and only refunds a reservation with explicit simulated payment proof. When enabled, a legacy reserved ticket with no payment reference may be cancelled under the same date policy; CANCEL, replay and GET report not_applicable and zero refund, without creating a receipt or reversal. Canonical v1 projection is implemented on the candidate and advertised only with explicit opt-in, a valid reader configuration and durable, readable journals. Remote event coverage and acceptance still require evidence. Rollback: false for new cancellations; preserve journal and GET/replay.

## Release gate

Owner of each gate: repository/deployment operator; production activation requires owner and PM authorization per the merged contract. Verify actual staging and production settings independently (do not log secret values). Preserve legacy 0.2 wire and advertise 0.3.0 only after all four consumers are compatible in production. No flag is changed by this documentation; staging acceptance and activation remain open.

## Scheduler candidate

The existing authenticated Vercel cron endpoint is `/api/v1/internal/booking-events/cron`. The runtime requires a distinct `CRON_SECRET`, `BOOKING_EVENT_SCOPE`, and independently enabled `BOOKING_EVENT_SYNC_ENABLED` / `BASKET_RECOVERY_ENABLED`; the next healthy poll is aligned to the two-minute slot. Configure Vercel Cron only after confirming the project plan supports the intended interval; proposed `crons` entry is `{"path":"/api/v1/internal/booking-events/cron","schedule":"*/2 * * * *"}`. If the plan cannot schedule every two minutes, use the fastest supported approved schedule, retain on-demand recheck before checkout, and record actual lag. No `vercel.json` cron or deployment setting is changed here. Keep reader, partner, staff and scheduler credentials distinct and preserve recovery journals during rollout.

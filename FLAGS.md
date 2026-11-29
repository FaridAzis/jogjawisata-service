# FLAGS.md — PM preflight inventory (draft)

Baseline `ba4d9e6fa45a7576409d2d167f2be905ee3275d7`. Contract 0.3 [PR #43](https://github.com/Sapexxx/jogjatrip-itinerary/pull/43) remains unmerged. This records source-code defaults, not deployed settings. Authorized repository operator owns each flag; activation requires PM release gates and staging acceptance. No settings or credentials changed. New features default off; preserve legacy 0.2 operations.

| Flag or gate | Observed default | Proposed activation condition | Disable |
| --- | --- | --- | --- |
| `ADDON_ENABLED` | Off unless stripped lowercase true | Both staging peer URLs/tokens and basket/payment/recovery tests | Set false after draining |
| `CATALOG_EVENT_SYNC_ENABLED` | Off unless exact true | Separate reader credentials and cursor tests | Set false |
| `BOOKING_EVENT_SCOPE / BOOKING_EVENT_HOTEL_TOKEN / BOOKING_EVENT_TRANSPORT_TOKEN` | Off without scope and credentials; explicit booking-sync flag absent | Verified staging scope, separate tokens, backoff and cursor tests | Stop scheduler and remove outbound reader credentials |
| `BOOKING_EVENT_FEED_KEYS` | Off without reader credentials | Separate reader credentials and event schema | Revoke dedicated reader credentials |
| `BOOKING_EVENT_SYNC_SECRET` | No authenticated scheduler without valid dedicated secret | Tested isolated scheduler | Stop scheduler and revoke scheduler secret |
| `WEBHOOK_SECRET / WEBHOOK_URLS` | Off if either empty | Approved staging URLs, signing secret and privacy review | Unset destination URLs |
| `WEBHOOK_INCLUDE_PII` | Off unless exact 1 | Keep off for interoperability acceptance | Set 0 |
| `Existing provider simulated payment` | Already supported without separate payment flag | Preserve existing 0.2 semantics; review new 0.3 extensions separately | Do not disable legacy confirm |

## Pending

Reconcile with the approved canonical template. Add explicit opt-in gates for new booking-feed scheduling and cancellation where absent. Test missing/false/true values, credential separation, and safe drain/reconciliation before activation. Never turn off recovery for outstanding transactions. Verify staging settings without printing secrets. Production remains unchanged. This inventory does not complete the PM flag implementation task.

# JogjaWisata — Exchange, Understand, Utilize candidate

This extends the locked checkout branch with the event feed/inbox from draft PR #4. No shared Contract 0.2 mutation; other repositories and production are unchanged.

## Data flow
1. A committed booking insert, relevant update or delete appends a durable outbox record in the same transaction. Rollback produces no event. The independently authenticated cursor feed accepts hotel, transport and itinerary credentials. Expiry is emitted when the existing lazy expiry operation changes a booking; authoritative availability already excludes expired holds.
2. Staff POST /api/v1/admin/booking-events/sync or scheduler POST /api/v1/internal/booking-events/sync pulls bounded pages from exact scope-specific Hotel and Transport origins. Scheduler requires its own BOOKING_EVENT_SYNC_SECRET; the job is not yet configured or scheduled. Cursor and inbox are isolated by scope and deduplicated by provider+sequence.
3. Customer-owned GET /api/v1/bookings/{code}/addon-revisions returns cursors only, not other customers' event data. On the payment view the client checks revisions every 15 seconds; on revision change or after 60 seconds it re-fetches authoritative offers. Before selected add-on checkout it re-fetches again. Matching uses resource/period/price, not short-lived signed offer IDs alone. A lost or changed selection requires explicit review before payment, even if all add-ons disappear. Holds remain the final atomic validation; events do not subtract stock.
4. Staff GET /api/v1/admin/interop-monitor renders actual traces, incoming/outgoing event records and cursors. Request/response summaries use strict allowlists and hashed opaque identifiers; raw headers, contact data, signed offers, tokens and vouchers are not retained. Outbound operations propagate X-Trace-ID. Trace writes are best-effort, bounded to the latest 5000; transaction and event journals remain authoritative. Offer snapshots record observed counts/remaining/price, not invented historical stock.

## Verification
Local API tests: transaction rollback, duplicate/cursor, scheduler credentials, scope isolation, owner-only revisions, authoritative offer read changing from available to sold-out with no ticket mutation, privacy-minimized trace. Browser fixtures exercise event-driven refresh, removal of unavailable selection, explicit review and no payment write.

## Remaining
- Configure actual scoped peer credentials and external scheduler on isolated staging; verify real six-direction delivery and itinerary consumer support. Job accepts POST and does not assume Vercel cron support.
- Hotel/Transport feed currently only booking events. Product creation, catalog price/detail updates, full refund, exact transactional stock-before/after and trace propagation by all peers need further provider implementation. Periodic live reads cover changes not yet signaled.
- Feed retention, bounded historical backfill, resolution of an unknown hold without its ID, remote Turso migration tests and HTTPS acceptance remain open. No production writes are used for testing.

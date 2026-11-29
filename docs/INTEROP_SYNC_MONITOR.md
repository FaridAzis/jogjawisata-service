# JogjaWisata — Exchange, Understand, Utilize candidate

This extends the locked checkout branch with the event feed/inbox from draft PR #4. No shared Contract 0.2 mutation or production deployment. Peer implementation candidates are in their own draft branches.

## Data flow
1. A committed booking insert, relevant update or delete appends a durable outbox record in the same transaction. Rollback produces no event. The independently authenticated cursor feed accepts hotel, transport and itinerary credentials. Expiry is emitted when the existing lazy expiry operation changes a booking; authoritative availability already excludes expired holds.
2. Staff POST /api/v1/admin/booking-events/sync or scheduler POST /api/v1/internal/booking-events/sync pulls bounded pages from exact scope-specific Hotel and Transport origins. Scheduler requires its own BOOKING_EVENT_SYNC_SECRET; the job is not yet configured or scheduled. Cursor and inbox are isolated by scope and deduplicated by provider+sequence.
3. Customer-owned GET /api/v1/bookings/{code}/addon-revisions returns cursors only, not other customers' event data. On the payment view the client checks revisions every 15 seconds; on revision change or after 60 seconds it re-fetches authoritative offers. Before selected add-on checkout it re-fetches again. Matching uses resource/period/price, not short-lived signed offer IDs alone. A lost or changed selection requires explicit review before payment, even if all add-ons disappear. Holds remain the final atomic validation; events do not subtract stock.
4. Staff GET /api/v1/admin/interop-monitor renders actual traces, incoming/outgoing event records and cursors. Request/response summaries use strict allowlists and hashed opaque identifiers; raw headers, contact data, signed offers, tokens and vouchers are not retained. Outbound operations propagate X-Trace-ID. Trace writes are best-effort, bounded to the latest 5000; transaction and event journals remain authoritative. Offer snapshots record observed counts/remaining/price, not invented historical stock.

## Verification
Local API tests: transaction rollback, duplicate/cursor, scheduler credentials, scope isolation, owner-only revisions, authoritative offer read changing from available to sold-out with no ticket mutation, privacy-minimized trace. Browser fixtures exercise event-driven refresh, removal of unavailable selection, explicit review and no payment write.

## Verified local six-direction baseline

Commit 0be9e6229852f203fc39d0f345d5a252dfee5eaf, Actions run 46257020933:
actual booking-event HTTP feeds into all three provider implementations, including
scope-separated inboxes, cursor replay and paid event evidence. Hotel uses its
actual consumer with a loopback transport adapter; Transport uses the compiled
Worker and a separate loopback-only fixture scope. This is not HTTPS staging.
Pre-confirm hold coverage, automatic scheduling and itinerary consumption are
not established by this run.

## Separate catalogue invalidation candidate

Wisata adds a transactional catalogue outbox for destination creation, deletion,
and changed catalogue details, prices or daily quota. GET
`/api/v1/interop/catalog-events?after=0&limit=50` uses the existing scoped feed
credentials, a separate sequence and event ID namespace, bounded pagination,
and no-store responses. Events provide resourceId, event type, priceChanged
and capacityChanged flags and timestamp. These flags are invalidation signals,
not historical remaining stock, prices, or payment evidence. Consumers must
re-read the authoritative provider API; no event modifies inventory.
Existing booking feeds and Contract 0.2 remain unchanged. Existing destinations
are not retroactively emitted; initial synchronization requires a live catalogue
read. New seed inserts emit creation events. All three provider candidates publish and consume the independent stream. Local Actions run 46264415223 verified all six catalogue directions with actual HTTP feeds, independent scoped inboxes, pagination and replay. Transport stock override mutation was observed through live Wisata offer reads. The admin monitor exposes scoped catalogue cursors, incoming invalidation flags and separate booking/catalogue sync results. Catalogue sync is opt-in via CATALOG_EVENT_SYNC_ENABLED=true; scheduler must call both sync endpoints. Hotel and Transport checkout revision checks are separate candidate commits, pending CI. Signals never substitute for authoritative holds.

## Remaining
- Configure actual scoped peer credentials and external scheduler on isolated staging; verify six-direction delivery over HTTPS and itinerary consumer support. Job accepts POST and does not assume Vercel cron support.
- Transport catalogue prices/details are static build data; only mutable stock overrides emit catalogue invalidations. Full confirmed refund, exact transactional stock-before/after, automatic event scheduling and trace propagation by all peers are not proven. Periodic live reads and final holds remain authoritative.
- Feed retention, bounded historical backfill, resolution of an unknown hold without its ID, remote Turso migration tests and HTTPS acceptance remain open. No production writes are used for testing.

# Candidate public status vocabulary

- `orderStatus`: `draft`, `awaiting_payment`, `paid`, `partially_fulfilled`, `cancelled`
- `reservationState`: `awaiting_payment`, `reserved`, `released`, `expired`, `cancelled`
- `paymentState`: `unpaid`, `paid`, `failed`, `refunded`
- `settlementState`: `allocated`, `reversed`
- `cancellationState`: `none`, `requested`, `done`, `rejected`
- `refundState`: `none`, `pending`, `done`
- `syncState`: `current`, `lagging`, `failed`

Reservation labels: Ditahan, Terkonfirmasi, Dilepas, Kedaluwarsa, Dibatalkan. Payment labels: Belum dibayar, Dibayar (simulasi), Gagal, Dikembalikan (simulasi). Preserve old 0.2 wire values; do not collapse old partial/expired/not-applicable payment or ambiguous saga states into a false terminal status. Mapping and event-status semantics require canonical review. Proposed max 3 lines per partner type, one hold per line. Cadence proposed 2 minutes.

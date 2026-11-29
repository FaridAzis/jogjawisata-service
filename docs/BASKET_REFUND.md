# Origin refund simulation: unfulfilled add-ons

Contract 0.2 only provides release for an unconfirmed hold. Hotel and Transport main implementations reject release of a confirmed hold. This candidate does not invent a provider cancellation/refund endpoint and does not change the shared contract.

After a paid partial basket, GET reconciliation can record a failed line as unpaid only on matching hold/provider/externalRef and terminal cancelled/expired state. A customer may explicitly request a simulated origin refund for one or more such lines; fresh GET proof including exact held amount is required. Every selected new line must pass before any local refund is written. The refund ledger is immutable, unique per item, uses journal amounts and stable references, and is committed atomically with the order claim release. Replays do not call providers or refund again. No remote mutation or real transfer occurs.

Gross simulated payment = verified allocations + pending allocations + refunded unallocated amounts. Net paid = gross minus recorded simulated refund. Main ticket and confirmed services remain valid. Order status remains partial rather than reporting an all-service success. The UI shows original payment, net paid, refund amount/reference and provider vouchers separately.

Confirmed-service cancellation/refund and whole-basket refund remain unavailable until an actual provider refund operation exists. The UI links basket owners to detailed status instead of offering misleading standalone ticket refund or reschedule. Unknown hold without ID remains unresolved. Local tests prove ledger accounting, replay, fresh evidence and no provider writes, not live remote refund acceptance.

## Release proof hardening (Step 11)

Origin compensation now requires an authoritative GET of the exact provider hold after a single release attempt, even when the release response reports a terminal error or times out. Identity, external reference, terminal reservation, unpaid status and integer held amount must match. Until proven, local cancellation is blocked and recovery remains GET-only. Refund proof uses the same strict identity and integer amount predicate, using the expected journal amount for paid baskets. The isolated actual-provider regression adds unpaid compensation/replay and confirmed-release/refund rejection checks. This is not an implementation of confirmed-service or whole-basket refunds; those remain unsupported by Contract 0.2.

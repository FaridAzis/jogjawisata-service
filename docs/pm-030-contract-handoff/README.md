# Contract 0.3.0 — review handoff, NOT canonical

Prepared from actual canonical Contract 0.2.0 and Wisata payment schema for the JogjaTrip developer, who owns Prompt 1. Not an approved contract, not a parallel contract for providers, and not a replacement of any runtime file. Source blobs: canonical YAML 69459891fbc8dce073bc804f982a20149e857094; Wisata YAML 847f8f77765134deaacc153168ab2f59ddb7f6b1; canonical capability schema 891574d8eeba212908fb97ee360153022095529f; canonical hold schema 60b0f56eb1645b9def5eaac9912935b3e620566d.

Includes proposed additive YAML and 8 JSON schemas, status vocabulary, log and flag documents. The existing six paths and old wire status values remain intact except the optional confirm body and added capabilities/version acceptance. Preserve previousDate in event schema for existing reschedule feeds. New feed schema requires schemaVersion. Values tagged SEPAKATI remain proposals.

Outstanding: review canonical event status semantics, cancellation policy and refund outcome, per-line correlation/reference compatibility, release vocabulary versus 0.2, optional amount in payment proof and 0.3 capability negotiation. Align YAML and JSON Schema with the canonical generator/validator. Extend the existing checker (payment mismatch and unchanged hold, replay, separate reader auth and monotonic feed, cancel reserved only, stock/refund/event once, legacy behavior unchanged); test old fixtures and new provider fixtures. The candidate checker has now passed its disposable legacy and modern fixture runs; it has NOT been integrated into the canonical repository, run against actual 0.3 providers, or reviewed by the contract owner. No implementation of Prompt 2–5 is authorized by this draft.

Owner should integrate only reviewed changes in canonical contract/0.3.0 and open the single PR requested by PM; three provider developers review it. Do not merge or deploy this handoff into any runtime.

## Verified review evidence — 30 Nov 2026, 00:01 WIB

Candidate commit: 6cfb76306a3dc930e2968f5518388e130dc5cf15.
[CI run 46287129166](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46287129166), job 141422208070, completed success.

| Disposable fixture | PASS | FAIL | SKIP |
|---|---:|---:|---:|
| 0.2.0 | 26 | 0 | 3 |
| 0.3.0 | 40 | 0 | 0 |

The 0.2 fixture skipped unadvertised optional operations; the 0.3 fixture passed separate event-reader auth, cursor pagination, invalid payment amount with unchanged hold, payment reference/voucher proof, changed replay rejection, cancellation ownership, reserved-only cancellation, refund bound and single stock restoration. The harness reported 2/2 tests passed. This is synthetic-fixture evidence, not actual provider/staging acceptance, canonical approval, or proof that the OpenAPI YAML itself has been validated by the canonical toolchain. The original 0.2 fixture supplied by JogjaTrip is a consumer fetch mock, not the HTTP fixture used here.

### Handoff to contract owner
Review this folder against PM Prompt 1 and the live canonical repository. Integrate only reviewed changes on contract/0.3.0, preserve canonical paths and generators, review unsettled semantics, run the original and candidate checkers with canonical fixtures and provider test environments, and open the single canonical PR. The candidate checker intentionally permits only disposable 127.0.0.1 HTTP; do not remove that safety boundary to test production. Share the approved merged commit SHA so all three providers can pin the same revision. Until then no numbered provider implementation starts under the PM gate.

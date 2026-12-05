# Pemetaan status JogjaWisata

Usulan untuk review pemilik sistem dan PM berdasarkan interop.py, basket_checkout.py, addons.py dan booking_events.py. Acuan keputusan PM 30 November 2026 dan PR JogjaTrip #43 commit 2b6e8f2f830761bbcf41d06a920dc1f538a052c1. Penyedia tetap mengumumkan 0.2.0.

| Dimensi | Bukti lokal | Proyeksi dan batas |
| --- | --- | --- |
| orderStatus | PREPARING, PAID_CONFIRMING, CONFIRMED, PARTIAL, CONFIRM_UNKNOWN | Sebelum bayar gunakan awaiting_payment saat hold siap. Confirm dengan hasil tidak pasti menjadi pending_confirmation. CONFIRMED dengan jurnal paid menjadi paid. PARTIAL dengan kegagalan pasti menjadi partially_fulfilled. LEGACY_REVIEW memerlukan rekonsiliasi. |
| reservationState | bookings.status PENDING, PAID, EXPIRED, CANCELLED | awaiting_payment, reserved, expired, cancelled. Bila operasi release tercatat, proyeksi tampilan menjadi released. Wire release 0.2 tetap cancelled. |
| paymentState | basket_orders.payment_state, pembayaran per baris, basket_refunds.amount | paid berasal dari bukti pembayaran. Untuk transaksi tanpa pembayaran gunakan not_applicable bila dibuktikan, dan pertahankan ketidakpastian bila bukti belum tersedia. Refund dibandingkan terhadap nominal yang dibayar untuk membedakan refunded dan partially_refunded. |
| settlementState | allocatedTotal dan baris paid yang CONFIRMED | allocated untuk nilai yang dialokasikan. Refund pada baris gagal sebelum alokasi tercatat sebagai not_allocated di kode lama. Pembalikan atas alokasi yang sudah terjadi memerlukan jurnal reversed sejumlah refundAmount. |
| cancellationState | RELEASED dan RELEASE_UNKNOWN pada jurnal add-on | Release hold berbeda dari pembatalan setelah bayar. State requested, done dan rejected memerlukan bukti hasil operasi cancel. |
| refundState | basket_refunds berisi satu entri per baris yang dikembalikan | none tanpa pengajuan, done bila entri refund final ada. Respons lama memakai refunded pada refundState baris dan partially_refunded pada refundState induk. |
| syncState | booking_events.py menyimpan event dan cursor per pembaca | Cursor saja tidak cukup untuk menyatakan current. Penentuan current, lagging dan failed membutuhkan hasil penarikan, waktu sukses dan kegagalan yang tercatat. |

Persetujuan pemetaan, pengumuman schemaVersion 1 dan bukti integrasi staging masih terbuka; jurnal pembatalan berbayar sudah tersedia di kandidat, dengan flag default off.

## Candidate runtime projection

Origin responses preserve legacy fields and add orderStatus, order.canonical and addons[].canonical. Unknown reservation/payment evidence remains null; pending cancellation is not success. Scoped sync evidence is read from scheduler journal; four-minute freshness is a conservative candidate threshold, not measured SLA. Approval and staging evidence remain mandatory. Primary and per-line cancellation journals now exist behind disabled-by-default flags.

### Candidate cancellation wire and receipt
With `INTEROP_CANCEL_ENABLED=false`, the historical 0.2 empty-confirm ticket projection remains unchanged (`paid` without a receipt); this is not proof of payment. With the new cancellation feature explicitly enabled after the PM consumer gate, an unreceipted reserved ticket projects `not_applicable`, matching CANCEL/replay/GET with zero refund. Paid cancellations retain the original simulated receipt and `paidAt` in GET; `refundAmount` is the journal amount, not a derived guess. No production flag or contract advertisement is changed.

### Final 0.3 reconciliation gate

Final contract head `2b6e8f2` requires GET after successful CANCEL to return the persisted refundAmount, including zero, with historical receipt when paid. Origin refund proof rejects missing, mismatched or unsafe integer amounts (maximum 9007199254740991 IDR). Legacy unpaid cancellation creates no fictional refund or reversal; RELEASE remains a distinct operation. Source inspection and local regression are not remote acceptance. Verify original receipt, hold identity, replay, policy, events and allocation in isolated staging before activation.

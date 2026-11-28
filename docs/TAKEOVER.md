# Serah terima teknis — Wisata Jogja

Basis: ZIP Jogja_wista, commit 8d53f74743c2c714a36c788f28f72edbe7ae46ac. Desain, aset, katalog dan route API lama dipertahankan. Tidak ada perubahan pada deployment lama atau database produksi.

## Perbaikan
- Adapter libSQL menggunakan stream transaksi yang sama untuk BEGIN, operasi SQL, commit, rollback. HTTPS/libsql dinormalisasi ke WSS karena transaksi interaktif diperlukan.
- `BEGIN IMMEDIATE` mengambil write lock sebelum pengecekan kuota, dengan UPDATE tanpa baris yang cocok. Retry HOLD memeriksa idempotency di dalam lock; retry confirm dengan key sama dan payload berbeda ditolak.
- Cursor membawa rowcount dan lastrowid dari SDK; koneksi remote yang salah tidak fallback ke SQLite lokal.
- Migrasi dan seed awal di bawah write transaction; tidak menghapus data. Probe readiness menguji transaksi dan schema booking. Mutasi interop di Vercel ditolak jika database tidak persisten.
- Pengujian adapter lokal menggunakan SQLite sebagai stand-in SDK, bukan bukti koneksi Turso produksi.

## Tahap deployment (staging dahulu)
1. Dengan persetujuan pemilik awal, buat repository GitHub baru atau fork yang bisa dikelola. Upload source ZIP hasil perbaikan; jangan commit secret atau database pelanggan.
2. Jalankan CI: `python -m pip install -r requirements.txt pytest` dan `python -m pytest test_api.py test_interop.py test_interop_0_2.py test_addons.py test_db_turso.py -q`. Workflow browser yang sudah ada tetap berlaku.
3. Hubungkan Vercel ke repository. Gunakan database Turso staging terpisah, jangan overwrite database lama. Environment variables pada project server:
   - `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN` (database milikmu; jangan dibagikan di repo)
   - `PARTNER_KEYS` (format `hotel:<secret>,transport:<secret>,itinerary:<secret>`; gunakan token unik baru)
   - `INTEROP_OFFER_SIGNING_KEY` (minimal 32 karakter, disarankan 64 hex), `SECRET_KEY` (random, stabil)
   - `ADMIN_EMAIL`, `ADMIN_PASSWORD` (kuat, nondefault), `ADMIN_TOKEN` (random, nondefault)
   - `HOTEL_API_URL`, `TRANSPORT_API_URL` bila perlu override; lihat integrations.py untuk semua pengaturan.
   - Konfirmasi akun admin lama tidak memakai password default sebelum expose publik.
4. Redeploy. GET `/api/v1/interop/capabilities` dengan Bearer token partner hotel harus 200, contract 0.2.0, provider wisata, durableStorage true, holds true, holdTtlMinutes 15, paymentSupported true, paymentMode simulated, entityTypes tourist_attraction.
5. Jalankan `tools/interop-contract-check.mjs` dengan opsi yang didokumentasikan pada `docs/INTEROP_0.2.md` di staging. Verifikasi HOLD, confirm, retry, release, pembacaan setelah restart, dan kuota pada request bersamaan dengan data uji saja. Pastikan tes Turso live benar-benar berhasil.
6. Baru setelah lulus, pertahankan URL lama melalui akses proyek Vercel yang sah atau putuskan URL baru bersama tim. Jika URL baru, sesuaikan allowlist dan konfigurasi semua konsumen, termasuk JogjaStay. Simpan secret partner di Cloudflare; aktifkan flag checkout hanya setelah capability dan smoke test berhasil.

## Batasan
Lingkungan lokal saat pembuatan paket tidak memiliki Flask/libSQL dan tidak dapat mengunduh dependensi. Tes adapter menggunakan stand-in lulus, tetapi suite API/browser dan koneksi database remote wajib dijalankan sebelum produksi. Tidak ada credential, data pengguna, ataupun deployment produksi yang diubah oleh paket ini.

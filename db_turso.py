"""
db_turso.py — Database adapter untuk Wisata Jogja.

Menyediakan API yang kompatibel dengan sqlite3 untuk:
  - SQLite lokal   (default; dev, CI, test)
  - Turso/libSQL   (production; jika TURSO_DATABASE_URL dan TURSO_AUTH_TOKEN di-set)

Penggunaan (sama persis dengan sqlite3):
    from db_turso import connect, is_turso_configured, is_durable

    conn = connect()           # mengembalikan sqlite3.Connection atau LibsqlConnection
    conn.execute(sql, params)  # kompatibel
    conn.commit()
    conn.close()

W2 contract:
  - is_turso_configured() → True jika URL + token tersedia
  - is_durable()          → True hanya setelah probe transaksi berhasil (fail-closed)
"""

import os
import sqlite3
import threading
import time
import logging

logger = logging.getLogger(__name__)

# ── Konfigurasi ────────────────────────────────────────────────────────────────
TURSO_DATABASE_URL = os.getenv("TURSO_DATABASE_URL", "").strip()
TURSO_AUTH_TOKEN   = os.getenv("TURSO_AUTH_TOKEN", "").strip()

# Cache probe result (thread-safe)
_probe_lock    = threading.Lock()
_probe_result  = None   # None = belum di-probe, True = OK, False = gagal
_probe_time    = 0.0
PROBE_TTL      = 60.0   # detik — re-probe setiap 60 detik


def is_turso_configured() -> bool:
    """
    True hanya jika TURSO_DATABASE_URL dan TURSO_AUTH_TOKEN keduanya di-set
    DAN URL berformat libsql:// atau https://.
    Tidak melakukan koneksi; gunakan is_durable() untuk probe aktual.
    """
    if not TURSO_DATABASE_URL or not TURSO_AUTH_TOKEN:
        return False
    return TURSO_DATABASE_URL.startswith(("libsql://", "https://", "wss://"))


def _transaction_url():
    # HTTP transport libsql-client does not support interactive transactions.
    if TURSO_DATABASE_URL.startswith(("https://", "libsql://")):
        return "wss://" + TURSO_DATABASE_URL.split("://", 1)[1]
    return TURSO_DATABASE_URL


def _do_probe() -> bool:
    """
    Uji stream transaksi, izin tulis dan schema booking di Turso.
    Kembalikan True jika berhasil, False jika error apapun.
    """
    if not is_turso_configured():
        return False
    try:
        import libsql_client  # type: ignore
    except ImportError:
        logger.warning("libsql_client tidak terinstall; Turso tidak aktif. "
                       "Jalankan: pip install libsql-client")
        return False
    try:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            result = conn.execute("SELECT 1 FROM bookings LIMIT 1")
            result.fetchall()
            conn.rollback()
            return True
        finally:
            conn.close()
    except Exception:
        logger.warning("Turso transaction probe failed")
        return False


def is_durable() -> bool:
    """
    True HANYA jika Turso terkonfigurasi DAN probe aktual berhasil.
    Fail-closed: jika probe gagal atau tidak dikonfigurasi → False.
    Hasil di-cache selama PROBE_TTL detik untuk menghindari overhead per-request.
    """
    global _probe_result, _probe_time
    if not is_turso_configured():
        return False
    with _probe_lock:
        now = time.monotonic()
        if _probe_result is None or (now - _probe_time) > PROBE_TTL:
            _probe_result = _do_probe()
            _probe_time   = now
        return bool(_probe_result)


def invalidate_probe():
    """Reset cache probe (untuk test)."""
    global _probe_result, _probe_time
    with _probe_lock:
        _probe_result = None
        _probe_time   = 0.0


# ── LibsqlConnection wrapper ────────────────────────────────────────────────────

class LibsqlRow:
    """Wrapper agar row Turso berperilaku seperti sqlite3.Row (akses via nama kolom)."""
    def __init__(self, columns, values):
        self._columns = columns
        self._values  = values
        self._map     = {c: v for c, v in zip(columns, values)}

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._map[key]

    def keys(self):
        return self._columns

    def __iter__(self):
        return iter(self._values)

    def get(self, key, default=None):
        return self._map.get(key, default)


class LibsqlCursor:
    """Cursor minimal kompatibel dengan sqlite3.Cursor."""
    def __init__(self, client, columns=None, rows=None, rowcount=-1, lastrowid=None):
        self._client  = client
        self._columns = columns or []
        self._rows    = [LibsqlRow(self._columns, list(r)) for r in (rows or [])]
        self._idx     = 0
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def fetchone(self):
        if self._idx < len(self._rows):
            row = self._rows[self._idx]; self._idx += 1; return row
        return None

    def fetchall(self):
        result = self._rows[self._idx:]
        self._idx = len(self._rows)
        return result

    def __iter__(self):
        return iter(self._rows[self._idx:])


class LibsqlConnection:
    """SQLite-compatible subset using a single interactive remote transaction.

    Mutations stay in the same remote stream until commit/rollback. A failed
    remote configuration must never fall back to a different local database.
    """
    def __init__(self, client):
        self._client = client
        self._tx = None

    def _begin(self, immediate=False):
        if self._tx is not None:
            raise sqlite3.OperationalError("cannot start a transaction within a transaction")
        self._tx = self._client.transaction()
        if immediate:
            try:
                # SDK starts with BEGIN (deferred). Obtain SQLite's write lock
                # before reading ticket quota or idempotency rows.
                self._tx.execute("UPDATE bookings SET status=status WHERE 0")
            except Exception:
                self.rollback()
                raise

    def execute(self, sql, params=()):
        command = sql.strip().rstrip(';').upper()
        if command in ("BEGIN", "BEGIN TRANSACTION", "BEGIN IMMEDIATE"):
            self._begin(command == "BEGIN IMMEDIATE")
            return LibsqlCursor(self._client)
        if command in ("COMMIT", "END"):
            self.commit()
            return LibsqlCursor(self._client)
        if command == "ROLLBACK":
            self.rollback()
            return LibsqlCursor(self._client)
        kind = command.split(None, 1)[0] if command else ""
        if kind in {"INSERT", "UPDATE", "DELETE", "REPLACE"} and self._tx is None:
            self._begin()
        executor = self._tx if self._tx is not None else self._client
        result = executor.execute(sql, list(params))
        return LibsqlCursor(self._client, list(result.columns), result.rows,
                            rowcount=result.rows_affected if kind in {"INSERT", "UPDATE", "DELETE", "REPLACE"} else -1,
                            lastrowid=result.last_insert_rowid)

    def executemany(self, sql, seq_of_params):
        count = 0
        for params in seq_of_params:
            cur = self.execute(sql, params)
            count += max(cur.rowcount, 0)
        return LibsqlCursor(self._client, rowcount=count)

    def executescript(self, script):
        # Existing schema scripts contain plain SQLite DDL. Batch is atomic.
        self.commit()
        import libsql_client
        statements = []
        pending = ''
        for char in script:
            pending += char
            if char == ';' and sqlite3.complete_statement(pending):
                statements.append(libsql_client.Statement(pending.strip()))
                pending = ''
        if pending.strip():
            statements.append(libsql_client.Statement(pending.strip()))
        if statements:
            self._client.batch(statements)
        return LibsqlCursor(self._client)

    def commit(self):
        if self._tx is not None:
            tx, self._tx = self._tx, None
            try:
                tx.commit()
            finally:
                tx.close()

    def rollback(self):
        if self._tx is not None:
            tx, self._tx = self._tx, None
            try:
                tx.rollback()
            finally:
                tx.close()

    def close(self):
        try:
            self.rollback()
        finally:
            self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def connect(db_path: str = None):
    """Remote when configured, local only when no remote credentials supplied."""
    if TURSO_DATABASE_URL or TURSO_AUTH_TOKEN:
        if not is_turso_configured():
            raise RuntimeError("Incomplete or invalid Turso configuration")
        import libsql_client
        return LibsqlConnection(libsql_client.create_client_sync(
            url=_transaction_url(), auth_token=TURSO_AUTH_TOKEN))
    is_vercel = bool(os.environ.get("VERCEL"))
    path = db_path or os.getenv("DB_PATH", "/tmp/wisata.db" if is_vercel else "wisata.db")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn

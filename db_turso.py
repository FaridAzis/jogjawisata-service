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
    return TURSO_DATABASE_URL.startswith(("libsql://", "https://", "wss://", "turso://"))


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
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE bookings SET status=status WHERE 0")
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


# Serverless transport: SQL over HTTPS, with a single baton per transaction.
import base64
import json
import urllib.request
from urllib.parse import urlsplit

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def _http_origin(raw):
    p = urlsplit(raw)
    if p.scheme not in ('https', 'libsql', 'turso', 'wss') or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ('', '/'):
        raise RuntimeError('Invalid Turso database origin')
    if p.port not in (None, 443):
        raise RuntimeError('Invalid Turso database port')
    return 'https://' + p.hostname.lower()

def _wire_value(v):
    if v is None:
        return {'type': 'null'}
    if isinstance(v, int):
        return {'type': 'integer', 'value': str(int(v))}
    if isinstance(v, float):
        return {'type': 'float', 'value': v}
    if isinstance(v, str):
        return {'type': 'text', 'value': v}
    if isinstance(v, bytes):
        return {'type': 'blob', 'base64': base64.b64encode(v).decode('ascii')}
    raise TypeError('Unsupported SQL argument')

def _read_value(v):
    t = v['type']
    if t == 'null': return None
    if t == 'integer': return int(v['value'])
    if t == 'float': return float(v['value'])
    if t == 'text': return v['value']
    if t == 'blob': return base64.b64decode(v['base64'])
    raise RuntimeError('Unexpected SQL value')

class _TursoBeginBusy(sqlite3.OperationalError):
    """Explicit SQLite lock contention; never a transport or unknown-outcome error."""


class HttpConnection:
    """Minimal DB-API wrapper for the documented Turso /v2/pipeline API.

    No mutation retries or fallback after a transport error. A transaction's
    returned baton is carried across every statement until COMMIT/ROLLBACK.
    """
    def __init__(self, url, token):
        self.origin = _http_origin(url)
        self._base = self.origin
        self._token = token
        self._baton = None
        self._active = False
        self._failed = False
        self._opener = urllib.request.build_opener(_NoRedirect())

    @staticmethod
    def _stmt(sql, params=()):
        return {'type':'execute','stmt':{'sql':sql,'args':[_wire_value(v) for v in params],'want_rows':True}}

    def _pipeline(self, ops, closing=False):
        if self._failed:
            raise sqlite3.OperationalError('Previous Turso transport result is unknown')
        payload = {'requests': ops + ([{'type':'close'}] if closing else [])}
        if self._baton:
            payload['baton'] = self._baton
        req = urllib.request.Request(self._base + '/v2/pipeline', data=json.dumps(payload).encode(),
              headers={'Authorization':'Bearer '+self._token,'Content-Type':'application/json','Accept':'application/json'}, method='POST')
        try:
            with self._opener.open(req, timeout=10) as response:
                raw = response.read(8_000_001)
                if len(raw) > 8_000_000: raise ValueError('Response too large')
                result = json.loads(raw)
            baton = result['baton']
            if closing and baton is not None: raise ValueError('Stream did not close')
            if not closing and not isinstance(baton, str): raise ValueError('Missing stream baton')
            base = result.get('base_url')
            if base:
                dest = _http_origin(base)
                if dest != self.origin and not (urlsplit(self.origin).hostname.endswith('.turso.io') and urlsplit(dest).hostname.endswith('.turso.io')):
                    raise ValueError('Untrusted stream origin')
                self._base = dest
            self._baton = baton
            rows = result['results']
            if len(rows) != len(payload['requests']): raise ValueError('Incomplete pipeline response')
        except Exception as exc:
            self._failed = True
            self._baton = None
            self._active = False
            raise sqlite3.OperationalError('Turso HTTPS request failed: '+type(exc).__name__) from None
        if closing:
            self._base = self.origin
            self._active = False
        # A statement error is not a transport error; caller must rollback.
        for item in rows:
            if item.get('type') != 'ok':
                err = item.get('error') or {}
                code = err.get('code', '')
                if not isinstance(code, str) or not code.replace('_','').isalnum(): code = 'SQL_ERROR'
                if code in ('SQLITE_BUSY', 'SQLITE_BUSY_RECOVERY', 'SQLITE_BUSY_SNAPSHOT', 'SQLITE_BUSY_TIMEOUT'):
                    raise _TursoBeginBusy('Turso SQL error: '+code)
                if 'CONSTRAINT' in code:
                    raise sqlite3.IntegrityError('Turso SQL constraint: '+code)
                raise sqlite3.OperationalError('Turso SQL error: '+code)
        return [x['response'] for x in rows[:len(ops)]]

    @staticmethod
    def _cursor(response, kind):
        r = response['result']
        cols = [c['name'] for c in r['cols']]
        rows = [[_read_value(v) for v in row] for row in r['rows']]
        last = r.get('last_insert_rowid')
        return LibsqlCursor(None, cols, rows, rowcount=int(r['affected_row_count']) if kind in ('INSERT','UPDATE','DELETE','REPLACE') else -1,
                            lastrowid=int(last) if last is not None else None)

    def _begin(self, sql='BEGIN IMMEDIATE'):
        if self._active: raise sqlite3.OperationalError('Transaction already active')
        # Retry only an explicitly rejected BEGIN, before any mutation.
        # Never retry writes, COMMIT, ambiguous network failures or failed cleanup.
        delays = (0.05, 0.1, 0.2, 0.4, 0.8)
        for attempt in range(len(delays) + 1):
            try:
                self._pipeline([self._stmt(sql)])
                self._active = True
                return
            except Exception as exc:
                clean = not self._failed
                if self._baton and clean:
                    try:
                        self._pipeline([], closing=True)
                    except Exception:
                        clean = False
                if (not isinstance(exc, _TursoBeginBusy) or not clean or
                        self._failed or self._baton is not None or attempt == len(delays)):
                    raise
                time.sleep(delays[attempt])

    def execute_atomic_insert(self, sql, params=()):
        """One autocommitted conditional INSERT; never retry an unknown outcome.

        The database evaluates the quota and idempotency predicates within the
        same SQLite write statement, without a network-held interactive lock.
        """
        if self._active or self._baton is not None or self._failed:
            raise sqlite3.OperationalError('Atomic insert requires a clean connection')
        if not sql.lstrip().upper().startswith('INSERT INTO BOOKINGS('):
            raise ValueError('Atomic insert restricted to bookings')
        return self._cursor(self._pipeline([self._stmt(sql, params)], closing=True)[0], 'INSERT')

    def execute(self, sql, params=()):
        command = sql.strip().rstrip(';').upper()
        if command in ('BEGIN', 'BEGIN TRANSACTION', 'BEGIN IMMEDIATE'):
            self._begin(command)
            return LibsqlCursor(None)
        if command in ('COMMIT', 'END'):
            self.commit(); return LibsqlCursor(None)
        if command == 'ROLLBACK':
            self.rollback(); return LibsqlCursor(None)
        kind = command.split(None, 1)[0] if command else ''
        if kind in ('INSERT','UPDATE','DELETE','REPLACE') and not self._active:
            self._begin()
        return self._cursor(self._pipeline([self._stmt(sql,params)], closing=not self._active)[0], kind)

    def executemany(self, sql, seq_of_params):
        ops = [self._stmt(sql,p) for p in seq_of_params]
        if not ops: return LibsqlCursor(None, rowcount=0)
        if not self._active: self._begin()
        kind = sql.strip().split(None,1)[0].upper()
        results = self._pipeline(ops)
        return LibsqlCursor(None, rowcount=sum(max(self._cursor(r,kind).rowcount,0) for r in results))

    def executescript(self, script):
        self.commit()
        pending = ''
        statements = []
        for c in script:
            pending += c
            if c == ';' and sqlite3.complete_statement(pending):
                statements.append(self._stmt(pending.strip()))
                pending = ''
        if pending.strip(): statements.append(self._stmt(pending.strip()))
        if not statements: return LibsqlCursor(None)
        self._begin()
        try:
            self._pipeline(statements)
            self.commit()
        except Exception:
            self.rollback()
            raise
        return LibsqlCursor(None)

    def commit(self):
        if self._failed: raise sqlite3.OperationalError('Unknown transaction outcome')
        if self._active: self._pipeline([self._stmt('COMMIT')], closing=True)

    def rollback(self):
        if self._active and not self._failed: self._pipeline([self._stmt('ROLLBACK')], closing=True)

    def close(self):
        try: self.rollback()
        finally:
            self._token = ''
            self._baton = None
            self._active = False

def connect(db_path: str = None):
    """Remote when configured, local only when no remote credentials supplied."""
    if TURSO_DATABASE_URL or TURSO_AUTH_TOKEN:
        if not is_turso_configured():
            raise RuntimeError("Incomplete or invalid Turso configuration")
        if os.environ.get('VERCEL') or os.getenv('TURSO_TRANSPORT') == 'http':
            return HttpConnection(TURSO_DATABASE_URL, TURSO_AUTH_TOKEN)
        import libsql_client
        return LibsqlConnection(libsql_client.create_client_sync(
            url=_transaction_url(), auth_token=TURSO_AUTH_TOKEN))
    is_vercel = bool(os.environ.get("VERCEL"))
    path = db_path or os.getenv("DB_PATH", "/tmp/wisata.db" if is_vercel else "wisata.db")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn

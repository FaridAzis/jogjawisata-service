"""Wisata Jogja - Backend REST API (Flask + SQLite). Jalankan: python app.py"""
import hashlib, hmac, json, os, random, re, sqlite3, string, threading, time, uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import webhooks
import basket_checkout
import booking_events
import interop_monitor
import interop_log
import integrations
import db_turso

from flask import Flask, Blueprint, Response, g, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash, check_password_hash

# ── Konfigurasi ────────────────────────────────────────────────────────────────
IS_VERCEL = bool(os.environ.get('VERCEL'))
STAGING_RUNTIME = IS_VERCEL and os.getenv('WISATA_STAGING_ONLY') == 'true'
ADMIN_TOKEN = os.getenv('ADMIN_TOKEN', '' if IS_VERCEL else 'admin123')
DB = os.getenv('DB_PATH', '/tmp/wisata.db' if IS_VERCEL else 'wisata.db')
SECRET_KEY = os.getenv('SECRET_KEY', '')
ADMIN_EMAIL = os.getenv('ADMIN_EMAIL', 'admin@wisatajogja.id')
ADMIN_PASSWORD = os.getenv('ADMIN_PASSWORD', '' if IS_VERCEL else 'Admin12345')
PAYMENT_WINDOW_MIN = 15  # Menit kedaluwarsa pembayaran simulasi
WEEKEND_SURCHARGE = int(os.getenv('WEEKEND_SURCHARGE', '5000'))  # 0 = nonaktif

if not SECRET_KEY:
    import secrets
    SECRET_KEY = secrets.token_hex(32)
    print("⚠️  SECRET_KEY tidak di-set. Gunakan env SECRET_KEY untuk produksi.")

if ADMIN_PASSWORD == 'Admin12345':
    print("⚠️  Gunakan env ADMIN_PASSWORD untuk mengganti password admin default.")

app = Flask(__name__, static_folder=None, static_url_path=None)
api_bp = Blueprint('api', __name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, 'public')

# ── Serializer Token ────────────────────────────────────────────────────────────
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
_ser = URLSafeTimedSerializer(SECRET_KEY)
TOKEN_MAX_AGE = 7 * 24 * 3600  # 7 hari

def make_token(user_id):
    return _ser.dumps(user_id, salt='auth')

def verify_token(token):
    try:
        return _ser.loads(token, salt='auth', max_age=TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None

# ── Rate Limiter Login ──────────────────────────────────────────────────────────
_login_fails = defaultdict(list)

def is_rate_limited(ip):
    now = time.time()
    _login_fails[ip] = [t for t in _login_fails[ip] if now - t < 60]
    return len(_login_fails[ip]) >= 5

def record_fail(ip):
    _login_fails[ip].append(time.time())

# ── Schema ──────────────────────────────────────────────────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS regions(slug TEXT PRIMARY KEY, name TEXT, tagline TEXT);
CREATE TABLE IF NOT EXISTS destinations(id INTEGER PRIMARY KEY AUTOINCREMENT, region TEXT, name TEXT, description TEXT,
  price_label TEXT, price INTEGER, price_max INTEGER, price_weekend INTEGER, photos TEXT DEFAULT '[]', daily_quota INTEGER DEFAULT 500);
CREATE TABLE IF NOT EXISTS bookings(code TEXT PRIMARY KEY, destination_id INTEGER, visit_date TEXT, qty INTEGER, tier TEXT,
  unit_price INTEGER, total INTEGER, name TEXT, email TEXT, phone TEXT, status TEXT DEFAULT 'PAID',
  refund_amount INTEGER DEFAULT 0, refund_reason TEXT, created_at TEXT, updated_at TEXT,
  user_id INTEGER REFERENCES users(id), expires_at TEXT, paid_at TEXT, payment_method TEXT,
  pending_visit_date TEXT, pending_unit_price INTEGER, due_amount INTEGER, source TEXT DEFAULT 'web',
  payment_reference TEXT, confirm_key TEXT, confirm_fingerprint TEXT, external_ref TEXT,
  idempotency_key TEXT, request_fingerprint TEXT, offer_id TEXT);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL, role TEXT DEFAULT 'user', created_at TEXT);
"""

def db():
    if 'db' not in g:
        g.db = db_turso.connect(DB)
    return g.db

@app.teardown_appcontext
def close(_):
    if 'db' in g: g.db.close()

def init():
    c = db_turso.connect(DB)
    try:
        c.executescript(SCHEMA)
        # Lock migrations and seeding across concurrent serverless cold starts.
        c.execute("BEGIN IMMEDIATE")
        # Upgrade database lama: tambah kolom via ALTER TABLE (dicek dengan PRAGMA)
        cols = [row[1] for row in c.execute("PRAGMA table_info(bookings)").fetchall()]
        if 'user_id' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN user_id INTEGER REFERENCES users(id)")
        if 'expires_at' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN expires_at TEXT")
        if 'paid_at' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN paid_at TEXT")
        if 'payment_method' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN payment_method TEXT")
        if 'pending_visit_date' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN pending_visit_date TEXT")
        if 'pending_unit_price' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN pending_unit_price INTEGER")
        if 'due_amount' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN due_amount INTEGER")
        if 'source' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN source TEXT DEFAULT 'web'")
            c.execute("UPDATE bookings SET source='web' WHERE source IS NULL")
        for extra_col in ('payment_reference', 'confirm_key', 'confirm_fingerprint'):
            if extra_col not in cols:
                c.execute(f"ALTER TABLE bookings ADD COLUMN {extra_col} TEXT")
        if 'external_ref' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN external_ref TEXT")
        if 'idempotency_key' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN idempotency_key TEXT")
        if 'request_fingerprint' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN request_fingerprint TEXT")
        if 'offer_id' not in cols:
            c.execute("ALTER TABLE bookings ADD COLUMN offer_id TEXT")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_bookings_source_external_ref ON bookings(source, external_ref) WHERE external_ref IS NOT NULL")
        c.execute("CREATE INDEX IF NOT EXISTS idx_bookings_idempotency ON bookings(source, idempotency_key) WHERE idempotency_key IS NOT NULL")
        basket_checkout.install(c)
        interop.install_cancel(c)
        booking_events.install(c)
        booking_events.install_canonical(c)
        booking_events.install_catalog(c)
        interop_monitor.install(c)
        # Keep migration and seed in the same transaction.
        # Isi data awal (idempotent: hanya jika tabel kosong)
        if not c.execute('SELECT 1 FROM regions').fetchone():
            d = json.load(open(os.path.join(BASE_DIR, 'data', 'destinations.json')))
            c.executemany('INSERT INTO regions VALUES(?,?,?)', [(r['slug'], r['name'], r['tagline']) for r in d['regions']])
            c.executemany('INSERT INTO destinations(id,region,name,description,price_label,price,price_max,price_weekend,photos) VALUES(?,?,?,?,?,?,?,?,?)',
                [(x['id'], x['region'], x['name'], x['description'], x['price_label'], x['price'], x['price_max'], x['price_weekend'], json.dumps(x['photos'])) for x in d['destinations']])
        # Admin otomatis
        if ADMIN_PASSWORD and (not IS_VERCEL or (len(ADMIN_PASSWORD) >= 24 and ADMIN_PASSWORD != 'Admin12345')) and not c.execute('SELECT 1 FROM users WHERE email=?', (ADMIN_EMAIL,)).fetchone():
            c.execute("INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)",
                ('Admin', ADMIN_EMAIL, generate_password_hash(ADMIN_PASSWORD), 'admin', datetime.now().isoformat(timespec='seconds')))
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

# ── Error Codes & Helpers ────────────────────────────────────────────────────────
ERROR_CODES = {
    400: 'VALIDATION_ERROR',
    401: 'UNAUTHORIZED',
    403: 'FORBIDDEN',
    404: 'NOT_FOUND',
    409: 'CONFLICT',
    410: 'GONE',
    422: 'UNPROCESSABLE',
    429: 'RATE_LIMITED',
    500: 'INTERNAL_ERROR',
    502: 'UPSTREAM_ERROR',
    503: 'INTEGRATION_NOT_CONFIGURED',
}

def dest(row):
    d = dict(row); d['photos'] = json.loads(d['photos'] or '[]'); return d

def err(msg, code=400, err_code=None):
    c = err_code or ERROR_CODES.get(code, 'INTERNAL_ERROR' if code >= 500 else 'VALIDATION_ERROR')
    return jsonify(error=msg, code=c), code

@app.errorhandler(404)
def handle_404(e):
    return jsonify(error="Tidak ditemukan", code="NOT_FOUND"), 404

@app.errorhandler(405)
def handle_405(e):
    return jsonify(error="Metode tidak diizinkan", code="VALIDATION_ERROR"), 405

@app.errorhandler(500)
def handle_500(e):
    return jsonify(error="Terjadi kesalahan pada server", code="INTERNAL_ERROR"), 500

@app.errorhandler(HTTPException)
def handle_http_exception(e):
    code_str = ERROR_CODES.get(e.code, 'VALIDATION_ERROR' if e.code < 500 else 'INTERNAL_ERROR')
    return jsonify(error=e.description or str(e), code=code_str), e.code

@app.errorhandler(Exception)
def handle_exception(e):
    app.logger.error("Unhandled exception type: %s", type(e).__name__)
    return jsonify(error="Terjadi kesalahan pada server", code="INTERNAL_ERROR"), 500

@app.before_request
def assign_request_id():
    g.request_id = str(uuid.uuid4())
    interop_monitor.begin()
    app.logger.info('[%s] %s %s',g.request_id,request.method,request.url_rule.rule if request.url_rule else 'unmatched')

@app.after_request
def handle_cors_and_request_id(response):
    req_id = getattr(g, 'request_id', None) or str(uuid.uuid4())
    response.headers['X-Request-Id'] = req_id
    response.headers['X-Trace-ID'] = interop_monitor.trace_header() or req_id
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    # Canonical staging GET must not persist even best-effort interop telemetry.
    # Preserve ordinary traces for every other route and environment.
    reader_get = STAGING_RUNTIME and request.method == 'GET' and request.path == '/api/v1/interop/booking-events'
    if not reader_get and re.match(r'^/api(?:/v1)?/interop/',request.path):
        interop_monitor.incoming(response,getattr(g,'event_peer',None) or current_partner(),db)
    if (getattr(g,'interop_records',[]) or getattr(g,'canonical_logs',[])) and (not STAGING_RUNTIME or _staging_initialized) and (not IS_VERCEL or db_turso.is_durable()):
        interop_monitor.flush(lambda: db_turso.connect(DB))
    
    cors_env = os.environ.get('CORS_ORIGINS', '').strip()
    origins = [o.strip() for o in cors_env.split(',') if o.strip()] if cors_env else []
    
    if request.path.startswith('/api'):
        eff_method = request.headers.get('Access-Control-Request-Method', request.method)
        if not origins:
            if eff_method not in ('GET', 'HEAD'):
                response.headers.pop('Access-Control-Allow-Origin', None)
                response.headers.pop('Access-Control-Allow-Methods', None)
                response.headers.pop('Access-Control-Allow-Headers', None)
        else:
            req_origin = request.headers.get('Origin')
            if req_origin not in origins and '*' not in origins:
                response.headers.pop('Access-Control-Allow-Origin', None)
                response.headers.pop('Access-Control-Allow-Methods', None)
                response.headers.pop('Access-Control-Allow-Headers', None)
    return response

def admin_only():
    """Menerima header X-Admin-Token ATAU token user dengan role admin."""
    token = request.headers.get('X-Admin-Token')
    if token:
        if (IS_VERCEL or os.getenv('FLASK_ENV') == 'production') and token in ('admin123', 'admin', 'password'):
            app.logger.warning("Kredensial X-Admin-Token default ditolak pada lingkungan produksi.")
            return False
        if token == ADMIN_TOKEN:
            return True
    u = current_user()
    return u and u['role'] == 'admin'

# ── Partner Auth & Rate Limiting ──────────────────────────────────────────────
_partner_reqs = defaultdict(list)

def parse_partner_keys():
    raw = os.getenv('PARTNER_KEYS', '').strip()
    m = {}
    if raw:
        for item in raw.split(','):
            item = item.strip()
            if not item or ':' not in item:
                continue
            partner, key = item.split(':', 1)
            partner, key = partner.strip(), key.strip()
            if len(key) < 24:
                print(f"⚠️  Peringatan: Kunci partner '{partner}' kurang dari 24 karakter (diabaikan).")
            else:
                m[partner] = key
    return m

# Run once at startup
parse_partner_keys()

# New staging credentials can be provisioned without reading or replacing the
# legacy PARTNER_KEYS secret. They map to the existing provider identities.
def _staging_partner_keys(legacy):
    if not (STAGING_RUNTIME and IS_VERCEL
            and os.getenv('VERCEL_ENV') == 'production'
            and os.getenv('WISATA_STAGING_ONLY') == 'true'
            and db_turso.TURSO_DATABASE_URL == 'libsql://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
            and db_turso.is_turso_configured()):
        return {}
    names = {peer: 'WISATA_STAGING_' + peer.upper() + '_PARTNER_TOKEN'
             for peer in ('hotel', 'transport')}
    keys = {peer: os.getenv(name, '') for peer, name in names.items()}
    keys = {peer: key for peer, key in keys.items() if key}
    if any(not 32 <= len(key) <= 256 or not key.isascii()
           or any(c.isspace() or ord(c) < 33 for c in key) for key in keys.values()):
        return {}
    other = set(legacy.values()) | {ADMIN_TOKEN, SECRET_KEY}
    for name, value in os.environ.items():
        if name == 'BOOKING_EVENT_FEED_KEYS':
            other.update(x.split(':', 1)[1].strip() for x in value.split(',') if ':' in x)
        elif name not in names.values() and name.endswith(('_TOKEN', '_SECRET', '_PASSWORD', '_SIGNING_KEY')):
            other.add(value)
    if len(set(keys.values())) != len(keys) or set(keys.values()) & other:
        return {}
    return keys


def _staging_readonly_qa(token):
    # An expiring digest, not a reusable partner credential. No hold, event,
    # legacy partner or admin route is authorized by this isolated principal.
    if not (STAGING_RUNTIME and IS_VERCEL
            and os.getenv('VERCEL_ENV') == 'production'
            and os.getenv('WISATA_STAGING_ONLY') == 'true'
            and os.getenv('BOOKING_EVENT_SCOPE') == 'staging'
            and db_turso.TURSO_DATABASE_URL == 'libsql://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
            and db_turso.is_turso_configured()
            and request.host == 'jogjawisata-interop-staging.vercel.app'
            and request.method == 'GET'
            and request.path in ('/api/v1/interop/capabilities', '/api/v1/interop/offers')):
        return False
    digest = os.getenv('WISATA_STAGING_READONLY_QA_SHA256', '')
    expires = os.getenv('WISATA_STAGING_READONLY_QA_EXPIRES_AT', '')
    if not re.fullmatch(r'[0-9a-f]{64}', digest) or not re.fullmatch(r'[0-9]{10}', expires):
        return False
    if not 0 < int(expires) - time.time() <= 1800:
        return False
    if not re.fullmatch(r'[A-Za-z0-9_-]{48}', token):
        return False
    return hmac.compare_digest(hashlib.sha256(token.encode('ascii')).hexdigest(), digest)


def _staging_hold_qa(token):
    # Unique, expiring identities restricted to unpaid QA holds. No confirm,
    # cancellation, event feed, legacy, or admin access; no existing keys used.
    if not (STAGING_RUNTIME and IS_VERCEL
            and os.getenv('VERCEL_ENV') == 'production'
            and os.getenv('WISATA_STAGING_ONLY') == 'true'
            and os.getenv('BOOKING_EVENT_SCOPE') == 'staging'
            and os.getenv('INTEROP_CANCEL_ENABLED') == 'false'
            and db_turso.TURSO_DATABASE_URL == 'libsql://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
            and db_turso.is_turso_configured()
            and request.host == 'jogjawisata-interop-staging.vercel.app'):
        return None
    expires = os.getenv('WISATA_STAGING_HOLD_QA_EXPIRES_AT', '')
    if not re.fullmatch(r'[0-9]{10}', expires) or not 0 < int(expires) - time.time() <= 1800:
        return None
    if not re.fullmatch(r'[A-Za-z0-9_-]{48}', token):
        return None
    a = os.getenv('WISATA_STAGING_HOLD_QA_A_SHA256', '')
    b = os.getenv('WISATA_STAGING_HOLD_QA_B_SHA256', '')
    if not re.fullmatch(r'[0-9a-f]{64}', a) or not re.fullmatch(r'[0-9a-f]{64}', b) or a == b:
        return None
    digest = hashlib.sha256(token.encode('ascii')).hexdigest()
    if hmac.compare_digest(digest, a):
        role = 'a'
    elif hmac.compare_digest(digest, b):
        role = 'b'
    else:
        return None
    path, method = request.path, request.method
    allowed = method == 'GET' and (path in ('/api/v1/interop/capabilities', '/api/v1/interop/offers')
        or re.fullmatch(r'/api/v1/interop/holds/WJ-[A-Z0-9]{8}', path))
    if role == 'a' and method == 'POST':
        if re.fullmatch(r'/api/v1/interop/holds/WJ-[A-Z0-9]{8}/release', path):
            allowed = True
        elif path == '/api/v1/interop/holds':
            body = request.get_json(silent=True)
            allowed = isinstance(body, dict) and body.get('externalRef') == 'QA-' + a[:24] and body.get('quantity') == 1 and body.get('customer') == {
                'name': 'Dummy QA', 'email': 'qa-dummy@example.test', 'phone': '081234567890'}
    return 'qa-hold-' + digest[:24] if allowed else None


def _trip_readonly_valid(token, digest, expires, now, method, path):
    if method != 'GET' or path not in ('/api/v1/interop/capabilities', '/api/v1/interop/offers'):
        return False
    if not re.fullmatch(r'jtr_ro_[A-Za-z0-9_-]{48}', token) or not re.fullmatch(r'[a-f0-9]{64}', digest) or not re.fullmatch(r'[0-9]{10}', expires):
        return False
    if not 0 < int(expires) - now <= 86400:
        return False
    return hmac.compare_digest(hashlib.sha256(token.encode('ascii')).hexdigest(), digest)


def _trip_staging_readonly(token):
    if not (STAGING_RUNTIME and IS_VERCEL
            and os.getenv('VERCEL_ENV') == 'production'
            and os.getenv('WISATA_STAGING_ONLY') == 'true'
            and os.getenv('BOOKING_EVENT_SCOPE') == 'staging'
            and db_turso.TURSO_DATABASE_URL == 'libsql://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
            and db_turso.is_turso_configured()
            and request.host == 'jogjawisata-interop-staging.vercel.app'):
        return False
    return _trip_readonly_valid(token, os.getenv('TRIP_STAGING_READONLY_SHA256', ''), os.getenv('TRIP_STAGING_READONLY_EXPIRES_AT', ''), time.time(), request.method, request.path)


def current_partner():
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return None
    token = auth[7:].strip()
    if token.startswith('jtr_ro_'):
        return 'trip-readonly' if _trip_staging_readonly(token) else None
    partner_map = parse_partner_keys()
    for partner, key in partner_map.items():
        if hmac.compare_digest(key, token):
            return partner
    for partner, key in _staging_partner_keys(partner_map).items():
        if hmac.compare_digest(key, token):
            return partner
    if _staging_readonly_qa(token):
        return 'qa-readonly'
    return _staging_hold_qa(token)

def check_partner_rate_limit(partner_name):
    now = time.time()
    _partner_reqs[partner_name] = [t for t in _partner_reqs[partner_name] if now - t < 60]
    if len(_partner_reqs[partner_name]) >= 120:
        oldest = _partner_reqs[partner_name][0]
        retry_after = max(1, int(60 - (now - oldest)))
        return False, retry_after
    _partner_reqs[partner_name].append(now)
    return True, 0

def require_partner():
    p = current_partner()
    if not p:
        return None, err('Partner API key tidak valid atau tidak disertakan', 401)
    allowed, retry_after = check_partner_rate_limit(p)
    if not allowed:
        resp, status = err('Batas permintaan partner terlampaui (120 req/menit)', 429)
        resp.headers['Retry-After'] = str(retry_after)
        return None, (resp, status)
    return p, None

def current_user():
    """Ambil user dari Bearer token. Resolver mencoba kunci partner dulu, lalu token pengguna."""
    if current_partner():
        return None
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return None
    uid = verify_token(auth[7:])
    if not uid:
        return None
    row = db().execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
    return dict(row) if row else None

def require_login():
    u = current_user()
    if not u:
        return err('Login diperlukan', 401)
    return u

def unit_price(d, visit, tier):
    """Satu fungsi harga untuk kalender, booking, dan ubah tanggal."""
    is_we = visit.weekday() >= 5  # Sabtu=5, Minggu=6
    if tier == 'plus' and d['price_max']:
        base = d['price_max']
        if is_we and WEEKEND_SURCHARGE > 0 and base > 0:
            return base + WEEKEND_SURCHARGE
        return base
    if d['price_weekend'] and is_we:
        return d['price_weekend']  # Tarif spreadsheet sudah final
    base = d['price'] or 0
    if is_we and WEEKEND_SURCHARGE > 0 and base > 0:
        return base + WEEKEND_SURCHARGE
    return base

def is_weekend_date(visit):
    return visit.weekday() >= 5

def weekend_note(d, visit):
    """Keterangan legend akhir pekan untuk frontend."""
    if not is_weekend_date(visit) or WEEKEND_SURCHARGE <= 0:
        return None
    if d['price_weekend']:
        return 'Tarif akhir pekan'
    base = d['price'] or 0
    if base <= 0:
        return None
    return f'Akhir pekan +Rp{WEEKEND_SURCHARGE:,}'

def now_iso():
    return datetime.now().isoformat(timespec='seconds')

def expire_stale():
    """Lazy expiry (tanpa job, cocok untuk Vercel):
    - PENDING lewat waktu -> EXPIRED
    - PAID dengan pending_visit_date lewat waktu -> buang pending, tanggal lama tetap
    """
    now = now_iso()
    conn = db()
    pending = "status='PENDING' AND expires_at IS NOT NULL AND expires_at < ?"
    reschedule = "status='PAID' AND pending_visit_date IS NOT NULL AND expires_at IS NOT NULL AND expires_at < ?"
    # Avoid taking a remote write lock for every request when there is no work.
    # UPDATE predicates are rechecked by SQLite; a newly expired row is handled
    # on the next request, and sold() independently excludes expired holds.
    if not conn.execute("SELECT 1 FROM bookings WHERE ("+pending+") OR ("+reschedule+") LIMIT 1",
                        (now, now)).fetchone():
        return
    conn.execute("UPDATE bookings SET status='EXPIRED', updated_at=? WHERE "+pending, (now, now))
    conn.execute("UPDATE bookings SET pending_visit_date=NULL, pending_unit_price=NULL, due_amount=NULL, expires_at=NULL, updated_at=? WHERE "+reschedule, (now, now))
    conn.commit()

def sold(dest_id, day, exclude=None):
    """Kuota terjual = PAID + PENDING yang belum kedaluwarsa."""
    r = db().execute("""SELECT COALESCE(SUM(qty),0) FROM bookings
        WHERE destination_id=? AND visit_date=? AND code!=?
          AND (status='PAID' OR (status='PENDING' AND expires_at IS NOT NULL AND expires_at > ?))""",
        (dest_id, day, exclude or '', now_iso())).fetchone()
    return r[0]

def parse_visit(s):
    try: v = date.fromisoformat(s)
    except Exception: return None, 'Tanggal kunjungan tidak valid (format YYYY-MM-DD)'
    if v < date.today(): return None, 'Tanggal kunjungan tidak boleh di masa lalu'
    return v, None

def safe_user(u):
    """Return user dict tanpa password_hash."""
    return {k: v for k, v in u.items() if k != 'password_hash'}

# ── Auth Endpoints ──────────────────────────────────────────────────────────────
@api_bp.post('/auth/register')
def register():
    b = request.get_json(force=True) or {}
    name = (b.get('name') or '').strip()
    email = (b.get('email') or '').strip().lower()
    password = b.get('password') or ''
    if not name: return err('Nama wajib diisi')
    if not re.match(r'^[^@]+@[^@]+\.[^@]+$', email): return err('Format email tidak valid')
    if len(password) < 8: return err('Password minimal 8 karakter', 400)
    if db().execute('SELECT 1 FROM users WHERE email=?', (email,)).fetchone():
        return err('Email sudah terdaftar', 409)
    phash = generate_password_hash(password)
    cur = db().execute("INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)",
        (name, email, phash, 'user', datetime.now().isoformat(timespec='seconds')))
    db().commit()
    uid = cur.lastrowid
    u = dict(db().execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone())
    token = make_token(uid)
    return jsonify(token=token, user=safe_user(u)), 201

@api_bp.post('/auth/login')
def login():
    ip = request.remote_addr
    if is_rate_limited(ip):
        return err('Terlalu banyak percobaan login. Coba lagi dalam 1 menit.', 429)
    b = request.get_json(force=True) or {}
    email = (b.get('email') or '').strip().lower()
    password = b.get('password') or ''
    row = db().execute('SELECT * FROM users WHERE email=?', (email,)).fetchone()
    if not row or (IS_VERCEL and row['role'] == 'admin' and password == 'Admin12345') or not check_password_hash(row['password_hash'], password):
        record_fail(ip)
        return err('Email atau kata sandi salah', 401)
    u = dict(row)
    token = make_token(u['id'])
    return jsonify(token=token, user=safe_user(u))

@api_bp.get('/auth/me')
def me():
    u = require_login()
    if isinstance(u, tuple): return u
    return jsonify(safe_user(u))

@api_bp.post('/auth/logout')
def logout():
    return '', 204

# ── Health ──────────────────────────────────────────────────────────────────────
@api_bp.get('/health')
def health():
    return jsonify({
        "status": "ok",
        "service": "wisata",
        "version": "1.0.0",
        **({"scope":"process_liveness","databaseInitialized":_staging_initialized} if STAGING_RUNTIME else {}),
        "time": datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    })

# ── Wilayah & Destinasi ─────────────────────────────────────────────────────────
@api_bp.get('/regions')
def regions():
    rows = db().execute('SELECT r.*, (SELECT COUNT(*) FROM destinations d WHERE d.region=r.slug) AS total FROM regions r').fetchall()
    return jsonify([dict(r) for r in rows])

@api_bp.get('/destinations')
def list_dest():
    q = request.args.get('q', '').strip()
    reg = request.args.get('region')
    ids_param = request.args.get('ids')
    
    where = ['1=1']
    args = []
    if q:
        where.append('name LIKE ?')
        args.append(f'%{q}%')
    if reg:
        where.append('region=?')
        args.append(reg)
    if ids_param is not None:
        ids = []
        for x in ids_param.split(','):
            x = x.strip()
            if x.isdigit():
                ids.append(int(x))
        ids = ids[:50]
        if ids:
            placeholders = ','.join('?' for _ in ids)
            where.append(f'id IN ({placeholders})')
            args.extend(ids)
        else:
            where.append('1=0')
            
    where_sql = ' AND '.join(where)
    count_row = db().execute(f'SELECT COUNT(*) FROM destinations WHERE {where_sql}', args).fetchone()
    total_count = count_row[0] if count_row else 0
    
    has_limit = 'limit' in request.args
    has_offset = 'offset' in request.args
    
    sql = f'SELECT * FROM destinations WHERE {where_sql} ORDER BY id'
    query_args = list(args)
    if has_limit or has_offset:
        try:
            limit = int(request.args.get('limit', 100))
        except (ValueError, TypeError):
            limit = 100
        limit = max(1, min(limit, 200))
        try:
            offset = int(request.args.get('offset', 0))
        except (ValueError, TypeError):
            offset = 0
        offset = max(0, offset)
        sql += ' LIMIT ? OFFSET ?'
        query_args.extend([limit, offset])
        
    rows = db().execute(sql, query_args).fetchall()
    resp = jsonify([dest(r) for r in rows])
    resp.headers['X-Total-Count'] = str(total_count)
    return resp

@api_bp.get('/destinations/<int:id>')
def get_dest(id):
    r = db().execute('SELECT * FROM destinations WHERE id=?', (id,)).fetchone()
    return jsonify(dest(r)) if r else err('Wisata tidak ditemukan', 404)

FIELDS = ['region', 'name', 'description', 'price_label', 'price', 'price_max', 'price_weekend', 'daily_quota']

@api_bp.post('/destinations')
def create_dest():
    if not admin_only(): return err('Akses ditolak', 403)
    b = request.get_json(force=True)
    if not b.get('name') or not b.get('region'): return err('name dan region wajib diisi')
    vals = [b.get(f) for f in FIELDS]
    cur = db().execute(f"INSERT INTO destinations({','.join(FIELDS)},photos) VALUES({','.join('?'*len(FIELDS))},?)", vals + [json.dumps(b.get('photos', []))])
    db().commit(); return get_dest(cur.lastrowid), 201

@api_bp.put('/destinations/<int:id>')
def update_dest(id):
    if not admin_only(): return err('Akses ditolak', 403)
    b = request.get_json(force=True); sets = [f for f in FIELDS + ['photos'] if f in b]
    if not sets: return err('Tidak ada field yang diubah')
    vals = [json.dumps(b[f]) if f == 'photos' else b[f] for f in sets]
    db().execute(f"UPDATE destinations SET {','.join(f+'=?' for f in sets)} WHERE id=?", vals + [id]); db().commit()
    return get_dest(id)

@api_bp.delete('/destinations/<int:id>')
def delete_dest(id):
    if not admin_only(): return err('Akses ditolak', 403)
    if db().execute("SELECT 1 FROM bookings WHERE destination_id=? AND status='PAID'", (id,)).fetchone():
        return err('Masih ada pesanan aktif untuk wisata ini', 409)
    db().execute('DELETE FROM destinations WHERE id=?', (id,)); db().commit(); return '', 204

@api_bp.get('/destinations/<int:id>/calendar')
def calendar(id):
    expire_stale()
    r = db().execute('SELECT * FROM destinations WHERE id=?', (id,)).fetchone()
    if not r: return err('Wisata tidak ditemukan', 404)
    try: y, m = map(int, request.args.get('month', date.today().strftime('%Y-%m')).split('-')); d0 = date(y, m, 1)
    except Exception: return err('month harus YYYY-MM')
    out, d = [], d0
    while d.month == m:
        is_we = d.weekday() >= 5
        price_plus = r['price_max']
        if is_we and WEEKEND_SURCHARGE > 0 and price_plus and price_plus > 0:
            price_plus += WEEKEND_SURCHARGE
        out.append(dict(date=d.isoformat(), price=unit_price(r, d, 'base'), price_plus=price_plus,
                        past=d < date.today(), is_weekend=is_we,
                        remaining=max(0, r['daily_quota'] - sold(id, d.isoformat())),
                        weekend_note=weekend_note(r, d)))
        d += timedelta(days=1)
    return jsonify(out)

@api_bp.get('/destinations/<int:id>/availability')
def destination_availability(id):
    expire_stale()
    d = db().execute('SELECT * FROM destinations WHERE id=?', (id,)).fetchone()
    if not d:
        return err('Wisata tidak ditemukan', 404)
    date_str = request.args.get('date', '').strip()
    if not date_str:
        return err('Parameter date wajib diisi (format YYYY-MM-DD)', 400)
    visit, e = parse_visit(date_str)
    if e:
        return err(e, 400)
    try:
        qty = int(request.args.get('qty', 1))
        if qty < 1:
            return err('qty minimal 1', 400)
    except (ValueError, TypeError):
        return err('qty harus berupa angka bulat', 400)
    tier = request.args.get('tier', 'base')
    rem = max(0, d['daily_quota'] - sold(d['id'], visit.isoformat()))
    avail = (rem >= qty)
    up = unit_price(d, visit, tier)
    is_we = is_weekend_date(visit)
    return jsonify({
        "destination_id": d['id'],
        "date": visit.isoformat(),
        "qty": qty,
        "available": avail,
        "remaining": rem,
        "unit_price": up,
        "total": up * qty,
        "currency": "IDR",
        "is_weekend": is_we
    })

@api_bp.get('/destinations/<int:id>/hotels')
def destination_hotels(id):
    d = db().execute('SELECT * FROM destinations WHERE id=?', (id,)).fetchone()
    if not d:
        return err('Wisata tidak ditemukan', 404)
        
    wisata_region = d['region']
    hotel_region = integrations.WISATA_TO_HOTEL_REGION.get(wisata_region)
    if not hotel_region:
        return err('Wilayah tidak dikenal', 422, 'UNPROCESSABLE')
        
    try:
        limit = int(request.args.get('limit', 6))
        if limit < 1:
            limit = 6
        elif limit > 20:
            limit = 20
    except (ValueError, TypeError):
        limit = 6
        
    try:
        url, key, path = integrations.get_hotel_config()
        timeout = integrations.get_hotel_timeout()
        if not url:
            return err('Integrasi hotel belum dikonfigurasi', 503, 'INTEGRATION_NOT_CONFIGURED')
            
        params = {'city': hotel_region, 'region': hotel_region}
        raw_hotels = integrations.http_get(url, path, params=params, api_key=key, timeout=timeout)
        
        if isinstance(raw_hotels, dict) and raw_hotels.get('error'):
            if raw_hotels.get('code') == 'INVALID_REGION':
                raw_hotels = []
            else:
                return err('Layanan hotel sedang tidak dapat diakses', 502, 'UPSTREAM_ERROR')
                
        if isinstance(raw_hotels, dict):
            for k in ('data', 'hotels', 'items'):
                if k in raw_hotels and isinstance(raw_hotels[k], list):
                    raw_hotels = raw_hotels[k]
                    break
        if not isinstance(raw_hotels, list):
            raw_hotels = []
            
        normalized = []
        for h in raw_hotels:
            if isinstance(h, dict):
                norm = integrations.normalize_hotel(h, base_url=url)
                if norm:
                    normalized.append(norm)
                    
        hotels = normalized[:limit]
        return jsonify({
            "destination_id": id,
            "region": wisata_region,
            "hotel_region": hotel_region,
            "source": "jogjastay",
            "match": "region",
            "count": len(hotels),
            "hotels": hotels
        }), 200
        
    except integrations.IntegrationNotConfiguredError:
        return err('Integrasi hotel belum dikonfigurasi', 503, 'INTEGRATION_NOT_CONFIGURED')
    except (integrations.UpstreamError, integrations.UpstreamNotFoundError):
        return err('Layanan hotel sedang tidak dapat diakses', 502, 'UPSTREAM_ERROR')

# ── Pemesanan ───────────────────────────────────────────────────────────────────
def booking(row):
    b = dict(row); v = date.fromisoformat(b['visit_date']); days = (v - date.today()).days
    b['basketLinked']=basket_checkout.linked(db(),b['code'])
    b['refundable_percent'] = refund_percent(days) if b['status'] == 'PAID' and not b['basketLinked'] else 0
    b['destination'] = db().execute('SELECT name, region FROM destinations WHERE id=?', (b['destination_id'],)).fetchone()
    b['destination'] = dict(b['destination']) if b['destination'] else None
    if 'source' not in b or b['source'] is None:
        b['source'] = 'web'
    return b

PARTNER_PAYMENT_NOTE = 'Dicatat lunas oleh kanal partner (simulasi); tidak ada pembayaran melalui aplikasi ini.'

def partner_booking(row):
    b = dict(row)
    d = db().execute('SELECT name, region FROM destinations WHERE id=?', (b['destination_id'],)).fetchone()
    dest_name = d['name'] if d else ''
    return {
        "code": b['code'],
        "destination_id": b['destination_id'],
        "destination_name": dest_name,
        "visit_date": b['visit_date'],
        "qty": b['qty'],
        "unit_price": b['unit_price'],
        "total": b['total'],
        "status": b['status'],
        "source": b.get('source') or 'web',
        "external_ref": b.get('external_ref'),
        "refund_amount": b.get('refund_amount') or 0,
        "created_at": b['created_at'],
        "destination": {"name": dest_name, "region": d['region'] if d else ''} if d else None,
        "name": b.get('name'),
        "email": b.get('email'),
        "phone": b.get('phone'),
        "tier": b.get('tier', 'base'),
        "updated_at": b.get('updated_at'),
        # PAID pada pesanan partner = dicatat lunas oleh kanal partner (simulasi); bukan pembayaran lewat aplikasi ini.
        "payment_note": PARTNER_PAYMENT_NOTE if (b.get('source') or 'web') != 'web' else None
    }

def refund_percent(days_left):
    return 100 if days_left >= 3 else 50 if days_left >= 1 else 0

def new_code(): return 'WJ-' + ''.join(random.choices(string.ascii_uppercase + string.digits, k=8))

def one(code):
    return db().execute('SELECT * FROM bookings WHERE code=?', (code,)).fetchone()

@api_bp.post('/bookings')
def create_booking():
    expire_stale()
    u = require_login()
    if isinstance(u, tuple): return u
    b = request.get_json(force=True)
    d = db().execute('SELECT * FROM destinations WHERE id=?', (b.get('destination_id'),)).fetchone()
    if not d: return err('Wisata tidak ditemukan', 404)
    visit, e = parse_visit(b.get('visit_date', ''))
    if e: return err(e)
    qty = int(b.get('qty', 0) or 0)
    if not 1 <= qty <= 20: return err('Jumlah tiket 1-20')
    # Nama dan email dari akun jika tidak dikirim
    name = (b.get('name') or u['name']).strip()
    email = (b.get('email') or u['email']).strip().lower()
    if not (name and '@' in email): return err('Nama dan email valid wajib diisi')
    tier = 'plus' if b.get('tier') == 'plus' and d['price_max'] else 'base'
    conn = db()
    conn.execute('BEGIN IMMEDIATE')
    if sold(d['id'], visit.isoformat()) + qty > d['daily_quota']:
        conn.rollback()
        return err('Kuota tanggal tersebut tidak mencukupi', 409)
    up = unit_price(d, visit, tier); now = now_iso(); code = new_code()
    expires_at = (datetime.now() + timedelta(minutes=PAYMENT_WINDOW_MIN)).isoformat(timespec='seconds')
    db().execute('INSERT INTO bookings(code,destination_id,visit_date,qty,tier,unit_price,total,name,email,phone,status,refund_amount,refund_reason,created_at,updated_at,user_id,expires_at,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (code, d['id'], visit.isoformat(), qty, tier, up, up * qty, name, email, b.get('phone', ''), 'PENDING', 0, None, now, now, u['id'], expires_at, 'web'))
    db().commit()
    b_resp = booking(db().execute('SELECT * FROM bookings WHERE code=?', (code,)).fetchone())
    webhooks.emit_event('booking.created', b_resp)
    return jsonify(b_resp), 201

@api_bp.get('/bookings')
def list_bookings():
    expire_stale()
    u = current_user()
    email_q, code_q = request.args.get('email', '').lower(), request.args.get('code', '')
    # Admin bisa lihat semua dengan filter
    if admin_only():
        sql, args = 'SELECT * FROM bookings WHERE 1=1', []
        if email_q: sql += ' AND email=?'; args.append(email_q)
        if code_q: sql += ' AND code=?'; args.append(code_q)
        return jsonify([booking(r) for r in db().execute(sql + ' ORDER BY created_at DESC', args)])
    # User login: lihat pesanan milik sendiri
    if u:
        sql, args = 'SELECT * FROM bookings WHERE user_id=?', [u['id']]
        if code_q: sql += ' AND code=?'; args.append(code_q)
        return jsonify([booking(r) for r in db().execute(sql + ' ORDER BY created_at DESC', args)])
    # Production must never expose customer records through unauthenticated legacy lookup.
    if IS_VERCEL: return err('Login diperlukan', 401)
    # Legacy local compatibility only
    if email_q or code_q:
        sql, args = 'SELECT * FROM bookings WHERE 1=1', []
        if email_q: sql += ' AND email=?'; args.append(email_q)
        if code_q: sql += ' AND code=?'; args.append(code_q)
        return jsonify([booking(r) for r in db().execute(sql + ' ORDER BY created_at DESC', args)])
    return err('Login atau isi email/kode booking', 401)

@api_bp.get('/bookings/<code>')
def get_booking(code):
    expire_stale()
    r = one(code)
    if not r: return err('Booking tidak ditemukan', 404)
    if IS_VERCEL and not can_modify_booking(r): return err('Akses ditolak', 403)
    return jsonify(booking(r))

def can_modify_booking(r):
    """Cek apakah user boleh modify booking ini."""
    if admin_only(): return True
    u = current_user()
    if u and r['user_id'] == u['id']: return True
    return False

PAYMENT_METHODS = {'qris', 'va_bca', 'va_bni', 'va_mandiri', 'gopay', 'ovo', 'dana'}

def settle_pending(r, code, method):
    """The one simulated payment of a PENDING ticket booking. Returns (booking_json, None) or (None, error_response)."""
    if r['expires_at'] and r['expires_at'] < now_iso():
        db().execute("UPDATE bookings SET status='EXPIRED', updated_at=? WHERE code=? AND status='PENDING' AND expires_at < ?", (now_iso(), code, now_iso()))
        db().commit()
        return None, err('Waktu pembayaran habis', 410)
    now = now_iso()
    cur = db().execute("UPDATE bookings SET status='PAID', paid_at=?, payment_method=?, updated_at=? WHERE code=? AND status='PENDING' AND expires_at > ? AND NOT EXISTS (SELECT 1 FROM basket_orders WHERE booking_code=?) AND NOT EXISTS (SELECT 1 FROM addon_orders WHERE booking_code=?)",
        (now, method, now, code, now, code, code))
    db().commit()
    if cur.rowcount != 1:
        return None, err('Status pesanan berubah; muat ulang pesanan.', 409)
    import mailer
    b_resp = booking(db().execute('SELECT * FROM bookings WHERE code=?', (code,)).fetchone())
    try:
        mailer.send_booking_success(b_resp)
        b_resp['email_sent'] = True
    except Exception as ex:
        app.logger.error(f"Mailer error: {ex}")
        b_resp['email_sent'] = False
    return b_resp, None

@api_bp.post('/bookings/<code>/pay')
def pay_booking(code):
    expire_stale()
    r = one(code)
    if not r: return err('Booking tidak ditemukan', 404)
    if not can_modify_booking(r): return err('Akses ditolak', 403)
    b = request.get_json(silent=True) or {}
    method = b.get('method', '')
    if method not in PAYMENT_METHODS:
        return err('Metode pembayaran tidak valid')
    # Kasus PENDING (booking baru)
    if r['status'] == 'PENDING':
        if basket_checkout.linked(db(),code): return err('Gunakan status keranjang; pembayaran tiket terpisah tidak diizinkan',409,'BASKET_EXISTS')
        b_resp, e = settle_pending(r, code, method)
        if e: return e
        return jsonify(b_resp)
    # Booking sudah EXPIRED (mungkin baru saja di-mark oleh expire_stale)
    if r['status'] == 'EXPIRED':
        return err('Waktu pembayaran habis', 410)
    # Kasus PAID dengan pending_visit_date (Fase 3: bayar selisih)
    if r['status'] == 'PAID' and r['pending_visit_date']:
        if r['expires_at'] and r['expires_at'] < now_iso():
            # Pending kedaluwarsa: buang pending, tanggal lama tetap
            db().execute("UPDATE bookings SET pending_visit_date=NULL, pending_unit_price=NULL, due_amount=NULL, expires_at=NULL, updated_at=? WHERE code=?",
                (now_iso(), code))
            db().commit()
            return err('Waktu pembayaran habis', 410)
        due = r['due_amount'] or 0
        new_up = r['pending_unit_price'] or r['unit_price']
        qty = r['qty']
        db().execute("UPDATE bookings SET visit_date=?, unit_price=?, total=?, pending_visit_date=NULL, pending_unit_price=NULL, due_amount=NULL, expires_at=NULL, paid_at=?, payment_method=?, updated_at=? WHERE code=?",
            (r['pending_visit_date'], new_up, new_up * qty, now_iso(), method, now_iso(), code))
        db().commit()
        import mailer
        b_resp = booking(db().execute('SELECT * FROM bookings WHERE code=?', (code,)).fetchone())
        try: mailer.send_booking_update(b_resp)
        except Exception as ex: app.logger.error(f"Mailer error: {ex}")
        webhooks.emit_event('booking.rescheduled', b_resp)
        return jsonify(b_resp)
    return err('Booking tidak dapat dibayar', 409)

@api_bp.get('/bookings/<code>/addon-offers')
def addon_offers(code):
    """Add-on recommendations for this ticket: only the ticket's region, dates around the visit."""
    import addons
    expire_stale()
    r = one(code)
    if not r: return err('Booking tidak ditemukan', 404)
    if not can_modify_booking(r): return err('Akses ditolak', 403)
    provider = request.args.get('provider', '')
    if provider not in addons.PROVIDERS: return err('provider harus hotel atau transport')
    # Vercel fallback: an event can invalidate an offer, never decide its stock.
    booking_events.scheduled_sync(db(),providers=(provider,))
    revision=booking_events.revisions(db())[provider]
    catalog_revision=booking_events.catalog_revisions(db())[provider]
    started=time.monotonic()
    def respond(offers, outcome, region=None):
        # Preserve the existing customer API while distinguishing a verified
        # empty catalogue from a failed read in staff communication evidence.
        data={'provider':provider,'available':bool(offers),'offers':offers,'revision':revision,'catalogRevision':catalog_revision}
        if region: data['regionId']='diy:'+region
        interop_monitor.record('out',provider,'availability_refresh',
            200 if outcome=='success' else None,started,
            data={'offers':offers,'available':bool(offers),'nextCursor':revision},outcome=outcome)
        response=jsonify(data)
        response.headers['Cache-Control']='no-store'
        return response
    if provider not in addons.configured():
        return respond([], 'disabled')
    d = db().execute('SELECT region FROM destinations WHERE id=?', (r['destination_id'],)).fetchone()
    if not d or not d['region']:
        return respond([], 'unavailable')
    try:
        offers = addons.recommend(r['visit_date'], d['region'], provider)
    except (addons.Rejected, addons.Unknown):
        return respond([], 'unavailable')
    # Only acknowledge the revision sampled BEFORE the authoritative provider read.
    # A concurrently received event causes another refresh, rather than being lost.
    return respond(offers, 'success', d['region'])

@api_bp.get('/bookings/<code>/addon-revisions')
def addon_revisions(code):
    r=one(code)
    if not r: return err('Booking tidak ditemukan',404)
    if not can_modify_booking(r): return err('Akses ditolak',403)
    sync=booking_events.booking_sync_view(db())
    response=jsonify(revisions=booking_events.revisions(db()),catalogRevisions=booking_events.catalog_revisions(db()),**({'sync':sync} if sync else {}))
    response.headers['Cache-Control']='no-store';return response

def basket_primary_policy(ticket,order):
    if not ticket or not order or ticket['status']!='PAID' or ticket['source']!='web' or ticket['total']!=order['ticket_total'] or not ticket['paid_at']: return None
    pct=refund_percent((date.fromisoformat(ticket['visit_date'])-date.today()).days)
    return ticket['total']*pct//100 if pct else None

@api_bp.get('/bookings/<code>/addons')
def booking_addons(code):
    r=one(code)
    if not r: return err('Booking tidak ditemukan',404)
    if not can_modify_booking(r): return err('Akses ditolak',403)
    conn=db();result=basket_checkout.result(conn,code)
    row=basket_checkout.order(conn,code)
    if os.getenv('BASKET_CANCEL_ENABLED','')=='true' and result.get('order') and result['status']!='CANCELLED' and basket_checkout.cancellation_eligible(conn,code,row,basket_checkout.items(conn,code)):
        amount=basket_primary_policy(r,row)
        result['order'].update(cancelAllEligible=amount is not None,primaryRefundEstimate=amount)
        for item in result['addons']:
            if item['state']=='CONFIRMED':item['cancelEligible']=True
    response=jsonify({'code':code,**result});response.headers['Cache-Control']='no-store';return response

@api_bp.post('/bookings/<code>/addons/reconcile')
def reconcile_basket(code):
    r=one(code)
    if not r: return err('Booking tidak ditemukan',404)
    if not can_modify_booking(r): return err('Akses ditolak',403)
    return jsonify({'code':code, **basket_checkout.reconcile(db(),code,now_iso)})

@api_bp.post('/bookings/<code>/addons/refund')
def refund_unfulfilled_addons(code):
    r=one(code)
    if not r: return err('Booking tidak ditemukan',404)
    if not can_modify_booking(r): return err('Akses ditolak',403)
    b=request.get_json(silent=True)
    requested=b.get('itemIds') if isinstance(b,dict) else None
    if not isinstance(requested,list) or not 1<=len(requested)<=basket_checkout.MAX_ITEMS or any(not basket_checkout.valid_item_id(i) for i in requested) or len(set(requested))!=len(requested) or b.get('consent') is not True:
        return err('Pilih layanan gagal dan konfirmasi refund simulasi',400,'INVALID_REFUND_REQUEST')
    out,error=basket_checkout.refund_unfulfilled(db(),code,requested,now_iso)
    if error: return jsonify({**out,'code':error,'message':'Refund belum dapat dicatat. Status gagal dan belum dibayar harus diverifikasi oleh provider.'}),409
    return jsonify(out)

@api_bp.post('/bookings/<code>/addons/cancel')
def cancel_confirmed_addons(code):
    r=one(code)
    if not r: return err('Booking tidak ditemukan',404)
    if not can_modify_booking(r): return err('Akses ditolak',403)
    if (r['source'] or 'web')!='web': return err('Pesanan partner dikelola origin',409)
    body=request.get_json(silent=True)
    requested=body.get('itemIds') if isinstance(body,dict) else None
    if not isinstance(requested,list) or not 1<=len(requested)<=basket_checkout.MAX_ITEMS or any(not basket_checkout.valid_item_id(i) for i in requested) or len(set(requested))!=len(requested) or body.get('consent') is not True:
        return err('Pilih layanan dan konfirmasi pembatalan simulasi',400,'INVALID_CANCEL_REQUEST')
    out,error=basket_checkout.cancel_confirmed_addons(db(),code,requested,now_iso)
    if error: return jsonify({**out,'code':error}),409
    return jsonify(out)

@api_bp.post('/bookings/<code>/basket/cancel')
def cancel_paid_basket(code):
    r=one(code)
    if not r: return err('Booking tidak ditemukan',404)
    if not can_modify_booking(r): return err('Akses ditolak',403)
    if (r['source'] or 'web')!='web': return err('Pesanan partner dikelola origin',409)
    body=request.get_json(silent=True)
    if not isinstance(body,dict) or body.get('consent') is not True or body.get('cancelAll') is not True:
        return err('Konfirmasi pembatalan seluruh keranjang wajib',400,'INVALID_CANCEL_REQUEST')
    out,error=basket_checkout.cancel_whole_basket(db(),code,now_iso,basket_primary_policy)
    if error:return jsonify({**out,'code':error}),409
    return jsonify(out)

@api_bp.post('/bookings/<code>/checkout')
def checkout_basket(code):
    """Origin owns one simulated payment; never silently drop selected services."""
    import addons
    expire_stale()
    r=one(code)
    if not r: return err('Booking tidak ditemukan',404)
    if not can_modify_booking(r): return err('Akses ditolak',403)
    if (r['source'] or 'web')!='web': return err('Pesanan partner dikelola origin',409)
    b=request.get_json(silent=True)
    if not isinstance(b,dict) or not isinstance(b.get('payment'),dict):
        return err('Format checkout tidak valid')
    method=b['payment'].get('method')
    if not isinstance(method,str) or method not in PAYMENT_METHODS: return err('Metode pembayaran tidak valid')
    reqs=b.get('addons',[])
    retry_from=b.get('retryFrom')
    if retry_from is not None and (b.get('reviewConsent') is not True or not isinstance(retry_from,str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,64}',retry_from)):
        return err('Persetujuan perubahan keranjang wajib',400,'REVIEW_CONSENT_REQUIRED')
    if not isinstance(reqs,list) or not (0 if retry_from else 1)<=len(reqs)<=basket_checkout.MAX_ITEMS:
        return err('Pilih 1 sampai 6 add-on atau gunakan pembayaran tiket saja')
    seen=set();clean=[]
    for a in reqs:
        if not isinstance(a,dict) or not isinstance(a.get('provider'),str) or a['provider'] not in addons.PROVIDERS:
            return err('Provider tidak valid')
        offer=a.get('offerId');price=a.get('expectedTotalPrice')
        if not isinstance(offer,str) or not offer or len(offer)>400 or (a['provider'],offer) in seen:
            return err('Offer tidak valid atau duplikat')
        if type(price) is not int or not 0<=price<=1000000000: return err('expectedTotalPrice tidak valid')
        seen.add((a['provider'],offer));clean.append({'provider':a['provider'],'offerId':offer,'expectedTotalPrice':price})
    if b.get('consent') is not True: return err('Persetujuan pengiriman data kontak wajib',400,'CONSENT_REQUIRED')
    contact=b.get('customer',{})
    if not isinstance(contact,dict): return err('Kontak tidak valid')
    phone=contact.get('phone') or r['phone'] or ''
    if not isinstance(phone,str) or not re.fullmatch(r'[-+ 0-9]{9,20}',phone.strip()):
        return err('Nomor telepon reservasi tidak valid')
    # Resume/status must remain available even if a provider's configuration changes.
    if not basket_checkout.order(db(),code) and any(a['provider'] not in addons.configured() for a in clean):
        return err('Add-on belum tersedia',503,'ADDON_NOT_CONFIGURED')
    customer={'name':r['name'],'phone':phone.strip(),'email':r['email']}
    if not basket_checkout.order(db(),code):
        booking_events.scheduled_sync(db(),providers=tuple(sorted({a['provider'] for a in clean})),force=True)
    out,error=basket_checkout.checkout(db(),code,clean,method,customer,now_iso,retry_from=retry_from)
    if error=='ADDON_LINE_LIMIT':
        return err('Maksimal tiga layanan tambahan per jenis',400,'ADDON_LINE_LIMIT')
    if error:
        return jsonify({**out,'code':error,'message':'Pesanan berbeda, tidak aktif, atau membutuhkan pemeriksaan; tidak ada pembayaran baru.'}),409
    out['booking']=booking(one(code))
    if out['status']=='REVIEW_REQUIRED':
        return jsonify({**out,'code':'BASKET_REVIEW_REQUIRED','message':'Add-on tidak dapat ditahan sesuai pilihan. Belum dibayar. Periksa ulang pilihan dan harga atau batalkan pesanan.'}),409
    if out['status'] in ('PREPARING','UNKNOWN_BEFORE_PAYMENT','PAID_CONFIRMING','RECOVERING'):
        return jsonify({**out,'code':'BASKET_PROCESSING','message':'Status keranjang belum pasti. Jangan buat pembayaran baru; periksa status pesanan.'}),503
    return jsonify(out)

@api_bp.post('/bookings/<code>/cancel')
def cancel_booking(code):
    expire_stale()
    r = one(code)
    if not r: return err('Booking tidak ditemukan', 404)
    if not can_modify_booking(r): return err('Akses ditolak', 403)
    if r['status'] != 'PENDING': return err('Hanya pesanan menunggu pembayaran yang dapat dibatalkan', 409)
    conn=db()
    conn.execute('BEGIN IMMEDIATE')
    if not basket_checkout.safe_to_cancel(conn,code):
        conn.rollback(); return err('Keranjang sedang diproses atau perlu rekonsiliasi',409,'BASKET_EXISTS')
    # Explicit cancellation keeps the old wire status EXPIRED but journals release.
    stamp=now_iso()
    cur=conn.execute("UPDATE bookings SET status='EXPIRED',updated_at=? WHERE code=? AND status='PENDING'",(stamp,code))
    if cur.rowcount==1 and r['expires_at'] and r['expires_at']>stamp and not (r['source'] or 'web').startswith('interop:'):
        conn.execute("""INSERT INTO canonical_booking_event_outbox(event_type,resource_id,visit_date,quantity,status,previous_status,previous_date,payment_state,occurred_at)
            VALUES('booking.changed',?,?,?,'released','awaiting_payment',?,'unpaid',strftime('%Y-%m-%dT%H:%M:%fZ','now'))""",
            (str(r['destination_id']),r['visit_date'],r['qty'],r['visit_date']))
    conn.commit()
    if cur.rowcount!=1: return err('Status pesanan berubah',409)
    return jsonify(booking(one(code)))

@api_bp.put('/bookings/<code>')
def update_booking(code):
    r = one(code)
    if not r: return err('Booking tidak ditemukan', 404)
    if not can_modify_booking(r): return err('Akses ditolak', 403)
    if r['status'] != 'PAID': return err('Booking tidak dapat diubah', 409)
    if basket_checkout.linked(db(),code): return err('Perubahan keranjang lintas provider memerlukan rekonsiliasi',409,'BASKET_EXISTS')
    b = request.get_json(silent=True) or {}
    # Hanya visit_date yang boleh dikirim
    extra = set(b.keys()) - {'visit_date'}
    if extra:
        return err('Hanya tanggal kunjungan yang dapat diubah')
    if 'visit_date' not in b:
        return err('visit_date wajib diisi')
    d = db().execute('SELECT * FROM destinations WHERE id=?', (r['destination_id'],)).fetchone()
    # Tanggal lama dan baru harus >= besok
    tomorrow = date.today() + timedelta(days=1)
    try:
        old_visit = date.fromisoformat(r['visit_date'])
    except Exception:
        return err('Tanggal lama tidak valid')
    try:
        new_visit = date.fromisoformat(b['visit_date'])
    except Exception:
        return err('Tanggal kunjungan tidak valid (format YYYY-MM-DD)')
    if old_visit < tomorrow:
        return err('Pesanan pada hari-H tidak dapat diubah tanggalnya')
    if new_visit < tomorrow:
        return err('Tanggal baru tidak boleh hari ini atau lampau')
    if sold(d['id'], new_visit.isoformat(), code) + r['qty'] > d['daily_quota']:
        return err('Kuota tidak mencukupi', 409)
    now = now_iso()
    new_up = unit_price(d, new_visit, r['tier'])
    old_up = r['unit_price']
    # Harga baru <= harga lama: tanggal langsung berubah, harga tetap
    if new_up <= old_up:
        db().execute('UPDATE bookings SET visit_date=?,updated_at=? WHERE code=?',
            (new_visit.isoformat(), now, code))
        db().commit()
        import mailer
        b_resp = get_booking(code).json
        try: mailer.send_booking_update(b_resp)
        except Exception as ex: app.logger.error(f"Mailer error: {ex}")
        webhooks.emit_event('booking.rescheduled', b_resp)
        return jsonify(b_resp)
    # Harga baru > harga lama: simpan pending, minta pembayaran selisih
    due = (new_up - old_up) * r['qty']
    expires_at = (datetime.now() + timedelta(minutes=PAYMENT_WINDOW_MIN)).isoformat(timespec='seconds')
    db().execute('UPDATE bookings SET pending_visit_date=?, pending_unit_price=?, due_amount=?, expires_at=?, updated_at=? WHERE code=?',
        (new_visit.isoformat(), new_up, due, expires_at, now, code))
    db().commit()
    b_resp = get_booking(code).json
    b_resp['requires_payment'] = True
    b_resp['due_amount'] = due
    b_resp['expires_at'] = expires_at
    return jsonify(b_resp)

@api_bp.post('/bookings/<code>/refund')
def refund(code):
    r = one(code)
    if not r: return err('Booking tidak ditemukan', 404)
    if not can_modify_booking(r): return err('Akses ditolak', 403)
    if r['status'] != 'PAID': return err('Booking sudah dibatalkan / di-refund', 409)
    if basket_checkout.linked(db(),code): return err('Refund keranjang lintas provider memerlukan rekonsiliasi',409,'BASKET_EXISTS')
    pct = refund_percent((date.fromisoformat(r['visit_date']) - date.today()).days)
    if pct == 0: return err('Refund tidak tersedia pada hari kunjungan atau setelahnya', 422)
    amount = r['total'] * pct // 100; reason = (request.get_json(silent=True) or {}).get('reason', '')
    db().execute("UPDATE bookings SET status='REFUNDED', refund_amount=?, refund_reason=?, updated_at=? WHERE code=?",
        (amount, reason, datetime.now().isoformat(timespec='seconds'), code))
    db().commit()
    import mailer
    b_resp = get_booking(code).json
    try: mailer.send_booking_refund(b_resp)
    except Exception as ex: app.logger.error(f"Mailer error: {ex}")
    webhooks.emit_event('booking.refunded', b_resp)
    return jsonify(b_resp)

@api_bp.delete('/bookings/<code>')
def delete_booking(code):
    if not admin_only(): return err('Akses ditolak', 403)
    if basket_checkout.linked(db(),code): return err('Jurnal keranjang tidak boleh dihapus',409,'BASKET_EXISTS')
    db().execute('DELETE FROM bookings WHERE code=?', (code,)); db().commit(); return '', 204

# ── Partner Endpoints ───────────────────────────────────────────────────────────
@api_bp.post('/partner/bookings')
def partner_create_booking():
    p, err_resp = require_partner()
    if err_resp: return err_resp
    
    b = request.get_json(silent=True) or {}
    fingerprint = hashlib.sha256(json.dumps(b, sort_keys=True, separators=(',', ':')).encode()).hexdigest() if b else None

    idem_key = request.headers.get('Idempotency-Key', '').strip()
    if idem_key:
        row = db().execute('SELECT * FROM bookings WHERE source=? AND idempotency_key=?', (p, idem_key)).fetchone()
        if row:
            if row['request_fingerprint']:
                if row['request_fingerprint'] != fingerprint:
                    return err('Idempotency-Key digunakan dengan isi permintaan berbeda', 409, 'IDEMPOTENCY_CONFLICT')
            else:
                if (row['external_ref'] != (b.get('external_ref') or '').strip() or
                    row['destination_id'] != b.get('destination_id') or
                    row['qty'] != b.get('qty') or
                    row['visit_date'] != b.get('visit_date')):
                    return err('Idempotency-Key digunakan dengan isi permintaan berbeda', 409, 'IDEMPOTENCY_CONFLICT')
            return jsonify(partner_booking(row)), 200

    dest_id = b.get('destination_id')
    try:
        dest_id = int(dest_id)
    except (ValueError, TypeError):
        return err('Wisata tidak ditemukan', 404)
    d = db().execute('SELECT * FROM destinations WHERE id=?', (dest_id,)).fetchone()
    if not d:
        return err('Wisata tidak ditemukan', 404)
        
    visit, e = parse_visit(b.get('visit_date', ''))
    if e:
        return err(e, 400)
        
    qty_raw = b.get('qty')
    if qty_raw is None or isinstance(qty_raw, bool):
        return err('Jumlah tiket harus berupa angka 1-20', 400)
    try:
        qty = int(qty_raw)
        if not 1 <= qty <= 20:
            return err('Jumlah tiket 1-20', 400)
    except (ValueError, TypeError):
        return err('Jumlah tiket harus berupa angka 1-20', 400)
        
    ext_ref = (b.get('external_ref') or '').strip()
    if not ext_ref:
        return err('external_ref wajib diisi', 400)
        
    existing_ext = db().execute('SELECT 1 FROM bookings WHERE source=? AND external_ref=?', (p, ext_ref)).fetchone()
    if existing_ext:
        return err('external_ref sudah digunakan', 409)
        
    cust = b.get('customer') or {}
    name = (cust.get('name') or '').strip()
    email = (cust.get('email') or '').strip().lower()
    phone = (cust.get('phone') or '').strip()
    if not name or not email or '@' not in email:
        return err('Nama dan email valid wajib diisi', 400)
        
    tier = 'plus' if b.get('tier') == 'plus' and d['price_max'] else 'base'
    if sold(d['id'], visit.isoformat()) + qty > d['daily_quota']:
        return err('Kuota tanggal tersebut tidak mencukupi', 409)
        
    up = unit_price(d, visit, tier)
    total = up * qty
    now = now_iso()
    code = new_code()
    
    db().execute("""INSERT INTO bookings(
        code, destination_id, visit_date, qty, tier, unit_price, total,
        name, email, phone, status, refund_amount, refund_reason,
        created_at, updated_at, user_id, expires_at, paid_at,
        payment_method, source, external_ref, idempotency_key, request_fingerprint
    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
        code, d['id'], visit.isoformat(), qty, tier, up, total,
        name, email, phone, 'PAID', 0, None,
        now, now, None, None, now,
        'partner', p, ext_ref, idem_key or None, fingerprint
    ))
    db().commit()
    
    row = db().execute('SELECT * FROM bookings WHERE code=?', (code,)).fetchone()
    b_resp = partner_booking(row)
    
    import mailer
    try:
        mailer.send_booking_success(b_resp)
    except Exception as ex:
        app.logger.error(f"Mailer error: {ex}")
        
    webhooks.emit_event('booking.created', b_resp)
    return jsonify(b_resp), 201

@api_bp.get('/partner/bookings/<code>')
def partner_get_booking(code):
    p, err_resp = require_partner()
    if err_resp: return err_resp
    
    row = db().execute('SELECT * FROM bookings WHERE code=?', (code,)).fetchone()
    if not row or row['source'] != p:
        return err('Booking tidak ditemukan', 404)
        
    return jsonify(partner_booking(row)), 200

@api_bp.get('/partner/bookings')
def partner_list_bookings():
    p, err_resp = require_partner()
    if err_resp: return err_resp
    
    ext_ref = request.args.get('external_ref', '').strip()
    where = ['source=?']
    args = [p]
    if ext_ref:
        where.append('external_ref=?')
        args.append(ext_ref)
        
    where_sql = ' AND '.join(where)
    count_row = db().execute(f'SELECT COUNT(*) FROM bookings WHERE {where_sql}', args).fetchone()
    total_count = count_row[0] if count_row else 0
    
    try:
        limit = int(request.args.get('limit', 100))
    except (ValueError, TypeError):
        limit = 100
    limit = max(1, min(limit, 200))
    try:
        offset = int(request.args.get('offset', 0))
    except (ValueError, TypeError):
        offset = 0
    offset = max(0, offset)
    
    sql = f'SELECT * FROM bookings WHERE {where_sql} ORDER BY created_at DESC LIMIT ? OFFSET ?'
    rows = db().execute(sql, args + [limit, offset]).fetchall()
    
    resp = jsonify([partner_booking(r) for r in rows])
    resp.headers['X-Total-Count'] = str(total_count)
    return resp

@api_bp.put('/partner/bookings/<code>')
def partner_update_booking(code):
    p, err_resp = require_partner()
    if err_resp: return err_resp
    
    r = one(code)
    if not r or r['source'] != p:
        return err('Booking tidak ditemukan', 404)
    if r['status'] != 'PAID':
        return err('Booking tidak dapat diubah', 409)
        
    b = request.get_json(silent=True) or {}
    extra = set(b.keys()) - {'visit_date'}
    if extra:
        return err('Hanya tanggal kunjungan yang dapat diubah', 400)
    if 'visit_date' not in b:
        return err('visit_date wajib diisi', 400)
        
    d = db().execute('SELECT * FROM destinations WHERE id=?', (r['destination_id'],)).fetchone()
    tomorrow = date.today() + timedelta(days=1)
    try:
        old_visit = date.fromisoformat(r['visit_date'])
    except Exception:
        return err('Tanggal lama tidak valid', 400)
    try:
        new_visit = date.fromisoformat(b['visit_date'])
    except Exception:
        return err('Tanggal kunjungan tidak valid (format YYYY-MM-DD)', 400)
        
    if old_visit < tomorrow:
        return err('Pesanan pada hari-H tidak dapat diubah tanggalnya', 400)
    if new_visit < tomorrow:
        return err('Tanggal baru tidak boleh hari ini atau lampau', 400)
        
    if sold(d['id'], new_visit.isoformat(), code) + r['qty'] > d['daily_quota']:
        return err('Kuota tidak mencukupi', 409)
        
    now = now_iso()
    new_up = unit_price(d, new_visit, r['tier'])
    old_up = r['unit_price']
    
    up_to_use = old_up if new_up <= old_up else new_up
    total_to_use = up_to_use * r['qty'] if new_up > old_up else r['total']
    
    db().execute('UPDATE bookings SET visit_date=?, unit_price=?, total=?, updated_at=? WHERE code=?',
        (new_visit.isoformat(), up_to_use, total_to_use, now, code))
    db().commit()
    
    row = db().execute('SELECT * FROM bookings WHERE code=?', (code,)).fetchone()
    b_resp = partner_booking(row)
    
    import mailer
    try:
        mailer.send_booking_update(b_resp)
    except Exception as ex:
        app.logger.error(f"Mailer error: {ex}")
        
    webhooks.emit_event('booking.rescheduled', b_resp)
    return jsonify(b_resp), 200

@api_bp.post('/partner/bookings/<code>/refund')
def partner_refund_booking(code):
    p, err_resp = require_partner()
    if err_resp: return err_resp
    
    r = one(code)
    if not r or r['source'] != p:
        return err('Booking tidak ditemukan', 404)
    if r['status'] != 'PAID':
        return err('Booking sudah dibatalkan / di-refund', 409)
        
    days = (date.fromisoformat(r['visit_date']) - date.today()).days
    pct = refund_percent(days)
    if pct == 0:
        return err('Refund tidak tersedia pada hari kunjungan atau setelahnya', 422)
        
    amount = r['total'] * pct // 100
    reason = (request.get_json(silent=True) or {}).get('reason', '')
    now = now_iso()
    
    db().execute("UPDATE bookings SET status='REFUNDED', refund_amount=?, refund_reason=?, updated_at=? WHERE code=?",
        (amount, reason, now, code))
    db().commit()
    
    row = db().execute('SELECT * FROM bookings WHERE code=?', (code,)).fetchone()
    b_resp = partner_booking(row)
    
    import mailer
    try:
        mailer.send_booking_refund(b_resp)
    except Exception as ex:
        app.logger.error(f"Mailer error: {ex}")
        
    webhooks.emit_event('booking.refunded', b_resp)
    return jsonify(b_resp), 200

# ── Integrations Endpoints ─────────────────────────────────────────────────────
@api_bp.get('/integrations/hotels')
def integration_hotels():
    try:
        data = integrations.get_hotels(request.args.to_dict())
        return jsonify(source='hotel', data=data), 200
    except integrations.IntegrationNotConfiguredError:
        return err('Integrasi hotel belum dikonfigurasi', 503, 'INTEGRATION_NOT_CONFIGURED')
    except integrations.UpstreamError:
        return err('Gagal menghubungi layanan hotel', 502, 'UPSTREAM_ERROR')

@api_bp.get('/integrations/hotels/<hotel_id>')
def integration_hotel_detail(hotel_id):
    try:
        url, key, path = integrations.get_hotel_config()
        raw = integrations.get_hotel_detail(hotel_id)
        if not isinstance(raw, dict):
            return err('Hotel tidak ditemukan', 404)
        if raw.get('error') and raw.get('code') in ('HOTEL_NOT_FOUND', 'NOT_FOUND'):
            return err('Hotel tidak ditemukan', 404)
            
        norm = integrations.normalize_hotel(raw, base_url=url)
        if not norm:
            return err('Hotel tidak ditemukan', 404)
            
        norm['description'] = raw.get('description')
        norm['area'] = raw.get('area')
        norm['rooms'] = raw.get('rooms')
        norm['source'] = 'jogjastay'
        
        return jsonify(norm), 200
    except integrations.IntegrationNotConfiguredError:
        return err('Integrasi hotel belum dikonfigurasi', 503, 'INTEGRATION_NOT_CONFIGURED')
    except integrations.UpstreamNotFoundError:
        return err('Hotel tidak ditemukan', 404)
    except integrations.UpstreamError:
        return err('Layanan hotel sedang tidak dapat diakses', 502, 'UPSTREAM_ERROR')

@api_bp.get('/integrations/transport')
def integration_transport():
    try:
        data = integrations.get_transport(request.args.to_dict())
        return jsonify(source='transport', data=data), 200
    except integrations.InvalidParamsError as e:
        return err(str(e), 400, 'INVALID_PARAMS')
    except integrations.IntegrationNotConfiguredError:
        return err('Integrasi transportasi belum dikonfigurasi', 503, 'INTEGRATION_NOT_CONFIGURED')
    except integrations.UpstreamError:
        return err('Gagal menghubungi layanan transportasi', 502, 'UPSTREAM_ERROR')

CRS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'crs-vocabulary.json')

@api_bp.get('/semantic')
def semantic():
    """Kamus CRS lintas layanan (salinan byte-identik dari JogjaTrans, v0.1.1)."""
    with open(CRS_FILE, 'rb') as f:
        body = f.read()
    resp = Response(body, mimetype='application/json')
    resp.headers['Cache-Control'] = 'public, max-age=300'
    return resp

@api_bp.get('/integrations/status')
def integration_status():
    return jsonify(integrations.get_status()), 200

# ── OpenAPI Spec & Swagger UI ──────────────────────────────────────────────────
import openapi_spec

@api_bp.get('/openapi.json')
def openapi_json():
    return jsonify(openapi_spec.get_openapi_spec())

SWAGGER_HTML = """<!DOCTYPE html>
<html lang="id">
<head>
  <meta charset="UTF-8">
  <title>Wisata Jogja - Dokumentasi API</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css" />
  <style>
    body { margin: 0; padding: 0; background: #fafafa; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
    .fallback-banner {
      background: #f0f4f8;
      border-bottom: 1px solid #d0d7de;
      padding: 10px 20px;
      font-size: 14px;
      color: #24292f;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .fallback-banner a {
      color: #0969da;
      text-decoration: none;
      font-weight: 600;
    }
    .fallback-banner a:hover {
      text-decoration: underline;
    }
  </style>
</head>
<body>
  <div class="fallback-banner">
    <span>Wisata Jogja - Dokumentasi API (OpenAPI 3.0.3)</span>
    <span>Cadangan spec JSON: <a href="/api/v1/openapi.json" target="_blank">/api/v1/openapi.json</a></span>
  </div>
  <div id="swagger-ui"></div>
  <script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-standalone-preset.js"></script>
  <script>
    window.onload = function() {
      window.ui = SwaggerUIBundle({
        url: "/api/v1/openapi.json",
        dom_id: '#swagger-ui',
        deepLinking: true,
        presets: [
          SwaggerUIBundle.presets.apis,
          SwaggerUIStandalonePreset
        ],
        layout: "StandaloneLayout"
      });
    };
  </script>
</body>
</html>"""

@app.get('/api/docs')
@app.get('/docs')
def swagger_ui():
    return SWAGGER_HTML, 200, {'Content-Type': 'text/html; charset=utf-8'}

@app.get('/')
def index():
    return send_from_directory(PUBLIC_DIR, 'index.html')

from functools import lru_cache

@lru_cache(maxsize=1)
def _owned_image_archive():
    # Vercel direct deployment packs the exact owned images into content-addressed chunks.
    from pathlib import Path
    root = Path(BASE_DIR) / 'ops' / 'asset-parts'
    parts = sorted(root.glob('part-*.bin'))
    if len(parts) != 16:
        raise RuntimeError('Owned image archive is incomplete')
    data = b''.join(p.read_bytes() for p in parts)
    if hashlib.sha256(data).hexdigest() != '4b4d9c66aab52e3edab8552bcccbd047234f434c8b76963d9fd7caf10b48ad87':
        raise RuntimeError('Owned image archive digest mismatch')
    return data

@app.get('/static/<path:filename>')
def static_files(filename):
    static_dir = os.path.join(PUBLIC_DIR, 'static')
    if IS_VERCEL and re.fullmatch(r'img/\d+-\d+\.jpg', filename) and not os.path.isfile(os.path.join(static_dir, filename)):
        from flask import send_file
        from io import BytesIO
        from zipfile import ZipFile
        try:
            with ZipFile(BytesIO(_owned_image_archive())) as archive:
                data = archive.read(filename.split('/')[-1])
        except KeyError:
            return '', 404
        return send_file(BytesIO(data), mimetype='image/jpeg', max_age=86400, etag=hashlib.sha256(data).hexdigest())
    return send_from_directory(static_dir, filename)

from flask_cors import CORS
CORS(app, resources={r"/api/*": {
    "origins": "*",
    "allow_headers": ["Authorization", "Content-Type", "Idempotency-Key", "X-Admin-Token"],
    "expose_headers": ["X-Request-Id", "X-Total-Count"],
    "methods": ["GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS"]
}})

# Contract 0.2 provider routes (/api/v1/interop/*): see interop.py and docs/INTEROP_0.2.md.
import interop
interop.attach(api_bp, dict(db=db, current_partner=current_partner, check_partner_rate_limit=check_partner_rate_limit,
    unit_price=unit_price, sold=sold, expire_stale=expire_stale, now_iso=now_iso, new_code=new_code,
    parse_visit=parse_visit, refund_percent=refund_percent, db_path=lambda: DB))

@api_bp.get('/readiness')
def readiness():
    durable = (not STAGING_RUNTIME or _ensure_staging_database()) and db_turso.is_durable()
    configured = bool(parse_partner_keys().get('hotel')) and len(os.getenv('INTEROP_OFFER_SIGNING_KEY', '')) >= 32
    ready = bool(durable and configured)
    return jsonify(service='wisata', contract='0.2.0', durableStorage=durable,
                   hotelPartnerConfigured=configured, ready=ready, simulation=True), 200 if ready else 503

# Keep the deployed staging process alive even if the remote DB is temporarily
# unavailable. All DB-dependent API requests fail closed until atomic init succeeds.
_staging_init_lock = threading.Lock()
_staging_initialized = False
_staging_init_retry_at = 0.0

def _ensure_staging_database():
    global _staging_initialized, _staging_init_retry_at
    if _staging_initialized:
        return True
    with _staging_init_lock:
        if _staging_initialized:
            return True
        if time.monotonic() < _staging_init_retry_at:
            return False
        try:
            init()
        except Exception as exc:
            app.logger.warning('Staging initialization unavailable: %s', type(exc).__name__)
            _staging_init_retry_at = time.monotonic() + 30
            return False
        _staging_initialized = True
        return True

@app.before_request
def staging_database_gate():
    if not STAGING_RUNTIME or not request.path.startswith('/api/'):
        return None
    if request.method == 'OPTIONS' or request.path in ('/api/health','/api/v1/health','/api/readiness','/api/v1/readiness'):
        return None
    if request.method == 'GET' and request.path == '/api/v1/interop/booking-events':
        # The reader authenticates and queries the existing Turso journal. Cold starts
        # must not run schema setup or seeding while serving this read-only route.
        return None
    if re.fullmatch(r'/api(?:/v1)?/interop/(?:capabilities|offers|holds(?:/[^/]+(?:/confirm|/release|/cancel)?)?)', request.path) and not current_partner():
        return jsonify(code='UNAUTHORIZED',message='Partner token required.'), 401
    if not _ensure_staging_database():
        return jsonify(code='INTEROP_NOT_CONFIGURED',message='Staging database unavailable.'), 503
    return None

@app.before_request
def production_safety():
    if not IS_VERCEL:
        return None
    path = request.path
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and path.startswith('/api/'):
        if request.headers.get('X-Admin-Token') in ('admin123', 'admin', 'password'):
            return err('Akses ditolak', 403)
        if not db_turso.is_durable():
            return err('Database persisten belum siap', 503)
        # Old partner writes bypass the Contract 0.2 hold/confirm protocol.
        if re.match(r'^/api(?:/v1)?/partner/bookings(?:/|$)', path):
            return err('Gunakan API interop Contract 0.2 untuk transaksi partner', 503)
        # Rescheduling requires a separate cross-provider quota reservation; keep it closed in this release.
        if request.method == 'PUT' and re.fullmatch(r'/api(?:/v1)?/bookings/[^/]+', path):
            return err('Perubahan tanggal belum tersedia pada deployment ini', 503)
    return None

@api_bp.get('/interop/log')
def canonical_interop_log():
    auth=request.headers.get('Authorization','')
    other=set(parse_partner_keys().values())|{ADMIN_TOKEN}
    for name,value in os.environ.items():
        if name=='BOOKING_EVENT_FEED_KEYS':
            other.update(x.split(':',1)[1].strip() for x in value.split(',') if ':' in x)
        elif (name.endswith('_TOKEN') or name.endswith('_SECRET') or name.endswith('_PASSWORD')) and name!='INTEROP_LOG_READ_TOKEN':other.add(value)
    if not admin_only() and not (auth.startswith('Bearer ') and interop_log.authorized(auth[7:],other)):
        return err('Akses ditolak',403)
    return interop_log.respond(db())

booking_events.register(api_bp,db,admin_only)
app.register_blueprint(api_bp, url_prefix='/api')
app.register_blueprint(api_bp, url_prefix='/api/v1', name='api_v1')

def verify_vercel_target():
    # The ordinary project preview has previously shared the production database.
    # Deny preview imports BEFORE init() can migrate or write to that database.
    # Use the dedicated, separately configured staging project for HTTPS acceptance.
    if IS_VERCEL and os.getenv('VERCEL_ENV') == 'preview':
        raise RuntimeError('Shared-project preview runtime disabled; use isolated staging')

    if not IS_VERCEL:
        return
    # Explicit opt-in for the separate staging project, with no production fallback.
    staging_database = 'libsql://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
    marker = os.getenv('WISATA_STAGING_ONLY') == 'true'
    if not marker:
        if db_turso.TURSO_DATABASE_URL == staging_database:
            raise RuntimeError('Staging database requires isolated staging marker')
        return
    if os.getenv('VERCEL_ENV') != 'production' or db_turso.TURSO_DATABASE_URL != staging_database or not db_turso.is_turso_configured():
        raise RuntimeError('Isolated staging database target not approved')
    if len(os.getenv('SECRET_KEY','')) < 32 or len(os.getenv('INTEROP_OFFER_SIGNING_KEY','')) < 32:
        raise RuntimeError('Staging signing and session configuration required')
    peers = {'HOTEL':'https://jogjastay-interop-02.jogjawisata.workers.dev',
             'TRANSPORT':'https://jogjatrans-interop-02.jogjawisata.workers.dev'}
    for name, origin in peers.items():
        # Missing catalog URL would activate the ordinary production fallback.
        if os.getenv(name+'_API_URL') not in ('', origin):
            raise RuntimeError('Explicit staging catalogue origin required')
        addon = os.getenv('ADDON_'+name+'_URL','')
        if addon not in ('',origin):
            raise RuntimeError('Non-staging add-on origin refused')
        if os.getenv('ADDON_ENABLED','').strip().lower() == 'true' and addon != origin:
            raise RuntimeError('Both staging add-on origins required')
    if os.getenv('BOOKING_EVENT_SCOPE','') not in ('','staging'):
        raise RuntimeError('Non-staging event scope refused')
    if any(os.getenv(flag,'')=='true' for flag in ('BOOKING_EVENT_SYNC_ENABLED','CATALOG_EVENT_SYNC_ENABLED','BASKET_RECOVERY_ENABLED')) and os.getenv('BOOKING_EVENT_SCOPE') != 'staging':
        raise RuntimeError('Staging event scope required')
    if os.getenv('WEBHOOK_URLS','').strip():
        raise RuntimeError('Webhooks disabled on isolated staging')


verify_vercel_target()
if IS_VERCEL and (not db_turso.is_turso_configured() or len(os.getenv('SECRET_KEY', '')) < 32):
    raise RuntimeError('Persistent database and secure session key required on Vercel')
if not STAGING_RUNTIME:
    init()
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', 5000)), debug=not IS_VERCEL)

"""Upgrade an early Wisata schema with a synthetic legacy paid ticket; never remote."""
import os
import sqlite3
import tempfile
from pathlib import Path
from contextlib import closing

assert not any(os.environ.get(k) for k in ('TURSO_DATABASE_URL','TURSO_AUTH_TOKEN','VERCEL'))
with tempfile.TemporaryDirectory() as folder:
    path=str(Path(folder)/'legacy.sqlite')
    os.environ.update(DB_PATH=path,SECRET_KEY='local-migration-fixture-only',ADMIN_PASSWORD='')
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""CREATE TABLE bookings(code TEXT PRIMARY KEY,destination_id INTEGER,visit_date TEXT,qty INTEGER,tier TEXT,
        unit_price INTEGER,total INTEGER,name TEXT,email TEXT,phone TEXT,status TEXT DEFAULT 'PAID',
        refund_amount INTEGER DEFAULT 0,refund_reason TEXT,created_at TEXT,updated_at TEXT);
        INSERT INTO bookings VALUES('WIS-MIGRATION-QA',1,'2030-01-03',1,'base',10000,10000,'Synthetic legacy','qa@example.test','','PAID',0,NULL,'2026-01-01T00:00:00','2026-01-01T00:00:00');""")
        old=db.execute("SELECT * FROM bookings").fetchone()
    import app
    for repeat in range(2):
        app.init()
        with closing(sqlite3.connect(path)) as db:
            row=db.execute("SELECT * FROM bookings WHERE code='WIS-MIGRATION-QA'").fetchone()
            assert row[:len(old)]==old
            cols={c[1] for c in db.execute("PRAGMA table_info(bookings)")}
            assert {'source','user_id','expires_at','payment_reference','confirm_key','idempotency_key','offer_id'}<=cols
            assert db.execute('PRAGMA integrity_check').fetchone()==('ok',)
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
            names={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert {'interop_cancellations','canonical_booking_event_outbox','booking_event_sync_state','booking_event_inbox','interop_log'}<=names
            assert db.execute("SELECT COUNT(*) FROM bookings WHERE code='WIS-MIGRATION-QA'").fetchone()==(1,)
print('PASS Wisata repeated legacy schema upgrade; preserved historical ticket and required journals')

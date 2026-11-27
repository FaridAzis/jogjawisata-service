"""Adapter contract tests with a SQLite-backed stand-in for the remote SDK.

No network access or production data. Real Turso verification is a separate gate.
"""
import sqlite3
from contextlib import closing
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from pathlib import Path
import db_turso as db


class Result:
    def __init__(self, cursor):
        self.columns = tuple(x[0] for x in cursor.description or ())
        self.rows = cursor.fetchall() if cursor.description else []
        self.rows_affected = max(cursor.rowcount, 0)
        self.last_insert_rowid = cursor.lastrowid


class Transaction:
    def __init__(self, conn):
        self.conn = conn
        conn.execute('BEGIN')
        self.closed = False
    def execute(self, sql, args=()):
        return Result(self.conn.execute(sql, args))
    def commit(self):
        self.conn.commit(); self.closed = True
    def rollback(self):
        self.conn.rollback(); self.closed = True
    def close(self):
        if not self.closed:
            self.rollback()


class Client:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, isolation_level=None, timeout=0.1)
        self.transactions = 0
    def transaction(self):
        self.transactions += 1
        return Transaction(self.conn)
    def execute(self, sql, args=()):
        return Result(self.conn.execute(sql, args))
    def close(self):
        self.conn.close()


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / 'test.db')
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute('CREATE TABLE bookings(id INTEGER PRIMARY KEY, status TEXT)')
            conn.commit()
        self.client = Client(self.path)
        self.conn = db.LibsqlConnection(self.client)
    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()
    def rows(self):
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute('SELECT * FROM bookings').fetchall()
    def test_insert_id_and_update_count(self):
        cur = self.conn.execute('INSERT INTO bookings(status) VALUES(?)', ('PENDING',))
        self.assertEqual(cur.lastrowid, 1)
        self.assertEqual(cur.rowcount, 1)
        self.assertEqual(self.rows(), [])
        self.conn.commit()
        cur = self.conn.execute("UPDATE bookings SET status='PAID' WHERE id=?", (1,))
        self.assertEqual(cur.rowcount, 1)
        self.conn.commit()
        self.assertEqual(self.rows(), [(1, 'PAID')])
        row = self.conn.execute('SELECT * FROM bookings').fetchone()
        self.assertEqual(dict(row), {'id': 1, 'status': 'PAID'})
        self.assertEqual(row[1], 'PAID')
    def test_hold_rollback_and_single_transaction(self):
        self.conn.execute('BEGIN IMMEDIATE')
        self.conn.execute("INSERT INTO bookings(status) VALUES('PENDING')")
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM bookings').fetchone()[0], 1)
        self.assertEqual(self.client.transactions, 1)
        self.conn.rollback()
        self.assertEqual(self.rows(), [])
    def test_immediate_blocks_competing_writer(self):
        self.conn.execute('BEGIN IMMEDIATE')
        other = db.LibsqlConnection(Client(self.path))
        try:
            with self.assertRaises(sqlite3.OperationalError):
                other.execute('BEGIN IMMEDIATE')
            self.conn.rollback()
            other.execute('BEGIN IMMEDIATE')
            other.execute("INSERT INTO bookings(status) VALUES('PENDING')")
            other.commit()
            self.assertEqual(self.rows(), [(1, 'PENDING')])
        finally:
            other.close()
    def test_incomplete_config_never_falls_back(self):
        with patch.object(db, 'TURSO_DATABASE_URL', 'libsql://test.invalid'), patch.object(db, 'TURSO_AUTH_TOKEN', ''):
            with self.assertRaises(RuntimeError):
                db.connect(self.path)
    def test_remote_failure_never_falls_back(self):
        def fail(**kwargs):
            raise ConnectionError('remote unavailable')
        sdk = types.SimpleNamespace(create_client_sync=fail)
        with patch.dict(sys.modules, {'libsql_client': sdk}), patch.object(db, 'TURSO_DATABASE_URL', 'https://test.invalid'), patch.object(db, 'TURSO_AUTH_TOKEN', 'test-only'):
            self.assertEqual(db._transaction_url(), 'wss://test.invalid')
            with self.assertRaises(ConnectionError):
                db.connect(self.path)
            self.assertFalse(db._do_probe())
    def test_probe_requires_transaction(self):
        sdk = types.SimpleNamespace(create_client_sync=lambda **kwargs: Client(self.path))
        with patch.dict(sys.modules, {'libsql_client': sdk}), patch.object(db, 'TURSO_DATABASE_URL', 'libsql://test.invalid'), patch.object(db, 'TURSO_AUTH_TOKEN', 'test-only'):
            self.assertTrue(db._do_probe())
        self.assertEqual(self.rows(), [])
    def test_executemany_is_rollbackable(self):
        cur = self.conn.executemany('INSERT INTO bookings(status) VALUES(?)', [('PENDING',), ('PENDING',)])
        self.assertEqual(cur.rowcount, 2)
        self.conn.rollback()
        self.assertEqual(self.rows(), [])

if __name__ == '__main__':
    unittest.main()

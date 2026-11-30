import json
import sqlite3
import unittest
from unittest.mock import patch
import db_turso as db

class Response:
    def __init__(self, payload): self.data=json.dumps(payload).encode()
    def __enter__(self): return self
    def __exit__(self,*_): pass
    def read(self,*_): return self.data

class Server:
    def __init__(self):
        self.conn=sqlite3.connect(':memory:', isolation_level=None)
        self.baton=None
        self.seq=0
        self.calls=[]
        self.fail=False
        self.busy_begins=0
        self.fail_close=False
    def open(self,req,timeout):
        assert req.full_url=='https://db.example.turso.io/v2/pipeline'
        assert req.get_header('Authorization')=='Bearer fixture-key'
        body=json.loads(req.data)
        self.calls.append(body)
        if self.fail: raise TimeoutError()
        if self.baton is not None: assert body.get('baton')==self.baton
        out=[]
        for op in body['requests']:
            if op['type']=='close':
                if self.fail_close: raise TimeoutError()
                if self.conn.in_transaction: self.conn.rollback()
                self.baton=None
                out.append({'type':'ok','response':{'type':'close'}})
                continue
            stmt=op['stmt']
            if stmt['sql']=='BEGIN IMMEDIATE' and self.busy_begins:
                self.busy_begins-=1
                out.append({'type':'error','error':{'code':'SQLITE_BUSY'}})
                continue
            try:
                cur=self.conn.execute(stmt['sql'],[db._read_value(v) for v in stmt['args']])
                cols=[{'name':x[0]} for x in cur.description or []]
                rows=[[db._wire_value(v) for v in row] for row in cur.fetchall()]
                out.append({'type':'ok','response':{'type':'execute','result':{'cols':cols,'rows':rows,'affected_row_count':max(0,cur.rowcount),'last_insert_rowid':str(cur.lastrowid) if cur.lastrowid else None}}})
            except sqlite3.Error:
                out.append({'type':'error','error':{'code':'SQL_ERROR'}})
        if body['requests'][-1]['type']!='close':
            self.seq+=1
            self.baton='baton-'+str(self.seq)
        return Response({'baton':self.baton,'base_url':None,'results':out})

class HttpTursoTest(unittest.TestCase):
    def setUp(self):
        self.s=Server()
        self.c=db.HttpConnection('libsql://db.example.turso.io','fixture-key')
        self.c._opener=self.s
        self.c.executescript('CREATE TABLE bookings(id INTEGER PRIMARY KEY,status TEXT);')
    def tearDown(self):
        self.c.close(); self.s.conn.close()
    def test_commit_and_cursor(self):
        cur=self.c.execute('INSERT INTO bookings(status) VALUES(?)',('PENDING',))
        self.assertEqual(cur.lastrowid,1); self.assertEqual(cur.rowcount,1)
        self.c.commit()
        self.assertEqual(dict(self.c.execute('SELECT * FROM bookings').fetchone()),{'id':1,'status':'PENDING'})
    def test_atomic_insert_is_single_closed_pipeline(self):
        before=len(self.s.calls)
        sql="INSERT INTO bookings(status) SELECT ? WHERE NOT EXISTS (SELECT 1 FROM bookings) RETURNING *"
        rows=self.c.execute_atomic_insert(sql,('PENDING',)).fetchall()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['status'],'PENDING')
        self.assertEqual(len(self.s.calls),before+1)
        self.assertEqual([x['type'] for x in self.s.calls[-1]['requests']],['execute','close'])
        self.assertEqual(self.c.execute_atomic_insert(sql,('PENDING',)).fetchall(),[])
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM bookings').fetchone()[0],1)
    def test_atomic_insert_unknown_outcome_never_retries(self):
        self.s.fail=True
        before=len(self.s.calls)
        with self.assertRaises(sqlite3.OperationalError):
            self.c.execute_atomic_insert('INSERT INTO bookings(status) VALUES(?)',('A',))
        self.assertEqual(len(self.s.calls),before+1)
        with self.assertRaises(sqlite3.OperationalError):
            self.c.execute_atomic_insert('INSERT INTO bookings(status) VALUES(?)',('A',))
        self.assertEqual(len(self.s.calls),before+1)
    def test_atomic_insert_refuses_active_transaction(self):
        self.c.execute('BEGIN IMMEDIATE')
        with self.assertRaises(sqlite3.OperationalError):
            self.c.execute_atomic_insert('INSERT INTO bookings(status) VALUES(?)',('A',))
        self.c.rollback()
    def test_multi_rows_use_same_transaction_and_rollback(self):
        self.c.execute('BEGIN IMMEDIATE')
        self.c.executemany('INSERT INTO bookings(status) VALUES(?)',[('A',),('B',)])
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM bookings').fetchone()[0],2)
        self.c.rollback()
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM bookings').fetchone()[0],0)
        self.assertTrue(any('baton' in x for x in self.s.calls))
    def test_failure_never_retries_or_commits(self):
        self.c.execute('BEGIN IMMEDIATE'); self.s.fail=True
        with self.assertRaises(sqlite3.OperationalError): self.c.execute('INSERT INTO bookings(status) VALUES(?)',('A',))
        n=len(self.s.calls)
        with self.assertRaises(sqlite3.OperationalError): self.c.commit()
        self.assertEqual(len(self.s.calls),n)
    def test_explicit_busy_begin_retries_only_after_closing_stream(self):
        self.s.busy_begins=2
        with patch.object(db.time,'sleep') as sleep:
            self.c.execute('BEGIN IMMEDIATE')
        self.assertEqual(sleep.call_count,2)
        self.c.execute('INSERT INTO bookings(status) VALUES(?)',('A',))
        self.c.commit()
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM bookings').fetchone()[0],1)
        inserts=[op for call in self.s.calls for op in call['requests']
                 if op.get('stmt',{}).get('sql','').startswith('INSERT')]
        self.assertEqual(len(inserts),1)
    def test_busy_begin_retry_is_bounded(self):
        self.s.busy_begins=20
        with patch.object(db.time,'sleep') as sleep:
            with self.assertRaises(sqlite3.OperationalError): self.c.execute('BEGIN IMMEDIATE')
        self.assertEqual(sleep.call_count,5)
        self.assertIsNone(self.c._baton)
        self.assertFalse(self.c._active)
    def test_busy_begin_with_failed_cleanup_does_not_retry(self):
        self.s.busy_begins=1
        self.s.fail_close=True
        with patch.object(db.time,'sleep') as sleep:
            with self.assertRaises(sqlite3.OperationalError): self.c.execute('BEGIN IMMEDIATE')
        sleep.assert_not_called()
        self.assertTrue(self.c._failed)
    def test_begin_transport_failure_does_not_retry(self):
        self.s.fail=True
        with patch.object(db.time,'sleep') as sleep:
            with self.assertRaises(sqlite3.OperationalError): self.c.execute('BEGIN IMMEDIATE')
        sleep.assert_not_called()
        self.assertTrue(self.c._failed)
    def test_invalid_origin_rejected(self):
        with self.assertRaises(RuntimeError): db.HttpConnection('https://db.example.turso.io@evil.invalid','fixture-key')
    def test_production_chooses_https_driver(self):
        with patch.dict('os.environ',{'VERCEL':'1'}),patch.object(db,'TURSO_DATABASE_URL','libsql://db.example.turso.io'),patch.object(db,'TURSO_AUTH_TOKEN','fixture-key'):
            c=db.connect(); self.assertIsInstance(c,db.HttpConnection); c.close()

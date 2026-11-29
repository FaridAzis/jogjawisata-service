import os
import sqlite3
import unittest
from unittest.mock import patch
from flask import Flask, Blueprint
import booking_events

class TestBookingEventFeed(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('CREATE TABLE bookings(code TEXT PRIMARY KEY,destination_id INTEGER,visit_date TEXT,qty INTEGER,status TEXT,name TEXT,email TEXT,phone TEXT)')
        booking_events.install(self.conn)
        booking_events.install(self.conn)
        self.conn.commit()
        app = Flask(__name__)
        bp = Blueprint('events', __name__)
        booking_events.register(bp, lambda: self.conn)
        app.register_blueprint(bp, url_prefix='/api/v1')
        self.client = app.test_client()
        self.token = 'local-event-fixture-only-hotel-123456789'
        self.config = patch.dict(os.environ, {'BOOKING_EVENT_FEED_KEYS': 'hotel:' + self.token})
        self.config.start()
    def tearDown(self):
        self.config.stop()
        self.conn.close()
    def feed(self, query=''):
        return self.client.get('/api/v1/interop/booking-events' + query, headers={'Authorization': 'Bearer ' + self.token})
    def insert(self, code='BOOK-1'):
        self.conn.execute('INSERT INTO bookings VALUES(?,?,?,?,?,?,?,?)',
            (code, 12, '2027-01-01', 2, 'PENDING', 'Private name', 'private@example.test', '08000000000'))
    def test_transaction_rollback_and_replay(self):
        self.insert()
        self.conn.rollback()
        self.assertEqual(self.feed().json['events'], [])
        self.insert()
        self.conn.commit()
        self.conn.execute("UPDATE bookings SET status='PAID' WHERE code='BOOK-1'")
        self.conn.commit()
        self.conn.execute("UPDATE bookings SET status='PAID' WHERE code='BOOK-1'")
        self.conn.commit()
        events = self.feed().json['events']
        self.assertEqual([e['status'] for e in events], ['PENDING','PAID'])
        self.assertEqual(self.feed().json['events'], events)
        self.assertEqual(self.feed('?after='+str(events[-1]['sequence'])).json['events'], [])
        self.assertNotIn('Private name', str(events))
        self.assertNotIn('private@example.test', str(events))
        self.assertNotIn('08000000000', str(events))
        self.assertNotIn('BOOK-1', str(events))
    def test_auth_and_cursor(self):
        self.assertEqual(self.client.get('/api/v1/interop/booking-events').status_code,401)
        self.assertEqual(self.feed('?after=-1').status_code,400)
        self.assertEqual(self.feed('?limit=101').status_code,400)
        self.insert()
        self.insert('BOOK-2')
        self.conn.commit()
        first = self.feed('?limit=1').json
        self.assertTrue(first['hasMore'])
        second = self.feed('?limit=1&after='+str(first['nextCursor'])).json
        self.assertFalse(second['hasMore'])
        self.assertNotEqual(first['events'][0]['eventId'],second['events'][0]['eventId'])
        with patch.dict(os.environ, {'BOOKING_EVENT_FEED_KEYS':''}):
            self.assertEqual(self.feed().status_code,401)

"""Minimal committed booking-event outbox; peers pull with dedicated credentials.

No event changes inventory. Consumers refresh availability from the owner.
The feed is off unless separate BOOKING_EVENT_FEED_KEYS credentials are configured.
"""
import hmac
import os
from flask import jsonify, request

_TABLE = """CREATE TABLE IF NOT EXISTS booking_event_outbox(
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL, resource_id TEXT NOT NULL,
    visit_date TEXT NOT NULL, quantity INTEGER NOT NULL,
    status TEXT NOT NULL, previous_date TEXT, previous_status TEXT,
    occurred_at TEXT NOT NULL
)"""
_INSERT = """CREATE TRIGGER IF NOT EXISTS booking_event_insert_v1
AFTER INSERT ON bookings BEGIN
  INSERT INTO booking_event_outbox(event_type,resource_id,visit_date,quantity,status,occurred_at)
    VALUES('booking.created',CAST(NEW.destination_id AS TEXT),NEW.visit_date,NEW.qty,NEW.status,
      strftime('%Y-%m-%dT%H:%M:%fZ','now'));
END"""
_UPDATE = """CREATE TRIGGER IF NOT EXISTS booking_event_update_v1
AFTER UPDATE ON bookings
WHEN OLD.status IS NOT NEW.status OR OLD.visit_date IS NOT NEW.visit_date
  OR OLD.qty IS NOT NEW.qty OR OLD.destination_id IS NOT NEW.destination_id
BEGIN
  INSERT INTO booking_event_outbox(event_type,resource_id,visit_date,quantity,status,previous_date,previous_status,occurred_at)
    VALUES('booking.changed',CAST(NEW.destination_id AS TEXT),NEW.visit_date,NEW.qty,NEW.status,
      OLD.visit_date,OLD.status,strftime('%Y-%m-%dT%H:%M:%fZ','now'));
END"""

def install(connection):
    # DDL and writes use the caller's transaction; never emit pre-commit.
    for statement in (_TABLE, _INSERT, _UPDATE):
        connection.execute(statement)

def _authorized():
    header = request.headers.get('Authorization', '')
    if not header.startswith('Bearer '):
        return False
    token = header[7:].strip()
    if len(token) < 32 or len(token) > 256:
        return False
    keys = {}
    for item in os.getenv('BOOKING_EVENT_FEED_KEYS', '').split(','):
        peer, sep, key = item.strip().partition(':')
        if not sep:
            continue
        if peer not in ('hotel', 'transport') or peer in keys or len(key) < 32 or len(key) > 256:
            return False
        keys[peer] = key
    if len(set(keys.values())) != len(keys):
        return False
    return any(hmac.compare_digest(token, key) for key in keys.values())

def register(blueprint, database):
    @blueprint.get('/interop/booking-events')
    def booking_event_feed():
        if not _authorized():
            return jsonify(code='UNAUTHORIZED', message='Booking event credential required'), 401
        try:
            after = int(request.args.get('after', '0'))
            limit = int(request.args.get('limit', '50'))
            if not 0 <= after <= 9223372036854775807 or not 1 <= limit <= 100:
                raise ValueError()
        except (TypeError, ValueError):
            return jsonify(code='INVALID_CURSOR', message='Invalid event cursor or page size'), 400
        rows = database().execute(
            "SELECT * FROM booking_event_outbox WHERE sequence>? ORDER BY sequence LIMIT ?",
            (after, limit + 1)).fetchall()
        events = []
        for row in rows[:limit]:
            events.append({
                'eventId': 'wisata:' + str(row['sequence']),
                'sequence': row['sequence'],
                'provider': 'wisata',
                'type': row['event_type'],
                'resourceId': row['resource_id'],
                'visitDate': row['visit_date'],
                'quantity': row['quantity'],
                'status': row['status'],
                'previousDate': row['previous_date'],
                'previousStatus': row['previous_status'],
                'occurredAt': row['occurred_at'],
            })
        response = jsonify(events=events, nextCursor=events[-1]['sequence'] if events else after, hasMore=len(rows)>limit)
        response.headers['Cache-Control'] = 'no-store'
        return response

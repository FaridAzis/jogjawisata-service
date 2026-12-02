"""Minimal committed booking-event outbox; peers pull with dedicated credentials.

No event changes inventory. Consumers refresh availability from the owner.
The feed is off unless separate BOOKING_EVENT_FEED_KEYS credentials are configured.
"""
import hmac
import os
import json
import re
import urllib.request
import urllib.error
import logging
import sqlite3
import ssl
import socket
import time
import uuid
import interop_monitor
from datetime import date, datetime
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

_INBOX = "CREATE TABLE IF NOT EXISTS booking_event_inbox(\n    scope TEXT NOT NULL, provider TEXT NOT NULL, sequence INTEGER NOT NULL, payload TEXT NOT NULL,\n    received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n    PRIMARY KEY(scope,provider,sequence)\n)"

_DELETE = """CREATE TRIGGER IF NOT EXISTS booking_event_delete_v1 AFTER DELETE ON bookings BEGIN
 INSERT INTO booking_event_outbox(event_type,resource_id,visit_date,quantity,status,previous_date,previous_status,occurred_at)
 VALUES('booking.changed',CAST(OLD.destination_id AS TEXT),OLD.visit_date,OLD.qty,'CANCELLED',OLD.visit_date,OLD.status,strftime('%Y-%m-%dT%H:%M:%fZ','now'));
END"""

def install(connection):
    # DDL and writes use the caller's transaction; never emit pre-commit.
    for statement in (_TABLE, _INSERT, _UPDATE, _DELETE, _INBOX, """CREATE TABLE IF NOT EXISTS booking_event_sync_state (
 scope TEXT NOT NULL, provider TEXT NOT NULL,
 failures INTEGER NOT NULL DEFAULT 0, next_attempt_ms INTEGER NOT NULL DEFAULT 0,
 lease_id TEXT, last_attempt_ms INTEGER, last_success_ms INTEGER,
 sync_state TEXT NOT NULL DEFAULT 'lagging' CHECK(sync_state IN ('current','lagging','failed')),
 PRIMARY KEY(scope,provider)
)"""):
        connection.execute(statement)

# Separate catalogue feed: existing booking-only consumers remain compatible.
_CATALOG_TABLE = """CREATE TABLE IF NOT EXISTS catalog_event_outbox(
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL, resource_id TEXT NOT NULL,
    price_changed INTEGER NOT NULL, capacity_changed INTEGER NOT NULL,
    occurred_at TEXT NOT NULL
)"""

_CATALOG_INBOX = _INBOX.replace('booking_event_inbox','catalog_event_inbox')

def install_catalog(connection):
    connection.execute(_CATALOG_TABLE)
    connection.execute(_CATALOG_INBOX)
    for operation,kind,row,price,capacity,condition in (
        ('INSERT','catalog.created','NEW','1','1',''),
        ('UPDATE','catalog.changed','NEW',
         '(OLD.price IS NOT NEW.price OR OLD.price_max IS NOT NEW.price_max OR OLD.price_weekend IS NOT NEW.price_weekend OR OLD.price_label IS NOT NEW.price_label)',
         '(OLD.daily_quota IS NOT NEW.daily_quota)',
         'WHEN OLD.region IS NOT NEW.region OR OLD.name IS NOT NEW.name OR OLD.description IS NOT NEW.description OR OLD.photos IS NOT NEW.photos OR OLD.price_label IS NOT NEW.price_label OR OLD.price IS NOT NEW.price OR OLD.price_max IS NOT NEW.price_max OR OLD.price_weekend IS NOT NEW.price_weekend OR OLD.daily_quota IS NOT NEW.daily_quota'),
        ('DELETE','catalog.deleted','OLD','1','1',''),
    ):
        connection.execute(f"""CREATE TRIGGER IF NOT EXISTS catalog_event_{operation.lower()}_v1
            AFTER {operation} ON destinations {condition} BEGIN
            INSERT INTO catalog_event_outbox(event_type,resource_id,price_changed,capacity_changed,occurred_at)
            VALUES('{kind}',CAST({row}.id AS TEXT),{price},{capacity},strftime('%Y-%m-%dT%H:%M:%fZ','now'));
            END""")

def _reader_keys():
    keys = {}
    for item in os.getenv('BOOKING_EVENT_FEED_KEYS', '').split(','):
        if not item.strip():
            continue
        peer, sep, key = item.strip().partition(':')
        key = key.strip()
        if (not sep or peer not in ('hotel', 'transport', 'itinerary') or peer in keys
                or not 32 <= len(key) <= 256 or any(c.isspace() for c in key)):
            return {}
        keys[peer] = key
    if len(set(keys.values())) != len(keys):
        return {}
    # A reader credential must never be usable as a transaction or staff token.
    other = {item.split(':', 1)[1].strip() for item in os.getenv('PARTNER_KEYS', '').split(',') if ':' in item}
    other.update(value for name, value in os.environ.items()
                 if name.endswith(('_TOKEN', '_SECRET', '_PASSWORD')))
    if set(keys.values()) & other:
        return {}
    return keys


def canonical_feed_ready(connection):
    if os.getenv('BOOKING_EVENT_CANONICAL_ENABLED', '') != 'true' or not _reader_keys():
        return False
    try:
        base = 1000000000000
        old = connection.execute('SELECT COALESCE(MAX(sequence),0) FROM booking_event_outbox').fetchone()[0]
        current = connection.execute('SELECT COALESCE(MAX(sequence),0) FROM canonical_booking_event_outbox').fetchone()[0]
        return old < base and current <= 9007199254740991 - base
    except Exception:
        return False


def _itinerary_reader(token):
    """Dedicated inbound reader; no modification of the existing peer map."""
    secret = os.getenv('BOOKING_EVENT_ITINERARY_READER_TOKEN', '')
    start = os.getenv('BOOKING_EVENT_ITINERARY_READER_START_AT', '')
    end = os.getenv('BOOKING_EVENT_ITINERARY_READER_EXPIRES_AT', '')
    if not (os.getenv('BOOKING_EVENT_SCOPE') == 'staging'
            and os.getenv('WISATA_STAGING_ONLY') == 'true'
            and os.getenv('BOOKING_EVENT_CANONICAL_ENABLED') == 'true'
            and request.host == 'jogjawisata-interop-staging.vercel.app'
            and request.method == 'GET' and request.path == '/api/v1/interop/booking-events'
            and re.fullmatch(r'[0-9a-f]{64}', secret)
            and re.fullmatch(r'[0-9]{10}', start) and re.fullmatch(r'[0-9]{10}', end)
            and int(start) <= time.time() < int(end) and int(end) - int(start) <= 86400):
        return False
    keys = _reader_keys()
    if not {'hotel', 'transport'}.issubset(keys) or 'itinerary' in keys or secret in keys.values():
        return False
    other = {item.split(':', 1)[1].strip() for item in os.getenv('PARTNER_KEYS', '').split(',') if ':' in item}
    other.update(value for name, value in os.environ.items()
                 if name != 'BOOKING_EVENT_ITINERARY_READER_TOKEN' and name.endswith(('_TOKEN', '_SECRET', '_PASSWORD', '_SIGNING_KEY')))
    other.update(os.getenv(name, '') for name in ('SECRET_KEY', 'ADMIN_TOKEN', 'CRON_SECRET'))
    return secret not in other and hmac.compare_digest(token.encode(), secret.encode())


def _authorized():
    header = request.headers.get('Authorization', '')
    if not header.startswith('Bearer '):
        return False
    token = header[7:].strip()
    if not 32 <= len(token) <= 256:
        return False
    if _itinerary_reader(token):
        return 'itinerary'
    matches = [peer for peer, key in _reader_keys().items() if hmac.compare_digest(token.encode(), key.encode())]
    return matches[0] if matches else False


def register(blueprint, database, staff_authorized=lambda: False):
    @blueprint.get('/interop/booking-events')
    def booking_event_feed():
        peer=_authorized()
        if not peer:
            return jsonify(code='UNAUTHORIZED', message='Booking event credential required'), 401
        if hasattr(interop_monitor.g,'interop_records'):
            interop_monitor.g.event_peer=peer
        try:
            after = int(request.args.get('after', '0'))
            limit = int(request.args.get('limit', '50'))
            if not 0 <= after <= 9007199254740991 or not 1 <= limit <= 100:
                raise ValueError()
        except (TypeError, ValueError):
            return jsonify(code='INVALID_CURSOR', message='Invalid event cursor or page size'), 400
        canonical=os.getenv('BOOKING_EVENT_CANONICAL_ENABLED','')=='true'
        base=1000000000000
        if not canonical and after>=base:
            return jsonify(code='INTEROP_NOT_CONFIGURED',message='Canonical feed is disabled'),503
        if canonical:
            try:
                conn=database()
                if conn.execute('SELECT COALESCE(MAX(sequence),0) FROM booking_event_outbox').fetchone()[0]>=base:
                    raise ValueError('Legacy cursor band exhausted')
                rows=conn.execute('SELECT * FROM canonical_booking_event_outbox WHERE sequence>? ORDER BY sequence LIMIT ?',(max(0,after-base),limit+1)).fetchall()
                if any(r['sequence']+base>9007199254740991 for r in rows): raise ValueError('Cursor exhausted')
                events=[{'eventId':'wisata:'+str(base+r['sequence']),'sequence':base+r['sequence'],'provider':'wisata',
                    'type':r['event_type'],'schemaVersion':'1','resourceId':r['resource_id'],'visitDate':r['visit_date'],
                    'endDate':r['end_date'],'quantity':r['quantity'],'status':r['status'],'previousStatus':r['previous_status'],
                    'previousDate':r['previous_date'],'paymentState':r['payment_state'],'occurredAt':r['occurred_at']} for r in rows[:limit]]
                response=jsonify(events=events,nextCursor=events[-1]['sequence'] if events else after,hasMore=len(rows)>limit)
                response.headers['Cache-Control']='no-store'
                return response
            except Exception:
                return jsonify(code='INTEROP_NOT_CONFIGURED',message='Canonical event journal unavailable'),503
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
                'paymentState': 'paid' if row['status']=='PAID' else 'refunded' if row['status']=='REFUNDED' else 'unpaid',
                'previousDate': row['previous_date'],
                'previousStatus': row['previous_status'],
                'occurredAt': row['occurred_at'],
            })
        response = jsonify(events=events, nextCursor=events[-1]['sequence'] if events else after, hasMore=len(rows)>limit)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @blueprint.get('/interop/catalog-events')
    def catalog_event_feed():
        peer=_authorized()
        if not peer:
            return jsonify(code='UNAUTHORIZED',message='Booking event credential required'),401
        if hasattr(interop_monitor.g,'interop_records'):
            interop_monitor.g.event_peer=peer
        try:
            a=request.args.get('after','0')
            l=request.args.get('limit','50')
            if not re.fullmatch(r'[0-9]{1,16}',a) or not re.fullmatch(r'[0-9]{1,3}',l):
                raise ValueError()
            after,limit=int(a),int(l)
            if not 0<=after<=9007199254740991 or not 1<=limit<=100:
                raise ValueError()
        except (TypeError,ValueError):
            return jsonify(code='INVALID_CURSOR',message='Invalid event cursor or page size'),400
        rows=database().execute('SELECT * FROM catalog_event_outbox WHERE sequence>? ORDER BY sequence LIMIT ?',(after,limit+1)).fetchall()
        events=[{'eventId':'wisata:catalog:'+str(r['sequence']),
                 'sequence':r['sequence'],'provider':'wisata','type':r['event_type'],
                 'resourceId':r['resource_id'],'priceChanged':bool(r['price_changed']),
                 'capacityChanged':bool(r['capacity_changed']),'occurredAt':r['occurred_at']}
                for r in rows[:limit]]
        response=jsonify(events=events,nextCursor=events[-1]['sequence'] if events else after,hasMore=len(rows)>limit)
        response.headers['Cache-Control']='no-store'
        return response

    @blueprint.get('/admin/booking-events')
    def booking_event_inbox():
        if not staff_authorized():
            return jsonify(code='UNAUTHORIZED', message='Staff required'), 401
        rows = database().execute("SELECT payload FROM booking_event_inbox WHERE scope=? ORDER BY received_at DESC,provider,sequence DESC LIMIT 100",(os.getenv("BOOKING_EVENT_SCOPE",""),)).fetchall()
        return jsonify(events=[json.loads(row['payload']) for row in rows])

    @blueprint.post('/admin/booking-events/sync')
    def booking_event_sync():
        if not staff_authorized():
            return jsonify(code='UNAUTHORIZED', message='Staff required'), 401
        return jsonify(peers=sync_all(database()))

    @blueprint.post('/internal/booking-events/sync')
    def scheduled_event_sync():
        # Separate scheduler credential; no user/partner key can trigger this job.
        secret=os.getenv('BOOKING_EVENT_SYNC_SECRET','')
        header=request.headers.get('Authorization','')
        if not 32<=len(secret)<=256 or not hmac.compare_digest(header.encode(),('Bearer '+secret).encode()):
            return jsonify(code='UNAUTHORIZED',message='Scheduler credential required'),401
        if os.getenv('BOOKING_EVENT_SYNC_ENABLED','')!='true':
            return jsonify(peers=sync_all(database()))  # existing explicit scheduler contract
        return jsonify(scheduled_sync(database()))

    @blueprint.get('/internal/booking-events/cron')
    def vercel_event_cron():
        secret=os.getenv('CRON_SECRET','')
        header=request.headers.get('Authorization','')
        other = {item.split(':', 1)[1].strip() for name in ('PARTNER_KEYS','BOOKING_EVENT_FEED_KEYS')
                 for item in os.getenv(name,'').split(',') if ':' in item}
        other.update(value for name,value in os.environ.items()
                     if name != 'CRON_SECRET' and name.endswith(('_TOKEN','_SECRET','_PASSWORD','_SIGNING_KEY')))
        if (not 32<=len(secret)<=256 or secret in other or any(c.isspace() for c in secret)
                or not hmac.compare_digest(header.encode(),('Bearer '+secret).encode())):
            return jsonify(code='UNAUTHORIZED',message='Cron credential required'),401
        conn=database()
        response=scheduled_sync(conn)
        # The separately authenticated cron is the only automatic recovery entry.
        import basket_checkout
        recovery=basket_checkout.scheduled_recovery(conn,lambda:datetime.now().isoformat(timespec='seconds'))
        if recovery['status']!='disabled':response['recovery']=recovery
        import interop_log
        try:
            conn.execute('DELETE FROM interop_log WHERE created_at<?',(interop_log.cutoff(),));conn.commit()
        except Exception:conn.rollback()
        return jsonify(response)

    @blueprint.post('/admin/catalog-events/sync')
    def catalog_event_sync():
        if not staff_authorized():
            return jsonify(code='UNAUTHORIZED',message='Staff required'),401
        return jsonify(peers=sync_catalog_all(database()))

    @blueprint.post('/internal/catalog-events/sync')
    def scheduled_catalog_sync():
        secret=os.getenv('BOOKING_EVENT_SYNC_SECRET','')
        header=request.headers.get('Authorization','')
        if not 32<=len(secret)<=256 or not hmac.compare_digest(header.encode(),('Bearer '+secret).encode()):
            return jsonify(code='UNAUTHORIZED',message='Scheduler credential required'),401
        return jsonify(peers=sync_catalog_all(database()))

    @blueprint.get('/admin/interop-monitor')
    def interop_monitor_view():
        if not staff_authorized():
            return jsonify(code='UNAUTHORIZED',message='Staff required'),401
        conn=database()
        data=interop_monitor.snapshot(conn)
        data['revisions']=revisions(conn)
        data['catalogRevisions']=catalog_revisions(conn)
        data['incomingCatalogEvents']=[json.loads(r['payload']) for r in conn.execute('SELECT payload FROM catalog_event_inbox WHERE scope=? ORDER BY received_at DESC,provider,sequence DESC LIMIT 50',(os.getenv('BOOKING_EVENT_SCOPE',''),)).fetchall()]
        data['incomingEvents']=[json.loads(r['payload']) for r in conn.execute('SELECT payload FROM booking_event_inbox WHERE scope=? ORDER BY received_at DESC,provider,sequence DESC LIMIT 50',(os.getenv('BOOKING_EVENT_SCOPE',''),)).fetchall()]
        data['outgoingEvents']=[{k:r[k] for k in ('sequence','event_type','resource_id','visit_date','quantity','status','previous_status','occurred_at')} for r in conn.execute('SELECT * FROM booking_event_outbox ORDER BY sequence DESC LIMIT 50').fetchall()]
        response=jsonify(data);response.headers['Cache-Control']='no-store';return response

_ORIGINS = {
    'staging': {'hotel':'https://jogjastay-interop-02.jogjawisata.workers.dev','transport':'https://jogjatrans-interop-02.jogjawisata.workers.dev'},
    'production': {'hotel':'https://jogjastay-hotel-service.jogjawisata.workers.dev','transport':'https://jogjatrans-service.jogjawisata.workers.dev'}
}
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None
def _read_page(origin, token, after):
    return _read_stream_page(origin,token,after,'booking-events')

def _read_catalog_page(origin,token,after):
    return _read_stream_page(origin,token,after,'catalog-events')

def _read_stream_page(origin, token, after, stream):
    req = urllib.request.Request(origin+'/api/v1/interop/'+stream+'?limit=50&after='+str(after),
        headers={'Authorization':'Bearer '+token,'Accept':'application/json',
                 'User-Agent':'WisataJogja/1.0 (interoperabilitas; layanan Wisata)'})
    with urllib.request.build_opener(_NoRedirect()).open(req, timeout=10) as response:
        raw = response.read(128001)
        if response.status != 200 or len(raw)>128000:
            raise ValueError('Unexpected event page')
        return json.loads(raw)
def _clean_event(event, peer, after):
    if not isinstance(event,dict): raise ValueError('Invalid event')
    seq = event.get('sequence')
    if type(seq) is not int or not after < seq <= 9007199254740991:
        raise ValueError('Invalid sequence')
    if event.get('provider')!=peer or event.get('eventId')!=peer+':'+str(seq):
        raise ValueError('Invalid identity')
    if event.get('type') not in ('booking.created','booking.changed'):
        raise ValueError('Invalid event type')
    resource = event.get('resourceId')
    if not isinstance(resource,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',resource):
        raise ValueError('Invalid resource')
    versioned = 'schemaVersion' in event
    if versioned and event['schemaVersion'] != '1': raise ValueError('Unsupported event schema')
    quantity = event.get('quantity')
    if type(quantity) is not int or not 1<=quantity<=(9007199254740991 if versioned else 10000):
        raise ValueError('Invalid quantity')
    clean = {k:event[k] for k in ('eventId','sequence','provider','type','resourceId','quantity')}
    if versioned: clean['schemaVersion']='1'
    for k in ('visitDate','endDate','previousDate'):
        value=event.get(k)
        if value is None and k!='visitDate': continue
        if not isinstance(value,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value): raise ValueError('Invalid date')
        date.fromisoformat(value)
        clean[k]=value
    for k in ('status','previousStatus','paymentState'):
        value=event.get(k)
        if value is None and k!='status': continue
        allowed = (('unpaid','paid','failed','refunded','partially_refunded','not_applicable') if k=='paymentState' else ('awaiting_payment','reserved','released','expired','cancelled')) if versioned else ('recorded','contacted','confirmed','checked_in','checked_out','cancelled','unpaid','paid','refunded','pending','PENDING','PAID','CANCELLED','EXPIRED','REFUNDED','RESCHEDULE_PENDING','PENDING_RESCHEDULE','RESCHEDULED')
        if value not in allowed:
            raise ValueError('Invalid state')
        clean[k]=value
    stamp=event.get('occurredAt')
    if not isinstance(stamp,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z',stamp):
        raise ValueError('Invalid timestamp')
    clean['occurredAt']=stamp
    return clean
def revisions(connection):
    scope=os.getenv('BOOKING_EVENT_SCOPE','')
    return {peer:connection.execute('SELECT COALESCE(MAX(sequence),0) FROM booking_event_inbox WHERE scope=? AND provider=?',(scope,peer)).fetchone()[0] for peer in ('hotel','transport')}

def sync_all(connection):
    results={}
    for peer in ('hotel','transport'):
        started=time.monotonic()
        try:
            results[peer]=sync_peer(connection,peer)
            interop_monitor.record('out',peer,'events',200 if results[peer]['status']=='ok' else None,started,data=results[peer],outcome='success' if results[peer]['status']=='ok' else 'disabled')
        except Exception:
            connection.rollback()
            results[peer]={'status':'unavailable'}
            interop_monitor.record('out',peer,'events',None,started,outcome='unavailable')
    return results

def _clean_catalog_event(event,peer,after):
    if not isinstance(event,dict): raise ValueError('Invalid catalog event')
    seq=event.get('sequence')
    if type(seq) is not int or not after<seq<=9007199254740991: raise ValueError('Invalid sequence')
    if event.get('provider')!=peer or event.get('eventId')!=peer+':catalog:'+str(seq):
        raise ValueError('Invalid identity')
    if event.get('type') not in ('catalog.created','catalog.changed','catalog.deleted'):
        raise ValueError('Invalid type')
    resource=event.get('resourceId')
    if not isinstance(resource,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',resource):
        raise ValueError('Invalid resource')
    for key in ('priceChanged','capacityChanged'):
        if type(event.get(key)) is not bool: raise ValueError('Invalid change flag')
    stamp=event.get('occurredAt')
    if not isinstance(stamp,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z',stamp):
        raise ValueError('Invalid timestamp')
    from datetime import datetime
    datetime.fromisoformat(stamp.replace('Z','+00:00'))
    return {k:event[k] for k in ('eventId','sequence','provider','type','resourceId','priceChanged','capacityChanged','occurredAt')}

def catalog_revisions(connection):
    scope=os.getenv('BOOKING_EVENT_SCOPE','')
    return {peer:connection.execute('SELECT COALESCE(MAX(sequence),0) FROM catalog_event_inbox WHERE scope=? AND provider=?',(scope,peer)).fetchone()[0] for peer in ('hotel','transport')}

def sync_catalog_all(connection):
    results={}
    for peer in ('hotel','transport'):
        started=time.monotonic()
        try:
            results[peer]=sync_catalog_peer(connection,peer)
            ok=results[peer]['status']=='ok'
            interop_monitor.record('out',peer,'catalog_events',200 if ok else None,started,data=results[peer],outcome='success' if ok else 'disabled')
        except Exception:
            connection.rollback()
            results[peer]={'status':'unavailable'}
            interop_monitor.record('out',peer,'catalog_events',None,started,outcome='unavailable')
    return results

def sync_catalog_peer(connection,peer):
    if os.getenv('CATALOG_EVENT_SYNC_ENABLED','')!='true':
        return {'status':'disabled'}
    return _sync_stream(connection,peer,True)

def sync_peer(connection,peer):
    return _sync_stream(connection,peer,False)

def _sync_stream(connection, peer, catalog):
    scope=os.getenv('BOOKING_EVENT_SCOPE','')
    origin = _ORIGINS.get(scope,{}).get(peer)
    token=os.getenv('BOOKING_EVENT_'+peer.upper()+'_TOKEN','')
    if not origin or not 32<=len(token)<=256 or any(c.isspace() for c in token):
        return {'status':'disabled'}
    table='catalog_event_inbox' if catalog else 'booking_event_inbox'
    after=connection.execute(f"SELECT COALESCE(MAX(sequence),0) FROM {table} WHERE scope=? AND provider=?",(scope,peer)).fetchone()[0]
    page=(_read_catalog_page if catalog else _read_page)(origin,token,after)
    if not isinstance(page,dict): raise ValueError('Invalid page')
    events=page.get('events')
    if not isinstance(events,list) or len(events)>50 or type(page.get('hasMore')) is not bool:
        raise ValueError('Invalid page')
    normalized=[]
    cursor=after
    for event in events:
        clean=(_clean_catalog_event if catalog else _clean_event)(event,peer,cursor)
        normalized.append(clean)
        cursor=clean['sequence']
    if type(page.get('nextCursor')) is not int or page['nextCursor']!=cursor or (page['hasMore'] and not events):
        raise ValueError('Invalid next cursor')
    actions=[]
    try:
        for event in normalized:
            payload=json.dumps(event,separators=(',',':'))
            inserted=connection.execute(f"INSERT INTO {table}(scope,provider,sequence,payload) VALUES(?,?,?,?) ON CONFLICT(scope,provider,sequence) DO NOTHING",
                (scope,peer,event['sequence'],payload))
            actions.append('stored' if inserted.rowcount==1 else 'duplicate_ignored')
            # Another sync may have committed this sequence since our read.
            # An identical replay is safe; a conflicting immutable event must
            # reject the entire page rather than advance the cursor silently.
            stored=connection.execute(
                f"SELECT payload FROM {table} WHERE scope=? AND provider=? AND sequence=?",
                (scope,peer,event['sequence'])).fetchone()
            if stored is None or json.loads(stored['payload']) != event:
                raise ValueError('Conflicting event replay')
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    if not catalog:
        import interop_log
        for event,action in zip(normalized,actions):
            interop_log.record('in',peer,'event_process',None,time.monotonic(),data={'reservationState':event.get('status'),'paymentState':event.get('paymentState'),'quantity':event.get('quantity'),'schemaVersion':event.get('schemaVersion')},trace=interop_monitor.trace_header(),event_id=event.get('eventId'),receiver_action=action)
    return {'status':'ok','received':len(normalized),'nextCursor':cursor,'hasMore':page['hasMore']}


def event_sync_delay(failures):
    return min(900000, 120000 * 2 ** min(max(failures,0),3))

def _staging_sync_diagnostic(peer, stage, exc):
    """Emit only allowlisted failure categories, never URLs, bodies or credentials."""
    if (os.getenv('BOOKING_EVENT_SCOPE')!='staging'
            or os.getenv('WISATA_STAGING_ONLY')!='true'
            or os.getenv('BOOKING_EVENT_STAGING_DIAGNOSTICS')!='true'
            or peer not in ('hotel','transport')
            or stage not in ('CLAIM','SYNC','STATE')):
        return
    if isinstance(exc, urllib.error.HTTPError):
        code='HTTP_'+str(exc.code) if type(exc.code) is int and 300<=exc.code<=599 else 'HTTP_OTHER'
    elif isinstance(exc, (TimeoutError,socket.timeout)):
        code='TIMEOUT'
    elif isinstance(exc, urllib.error.URLError):
        reason=exc.reason
        code=('TLS' if isinstance(reason,ssl.SSLError) else 'DNS' if isinstance(reason,socket.gaierror)
              else 'TIMEOUT' if isinstance(reason,TimeoutError) else 'NETWORK')
    elif isinstance(exc, json.JSONDecodeError):
        code='BODY_JSON'
    elif isinstance(exc, sqlite3.IntegrityError):
        code='DB_CONSTRAINT'
    elif isinstance(exc, sqlite3.OperationalError):
        code='DB_OPERATION'
    elif isinstance(exc, ValueError):
        code={
            'Invalid event':'EVENT_SHAPE','Invalid sequence':'EVENT_SEQUENCE',
            'Invalid identity':'EVENT_IDENTITY','Invalid event type':'EVENT_TYPE',
            'Invalid resource':'EVENT_RESOURCE','Unsupported event schema':'EVENT_SCHEMA',
            'Invalid quantity':'EVENT_QUANTITY','Invalid date':'EVENT_DATE','Invalid state':'EVENT_STATE',
            'Invalid timestamp':'EVENT_TIME','Invalid page':'PAGE_SHAPE',
            'Invalid next cursor':'PAGE_CURSOR','Conflicting event replay':'EVENT_CONFLICT',
            'Unexpected event page':'PAGE_RESPONSE',
        }.get(str(exc),'VALUE')
    else:
        code='OTHER'
    logging.getLogger(__name__).warning('PM030_WISATA_SYNC peer=%s stage=%s code=%s',peer,stage,code)


def scheduled_sync(connection, *, clock=None, providers=('hotel','transport'), force=False):
    """Opt-in pull only. Own transaction boundary; call before checkout writes."""
    if os.getenv('BOOKING_EVENT_SYNC_ENABLED','')!='true':
        return {'status':'disabled'}
    scope=os.getenv('BOOKING_EVENT_SCOPE','')
    if scope not in _ORIGINS:
        return {'status':'disabled'}
    clock=clock or (lambda: int(time.time()*1000))
    results={}
    for peer in providers:
        token=os.getenv('BOOKING_EVENT_'+peer.upper()+'_TOKEN','')
        if peer not in _ORIGINS[scope] or not 32<=len(token)<=256 or any(c.isspace() for c in token):
            results[peer]={'status':'disabled'}
            continue
        at=clock()
        lease=uuid.uuid4().hex
        try:
            # Forced pre-checkout reads can bypass healthy cadence, never failure backoff
            # or an active lease. Read and release the claim before HTTP.
            connection.execute("""INSERT INTO booking_event_sync_state(scope,provider,lease_id,last_attempt_ms,next_attempt_ms)
                VALUES(?,?,?,?,?) ON CONFLICT(scope,provider) DO UPDATE SET
                lease_id=excluded.lease_id,last_attempt_ms=excluded.last_attempt_ms,next_attempt_ms=excluded.next_attempt_ms
                WHERE booking_event_sync_state.next_attempt_ms<=?
                OR (?=1 AND booking_event_sync_state.lease_id IS NULL AND booking_event_sync_state.failures=0)""",
                (scope,peer,lease,at,at+120000,at,int(force)))
            claim=connection.execute('SELECT failures,lease_id FROM booking_event_sync_state WHERE scope=? AND provider=?',(scope,peer)).fetchone()
            connection.commit()
            if not claim or claim['lease_id']!=lease:
                results[peer]={'status':'deferred'}
                continue
        except Exception as exc:
            _staging_sync_diagnostic(peer,'CLAIM',exc)
            connection.rollback()
            results[peer]={'status':'unavailable'}
            continue
        try:
            result=sync_peer(connection,peer)
        except Exception as exc:
            _staging_sync_diagnostic(peer,'SYNC',exc)
            connection.rollback()
            result={'status':'unavailable'}
        ok=result['status']=='ok'
        failures=0 if ok else min(30,claim['failures']+1)
        state=('lagging' if result.get('hasMore') else 'current') if ok else 'failed'
        finished=clock()
        try:
            connection.execute("""UPDATE booking_event_sync_state SET failures=?,next_attempt_ms=?,lease_id=NULL,
                last_success_ms=CASE WHEN ? THEN ? ELSE last_success_ms END,sync_state=?
                WHERE scope=? AND provider=? AND lease_id=?""",
                (failures,(at//120000+1)*120000 if ok else finished+event_sync_delay(failures),int(ok),finished,state,scope,peer,lease))
            connection.commit()
            results[peer]={**result,'syncState':state}
        except Exception as exc:
            _staging_sync_diagnostic(peer,'STATE',exc)
            connection.rollback()
            results[peer]={'status':'unavailable'}
    return {'status':'ok','peers':results}

# Candidate journal has an independent cursor; legacy feed remains unchanged.
def install_canonical(connection):
    for statement in (
        """CREATE TABLE IF NOT EXISTS canonical_booking_event_outbox (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL,
 resource_id TEXT NOT NULL, visit_date TEXT NOT NULL, end_date TEXT, quantity INTEGER NOT NULL CHECK(quantity>0),
 status TEXT NOT NULL CHECK(status IN ('awaiting_payment','reserved','released','expired','cancelled')),
 previous_status TEXT, previous_date TEXT, payment_state TEXT, occurred_at TEXT NOT NULL
)""",
        """CREATE TRIGGER IF NOT EXISTS canonical_wisata_insert_v1 AFTER INSERT ON bookings
WHEN NEW.status IN ('PENDING','PAID') AND NEW.qty>0 BEGIN
 INSERT INTO canonical_booking_event_outbox(event_type,resource_id,visit_date,quantity,status,previous_status,previous_date,payment_state,occurred_at) VALUES('booking.created',CAST(NEW.destination_id AS TEXT),NEW.visit_date,NEW.qty,CASE NEW.status WHEN 'PENDING' THEN 'awaiting_payment' WHEN 'PAID' THEN 'reserved' WHEN 'EXPIRED' THEN 'expired' ELSE 'cancelled' END,NULL,NULL,CASE WHEN NEW.status IN ('PENDING','EXPIRED','CANCELLED') THEN 'unpaid'
 WHEN NEW.status='PAID' AND NEW.source LIKE 'interop:%' AND NEW.payment_reference IS NULL THEN 'not_applicable'
 WHEN NEW.status='PAID' AND NEW.paid_at IS NOT NULL THEN 'paid'
 WHEN NEW.status='REFUNDED' AND NEW.paid_at IS NOT NULL AND NEW.refund_amount=NEW.total THEN 'refunded'
 WHEN NEW.status='REFUNDED' AND NEW.paid_at IS NOT NULL AND NEW.refund_amount>0 AND NEW.refund_amount<NEW.total THEN 'partially_refunded'
 ELSE NULL END,strftime('%Y-%m-%dT%H:%M:%fZ','now'));
END""",
        """CREATE TRIGGER IF NOT EXISTS canonical_wisata_change_v1 AFTER UPDATE ON bookings
WHEN NEW.status IN ('PENDING','PAID','EXPIRED','CANCELLED','REFUNDED') AND OLD.status IN ('PENDING','PAID','EXPIRED','CANCELLED','REFUNDED')
 AND (NEW.status IS NOT OLD.status OR NEW.visit_date IS NOT OLD.visit_date OR NEW.destination_id IS NOT OLD.destination_id OR NEW.qty IS NOT OLD.qty OR NEW.payment_reference IS NOT OLD.payment_reference OR NEW.paid_at IS NOT OLD.paid_at)
 AND NOT (COALESCE(NEW.source,'web') LIKE 'interop:%' AND OLD.status='PAID' AND NEW.status IN ('CANCELLED','REFUNDED'))
 AND NOT (OLD.status='PENDING' AND NEW.status='EXPIRED' AND COALESCE(NEW.source,'web') NOT LIKE 'interop:%' AND OLD.expires_at>NEW.updated_at)
 AND NEW.qty>0 BEGIN
 INSERT INTO canonical_booking_event_outbox(event_type,resource_id,visit_date,quantity,status,previous_status,previous_date,payment_state,occurred_at) VALUES('booking.changed',CAST(NEW.destination_id AS TEXT),NEW.visit_date,NEW.qty,CASE WHEN OLD.status='PENDING' AND NEW.status='CANCELLED' THEN 'released' ELSE CASE NEW.status WHEN 'PENDING' THEN 'awaiting_payment' WHEN 'PAID' THEN 'reserved' WHEN 'EXPIRED' THEN 'expired' ELSE 'cancelled' END END,CASE OLD.status WHEN 'PENDING' THEN 'awaiting_payment' WHEN 'PAID' THEN 'reserved' WHEN 'EXPIRED' THEN 'expired' ELSE 'cancelled' END,OLD.visit_date,CASE WHEN NEW.status IN ('PENDING','EXPIRED','CANCELLED') THEN 'unpaid'
 WHEN NEW.status='PAID' AND NEW.source LIKE 'interop:%' AND NEW.payment_reference IS NULL THEN 'not_applicable'
 WHEN NEW.status='PAID' AND NEW.paid_at IS NOT NULL THEN 'paid'
 WHEN NEW.status='REFUNDED' AND NEW.paid_at IS NOT NULL AND NEW.refund_amount=NEW.total THEN 'refunded'
 WHEN NEW.status='REFUNDED' AND NEW.paid_at IS NOT NULL AND NEW.refund_amount>0 AND NEW.refund_amount<NEW.total THEN 'partially_refunded'
 ELSE NULL END,strftime('%Y-%m-%dT%H:%M:%fZ','now'));
END""",
        """CREATE TRIGGER IF NOT EXISTS canonical_wisata_provider_cancel_v1 AFTER INSERT ON interop_cancellations BEGIN
 INSERT INTO canonical_booking_event_outbox(event_type,resource_id,visit_date,quantity,status,previous_status,previous_date,payment_state,occurred_at) SELECT 'booking.changed',CAST(b.destination_id AS TEXT),b.visit_date,b.qty,'cancelled','reserved',b.visit_date,NEW.payment_state,strftime('%Y-%m-%dT%H:%M:%fZ','now') FROM bookings b WHERE b.code=NEW.hold_id AND b.qty>0;
END""",
    ):
        connection.execute(statement)

def booking_sync_view(connection,clock=None):
    scope=os.getenv('BOOKING_EVENT_SCOPE','')
    if scope not in _ORIGINS or os.getenv('BOOKING_EVENT_SYNC_ENABLED','')!='true':return {}
    now=(clock or (lambda:int(time.time()*1000)))()
    try:
        rows=connection.execute('SELECT provider,sync_state,last_attempt_ms,last_success_ms,next_attempt_ms FROM booking_event_sync_state WHERE scope=?',(scope,)).fetchall()
        return {r['provider']:{'syncState':'lagging' if r['sync_state']=='current' and now-(r['last_success_ms'] or 0)>240000 else r['sync_state'],
            'lastAttemptMs':r['last_attempt_ms'],'lastSuccessMs':r['last_success_ms'],'nextAttemptMs':r['next_attempt_ms']} for r in rows}
    except Exception:return {}

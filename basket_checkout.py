import sqlite3
"""Origin-owned simulated basket. Contract 0.2 provider APIs remain unchanged.

A durable exclusive claim prevents concurrent checkout/compensation. An interrupted
claim can be fenced after a quiet window; recovery only reads provider state.
A hold sent without a returned ID remains unresolved, never retried blindly.
Legacy addon_orders remain readable and are not migrated or recharged.
"""
import hashlib
import json
import secrets
import os
import re
import time
from datetime import datetime, timedelta, timezone
import addons
import interop_monitor
from functools import wraps

MAX_ITEMS = 6
MAX_PER_PROVIDER = 3
RECOVERY_IDLE_MINUTES = 5

class ClaimLost(RuntimeError):
    pass
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS basket_orders (
       booking_code TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
       state TEXT NOT NULL, payment_state TEXT NOT NULL DEFAULT 'unpaid',
       payment_reference TEXT NOT NULL UNIQUE, payment_method TEXT NOT NULL,
       ticket_total INTEGER NOT NULL, total INTEGER NOT NULL,
       owner TEXT, updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS basket_items (
       booking_code TEXT NOT NULL, item_id TEXT NOT NULL, provider TEXT NOT NULL,
       offer_id TEXT NOT NULL, expected_total INTEGER NOT NULL,
       state TEXT NOT NULL, hold_id TEXT, held_total INTEGER, expires_at TEXT,
       voucher TEXT, payment_state TEXT, error_code TEXT,
       PRIMARY KEY(booking_code,item_id)
    )""",
    """CREATE TABLE IF NOT EXISTS basket_refunds (
       booking_code TEXT NOT NULL, item_id TEXT NOT NULL, amount INTEGER NOT NULL,
       refund_reference TEXT NOT NULL UNIQUE, verified_state TEXT NOT NULL, created_at TEXT NOT NULL,
       PRIMARY KEY(booking_code,item_id)
    )""",
    """CREATE TABLE IF NOT EXISTS basket_cancellations (
       booking_code TEXT NOT NULL, item_id TEXT NOT NULL, cancel_key TEXT NOT NULL UNIQUE,
       reference TEXT NOT NULL UNIQUE, state TEXT NOT NULL CHECK(state IN ('requested','pending_confirmation','done','rejected','manual_required')),
       armed INTEGER NOT NULL DEFAULT 0, owner TEXT, lease_until INTEGER NOT NULL DEFAULT 0,
       refund_amount INTEGER, payment_state TEXT, error_code TEXT,
       PRIMARY KEY(booking_code,item_id), CHECK(refund_amount IS NULL OR refund_amount>=0)
    )""",
    """CREATE TABLE IF NOT EXISTS basket_primary_cancellations (
        booking_code TEXT PRIMARY KEY, reference TEXT NOT NULL UNIQUE,
        state TEXT NOT NULL CHECK(state IN ('requested','done','manual_required')),
        refund_amount INTEGER CHECK(refund_amount IS NULL OR refund_amount>=0),
        payment_state TEXT, error_code TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS basket_recovery (
        booking_code TEXT PRIMARY KEY, started_ms INTEGER NOT NULL, deadline_ms INTEGER NOT NULL,
        next_attempt_ms INTEGER NOT NULL, lease_id TEXT, lease_until_ms INTEGER NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'pending'
        CHECK(state IN ('pending','done','manual_required'))
    )""",
    """CREATE TABLE IF NOT EXISTS basket_review_history (
       booking_code TEXT NOT NULL, prior_reference TEXT PRIMARY KEY, new_reference TEXT NOT NULL UNIQUE,
       order_snapshot TEXT NOT NULL, item_snapshot TEXT NOT NULL, created_at TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS basket_review_history_code ON basket_review_history(booking_code)""",
    """CREATE INDEX IF NOT EXISTS basket_recovery_due ON basket_recovery(state,next_attempt_ms)""",
    """CREATE TRIGGER IF NOT EXISTS basket_recovery_start_v1 AFTER UPDATE OF payment_state ON basket_orders
        WHEN OLD.payment_state='unpaid' AND NEW.payment_state='paid' BEGIN
        INSERT INTO basket_recovery(booking_code,started_ms,deadline_ms,next_attempt_ms)
        SELECT NEW.booking_code,at,at+1800000,at+120000
        FROM (SELECT CAST((julianday('now')-2440587.5)*86400000 AS INTEGER) AS at)
        WHERE 1 ON CONFLICT(booking_code) DO NOTHING;
    END""",
)

def install(conn):
    conn.execute(addons.DDL)
    for sql in SCHEMA:
        conn.execute(sql)

def _hash(*parts):
    return hashlib.sha256(json.dumps(parts,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()

def order(conn, code):
    return conn.execute('SELECT * FROM basket_orders WHERE booking_code=?',(code,)).fetchone()

def items(conn,code):
    return conn.execute('SELECT * FROM basket_items WHERE booking_code=? ORDER BY provider,item_id',(code,)).fetchall()

def linked(conn,code):
    return bool(order(conn,code) or conn.execute('SELECT 1 FROM addon_orders WHERE booking_code=? LIMIT 1',(code,)).fetchone())

def review_enabled():
    return os.getenv('BASKET_REVIEW_RETRY_ENABLED','')=='true' and os.getenv('INTEROP_CORRELATION_ENABLED','')=='true'

def review_safe(conn,code,row):
    return bool(row and row['state']=='REVIEW_REQUIRED' and row['payment_state']=='unpaid' and not row['owner'] and all(x['state'] in ('RELEASED','HOLD_FAILED') for x in items(conn,code)))

def safe_to_cancel(conn,code):
    row=order(conn,code)
    if row:
        return review_safe(conn,code,row)
    return not linked(conn,code)

def _id(provider,offer):
    return _hash(provider,offer)[:32]

def correlation_id(code):
    value='WIS-'+code
    if not re.fullmatch(r'[A-Za-z0-9-]{8,56}',value):
        raise ValueError('INVALID_CORRELATION_ID')
    return value

def canonical_line_id(item):
    return isinstance(item,str) and re.fullmatch(r'WIS-[A-Za-z0-9-]{4,52}-L[1-9]',item) is not None

def valid_item_id(item):
    return isinstance(item,str) and (canonical_line_id(item) or re.fullmatch(r'[0-9a-f]{32}',item) is not None)

def _key(action,code,item):
    if canonical_line_id(item):
        return item+'-'+{'hold':'HOLD','confirm':'CONF','release':'REL','cancel':'CANC'}[action]
    return 'WB-'+_hash(action,code,item)[:40]

def _ref(code,item):
    return item if canonical_line_id(item) else 'WB-'+_hash(code,item)[:48]

def _public_item(row):
    paid=row['payment_state']=='paid'
    return {'itemId':row['item_id'],'provider':row['provider'],'state':row['state'],
            'holdId':row['hold_id'],'totalPrice':row['expected_total'],
            **({'observedTotalPrice':row['held_total']} if row['held_total'] is not None and row['held_total']!=row['expected_total'] else {}),
            'voucher':json.loads(row['voucher']) if paid and row['state']=='CONFIRMED' and row['voucher'] else None,
            'paymentState':'paid' if paid else 'unpaid' if row['state'] in ('HELD','RELEASED','HOLD_FAILED','NOT_STARTED') else (row['payment_state'] or 'unknown'),
            'settlementState':'allocated' if paid and row['state']=='CONFIRMED' else 'pending',
            **({'errorCode':row['error_code']} if row['error_code'] else {})}

def refunds(conn,code):
    return {r['item_id']:dict(r) for r in conn.execute('SELECT * FROM basket_refunds WHERE booking_code=?',(code,)).fetchall()}

def result(conn,code):
    row=order(conn,code)
    if not row:
        old=addons.list_orders(conn,code)
        # A legacy CONFIRMED flag alone is not proof of payment or a complete basket.
        return {'status':'LEGACY_REVIEW' if old else 'NONE','order':None,'addons':[addons.public(x) for x in old]}
    recorded=refunds(conn,code)
    cancelled=cancellations(conn,code)
    lines=[]
    for item in items(conn,code):
        line=_public_item(item)
        refund=recorded.get(item['item_id'])
        line['refundState']='refunded' if refund else 'none'
        line['refundEligible']=not refund and row['payment_state']=='paid' and not row['owner'] and item['state']=='CONFIRM_FAILED' and item['payment_state']=='unpaid'
        if refund:
            line['settlementState']='not_allocated'
            line['refundAmount']=refund['amount']
            line['refundReference']=refund['refund_reference']
            line['voucher']=None
        cancellation=cancelled.get(item['item_id'])
        if cancellation:
            line['cancellationState']=cancellation['state']
            line['cancellationError']=cancellation['error_code']
            if cancellation['state']=='done':
                line.update(state='CANCELLED',reservationState='cancelled',paymentState=cancellation['payment_state'],
                    refundState='done' if cancellation['refund_amount'] else 'none',refundAmount=cancellation['refund_amount'],
                    refundReference=cancellation['reference'],settlementState='reversed' if cancellation['refund_amount'] else 'allocated',
                    settlementReversedAmount=cancellation['refund_amount'],voucher=None,refundEligible=False)
            elif cancellation['armed'] and cancellation['state']!='done':
                line['voucher']=None  # a dispatched cancellation may already have invalidated it
        line['canonical']=canonical_line(line,cancellation,refund)
        lines.append(line)
    reversed_total=sum(x['refund_amount'] for x in cancelled.values() if x['state']=='done')
    primary=conn.execute('SELECT * FROM basket_primary_cancellations WHERE booking_code=?',(code,)).fetchone()
    primary_refund=primary['refund_amount'] if primary and primary['state']=='done' else 0
    reversed_total+=primary_refund
    refunded=sum(x['amount'] for x in recorded.values())+reversed_total
    allocated=(row['ticket_total']-primary_refund if row['payment_state']=='paid' else 0)+sum(x['totalPrice']-x.get('settlementReversedAmount',0) for x in lines if x['settlementState'] in ('allocated','reversed'))
    status=('CANCELLED' if primary and primary['state']=='done' else 'CANCEL_PENDING' if primary and primary['state']!='done' else 'CANCEL_PENDING' if any(x['armed'] and x['state']!='done' for x in cancelled.values()) else 'PARTIALLY_FULFILLED' if any(x['state']=='done' for x in cancelled.values()) else row['state'])
    order_status=canonical_order_status(status,lines)
    canonical={'orderStatus':order_status,'paymentState':('refunded' if refunded==row['total'] else 'partially_refunded') if refunded else row['payment_state'],
        'settlementState':'reversed' if reversed_total else 'allocated' if row['payment_state']=='paid' and row['total']==allocated+refunded else None,
        'cancellationState':'done' if primary and primary['state']=='done' else 'requested' if primary or any(x['state'] not in ('done','rejected') for x in cancelled.values()) else 'done' if any(x['state']=='done' for x in cancelled.values()) else 'rejected' if cancelled else 'none',
        'refundState':'pending' if status=='CANCEL_PENDING' else 'done' if refunded else 'none'}
    return {'status':status,'orderStatus':order_status,'order':{'orderId':code,'currency':'IDR','simulation':True,'canonical':canonical,**({'correlationId':row['payment_reference'][4:]} if row['payment_reference'].startswith('PAY-WIS-') else {}),
        'paymentState':row['payment_state'],'paymentReference':row['payment_reference'] if row['payment_state']=='paid' else None,
        'ticketTotal':row['ticket_total'],'totalPrice':row['total'],
        'allocatedTotal':allocated,'pendingAllocation':row['total']-allocated-refunded if row['payment_state']=='paid' else 0,
        'refundState':('refunded' if refunded==row['total'] else 'partially_refunded') if refunded else 'none','refundedTotal':refunded,'settlementReversedTotal':reversed_total,
        'netPaidTotal':row['total']-refunded if row['payment_state']=='paid' else 0,
        'settlementState':'reversed' if primary and primary['state']=='done' else 'allocated' if row['state']=='CONFIRMED' else 'pending',
        'primaryCancellation':({'state':primary['state'],'refundAmount':primary['refund_amount'],'paymentState':primary['payment_state'],'reference':primary['reference'],'errorCode':primary['error_code']} if primary else None),
        'processing':bool(row['owner']),'recoveryAvailable':not row['owner'] or _stale(row),
        **({'reviewToken':row['payment_reference']} if review_enabled() and review_safe(conn,code,row) else {})},'addons':lines}

def _stamp():
    return datetime.now().isoformat(timespec='seconds')

def _stale(row):
    try:
        return datetime.fromisoformat(row['updated_at']) <= datetime.now()-timedelta(minutes=RECOVERY_IDLE_MINUTES)
    except (ValueError,TypeError):
        return False

def _item_update(conn,code,item,owner,**fields):
    # Every state transition is fenced by the current durable claim. Renew before
    # each network mutation; a previously armed request can still be in flight.
    conn.execute('BEGIN IMMEDIATE')
    try:
        claim=conn.execute('UPDATE basket_orders SET updated_at=? WHERE booking_code=? AND owner=?',(_stamp(),code,owner))
        if claim.rowcount!=1: raise ClaimLost('basket claim lost')
        cur=conn.execute('UPDATE basket_items SET '+','.join(k+'=?' for k in fields)+" WHERE booking_code=? AND item_id=? AND state<>'CONFIRMED'",(*fields.values(),code,item))
        if cur.rowcount!=1: raise ClaimLost('item state changed')
        conn.commit()
    except Exception:
        conn.rollback()
        raise

def _finish(conn,code,owner,state,now):
    cur=conn.execute('UPDATE basket_orders SET state=?,owner=NULL,updated_at=? WHERE booking_code=? AND owner=?',(state,now,code,owner))
    if cur.rowcount!=1:
        conn.rollback()
        raise ClaimLost('basket claim lost')
    conn.commit()

def _recover_claim(conn,code,*,refund_expected_state=None):
    """CAS fence; never assume a timed-out network request did not execute."""
    conn.execute('BEGIN IMMEDIATE')
    try:
        row=order(conn,code)
        if not row or row['state'] in ('CONFIRMED','REVIEW_REQUIRED') or (row['owner'] and not _stale(row)):
            conn.rollback()
            return None
        # Refund must not take over a concurrent recovery or restore a stale
        # pre-claim order state. Check the expected idle paid state under lock.
        if refund_expected_state is not None and (
            row['owner'] or row['payment_state']!='paid' or
            row['state'] not in ('PARTIAL','UNKNOWN') or row['state']!=refund_expected_state
        ):
            conn.rollback()
            return None
        owner=secrets.token_hex(16)
        cur=conn.execute("""UPDATE basket_orders SET owner=?,state='RECOVERING',updated_at=?
           WHERE booking_code=? AND owner IS ? AND updated_at=?""",(owner,_stamp(),code,row['owner'],row['updated_at']))
        if cur.rowcount!=1:
            conn.rollback()
            return None
        conn.commit()
        return owner
    except Exception:
        conn.rollback()
        raise

def _prepare(conn,code,requests,method,customer,now,retry_from=None):
    canonical=sorted(requests,key=lambda x:(x['provider'],x['offerId']))
    fingerprint=_hash(method,canonical,customer)
    owner=secrets.token_hex(16)
    conn.execute('BEGIN IMMEDIATE')
    try:
        existing=order(conn,code)
        retry=False
        if existing:
            if retry_from is None:
                conn.rollback()
                if existing['fingerprint']!=fingerprint:return None,'BASKET_CONFLICT'
                return None,None
            archived=conn.execute('SELECT new_reference FROM basket_review_history WHERE booking_code=? AND prior_reference=?',(code,retry_from)).fetchone()
            if archived:
                conn.rollback()
                return (None,None) if archived['new_reference']==existing['payment_reference'] and existing['fingerprint']==fingerprint else (None,'BASKET_CONFLICT')
            if not review_enabled() or retry_from!=existing['payment_reference'] or not review_safe(conn,code,existing):
                conn.rollback();return None,'REVIEW_NOT_ELIGIBLE'
            if any(conn.execute('SELECT 1 FROM '+table+' WHERE booking_code=? LIMIT 1',(code,)).fetchone() for table in ('basket_refunds','basket_cancellations','basket_primary_cancellations','basket_recovery')):
                conn.rollback();return None,'REVIEW_NOT_ELIGIBLE'
            retry=True
        elif retry_from is not None or not canonical:
            conn.rollback();return None,'REVIEW_NOT_ELIGIBLE'
        # Existing baskets retain their immutable replay semantics.
        if any(sum(x['provider']==p for x in canonical)>MAX_PER_PROVIDER for p in addons.PROVIDERS):
            conn.rollback()
            return None,'ADDON_LINE_LIMIT'
        if conn.execute('SELECT 1 FROM addon_orders WHERE booking_code=? LIMIT 1',(code,)).fetchone():
            conn.rollback()
            return None,'LEGACY_REVIEW'
        ticket=conn.execute('SELECT status,total,expires_at FROM bookings WHERE code=?',(code,)).fetchone()
        if not ticket or ticket['status']!='PENDING' or not ticket['expires_at'] or ticket['expires_at']<=now:
            conn.rollback()
            return None,'TICKET_NOT_PENDING'
        total=ticket['total']+sum(x['expectedTotalPrice'] for x in canonical)
        correlation=None
        if os.getenv('INTEROP_CORRELATION_ENABLED','')=='true':
            try:
                count=conn.execute('SELECT COUNT(*) FROM basket_review_history WHERE booking_code=?',(code,)).fetchone()[0] if retry else 0
                correlation=correlation_id(code+('-R'+str(count+2) if retry else ''))
            except ValueError:
                conn.rollback()
                return None,'INVALID_CORRELATION_ID'
        reference='PAY-'+correlation if correlation else 'PAY_'+_hash(code)[:32]
        if retry:
            previous=items(conn,code)
            conn.execute('INSERT INTO basket_review_history VALUES(?,?,?,?,?,?)',(code,existing['payment_reference'],reference,json.dumps(dict(existing)),json.dumps([dict(x) for x in previous]),now))
            conn.execute('DELETE FROM basket_items WHERE booking_code=?',(code,))
            conn.execute("""UPDATE basket_orders SET fingerprint=?,state='PREPARING',payment_reference=?,payment_method=?,ticket_total=?,total=?,owner=?,updated_at=? WHERE booking_code=?""",
                         (fingerprint,reference,method,ticket['total'],total,owner,now,code))
        else:
            conn.execute("""INSERT INTO basket_orders(booking_code,fingerprint,state,payment_reference,payment_method,ticket_total,total,owner,updated_at)
                            VALUES(?,?,'PREPARING',?,?,?,?,?,?)""",(code,fingerprint,reference,method,ticket['total'],total,owner,now))
        for index,rq in enumerate(canonical,1):
            conn.execute("""INSERT INTO basket_items(booking_code,item_id,provider,offer_id,expected_total,state)
                            VALUES(?,?,?,?,?,'NOT_STARTED')""",(code,f'{correlation}-L{index}' if correlation else _id(rq['provider'],rq['offerId']),rq['provider'],rq['offerId'],rq['expectedTotalPrice']))
        conn.commit()
        return owner,None
    except Exception:
        conn.rollback()
        raise

def _terminal_unpaid(d,row,code,amount):
    return (d.get('holdId')==row['hold_id'] and d.get('provider')==row['provider']
            and d.get('externalRef')==_ref(code,row['item_id'])
            and d.get('reservationState') in ('cancelled','expired')
            and d.get('paymentState')=='unpaid'
            and type(amount) is int and type(d.get('totalPrice')) is int
            and d['totalPrice']==amount)


def _release(conn,code,row,owner):
    if row['state']!='HELD':
        return
    item=row['item_id']
    _item_update(conn,code,item,owner,state='RELEASE_PENDING')
    # A release reply or terminal error alone is not proof of stock compensation.
    # Never repeat the mutation; even after a timeout, read the authoritative hold.
    try:
        addons._call(row['provider'],'POST','/holds/'+row['hold_id']+'/release',key=_key('release',code,item))
    except (addons.Rejected,addons.Unknown):
        pass
    try:
        d=addons._call(row['provider'],'GET','/holds/'+row['hold_id'])
        if not _terminal_unpaid(d,row,code,row['held_total']):
            raise addons.Unknown('release not verified')
        _item_update(conn,code,item,owner,state='RELEASED',payment_state='unpaid')
    except (addons.Rejected,addons.Unknown):
        _item_update(conn,code,item,owner,state='RELEASE_UNKNOWN',error_code='OUTCOME_UNKNOWN')

def _abort(conn,code,owner,now,held_order):
    # Reverse compensation only while local payment is known not to have occurred.
    for row in reversed(held_order):
        _release(conn,code,row,owner)
    rows=items(conn,code)
    for row in rows:
        if row['state']=='NOT_STARTED':
            _item_update(conn,code,row['item_id'],owner,state='HOLD_FAILED',error_code='NOT_DISPATCHED')
    rows=items(conn,code)
    uncertain=any(x['state'] in ('HOLD_UNKNOWN','HOLD_IN_FLIGHT','HOLD_PENDING','RELEASE_PENDING','RELEASE_UNKNOWN','HELD') for x in rows)
    _finish(conn,code,owner,'UNKNOWN_BEFORE_PAYMENT' if uncertain else 'REVIEW_REQUIRED',now)

def _paid_proof(d,row,reference,code=None):
    voucher=d.get('voucher')
    payment=d.get('payment')
    return (d.get('holdId')==row['hold_id'] and d.get('provider')==row['provider']
            and d.get('offerId')==row['offer_id']
            and d.get('externalRef')==_ref(code or row['booking_code'],row['item_id'])
            and d.get('reservationState')=='reserved'
            and d.get('paymentState')=='paid' and isinstance(payment,dict)
            and payment.get('reference')==reference and payment.get('method')=='simulated'
            and type(payment.get('amount')) is int and payment['amount']==row['expected_total']
            and type(d.get('totalPrice')) is int and d['totalPrice']==row['expected_total']
            and isinstance(voucher,dict) and isinstance(voucher.get('code'),str) and bool(addons.ID_RE.fullmatch(voucher['code'])))

def _record_confirm(conn,code,row,d,owner):
    # Persist only necessary voucher fields; never trust arbitrary nested provider data.
    v=d['voucher']
    voucher={k:v[k] for k in ('code','bookingId','roomId','hotelId','vehicleId','startDate','endDate','visitDate','destinationName','quantity') if k in v and isinstance(v[k],(str,int)) and not isinstance(v[k],bool)}
    _item_update(conn,code,row['item_id'],owner,state='CONFIRMED',payment_state='paid',voucher=json.dumps(voucher),error_code=None)

def staging_e46_fixture(conn,code,scenario):
    """Disabled by default; only a single explicitly named isolated staging fixture.
    Never changes the provider, bypasses authentication, or affects a normal booking.
    """
    run=os.getenv('WISATA_STAGING_E46_RUN_TAG','')
    if (os.getenv('WISATA_STAGING_E46_ENABLED')!='true'
            or os.getenv('WISATA_STAGING_ONLY')!='true'
            or os.getenv('BOOKING_EVENT_SCOPE')!='staging'
            or os.getenv('VERCEL_ENV')!='production'
            or not re.fullmatch(r'[0-9]{1,20}',run)
            or not re.fullmatch(r'WJ-[A-Z0-9]{8}',code)
            or scenario not in ('E4','E6')):
        return False
    from flask import has_request_context, request
    import db_turso
    if (not has_request_context()
            or request.host!='jogjawisata-interop-staging.vercel.app'
            or request.method!='POST'
            or request.path!='/api/v1/bookings/'+code+'/checkout'
            or db_turso.TURSO_DATABASE_URL!='libsql://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
            or not db_turso.is_turso_configured()
            or not isinstance(conn,db_turso.HttpConnection)
            or conn.origin!='https://jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'):
        return False
    name='PM030-WIS-'+scenario+'-'+run
    email=name.lower()+'@example.test'
    rows=conn.execute("""SELECT b.code,b.destination_id,b.source,b.qty,b.name,b.email,
        u.email AS owner_email,u.name AS owner_name
        FROM bookings b JOIN users u ON u.id=b.user_id
        WHERE b.email=? AND b.name=?""",(email,name)).fetchall()
    if len(rows)!=1:
        return False
    b=rows[0]
    return bool(b['code']==code and b['destination_id']==66 and b['qty']==1
        and b['source']=='web' and b['name']==name and b['email']==email
        and b['owner_email']==email and b['owner_name']==name)


def _pay(conn,code,owner,now):
    """Atomically record local ticket and entire simulated order payment."""
    conn.execute('BEGIN IMMEDIATE')
    try:
        r=order(conn,code)
        if not r or r['owner']!=owner or r['payment_state']!='unpaid':
            raise RuntimeError('basket claim lost')
        lines=items(conn,code)
        if any(x['state']!='HELD' or not x['hold_id'] for x in lines) or r['total']!=r['ticket_total']+sum(x['expected_total'] for x in lines):
            raise RuntimeError('basket not fully held')
        if not lines and not conn.execute('SELECT 1 FROM basket_review_history WHERE booking_code=? AND new_reference=?',(code,r['payment_reference'])).fetchone():
            raise RuntimeError('empty basket requires explicit review')
        try:
            if any((datetime.fromisoformat(x['expires_at'].replace('Z','+00:00'))-datetime.now(timezone.utc)).total_seconds()<=30 for x in items(conn,code)):
                conn.rollback()
                return False
        except (ValueError,TypeError,AttributeError):
            conn.rollback()
            return False
        inject=staging_e46_fixture(conn,code,'E4') and bool(lines) and all(x['provider']=='hotel' for x in lines)
        current=now()
        cur=conn.execute("""UPDATE bookings SET status='PAID',paid_at=?,payment_method=?,payment_reference=?,updated_at=?
            WHERE code=? AND source='web' AND status='PENDING' AND expires_at>? AND total=?""",
            (current,r['payment_method'],r['payment_reference'],current,code,current,r['ticket_total']))
        if cur.rowcount!=1:
            conn.rollback()
            return False
        if inject:
            # Controlled rollback after the primary write, before durable payment.
            conn.rollback()
            return False
        cur=conn.execute("""UPDATE basket_orders SET state='PAID_CONFIRMING',payment_state='paid',updated_at=?
            WHERE booking_code=? AND owner=? AND payment_state='unpaid'""",(current,code,owner))
        if cur.rowcount!=1:
            raise RuntimeError('basket claim lost')
        conn.commit()
        return True
    except Exception:
        # Never compensate a payment with ambiguous commit outcome.
        conn.rollback()
        raise

def trace_basket(allow_new=False):
    def decorate(fn):
        @wraps(fn)
        def wrapped(conn,code,*args,**kwargs):
            row=order(conn,code)
            ref=row['payment_reference'] if row else None
            correlation=ref[4:] if ref and ref.startswith('PAY-WIS-') else None
            if not row and allow_new and os.getenv('INTEROP_CORRELATION_ENABLED','')=='true':
                try:correlation=correlation_id(code)
                except ValueError:pass
            with interop_monitor.origin_trace(correlation):
                return fn(conn,code,*args,**kwargs)
        return wrapped
    return decorate

def checkout(conn,code,requests,method,customer,now,retry_from=None):
    owner,error=_prepare(conn,code,requests,method,customer,now(),retry_from)
    if not owner:
        return result(conn,code),error
    ref=order(conn,code)['payment_reference']
    with interop_monitor.origin_trace(ref[4:] if ref.startswith('PAY-WIS-') else None):
        return _execute_checkout(conn,code,requests,customer,now,owner)

def _execute_checkout(conn,code,requests,customer,now,owner):
    held_order=[]
    # Preflight all capabilities before any hold; do not reserve unpaid add-ons.
    try:
        for provider in sorted(set(x['provider'] for x in requests)):
            if not addons.check_ready(provider):
                raise addons.Rejected(503,'PAYMENT_NOT_SUPPORTED')
    except (addons.Rejected,addons.Unknown) as e:
        for row in items(conn,code):
            _item_update(conn,code,row['item_id'],owner,state='HOLD_FAILED',error_code=getattr(e,'code','PROVIDER_UNAVAILABLE'))
        _finish(conn,code,owner,'REVIEW_REQUIRED',now())
        return result(conn,code),None
    for row in items(conn,code):
        item=row['item_id'];p=row['provider']
        try:
            _item_update(conn,code,item,owner,state='HOLD_IN_FLIGHT')
            d=addons._call(p,'POST','/holds',key=_key('hold',code,item),body={
              'offerId':row['offer_id'],'quantity':1,'externalRef':_ref(code,item),'consent':True,
              'customer':{k:v for k,v in customer.items() if v}})
            if not addons._hold_ok(p,d,_ref(code,item),row['offer_id']) or d.get('provider')!=p or type(d.get('totalPrice')) is not int or d['totalPrice']<0:
                raise addons.Unknown('invalid hold')
            _item_update(conn,code,item,owner,state='HELD',hold_id=d['holdId'],held_total=d['totalPrice'],expires_at=d.get('expiresAt') if isinstance(d.get('expiresAt'),str) else None)
            fresh=conn.execute('SELECT * FROM basket_items WHERE booking_code=? AND item_id=?',(code,item)).fetchone()
            held_order.append(fresh)
            if d['totalPrice']!=row['expected_total'] or d.get('paymentState')!='unpaid':
                _item_update(conn,code,item,owner,error_code='OFFER_CHANGED')
                _abort(conn,code,owner,now(),held_order)
                return result(conn,code),None
            # Provider TTL is authoritative; require enough time left to start payment.
            try:
                expires=datetime.fromisoformat(d['expiresAt'].replace('Z','+00:00'))
                valid=expires.tzinfo is not None and (expires-datetime.now(timezone.utc)).total_seconds()>30
            except (KeyError,ValueError,TypeError,AttributeError):
                valid=False
            if not valid:
                _item_update(conn,code,item,owner,error_code='HOLD_EXPIRED')
                _abort(conn,code,owner,now(),held_order)
                return result(conn,code),None
        except addons.Rejected as e:
            _item_update(conn,code,item,owner,state='HOLD_FAILED',error_code=e.code)
            _abort(conn,code,owner,now(),held_order)
            return result(conn,code),None
        except addons.Unknown:
            _item_update(conn,code,item,owner,state='HOLD_UNKNOWN',error_code='OUTCOME_UNKNOWN')
            _abort(conn,code,owner,now(),held_order)
            return result(conn,code),None
    # On DB failure, re-read both durable receipts before any release. Never
    # compensate an ambiguous paid transition as though it were unpaid.
    try:
        paid=_pay(conn,code,owner,now)
    except sqlite3.IntegrityError:
        current=order(conn,code)
        primary=conn.execute('SELECT status,paid_at,payment_reference FROM bookings WHERE code=?',(code,)).fetchone()
        if not (current and current['owner']==owner and current['payment_state']=='unpaid' and primary and primary['status'] in ('PENDING','EXPIRED','CANCELLED') and not primary['paid_at'] and not primary['payment_reference']):
            raise
        paid=False
    if not paid:
        _abort(conn,code,owner,now(),held_order)
        return result(conn,code),None
    reference=order(conn,code)['payment_reference']
    for row in held_order:
        p=row['provider'];item=row['item_id'];hid=row['hold_id']
        _item_update(conn,code,item,owner,state='CONFIRM_PENDING')
        try:
            d=addons._call(p,'POST','/holds/'+hid+'/confirm',key=_key('confirm',code,item),body={
                'payment':{'method':'simulated','reference':reference,'amount':row['expected_total']}})
            if not _paid_proof(d,row,reference):
                raise addons.Unknown('unverified paid confirmation')
            if (p=='hotel' and len(held_order)==2 and item==held_order[0]['item_id']
                    and all(x['provider']=='hotel' for x in held_order)
                    and staging_e46_fixture(conn,code,'E6')):
                # Real provider commit was proved; simulate lost reply + immediate GET.
                # Reconciliation remains the ordinary authenticated GET path.
                _item_update(conn,code,item,owner,state='CONFIRM_UNKNOWN',error_code='OUTCOME_UNKNOWN')
                continue
            _record_confirm(conn,code,row,d,owner)
        except (addons.Rejected,addons.Unknown):
            try:
                d=addons._call(p,'GET','/holds/'+hid)
                if (d.get('provider')==p and d.get('externalRef')==_ref(code,item)
                        and _paid_proof(d,row,reference)):
                    _record_confirm(conn,code,row,d,owner)
                    continue
                if _terminal_unpaid(d,row,code,row['expected_total']):
                    _item_update(conn,code,item,owner,state='CONFIRM_FAILED',payment_state='unpaid',error_code='HOLD_NOT_ACTIVE')
                    continue
            except (addons.Unknown,addons.Rejected):
                pass
            _item_update(conn,code,item,owner,state='CONFIRM_UNKNOWN',error_code='OUTCOME_UNKNOWN')
        # Continue processing the other already-paid holds.
    outcomes=items(conn,code)
    state='CONFIRMED' if all(i['state']=='CONFIRMED' for i in outcomes) else 'UNKNOWN' if any(i['state']=='CONFIRM_UNKNOWN' for i in outcomes) else 'PARTIAL'
    _finish(conn,code,owner,state,now())
    return result(conn,code),None

@trace_basket()
def reconcile(conn,code,now):
    """GET-only recovery for both paid and unpaid orders, including stale owners.

    An in-flight HOLD without its ID cannot be resolved by Contract 0.2 GET.
    Never guess that it expired, never reissue HOLD/CONFIRM/RELEASE here.
    """
    owner=_recover_claim(conn,code)
    if not owner: return result(conn,code)
    row=order(conn,code)
    paid=row['payment_state']=='paid'
    refunded=refunds(conn,code)
    for item in items(conn,code):
        state=item['state']; iid=item['item_id']
        if iid in refunded or state in ('CONFIRMED','RELEASED','HOLD_FAILED'): continue
        if not item['hold_id']:
            # NOT_STARTED is written before any send; legacy HOLD_PENDING is ambiguous.
            _item_update(conn,code,iid,owner,state='HOLD_FAILED' if state=='NOT_STARTED' and not paid else 'CONFIRM_UNKNOWN' if paid else 'HOLD_UNKNOWN',error_code='NOT_DISPATCHED' if state=='NOT_STARTED' and not paid else 'OUTCOME_UNKNOWN')
            continue
        try:
            d=addons._call(item['provider'],'GET','/holds/'+item['hold_id'])
            if d.get('holdId')!=item['hold_id'] or d.get('provider')!=item['provider'] or d.get('externalRef')!=_ref(code,iid):
                raise addons.Unknown('unverified hold identity')
            if paid and _paid_proof(d,item,row['payment_reference']):
                _record_confirm(conn,code,item,d,owner)
            elif _terminal_unpaid(d,item,code,item['expected_total'] if paid else item['held_total']):
                _item_update(conn,code,iid,owner,state='CONFIRM_FAILED' if paid else 'RELEASED',payment_state='unpaid',error_code='HOLD_NOT_ACTIVE')
            else:
                _item_update(conn,code,iid,owner,state='CONFIRM_UNKNOWN' if paid else 'HOLD_UNKNOWN',error_code='OUTCOME_UNKNOWN')
        except (addons.Unknown,addons.Rejected):
            _item_update(conn,code,iid,owner,state='CONFIRM_UNKNOWN' if paid else 'HOLD_UNKNOWN',error_code='OUTCOME_UNKNOWN')
    lines=items(conn,code)
    if paid:
        state='CONFIRMED' if all(x['state']=='CONFIRMED' for x in lines) else 'UNKNOWN' if any(x['state']=='CONFIRM_UNKNOWN' for x in lines) else 'PARTIAL' if any(x['state']=='CONFIRM_FAILED' for x in lines) else 'UNKNOWN'
    else:
        state='REVIEW_REQUIRED' if all(x['state'] in ('RELEASED','HOLD_FAILED') for x in lines) else 'UNKNOWN_BEFORE_PAYMENT'
    _finish(conn,code,owner,state,now())
    return result(conn,code)


@trace_basket()
def refund_unfulfilled(conn,code,requested,now):
    """Local simulated refund of unallocated, authoritatively terminal unpaid lines.
    Never cancels a confirmed service or claims a remote refund. All requested new
    lines must pass fresh proof; the amount and reference come from our journal.
    """
    row=order(conn,code)
    if not row or row['payment_state']!='paid':
        return result(conn,code),'REFUND_NOT_ELIGIBLE'
    by_id={x['item_id']:x for x in items(conn,code)}
    recorded=refunds(conn,code)
    if any(i not in by_id for i in requested):
        return result(conn,code),'REFUND_NOT_ELIGIBLE'
    new=[by_id[i] for i in requested if i not in recorded]
    if not new: return result(conn,code),None
    if row['owner'] or row['state'] not in ('PARTIAL','UNKNOWN'):
        return result(conn,code),'REFUND_NOT_READY'
    if any(x['state']!='CONFIRM_FAILED' or x['payment_state']!='unpaid' or not x['hold_id'] for x in new):
        return result(conn,code),'REFUND_NOT_ELIGIBLE'
    owner=_recover_claim(conn,code,refund_expected_state=row['state'])
    if not owner: return result(conn,code),'REFUND_NOT_READY'
    # The pre-claim snapshot is not authoritative; re-read under exclusive claim.
    recorded=refunds(conn,code)
    by_id={x['item_id']:x for x in items(conn,code)}
    new=[by_id[i] for i in requested if i not in recorded]
    checked=[]
    for item in new:
        iid=item['item_id']
        if item['state']!='CONFIRM_FAILED' or item['payment_state']!='unpaid' or not item['hold_id']:
            _finish(conn,code,owner,row['state'],now())
            return result(conn,code),'REFUND_NOT_ELIGIBLE'
        try:
            d=addons._call(item['provider'],'GET','/holds/'+item['hold_id'])
            if not _terminal_unpaid(d,item,code,item['expected_total']):
                raise addons.Unknown('refund proof unavailable')
            checked.append((iid,item['expected_total'],d['reservationState']))
        except (addons.Unknown,addons.Rejected):
            _finish(conn,code,owner,row['state'],now())
            return result(conn,code),'REFUND_PROOF_REQUIRED'
    conn.execute('BEGIN IMMEDIATE')
    try:
        current=order(conn,code)
        if not current or current['owner']!=owner or current['payment_state']!='paid':
            raise ClaimLost('refund claim lost')
        for iid,amount,state in checked:
            conn.execute("""INSERT INTO basket_refunds(booking_code,item_id,amount,refund_reference,verified_state,created_at)
                VALUES(?,?,?,?,?,?)""",(code,iid,amount,'REF_'+_hash(code,iid)[:32],state,now()))
        cur=conn.execute("UPDATE basket_orders SET owner=NULL,state=?,updated_at=? WHERE booking_code=? AND owner=?",(row['state'],now(),code,owner))
        if cur.rowcount!=1: raise ClaimLost('refund claim lost')
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return result(conn,code),None


def cancellations(conn,code):
    return {r['item_id']:dict(r) for r in conn.execute('SELECT * FROM basket_cancellations WHERE booking_code=?',(code,)).fetchall()}

def _cancel_identity(d,item,code):
    return (isinstance(d,dict) and d.get('holdId')==item['hold_id'] and d.get('provider')==item['provider']
        and d.get('externalRef')==_ref(code,item['item_id']) and d.get('offerId')==item['offer_id']
        and d.get('currency')=='IDR' and d.get('simulation') is True
        and type(d.get('totalPrice')) is int and d['totalPrice']==item['expected_total'])

def _cancel_amount(d,total):
    if not isinstance(d,dict) or d.get('reservationState')!='cancelled': return None
    amount=d.get('refundAmount')
    if type(amount) is not int or not 0<=amount<=min(total, 9_007_199_254_740_991): return None
    state=d.get('paymentState')
    # A previously paid line cannot become legacy unpaid.
    expected='refunded' if amount==total else 'partially_refunded' if amount>0 else 'paid'
    return (amount,state) if state==expected else None

def cancellation_eligible(conn,code,row,lines):
    if not row or row['state'] not in ('CONFIRMED','PARTIAL') or row['payment_state']!='paid' or row['owner']:return False
    recorded=refunds(conn,code)
    return all((i['state']=='CONFIRMED' and i['payment_state']=='paid' and i['hold_id']) or (i['state']=='CONFIRM_FAILED' and i['payment_state']=='unpaid' and recorded.get(i['item_id'],{}).get('amount')==i['expected_total']) for i in lines)

@trace_basket()
def cancel_confirmed_addons(conn,code,requested,now):
    """Cancel selected paid add-ons only; primary ticket remains unchanged.
    Persist the same request key before network I/O; never infer refunds from price.
    A provider GET must match the original line and corroborate the cancellation result.
    """
    if os.getenv('BASKET_CANCEL_ENABLED','')!='true':
        return result(conn,code),'CANCEL_DISABLED'
    row=order(conn,code)
    by_id={i['item_id']:i for i in items(conn,code)}
    if (not cancellation_eligible(conn,code,row,list(by_id.values()))
        or any(i not in by_id or by_id[i]['state']!='CONFIRMED' or by_id[i]['payment_state']!='paid'
               or not by_id[i]['hold_id'] for i in requested)):
        return result(conn,code),'CANCEL_NOT_READY'
    for iid in requested:
        item=by_id[iid]
        owner=secrets.token_hex(16)
        at=int(time.time())
        key=_key('cancel',code,iid)
        reference='REF-'+_hash('cancel',code,iid)[:40]
        conn.execute('BEGIN IMMEDIATE')
        try:
            current=order(conn,code)
            if not cancellation_eligible(conn,code,current,items(conn,code)):
                conn.rollback();return result(conn,code),'CANCEL_NOT_READY'
            conn.execute("""INSERT INTO basket_cancellations(booking_code,item_id,cancel_key,reference,state)
                VALUES(?,?,?,?,'requested') ON CONFLICT(booking_code,item_id) DO NOTHING""",(code,iid,key,reference))
            claimed=conn.execute("""UPDATE basket_cancellations SET owner=?,lease_until=?
                WHERE booking_code=? AND item_id=? AND state IN ('requested','pending_confirmation','manual_required','rejected')
                AND (owner IS NULL OR lease_until<=?)""",(owner,at+120,code,iid,at))
            journal=conn.execute('SELECT * FROM basket_cancellations WHERE booking_code=? AND item_id=?',(code,iid)).fetchone()
            conn.commit()
        except Exception:
            conn.rollback();raise
        if claimed.rowcount!=1: continue
        def save(state,error=None,proof=None,arm=False):
            cur=conn.execute("""UPDATE basket_cancellations SET state=?,error_code=?,refund_amount=?,payment_state=?,
                armed=CASE WHEN ? THEN 1 ELSE armed END,owner=?,lease_until=?
                WHERE booking_code=? AND item_id=? AND owner=?""",
                (state,error,proof[0] if proof else None,proof[1] if proof else None,int(arm),
                owner if arm else None,at+120 if arm else 0,code,iid,owner))
            if cur.rowcount!=1:
                conn.rollback();raise ClaimLost('cancellation claim lost')
            conn.commit()
        path='/holds/'+item['hold_id']
        armed=bool(journal['armed'])
        try:
            cap=addons._call(item['provider'],'GET','/capabilities')
            if cap.get('provider')!=item['provider'] or cap.get('contract') not in ('0.2.0','0.3.0') or cap.get('durableStorage') is not True:
                raise addons.Unknown('capability identity')
            if cap.get('cancelSupported') is not True and not journal['armed']:
                save('manual_required','CANCEL_NOT_SUPPORTED');continue
            d=addons._call(item['provider'],'GET',path)
            if not _cancel_identity(d,item,code): raise addons.Unknown('hold identity')
            if not journal['armed']:
                if not _paid_proof(d,item,row['payment_reference']) or d.get('payment',{}).get('amount')!=item['expected_total']:
                    save('manual_required','PAYMENT_PROOF_REQUIRED');continue
            # Stable key and reference even when a previous request timed out.
            save('pending_confirmation',arm=True)
            armed=True
            response=addons._call(item['provider'],'POST',path+'/cancel',key=journal['cancel_key'],
                body={'reason':'customer_request','refund':{'method':'simulated','reference':journal['reference']}})
            proof=_cancel_amount(response,item['expected_total'])
            verified=addons._call(item['provider'],'GET',path)
            if proof is None or not _cancel_identity(verified,item,code) or _cancel_amount(verified,item['expected_total'])!=proof or not isinstance(verified.get('payment'),dict) or verified['payment'].get('method')!='simulated' or verified['payment'].get('reference')!=row['payment_reference'] or type(verified['payment'].get('amount')) is not int or verified['payment']['amount']!=item['expected_total']:
                raise addons.Unknown('cancellation proof unavailable')
            save('done',proof=proof)
        except addons.Rejected as e:
            # Even a definitive refusal after dispatch is not proof the earlier request did not succeed.
            save('pending_confirmation' if armed or e.code!='CANCEL_NOT_ALLOWED' else 'rejected',e.code)
        except addons.Unknown:
            save('pending_confirmation','OUTCOME_UNKNOWN')
    return result(conn,code),None


@trace_basket()
def cancel_whole_basket(conn,code,now,refund_policy):
    """Customer-requested full basket cancellation; provider rules determine refunds.
    Never void the primary ticket before every paid add-on is authoritatively cancelled.
    """
    if os.getenv('BASKET_CANCEL_ENABLED','')!='true':
        return result(conn,code),'CANCEL_DISABLED'
    conn.execute('BEGIN IMMEDIATE')
    try:
        row=order(conn,code)
        existing=conn.execute('SELECT * FROM basket_primary_cancellations WHERE booking_code=?',(code,)).fetchone()
        if existing and existing['state']=='done':
            conn.rollback();return result(conn,code),None
        ticket=conn.execute('SELECT * FROM bookings WHERE code=?',(code,)).fetchone()
        lines=items(conn,code)
        if not cancellation_eligible(conn,code,row,lines):
            conn.rollback();return result(conn,code),'CANCEL_NOT_READY'
        amount=refund_policy(ticket,row) if ticket else None
        if amount is None or type(amount) is not int or not 0<=amount<=row['ticket_total']:
            conn.rollback();return result(conn,code),'PRIMARY_CANCEL_NOT_ALLOWED'
        conn.execute("""INSERT INTO basket_primary_cancellations(booking_code,reference,state)
            VALUES(?,?,'requested') ON CONFLICT(booking_code) DO UPDATE SET state='requested',error_code=NULL WHERE state!='done'""",
            (code,'REF-'+_hash('primary-cancel',code)[:40]))
        conn.commit()
    except Exception:
        conn.rollback();raise
    confirmed=[i for i in lines if i['state']=='CONFIRMED']
    if confirmed:
        _,error=cancel_confirmed_addons(conn,code,[i['item_id'] for i in confirmed],now)
        if error:return result(conn,code),error
    conn.execute('BEGIN IMMEDIATE')
    try:
        primary=conn.execute('SELECT * FROM basket_primary_cancellations WHERE booking_code=?',(code,)).fetchone()
        if primary['state']=='done':
            conn.rollback();return result(conn,code),None
        evidence=cancellations(conn,code)
        if any(evidence.get(i['item_id'],{}).get('state')!='done' for i in confirmed):
            conn.rollback();return result(conn,code),'ADDON_CANCEL_INCOMPLETE'
        ticket=conn.execute('SELECT * FROM bookings WHERE code=?',(code,)).fetchone()
        current=order(conn,code)
        amount=refund_policy(ticket,current) if ticket and current else None
        if amount is None or type(amount) is not int or not 0<=amount<=current['ticket_total'] or not cancellation_eligible(conn,code,current,items(conn,code)):
            conn.execute("UPDATE basket_primary_cancellations SET state='manual_required',error_code='PRIMARY_POLICY_CHANGED' WHERE booking_code=?",(code,))
            conn.commit();return result(conn,code),'PRIMARY_CANCEL_NOT_ALLOWED'
        state='refunded' if amount==current['ticket_total'] else 'partially_refunded' if amount else 'paid'
        changed=conn.execute("""UPDATE bookings SET status='REFUNDED',refund_amount=?,refund_reason='customer_request',updated_at=?
            WHERE code=? AND status='PAID' AND source='web' AND total=?""",(amount,now(),code,current['ticket_total']))
        if changed.rowcount!=1:raise ClaimLost('primary cancellation changed')
        changed=conn.execute("""UPDATE basket_primary_cancellations SET state='done',refund_amount=?,payment_state=?,error_code=NULL
            WHERE booking_code=? AND state='requested'""",(amount,state,code))
        if changed.rowcount!=1:raise ClaimLost('primary cancellation claim changed')
        conn.commit()
    except Exception:
        conn.rollback();raise
    return result(conn,code),None


def canonical_order_status(state,lines):
    if state=='CANCELLED': return 'cancelled'
    if state=='CANCEL_PENDING' or (state!='PREPARING' and any(x['state'] in ('HOLD_UNKNOWN','HOLD_IN_FLIGHT','CONFIRM_UNKNOWN','CONFIRM_PENDING','RELEASE_UNKNOWN','RELEASE_PENDING','HELD') for x in lines)):return 'pending_confirmation'
    if state in ('PARTIAL','PARTIALLY_FULFILLED'):return 'partially_fulfilled'
    if state=='CONFIRMED':return 'paid'
    if state in ('NONE','REVIEW_REQUIRED'):return 'draft'
    if state=='PREPARING':return 'awaiting_payment'
    return 'pending_confirmation'

def canonical_line(line,cancellation,refund):
    requested=bool(cancellation and cancellation['state'] not in ('done','rejected'))
    unresolved=bool(requested and cancellation['armed'])
    return {'reservationState':None if unresolved else 'cancelled' if line['state']=='CANCELLED' else 'reserved' if line['state']=='CONFIRMED' else 'awaiting_payment' if line['state']=='HELD' else None,
        'paymentState':'refunded' if refund else line['paymentState'] if line['paymentState'] in ('unpaid','paid','failed','refunded','partially_refunded','not_applicable') else None,
        'settlementState':line['settlementState'] if line['settlementState'] in ('allocated','reversed') else None,
        'cancellationState':'done' if cancellation and cancellation['state']=='done' else 'rejected' if cancellation and cancellation['state']=='rejected' else 'requested' if requested else 'none',
        'refundState':'done' if refund or line.get('refundAmount',0)>0 else 'pending' if unresolved else 'none'}


def scheduled_recovery(conn,now,*,clock=None):
    """Opt-in PM recovery; no new hold, confirmation or payment is dispatched.
    Only new paid baskets have a deadline; historic rows require manual review.
    """
    if os.getenv('BASKET_RECOVERY_ENABLED','')!='true' or os.getenv('BOOKING_EVENT_SCOPE','') not in ('staging','production'):
        return {'status':'disabled'}
    clock=clock or (lambda:int(time.time()*1000))
    at=clock()
    try:
        conn.execute("""UPDATE basket_recovery SET state='done',lease_id=NULL
            WHERE state='pending' AND lease_until_ms<=? AND EXISTS(SELECT 1 FROM basket_orders o
            WHERE o.booking_code=basket_recovery.booking_code AND o.state='CONFIRMED' AND o.owner IS NULL)""",(at,))
        conn.execute("UPDATE basket_recovery SET state='manual_required',lease_id=NULL WHERE state='pending' AND deadline_ms<=? AND lease_until_ms<=?",(at,at))
        jobs=conn.execute("""SELECT booking_code FROM basket_recovery WHERE state='pending'
            AND next_attempt_ms<=? AND deadline_ms>? AND lease_until_ms<=? ORDER BY next_attempt_ms LIMIT 3""",(at,at,at)).fetchall()
        conn.commit()
    except Exception:
        conn.rollback()
        return {'status':'unavailable'}
    processed=0
    for job in jobs:
        code=job['booking_code'];at=clock();lease=secrets.token_hex(16)
        try:
            conn.execute('BEGIN IMMEDIATE')
            changed=conn.execute("""UPDATE basket_recovery SET lease_id=?,lease_until_ms=?,attempts=attempts+1
                WHERE booking_code=? AND state='pending' AND next_attempt_ms<=? AND deadline_ms>? AND lease_until_ms<=?""",
                (lease,at+120000,code,at,at,at))
            claim=conn.execute("SELECT * FROM basket_recovery WHERE booking_code=? AND lease_id=?",(code,lease)).fetchone()
            conn.commit()
            if changed.rowcount!=1 or not claim:continue
        except Exception:
            conn.rollback();continue
        processed+=1;done=False
        try:
            view=reconcile(conn,code,now)
            for line in view.get('addons',[]):
                if clock()>=claim['deadline_ms']:break
                if line.get('refundEligible'):
                    try:view,_=refund_unfulfilled(conn,code,[line['itemId']],now)
                    except Exception:conn.rollback()
            done=bool(view.get('order')) and not view['order']['processing'] and all(
                x['state']=='CONFIRMED' or (x['state']=='CONFIRM_FAILED' and x.get('refundState')=='refunded')
                for x in view['addons'])
        except Exception:
            conn.rollback()
        try:
            end=clock()
            conn.execute("""UPDATE basket_recovery SET state=?,next_attempt_ms=?,lease_id=NULL,lease_until_ms=0
                WHERE booking_code=? AND lease_id=?""",
                ('done' if done else 'manual_required' if end>=claim['deadline_ms'] else 'pending',(at//120000+1)*120000,code,lease))
            conn.commit()
        except Exception:conn.rollback()
    return {'status':'ok','processed':processed}

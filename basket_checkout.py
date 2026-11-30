"""Origin-owned simulated basket. Contract 0.2 provider APIs remain unchanged.

A durable exclusive claim prevents concurrent checkout/compensation. An interrupted
claim can be fenced after a quiet window; recovery only reads provider state.
A hold sent without a returned ID remains unresolved, never retried blindly.
Legacy addon_orders remain readable and are not migrated or recharged.
"""
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
import addons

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

def safe_to_cancel(conn,code):
    row=order(conn,code)
    if row:
        return row['state']=='REVIEW_REQUIRED' and row['payment_state']=='unpaid' and not row['owner']
    return not linked(conn,code)

def _id(provider,offer):
    return _hash(provider,offer)[:32]

def _key(action,code,item):
    return 'WB-'+_hash(action,code,item)[:40]

def _ref(code,item):
    return 'WB-'+_hash(code,item)[:48]

def _public_item(row):
    paid=row['payment_state']=='paid'
    return {'itemId':row['item_id'],'provider':row['provider'],'state':row['state'],
            'holdId':row['hold_id'],'totalPrice':row['expected_total'],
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
        lines.append(line)
    refunded=sum(x['amount'] for x in recorded.values())
    allocated=(row['ticket_total'] if row['payment_state']=='paid' else 0)+sum(x['totalPrice'] for x in lines if x['settlementState']=='allocated')
    return {'status':row['state'],'order':{'orderId':code,'currency':'IDR','simulation':True,
        'paymentState':row['payment_state'],'paymentReference':row['payment_reference'] if row['payment_state']=='paid' else None,
        'ticketTotal':row['ticket_total'],'totalPrice':row['total'],
        'allocatedTotal':allocated,'pendingAllocation':row['total']-allocated-refunded if row['payment_state']=='paid' else 0,
        'refundState':'partially_refunded' if recorded else 'none','refundedTotal':refunded,
        'netPaidTotal':row['total']-refunded if row['payment_state']=='paid' else 0,
        'settlementState':'allocated' if row['state']=='CONFIRMED' else 'pending',
        'processing':bool(row['owner']),'recoveryAvailable':not row['owner'] or _stale(row)},'addons':lines}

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

def _prepare(conn,code,requests,method,customer,now):
    canonical=sorted(requests,key=lambda x:(x['provider'],x['offerId']))
    fingerprint=_hash(method,canonical,customer)
    owner=secrets.token_hex(16)
    conn.execute('BEGIN IMMEDIATE')
    try:
        existing=order(conn,code)
        if existing:
            conn.rollback()
            if existing['fingerprint']!=fingerprint:
                return None,'BASKET_CONFLICT'
            return None,None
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
        conn.execute("""INSERT INTO basket_orders(booking_code,fingerprint,state,payment_reference,payment_method,ticket_total,total,owner,updated_at)
                        VALUES(?,?,'PREPARING',?,?,?,?,?,?)""",(code,fingerprint,'PAY_'+_hash(code)[:32],method,ticket['total'],total,owner,now))
        for rq in canonical:
            conn.execute("""INSERT INTO basket_items(booking_code,item_id,provider,offer_id,expected_total,state)
                            VALUES(?,?,?,?,?,'NOT_STARTED')""",(code,_id(rq['provider'],rq['offerId']),rq['provider'],rq['offerId'],rq['expectedTotalPrice']))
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
    uncertain=any(x['state'] in ('HOLD_UNKNOWN','HOLD_IN_FLIGHT','HOLD_PENDING','RELEASE_PENDING','RELEASE_UNKNOWN','HELD') for x in rows)
    _finish(conn,code,owner,'UNKNOWN_BEFORE_PAYMENT' if uncertain else 'REVIEW_REQUIRED',now)

def _paid_proof(d,row,reference):
    voucher=d.get('voucher')
    payment=d.get('payment')
    return (d.get('holdId')==row['hold_id'] and d.get('reservationState')=='reserved'
            and d.get('paymentState')=='paid' and isinstance(payment,dict)
            and payment.get('reference')==reference and payment.get('method')=='simulated'
            and type(d.get('totalPrice')) is int and d['totalPrice']==row['expected_total']
            and isinstance(voucher,dict) and isinstance(voucher.get('code'),str) and bool(addons.ID_RE.fullmatch(voucher['code'])))

def _record_confirm(conn,code,row,d,owner):
    # Persist only necessary voucher fields; never trust arbitrary nested provider data.
    v=d['voucher']
    voucher={k:v[k] for k in ('code','bookingId','roomId','hotelId','vehicleId','startDate','endDate','visitDate','destinationName','quantity') if k in v and isinstance(v[k],(str,int)) and not isinstance(v[k],bool)}
    _item_update(conn,code,row['item_id'],owner,state='CONFIRMED',payment_state='paid',voucher=json.dumps(voucher),error_code=None)

def _pay(conn,code,owner,now):
    """Atomically record local ticket and entire simulated order payment."""
    conn.execute('BEGIN IMMEDIATE')
    try:
        r=order(conn,code)
        if not r or r['owner']!=owner or r['payment_state']!='unpaid':
            raise RuntimeError('basket claim lost')
        if any(x['state']!='HELD' for x in items(conn,code)):
            raise RuntimeError('basket not fully held')
        try:
            if any((datetime.fromisoformat(x['expires_at'].replace('Z','+00:00'))-datetime.now(timezone.utc)).total_seconds()<=30 for x in items(conn,code)):
                conn.rollback()
                return False
        except (ValueError,TypeError,AttributeError):
            conn.rollback()
            return False
        current=now()
        cur=conn.execute("""UPDATE bookings SET status='PAID',paid_at=?,payment_method=?,payment_reference=?,updated_at=?
            WHERE code=? AND status='PENDING' AND expires_at>? AND total=?""",
            (current,r['payment_method'],r['payment_reference'],current,code,current,r['ticket_total']))
        if cur.rowcount!=1:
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

def checkout(conn,code,requests,method,customer,now):
    owner,error=_prepare(conn,code,requests,method,customer,now())
    if not owner:
        return result(conn,code),error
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
    # No compensation on unexpected DB/commit failure; durable claim remains for review.
    if not _pay(conn,code,owner,now):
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
            _record_confirm(conn,code,row,d,owner)
        except addons.Rejected as e:
            _item_update(conn,code,item,owner,state='CONFIRM_FAILED',error_code=e.code)
            _finish(conn,code,owner,'PARTIAL',now())
            return result(conn,code),None
        except addons.Unknown:
            try:
                d=addons._call(p,'GET','/holds/'+hid)
                # A status GET must match the complete provider hold identity.
                if (d.get('provider')==p and d.get('externalRef')==_ref(code,item)
                        and _paid_proof(d,row,reference)):
                    _record_confirm(conn,code,row,d,owner)
                    continue
            except (addons.Unknown,addons.Rejected):
                pass
            _item_update(conn,code,item,owner,state='CONFIRM_UNKNOWN',error_code='OUTCOME_UNKNOWN')
            _finish(conn,code,owner,'UNKNOWN',now())
            return result(conn,code),None
    _finish(conn,code,owner,'CONFIRMED',now())
    return result(conn,code),None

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
        state='CONFIRMED' if all(x['state']=='CONFIRMED' for x in lines) else 'PARTIAL' if any(x['state']=='CONFIRM_FAILED' for x in lines) else 'UNKNOWN'
    else:
        state='REVIEW_REQUIRED' if all(x['state'] in ('RELEASED','HOLD_FAILED') for x in lines) else 'UNKNOWN_BEFORE_PAYMENT'
    _finish(conn,code,owner,state,now())
    return result(conn,code)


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

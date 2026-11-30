"""Staff-only communication evidence. Never persist raw headers, bodies, contact data,
signed offers, voucher codes, bearer credentials, or arbitrary upstream error text.
Operational traces are best-effort; the transactional outbox and basket are authoritative.
"""
import hashlib
import interop_log
import json
import re
import time
import uuid
import secrets
from contextvars import ContextVar
from contextlib import contextmanager
from flask import g, has_request_context, jsonify, request, current_app

DDL="""CREATE TABLE IF NOT EXISTS interop_trace(
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, trace_id TEXT NOT NULL, request_id TEXT NOT NULL,
 direction TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL, operation TEXT NOT NULL,
 http_status INTEGER, outcome TEXT NOT NULL, duration_ms INTEGER NOT NULL,
 transaction_ref TEXT, request_summary TEXT NOT NULL, response_summary TEXT NOT NULL,
 occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)"""
PEERS={'hotel','transport','wisata','itinerary'}
STATES={'awaiting_payment','reserved','cancelled','expired','paid','unpaid','refunded','not_assigned','ticket_issued','recorded','confirmed'}
CODES={'NOT_AVAILABLE','HOLD_EXPIRED','HOLD_RELEASED','INVALID_OFFER','INVALID_PAYMENT','PAYMENT_NOT_SUPPORTED','IDEMPOTENCY_CONFLICT','UNAUTHORIZED','INTEROP_NOT_CONFIGURED','OUTCOME_UNKNOWN','NOT_READY','ADDON_NOT_CONFIGURED','INVALID_CURSOR','CONSENT_REQUIRED','VALIDATION_ERROR'}
OPS={'capabilities','offers','hold','status','confirm','release','cancel','events','catalog_events','availability_refresh'}
def install(conn):
    conn.execute(DDL)
    interop_log.install(conn)

def opaque(value):
    return hashlib.sha256(value.encode()).hexdigest()[:24] if isinstance(value,str) and 0<len(value)<=2048 else None

def operation(method,path):
    if path in ('/capabilities','/offers'): return path[1:]
    if path=='/booking-events': return 'events'
    if path=='/catalog-events': return 'catalog_events'
    if path=='/holds' and method=='POST': return 'hold'
    if re.fullmatch(r'/holds/[A-Za-z0-9_-]+(?:/(?:confirm|release|cancel))?',path):
        return path.rsplit('/',1)[1] if path.endswith(('/confirm','/release','/cancel')) else 'status'
    return None

_origin_trace=ContextVar('interop_origin_trace',default=None)

def parse_traceparent(value):
    match=re.fullmatch(r'00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})',value or '')
    if not match or int(match[1],16)==0 or int(match[2],16)==0:return None
    return (match[1],match[3])

@contextmanager
def origin_trace(correlation):
    if correlation and re.fullmatch(r'WIS-[A-Za-z0-9-]{4,52}',correlation):
        trace=hashlib.sha256(('interop-trace-v1:'+correlation).encode()).hexdigest()[:32]
        token=_origin_trace.set((correlation,trace if int(trace,16) else '0'*31+'1','01'))
    else:token=_origin_trace.set(None)
    try:yield
    finally:_origin_trace.reset(token)

def outgoing_trace_headers():
    ctx=_origin_trace.get()
    if ctx: correlation,trace,flags=ctx
    elif has_request_context():
        trace=getattr(g,'interop_w3c_trace',None)
        if not trace:return {}
        flags=getattr(g,'interop_w3c_flags','01')
        correlation=None
    else:return {}
    span=secrets.token_hex(8)
    while not int(span,16):span=secrets.token_hex(8)
    return {'traceparent':f'00-{trace}-{span}-{flags}',**({'X-Correlation-ID':correlation} if correlation else {})}

def begin():
    g.interop_started=time.monotonic()
    g.interop_records=[]
    g.canonical_logs=[]
    parent=request.headers.get('traceparent','')
    parsed=parse_traceparent(parent)
    g.interop_trace_replaced=bool(parent and not parsed)
    if parsed:
        g.interop_w3c_trace,g.interop_w3c_flags=parsed
        g.interop_trace_id=str(uuid.UUID(hex=parsed[0]))
    else:
        candidate=request.headers.get('X-Trace-ID','') if not parent else ''
        try: g.interop_trace_id=str(uuid.UUID(candidate))
        except (ValueError,AttributeError): g.interop_trace_id=str(uuid.uuid4())
        g.interop_w3c_trace=uuid.UUID(g.interop_trace_id).hex
        if not int(g.interop_w3c_trace,16):g.interop_w3c_trace=uuid.uuid4().hex;g.interop_trace_id=str(uuid.UUID(hex=g.interop_w3c_trace))
        g.interop_w3c_flags='01'

def trace_header():
    ctx=_origin_trace.get()
    return str(uuid.UUID(hex=ctx[1])) if ctx else getattr(g,'interop_trace_id',None) if has_request_context() else None

def _numeric(v):
    return v if type(v) is int and 0<=v<=10**12 else None

def _day(v):
    return v if isinstance(v,str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}',v) else None

def _summary(data):
    if not isinstance(data,dict): return {}
    out={}
    for k in ('quantity','totalPrice','remaining','amount','nextCursor','received'):
        v=_numeric(data.get(k))
        if v is not None: out[k]=v
    for k in ('startDate','endDate','visitDate'):
        v=_day(data.get(k))
        if v: out[k]=v
    for k in ('reservationState','paymentState','fulfillmentState'):
        v=data.get(k)
        if isinstance(v,str) and v in STATES: out[k]=v
    for k in ('available','paymentSupported','durableStorage','hasMore'):
        if type(data.get(k)) is bool: out[k]=data[k]
    if isinstance(data.get('code'),str) and data['code'] in CODES: out['code']=data['code']
    for k in ('resourceId','holdId','externalRef'):
        v=opaque(data.get(k))
        if v: out[k+'Ref']=v
    payment=data.get('payment')
    if isinstance(payment,dict):
        ref=opaque(payment.get('reference'))
        if ref: out['paymentRef']=ref
        amount=_numeric(payment.get('amount'))
        if amount is not None: out['paymentAmount']=amount
    offers=data.get('offers')
    if isinstance(offers,list):
        out['offerCount']=len(offers)
        out['availability']=[{k:v for k,v in {'resourceRef':opaque(o.get('resourceId')),'remaining':_numeric(o.get('remaining')),'totalPrice':_numeric(o.get('totalPrice')),'available':o.get('available') if type(o.get('available')) is bool else None}.items() if v is not None} for o in offers[:20] if isinstance(o,dict)]
    events=data.get('events')
    if isinstance(events,list): out['eventCount']=len(events)
    return out

def record(direction,peer,op,status,started,body=None,data=None,outcome=None,transaction=None):
    if not has_request_context() or peer not in PEERS or peer=='wisata' or op not in OPS: return
    records=getattr(g,'interop_records',None)
    if records is None or len(records)>=100: return
    ctx=_origin_trace.get()
    interop_log.record(direction,peer,op,status,started,body,data,trace_header(),ctx[0] if ctx else None)
    ref=opaque(transaction) or opaque((request.view_args or {}).get('code'))
    records.append((trace_header(),g.request_id,direction,peer if direction=='in' else 'wisata','wisata' if direction=='in' else peer,op,status,
        outcome or ('success' if status is not None and 200<=status<300 else 'rejected' if status is not None and 400<=status<500 else 'unavailable'),
        max(0,int((time.monotonic()-started)*1000)),ref,json.dumps(_summary(body),separators=(',',':')),json.dumps(_summary(data),separators=(',',':'))))

def incoming(response,peer,database=None):
    path=re.sub(r'^/api(?:/v1)?/interop','',request.path)
    op=operation(request.method,path)
    if not op or not peer: return
    data=response.get_json(silent=True)
    body=request.get_json(silent=True) if request.method=='POST' else request.args.to_dict()
    tx=(data or {}).get('holdId') if isinstance(data,dict) else None
    if op=='cancel' and 200<=response.status_code<300 and database and isinstance(data,dict):
        try:
            hold_id=path.split('/')[2]
            row=database().execute('SELECT external_ref FROM bookings WHERE code=? AND source=?',(hold_id,'interop:'+peer)).fetchone()
            if row:data={**data,'externalRef':row['external_ref'],'holdId':hold_id}
        except Exception:pass
    record('in',peer,op,response.status_code,getattr(g,'interop_started',time.monotonic()),body,data,transaction=tx)

def flush(connect):
    records=getattr(g,'interop_records',[])
    if not records and not getattr(g,'canonical_logs',[]): return
    conn=None
    try:
        conn=connect()
        conn.executemany("""INSERT INTO interop_trace(trace_id,request_id,direction,source,target,operation,http_status,outcome,duration_ms,transaction_ref,request_summary,response_summary)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",records)
        # Bound operational storage; authoritative transaction journals are not pruned.
        conn.execute('DELETE FROM interop_trace WHERE sequence <= (SELECT COALESCE(MAX(sequence),0)-5000 FROM interop_trace)')
        interop_log.flush(conn)
        conn.commit()
    except Exception:
        if conn:
            try: conn.rollback()
            except Exception: pass
        current_app.logger.warning('Interop trace persistence unavailable')
    finally:
        if conn: conn.close()

def snapshot(conn):
    rows=conn.execute('SELECT * FROM interop_trace ORDER BY sequence DESC LIMIT 100').fetchall()
    traces=[]
    for row in rows:
        d=dict(row)
        for key in ('request_summary','response_summary'): d[key]=json.loads(d[key])
        traces.append(d)
    counts=conn.execute('SELECT outcome,COUNT(*) n FROM interop_trace GROUP BY outcome').fetchall()
    return {'traces':traces,'counts':{r['outcome']:r['n'] for r in counts},'retentionLimit':5000}

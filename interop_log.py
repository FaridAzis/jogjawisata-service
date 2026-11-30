"""Canonical read-only monitor. Only allowlisted evidence; never raw payloads."""
import csv, io, json, re, time, hmac, os, uuid, hashlib
from datetime import datetime, timezone
from flask import request, g, jsonify, Response, has_request_context

FIELDS='log_id correlation_id trace_id event_id transaction_id request_id source target direction operation contract_version http_status business_status latency_ms retry_count error_code before_json after_json receiver_action created_at'.split()
PEERS={'hotel','transport','wisata','itinerary'}
OPS={'capabilities':'CAPABILITIES','offers':'OFFERS','hold':'HOLD','status':'GET_HOLD','confirm':'CONFIRM','release':'RELEASE','cancel':'CANCEL','events':'BOOKING_EVENTS','event_process':'EVENT_PROCESS'}
PREFIX={'hotel':'STY','transport':'TRN','wisata':'WIS','itinerary':'TRP'}
STATES={'orderStatus':{'draft','awaiting_payment','paid','partially_fulfilled','cancelled','pending_confirmation'},'reservationState':{'awaiting_payment','reserved','released','expired','cancelled'},'paymentState':{'unpaid','paid','failed','refunded','partially_refunded','not_applicable'},'settlementState':{'allocated','reversed'},'cancellationState':{'none','requested','done','rejected'},'refundState':{'none','pending','done'},'syncState':{'current','lagging','failed'}}
ERRORS={'NOT_AVAILABLE','HOLD_EXPIRED','HOLD_RELEASED','INVALID_OFFER','INVALID_PAYMENT','PAYMENT_NOT_SUPPORTED','IDEMPOTENCY_CONFLICT','UNAUTHORIZED','INTEROP_NOT_CONFIGURED','OUTCOME_UNKNOWN','NOT_READY','ADDON_NOT_CONFIGURED','INVALID_CURSOR','CONSENT_REQUIRED','VALIDATION_ERROR','CANCEL_NOT_ALLOWED','TRACE_REPLACED'}
DDL="""CREATE TABLE IF NOT EXISTS interop_log (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, correlation_id TEXT, trace_id TEXT, event_id TEXT,
 transaction_id TEXT, request_id TEXT, source TEXT NOT NULL,target TEXT NOT NULL,direction TEXT NOT NULL,
 operation TEXT NOT NULL,contract_version TEXT NOT NULL,http_status INTEGER,business_status TEXT,
 latency_ms INTEGER,retry_count INTEGER NOT NULL,error_code TEXT,before_json TEXT,after_json TEXT,
 receiver_action TEXT,created_at TEXT NOT NULL
)"""
def install(conn):
    conn.execute(DDL)
    conn.execute('CREATE INDEX IF NOT EXISTS interop_log_correlation ON interop_log(correlation_id,seq)')
    conn.execute('CREATE INDEX IF NOT EXISTS interop_log_created ON interop_log(created_at)')
def stamp(at=None):
    return datetime.fromtimestamp(time.time() if at is None else at,timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def cutoff():return stamp(time.time()-90*86400)
def correlation(v):return v if isinstance(v,str) and re.fullmatch(r'(STY|TRN|WIS|TRP)-[A-Za-z0-9-]{4,52}',v) else None
def from_line(v):
    return correlation(v[:-3]) if isinstance(v,str) and re.search(r'-L[1-9]$',v) else None
def safe_summary(data):
    if not isinstance(data,dict):return None
    out={k:data[k] for k,allowed in STATES.items() if isinstance(data.get(k),str) and data[k] in allowed}
    out.update({k:data[k] for k in ('quantity','totalPrice','refundAmount','remaining') if type(data.get(k)) is int and 0<=data[k]<=9007199254740991})
    return out or None
def opaque(v):
    return hashlib.sha256(v.encode()).hexdigest()[:32] if isinstance(v,str) and 0<len(v)<=2048 else None
def record(direction,peer,op,status,started,body=None,data=None,trace=None,origin=None,event_id=None,receiver_action=None):
    if not has_request_context() or peer not in PEERS or peer=='wisata' or op not in OPS:return
    records=getattr(g,'canonical_logs',None)
    if records is None:return
    body=body if isinstance(body,dict) else {};data=data if isinstance(data,dict) else {}
    corr=correlation(origin)
    if direction=='in' and status is not None and 200<=status<300:
        line=from_line(data.get('externalRef'))
        if line and line.startswith(PREFIX[peer]+'-'):corr=line
    tr=trace.replace('-','') if isinstance(trace,str) else None
    tr=tr if tr and re.fullmatch('[0-9a-f]{32}',tr) and int(tr,16) else None
    rid=getattr(g,'request_id',None)
    rid=rid if isinstance(rid,str) and re.fullmatch('[A-Za-z0-9_-]{16,100}',rid) else None
    after=safe_summary(data);before=safe_summary(body)
    err=data.get('code') if isinstance(data.get('code'),str) and data['code'] in ERRORS else None
    if getattr(g,'interop_trace_replaced',False) and direction=='in' and not err:err='TRACE_REPLACED'
    business=next((after[k] for k in ('reservationState','paymentState','syncState') if after and k in after),None)
    version=data.get('contract') if data.get('contract') in ('0.2.0','0.3.0') else '0.3.0' if op in ('cancel','event_process') or data.get('schemaVersion')=='1' else '0.2.0'
    safe_event=event_id if isinstance(event_id,str) and re.fullmatch(re.escape(peer)+r':[0-9]{1,16}',event_id) else None
    records.append((corr,tr,safe_event,opaque(data.get('holdId')),rid,peer if direction=='in' else 'wisata','wisata' if direction=='in' else peer,'inbound' if direction=='in' else 'outbound',OPS[op],version,status if type(status) is int and 100<=status<=599 else None,business,max(0,int((time.monotonic()-started)*1000)),0,err,json.dumps(before) if before else None,json.dumps(after) if after else None,receiver_action,stamp()))
def flush(conn):
    rows=getattr(g,'canonical_logs',[])
    if rows:conn.executemany('INSERT INTO interop_log('+','.join(FIELDS[1:])+') VALUES('+','.join('?' for _ in FIELDS[1:])+')',rows)
    conn.execute('DELETE FROM interop_log WHERE created_at<?',(cutoff(),))
def authorized(token,other_tokens):
    secret=os.getenv('INTEROP_LOG_READ_TOKEN','')
    return len(secret)>=32 and not any(c.isspace() for c in secret) and secret not in other_tokens and hmac.compare_digest(token,secret)
def page(conn,correlation_id=None,after=None,limit=1000):
    if correlation_id is not None and not correlation(correlation_id):raise ValueError('INVALID_FILTER')
    if after is not None and not re.fullmatch(r'[0-9]{20}',after):raise ValueError('INVALID_CURSOR')
    if type(limit) is not int or not 1<=limit<=1000:raise ValueError('INVALID_FILTER')
    cursor=int(after or '0')
    if cursor>9223372036854775807:raise ValueError('INVALID_CURSOR')
    rows=conn.execute('SELECT * FROM interop_log WHERE seq>? AND created_at>=? AND (? IS NULL OR correlation_id=?) ORDER BY seq LIMIT ?',(cursor,cutoff(),correlation_id,correlation_id,limit+1)).fetchall()
    result=[]
    for row in rows[:limit]:
        d=dict(row);d['log_id']=str(d.pop('seq')).zfill(20)
        for k in ('before_json','after_json'):d[k]=json.loads(d[k]) if d[k] else None
        result.append(d)
    return {'logs':result,'nextCursor':result[-1]['log_id'] if result else None,'hasMore':len(rows)>limit}
def csv_text(rows):
    buf=io.StringIO();writer=csv.writer(buf);writer.writerow(FIELDS)
    for row in rows:
        values=[]
        for k in FIELDS:
            v=row[k];v=json.dumps(v,separators=(',',':')) if isinstance(v,dict) else '' if v is None else str(v)
            if v.startswith(('=','+','-','@','\t','\r','\n')):v="'"+v
            values.append(v)
        writer.writerow(values)
    return buf.getvalue()
def respond(conn):
    try:
        limit=request.args.get('limit','1000')
        if not re.fullmatch(r'[0-9]{1,4}',limit):raise ValueError('INVALID_FILTER')
        result=page(conn,request.args.get('correlationId'),request.args.get('after'),int(limit))
    except ValueError as e:return jsonify(code=str(e)),400
    except Exception:return jsonify(code='INTEROP_NOT_CONFIGURED'),503
    if 'text/csv' in request.headers.get('Accept',''):
        response=Response(csv_text(result['logs']),mimetype='text/csv')
        response.headers['X-Next-Cursor']=result['nextCursor'] or ''
        response.headers['X-Has-More']=str(result['hasMore']).lower()
    else:response=jsonify(result)
    response.headers['Cache-Control']='no-store'
    return response

"""Read actual isolated Turso canonical outbox using two temporary loopback reader identities."""
import os, json, re, time, uuid, subprocess, tempfile, urllib.request, urllib.error
from pathlib import Path
from datetime import datetime, date, timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from secrets import token_hex

e={'scope':'Actual Turso canonical event feed through loopback HTTP; not deployed consumer sync or lag acceptance','checks':[],'cleaned':False,'result':'PENDING'}
def check(label, ok):
    e['checks'].append({'label':label,'pass':bool(ok)})
    assert ok,label

approved=os.environ['STAGING_HOST'].strip().lower()
prod=os.environ['PRODUCTION_HOST'].strip().lower()
assert approved=='jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
assert prod=='jogjawisata-db-vercel-icfg-gtbmvi31m4fcel0kxlwmxwcj.aws-us-east-1.turso.io' and approved!=prod
assert os.environ['TURSO_AUTH_TOKEN'].strip()
os.environ['TURSO_DATABASE_URL']='libsql://'+approved
os.environ['TURSO_TRANSPORT']='http'
a,b=token_hex(32),token_hex(32)
os.environ.update(PARTNER_KEYS=f'hotel:{a},transport:{b}',INTEROP_OFFER_SIGNING_KEY=token_hex(32),SECRET_KEY=token_hex(32),ADMIN_PASSWORD='',ADMIN_TOKEN=token_hex(32),BOOKING_EVENT_SCOPE='staging',INTEROP_CANCEL_ENABLED='false',BOOKING_EVENT_CANONICAL_ENABLED='true',BOOKING_EVENT_SYNC_ENABLED='false',ADDON_ENABLED='false',WEBHOOK_URLS='')
import db_turso

def query(sql,params=()):
    c=db_turso.connect()
    try: return c.execute(sql,params).fetchall()
    finally: c.close()

def req(port,path,token=a,body=None,idem=None):
    headers={'Accept':'application/json'}
    if token: headers['Authorization']='Bearer '+token
    if body is not None: headers.update({'Content-Type':'application/json','Idempotency-Key':idem or uuid.uuid4().hex})
    r=urllib.request.Request(f'http://127.0.0.1:{port}'+path,headers=headers,data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(r,timeout=45) as response: return response.status,json.load(response)
    except urllib.error.HTTPError as exc: return exc.code,json.load(exc)

def start(port,env):
    # Retry startup independently; never repeat a reservation mutation.
    for attempt in range(3):
        with tempfile.TemporaryFile(mode='w+t') as log:
            proc=subprocess.Popen([os.sys.executable,'-c',f'import app; app.app.run(host="127.0.0.1",port={port},debug=False,use_reloader=False)'],env=env,stdout=subprocess.DEVNULL,stderr=log)
            try:
                for _ in range(90):
                    if proc.poll() is not None: break
                    try:
                        if req(port,'/api/v1/health',None)[0]==200: return proc
                    except OSError: pass
                    time.sleep(1)
            except BaseException:
                proc.terminate();proc.wait(timeout=10);raise
            proc.terminate();proc.wait(timeout=10)
            log.seek(0)
            e.setdefault('startupErrors',[]).append(re.findall(r'Turso (?:HTTPS request failed: [A-Za-z0-9_]+|SQL error: [A-Z0-9_]+)',log.read()))
        time.sleep(10*(attempt+1))
    raise AssertionError('Remote persistence verification startup unavailable')

P='/api/v1/interop'
reader_h,reader_t=token_hex(32),token_hex(32)
os.environ['BOOKING_EVENT_FEED_KEYS']=f'hotel:{reader_h},transport:{reader_t}'
BASE=1000000000000
ALLOWED={'eventId','sequence','provider','type','schemaVersion','resourceId','visitDate','endDate','quantity','status','previousStatus','previousDate','paymentState','occurredAt'}

def feed(port,token,after,limit):
    status,page=req(port,P+f'/booking-events?after={after}&limit={limit}',token)
    assert status==200
    assert set(page)=={'events','nextCursor','hasMore'}
    assert type(page['hasMore']) is bool
    cursor=after
    for row in page['events']:
        assert set(row)==ALLOWED
        assert row['sequence']>cursor and row['eventId']=='wisata:'+str(row['sequence'])
        assert row['provider']=='wisata' and row['schemaVersion']=='1' and type(row['quantity']) is int and row['quantity']>0
        cursor=row['sequence']
    assert cursor==page['nextCursor']
    assert len(page['events'])<=limit and (not page['hasMore'] or page['events'])
    return page

try:
    prior=json.loads(Path('verified-paid/pm030-wisata-mixed-paid.json').read_text())
    check('verified prior actual Turso transaction batch',prior['result']=='PASS' and prior['cleaned'] and len(prior['checks'])==33 and all(x['pass'] for x in prior['checks']))
    check('dedicated actual Turso durable',db_turso.is_durable())
    fixtures=prior['fixtures']
    check('four exact known synthetic resources',[(x['resourceId'],x['label']) for x in fixtures]==[('66','mixed'),('67','full'),('68','partial'),('69','legacy')])
    ids=[x['resourceId'] for x in fixtures]
    rows=query("SELECT sequence,resource_id,status,previous_status,payment_state FROM canonical_booking_event_outbox WHERE resource_id IN (?,?,?,?) ORDER BY sequence",tuple(ids))
    assert rows
    for item in fixtures:
        events=[(r['status'],r['previous_status'],r['payment_state']) for r in rows if r['resource_id']==item['resourceId']]
        expected=[('awaiting_payment',None,'unpaid')]
        if item['label']=='mixed':
            expected.append(('released','awaiting_payment','unpaid'))
        else:
            state='not_applicable' if item['label']=='legacy' else 'paid'
            refund={'full':'refunded','partial':'partially_refunded','legacy':'not_applicable'}[item['label']]
            expected.extend([('reserved','awaiting_payment',state),('cancelled','reserved',refund)])
        check(item['label']+' canonical persisted transitions',events==expected)
    first=BASE+rows[0]['sequence']-1
    last=BASE+rows[-1]['sequence']
    with tempfile.TemporaryDirectory() as directory:
        fallback=Path(directory)/'forbidden.sqlite'
        env=dict(os.environ,DB_PATH=str(fallback))
        proc=start(8781,env)
        try:
            status,cap=req(8781,P+'/capabilities',a)
            check('canonical feed capability advertised',status==200 and cap.get('bookingEvents') is True and cap.get('contract')=='0.2.0')
            check('transaction token rejected by feed',req(8781,P+'/booking-events?limit=1',a)[0]==401)
            check('anonymous feed rejected',req(8781,P+'/booking-events?limit=1',None)[0]==401)
            for token,label in [(reader_h,'hotel'),(reader_t,'transport')]:
                check(label+' reader cannot transact',req(8781,P+'/capabilities',token)[0]==401)
                cursor=first
                seen=[]
                for _ in range(100):
                    page=feed(8781,token,cursor,3)
                    if page['nextCursor']==cursor: break
                    for event in page['events']:
                        if event['resourceId'] in ids and first<event['sequence']<=last: seen.append(event)
                    cursor=page['nextCursor']
                    if cursor>=last: break
                check(label+' reader receives all exact fixture events', [x['sequence'] for x in seen]==[BASE+r['sequence'] for r in rows])
                check(label+' cursor strictly exclusive and replay stable',feed(8781,token,first,3)==feed(8781,token,first,3))
                check(label+' invalid cursor rejected',req(8781,P+'/booking-events?after=-1',token)[0]==400)
            check('no SQLite fallback',not fallback.exists())
        finally:
            proc.terminate();proc.wait(timeout=10)
    e['result']='PASS'
    e['eventCount']=len(rows)
    e['readerScope']='two independently authenticated local HTTP readers, no deployed receiver inbox or scheduler evidence'
finally:
    Path('pm030-wisata-event-feed.json').write_text(json.dumps(e,indent=2))
    print(json.dumps(e))

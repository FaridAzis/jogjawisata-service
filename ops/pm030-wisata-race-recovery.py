"""Recover one exact unpaid synthetic race fixture, then audit remote persistence.
No new holds, no payment, no cancellation of paid bookings, no production access.
"""
import os, json, re, time, uuid, subprocess, tempfile, urllib.request, urllib.error
from pathlib import Path
from datetime import datetime
from secrets import token_hex

e={'scope':'recovery and persistence audit for remote race 46453451737; not HTTPS acceptance','checks':[],'cleaned':False,'result':'PENDING'}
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
os.environ.update(PARTNER_KEYS=f'hotel:{a},transport:{b}',INTEROP_OFFER_SIGNING_KEY=token_hex(32),SECRET_KEY=token_hex(32),ADMIN_PASSWORD='',ADMIN_TOKEN=token_hex(32),BOOKING_EVENT_SCOPE='staging',INTEROP_CANCEL_ENABLED='false',BOOKING_EVENT_CANONICAL_ENABLED='false',BOOKING_EVENT_SYNC_ENABLED='false',ADDON_ENABLED='false',WEBHOOK_URLS='')
import db_turso

def query(sql,params=()):
    c=db_turso.connect()
    try: return c.execute(sql,params).fetchall()
    finally: c.close()

def req(port,path,token=a,body=None):
    headers={'Accept':'application/json'}
    if token: headers['Authorization']='Bearer '+token
    if body is not None: headers.update({'Content-Type':'application/json','Idempotency-Key':uuid.uuid4().hex})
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

try:
    prior=json.loads(Path('verified-race/pm030-wisata-remote-race.json').read_text())
    check('prior real remote race passed',prior['race']['attempts']==30 and sorted(prior['race']['statuses'])==[201]+[409]*29 and prior['race']['codes'].count('NOT_AVAILABLE')==29 and len(prior['checks'])==3 and all(x['pass'] for x in prior['checks']) and not prior['cleaned'])
    check('actual dedicated Turso durable',db_turso.is_durable())
    # Prior artifact omitted fixture ID. Find exactly one matching synthetic
    # booking in the verified run's UTC execution interval, not a broad cleanup.
    rows=query("""SELECT b.*,d.name AS fixture_name,d.description AS fixture_description,d.daily_quota AS fixture_quota
        FROM bookings b JOIN destinations d ON b.destination_id=d.id
        WHERE b.source='interop:hotel' AND b.external_ref LIKE 'PM030R-%'
          AND d.name LIKE '000 PM030 race synthetic %'
          AND d.description='Isolated PM030 race fixture' AND d.daily_quota=1
          AND b.created_at BETWEEN '2026-11-30T15:46:27' AND '2026-11-30T15:49:39'""")
    check('exactly one matching run fixture',len(rows)==1)
    row=rows[0];tag=row['fixture_name'].removeprefix('000 PM030 race synthetic ')
    check('strict synthetic identity and no payment',bool(re.fullmatch(r'[a-f0-9]{32}',tag)) and bool(re.fullmatch('PM030R-'+tag+r'-[a-f0-9]{8}',row['external_ref'])) and row['qty']==1 and row['user_id'] is None and not row['payment_reference'] and not row['paid_at'] and row['status'] in ('PENDING','EXPIRED','CANCELLED') and (row['name'],row['email'],row['phone']) in [('W2 synthetic','w2@example.test','0000000000'),('','','')])
    ref,code,resource=row['external_ref'],row['code'],row['destination_id']
    assert re.fullmatch(r'WJ-[A-Z0-9]{8}',code)
    check('no other reservations on synthetic fixture',len(query('SELECT code FROM bookings WHERE destination_id=?',(resource,)))==1)
    e['fixture']={'resourceId':str(resource),'stateBefore':row['status']}
    # Recovery only: same unpaid release/scrub semantics as interop_release.
    # Explicitly scoped to exact id, code, source, reference and no payment.
    # Do not depend on application cold start to free a known test reservation.
    conn=db_turso.connect()
    try:
        conn.execute("""UPDATE bookings SET status=CASE WHEN status='PENDING' THEN 'CANCELLED' ELSE status END,
          name='',email='',phone='',expires_at=NULL,updated_at=?
          WHERE id=? AND code=? AND destination_id=? AND source='interop:hotel' AND external_ref=?
          AND status IN ('PENDING','EXPIRED','CANCELLED') AND payment_reference IS NULL AND paid_at IS NULL
          AND user_id IS NULL AND qty=1""",(datetime.now().isoformat(timespec='seconds'),row['id'],code,resource,ref))
        conn.commit()
    finally: conn.close()
    result=query('SELECT status,name,email,phone,payment_reference,paid_at FROM bookings WHERE id=? AND code=?',(row['id'],code))
    check('exact synthetic unpaid fixture released or expired and scrubbed',len(result)==1 and result[0]['status'] in ('CANCELLED','EXPIRED') and all(result[0][k]=='' for k in ('name','email','phone')) and not result[0]['payment_reference'] and not result[0]['paid_at'])
    check('stock restored in authoritative database',query("""SELECT daily_quota-(SELECT COALESCE(SUM(qty),0) FROM bookings WHERE destination_id=d.id AND visit_date=? AND (status='PAID' OR (status='PENDING' AND expires_at>?))) n FROM destinations d WHERE id=?""",(row['visit_date'],datetime.now().isoformat(timespec='seconds'),resource))[0]['n']==1)
    e['cleaned']=True
    e['cleanupMethod']='scoped database recovery; not API release proof'
    with tempfile.TemporaryDirectory() as directory:
        fallback=Path(directory)/'forbidden.sqlite'
        env=dict(os.environ,DB_PATH=str(fallback))
        proc=start(8781,env)
        try:
            s,r=req(8781,'/api/v1/interop/holds/'+code)
            check('new process reads persisted terminal hold',s==200 and r.get('holdId')==code and r.get('reservationState') in ('cancelled','expired'))
            check('another partner cannot read hold',req(8781,'/api/v1/interop/holds/'+code,b)[0]==404)
            check('no local fallback file',not fallback.exists())
        finally:
            proc.terminate();proc.wait(timeout=10)
    e['result']='PASS'
finally:
    Path('pm030-wisata-race-recovery.json').write_text(json.dumps(e,indent=2))
    print(json.dumps(e))

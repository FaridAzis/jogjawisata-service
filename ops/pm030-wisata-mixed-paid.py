"""Dedicated Turso: mixed direct/partner race and simulated refund on exact synthetic fixtures."""
import os, json, re, time, uuid, subprocess, tempfile, urllib.request, urllib.error
from pathlib import Path
from datetime import datetime, date, timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from secrets import token_hex

e={'scope':'Mixed race and simulated payment/refund via loopback HTTP with actual Turso; not HTTPS acceptance','checks':[],'cleaned':False,'result':'PENDING'}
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
os.environ.update(PARTNER_KEYS=f'hotel:{a},transport:{b}',INTEROP_OFFER_SIGNING_KEY=token_hex(32),SECRET_KEY=token_hex(32),ADMIN_PASSWORD='',ADMIN_TOKEN=token_hex(32),BOOKING_EVENT_SCOPE='staging',INTEROP_CANCEL_ENABLED='true',BOOKING_EVENT_CANONICAL_ENABLED='false',BOOKING_EVENT_SYNC_ENABLED='false',ADDON_ENABLED='false',WEBHOOK_URLS='')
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
port=8781
tag=uuid.uuid4().hex
email='pm030-mixed-'+tag+'@example.test'
guest='PM030 Synthetic'
fixtures=[]
user=None
proc=None

def execute(sql,params):
    c=db_turso.connect()
    try:
        c.execute(sql,params)
        c.commit()
    finally: c.close()

def fixture(label,days):
    name='000 PM030 batch '+tag+' '+label
    execute('INSERT INTO destinations(region,name,description,price_label,price,price_max,price_weekend,daily_quota) VALUES(?,?,?,?,?,?,?,?)',
            ('kabupaten-sleman',name,'Isolated PM030 batch fixture','simulated',10000,10000,10000,1))
    rows=query('SELECT id FROM destinations WHERE name=? AND description=?',(name,'Isolated PM030 batch fixture'))
    assert len(rows)==1
    item={'resource':rows[0][0],'day':(date.today()+timedelta(days=days)).isoformat(),'ref':'PM030B-'+tag+'-'+label,'label':label,'refundRef':'REF-'+uuid.uuid4().hex,'cancelKey':uuid.uuid4().hex,'releaseKey':uuid.uuid4().hex}
    fixtures.append(item)
    e.setdefault('fixtures',[]).append({'resourceId':str(item['resource']),'label':label,'day':item['day']})
    return item

def rows(item):
    result=query('SELECT * FROM bookings WHERE destination_id=? AND visit_date=?',(item['resource'],item['day']))
    assert all((r['source']=='interop:hotel' and r['external_ref']==item['ref'] and r['user_id'] is None) or
               (r['source']=='web' and r['email']==email and r['name']==guest and r['user_id'] is not None)
               for r in result),'Unexpected unrelated booking: stop'
    return result

def offer(item):
    from urllib.parse import urlencode
    status,body=req(port,P+'/offers?'+urlencode({'startDate':item['day'],'regionId':'diy:kabupaten-sleman','limit':100,'quantity':1}))
    assert status==200
    return next((o for o in body['offers'] if o['resourceId']==str(item['resource'])),None)

def make_hold(item,o,idem):
    return req(port,P+'/holds',a,{'offerId':o['offerId'],'externalRef':item['ref'],'quantity':1,'consent':True,
               'customer':{'name':guest,'email':email}},idem)

def refund_body(item):
    return {'reason':'customer_request','refund':{'method':'simulated','reference':item['refundRef']}}

def cleanup(item):
    for r in rows(item):
        code=r['code']
        assert re.fullmatch(r'WJ-[A-Z0-9]{8}',code)
        if r['status']=='PENDING':
            if r['source']=='web':
                assert user
                status,_=req(port,'/api/v1/bookings/'+code+'/cancel',user,{})
            else:
                status,_=req(port,P+'/holds/'+code+'/release',a,{},item['releaseKey'])
            assert status==200
        elif r['status']=='PAID':
            # Only this script's exact synthetic partner booking. Never directly
            # edit a paid row: normal cancellation must persist its journal.
            assert r['source']=='interop:hotel' and r['external_ref']==item['ref']
            status,_=req(port,P+'/holds/'+code+'/cancel',a,refund_body(item),item['cancelKey'])
            assert status==200
    assert all(r['status'] in ('CANCELLED','REFUNDED','EXPIRED') for r in rows(item))
    assert query("""SELECT daily_quota-(SELECT COALESCE(SUM(qty),0) FROM bookings WHERE destination_id=d.id AND visit_date=? AND (status='PAID' OR (status='PENDING' AND expires_at>?))) n FROM destinations d WHERE id=?""",
                 (item['day'],datetime.now().isoformat(timespec='seconds'),item['resource']))[0]['n']==1

try:
    prior=json.loads(Path('verified-recovery/pm030-wisata-race-recovery.json').read_text())
    check('prior 30-way race recovery evidence',prior['result']=='PASS' and prior['cleaned'] and len(prior['checks'])==10 and all(x['pass'] for x in prior['checks']))
    check('dedicated actual Turso is durable',db_turso.is_durable())
    with tempfile.TemporaryDirectory() as directory:
        fallback=Path(directory)/'forbidden.sqlite'
        env=dict(os.environ,DB_PATH=str(fallback))
        proc=start(port,env)
        try:
            status,cap=req(port,P+'/capabilities')
            check('isolated payment and cancel capabilities',status==200 and cap.get('durableStorage') is True and cap.get('paymentSupported') is True and cap.get('cancelSupported') is True)
            status,r=req(port,'/api/v1/auth/register',None,{'name':guest,'email':email,'password':token_hex(24)})
            assert status==201
            user=r['token']
            m=fixture('mixed',45)
            o=offer(m);assert o and o['remaining']==1
            barrier=Barrier(2,timeout=10)
            def attempt(is_direct):
                barrier.wait()
                if is_direct:
                    return req(port,'/api/v1/bookings',user,{'destination_id':m['resource'],'visit_date':m['day'],'qty':1,'name':guest,'email':email})
                return make_hold(m,o,uuid.uuid4().hex)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(attempt,(True,False)))
            e['mixedStatuses']=[x[0] for x in results]
            check('direct and partner share the last ticket',sorted(e['mixedStatuses'])==[201,409])
            check('exactly one persisted pending booking',len(rows(m))==1 and rows(m)[0]['status']=='PENDING')
            check('no offer after mixed race',offer(m) is None)
            cleanup(m)
            check('mixed stock restored',offer(m)['remaining']==1)
            for label,days,pct in [('full',10,100),('partial',2,50),('legacy',10,0)]:
                f=fixture(label,days)
                o=offer(f);assert o and o['remaining']==1
                status,h=make_hold(f,o,uuid.uuid4().hex);assert status==201
                hid=h['holdId'];path=P+'/holds/'+hid
                assert re.fullmatch(r'WJ-[A-Z0-9]{8}',hid)
                if label=='legacy':
                    pay={}
                else:
                    pay={'payment':{'method':'simulated','reference':'PAY-'+uuid.uuid4().hex,'amount':h['totalPrice']}}
                    bad={'payment':{**pay['payment'],'amount':h['totalPrice']-1}}
                    status,r=req(port,path+'/confirm',a,bad)
                    check(label+' rejects incorrect amount',status==400 and r.get('code')=='INVALID_PAYMENT')
                idem=uuid.uuid4().hex
                status,paid=req(port,path+'/confirm',a,pay,idem)
                check(label+' confirm reserved',status==200 and paid.get('reservationState')=='reserved' and paid.get('paymentState')==('not_applicable' if label=='legacy' else 'paid'))
                if label!='legacy':
                    check(label+' receipt matches amount and reference',paid.get('payment',{}).get('amount')==h['totalPrice'] and paid['payment']['reference']==pay['payment']['reference'])
                status,replay=req(port,path+'/confirm',a,pay,idem)
                check(label+' confirm replay unchanged',status==200 and replay==paid)
                status,r=req(port,path+'/cancel',a,refund_body(f),f['cancelKey'])
                expected={'reservationState':'cancelled','paymentState':('not_applicable' if label=='legacy' else 'refunded' if pct==100 else 'partially_refunded'),'refundAmount':h['totalPrice']*pct//100}
                check(label+' policy refund matches',status==200 and r==expected)
                check(label+' cancel replay unchanged',req(port,path+'/cancel',a,refund_body(f),f['cancelKey'])==(200,expected))
                status,r=req(port,path)
                check(label+' GET reconciles refund',status==200 and all(r.get(k)==v for k,v in expected.items()))
                journal=query('SELECT refund_amount,payment_state FROM interop_cancellations WHERE hold_id=?',(hid,))
                check(label+' exactly one refund journal',len(journal)==1 and journal[0]['refund_amount']==expected['refundAmount'] and journal[0]['payment_state']==expected['paymentState'])
                cleanup(f)
                check(label+' quota restored',offer(f)['remaining']==1)
            check('no local fallback',not fallback.exists())
            e['result']='PASS'
        finally:
            try:
                for item in fixtures: cleanup(item)
                e['cleaned']=True
            finally:
                proc.terminate();proc.wait(timeout=10);proc=None
finally:
    Path('pm030-wisata-mixed-paid.json').write_text(json.dumps(e,indent=2))
    print(json.dumps(e))

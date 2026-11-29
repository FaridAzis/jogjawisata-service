"""Disposable remote-storage acceptance for locked checkout. No production or live provider calls."""
import os
import sys
import tempfile
import subprocess
from pathlib import Path
from datetime import date, timedelta
from secrets import token_hex

APPROVED='jogjawisata-interop-staging-prophetic-leo-tp5sp7.aws-ap-southeast-1.turso.io'
PROD='jogjawisata-db-vercel-icfg-gtbmvi31m4fcel0kxlwmxwcj.aws-us-east-1.turso.io'

def guard():
    assert os.environ.get('STAGING_HOST','').strip().lower()==APPROVED
    assert os.environ.get('PRODUCTION_HOST','').strip().lower()==PROD
    assert APPROVED!=PROD and os.environ.get('TURSO_AUTH_TOKEN','').strip()
    assert not os.environ.get('VERCEL')
    os.environ['TURSO_DATABASE_URL']='libsql://'+APPROVED
    os.environ['TURSO_TRANSPORT']='http'
    os.environ['ADMIN_PASSWORD']=''
    os.environ['ADMIN_TOKEN']=token_hex(32)
    os.environ['SECRET_KEY']=token_hex(32)
    os.environ['INTEROP_OFFER_SIGNING_KEY']=token_hex(32)
    os.environ['PARTNER_KEYS']='hotel:'+token_hex(32)+',transport:'+token_hex(32)
    os.environ.update(ADDON_ENABLED='true',ADDON_HOTEL_URL='https://hotel.invalid',
        ADDON_TRANSPORT_URL='https://trans.invalid',ADDON_HOTEL_TOKEN=token_hex(32),
        ADDON_TRANSPORT_TOKEN=token_hex(32))

def run():
    guard()
    with tempfile.TemporaryDirectory() as tmp:
        fallback=Path(tmp)/'forbidden.sqlite'
        os.environ['DB_PATH']=str(fallback)
        import app as wisata
        import db_turso
        import addons
        from test_addons import Fake
        assert db_turso.is_durable() and not fallback.exists()
        client=wisata.app.test_client()
        account=client.post('/api/v1/auth/register',json={'name':'Synthetic QA','email':'qa-'+token_hex(12)+'@example.test','password':'Synthetic-'+token_hex(16)})
        assert account.status_code in (200,201)
        auth={'Authorization':'Bearer '+account.json['token']}
        db=db_turso.connect(str(fallback))
        try:
            dest=db.execute("SELECT id FROM destinations WHERE region='kabupaten-sleman' ORDER BY id LIMIT 1").fetchone()[0]
        finally:
            db.close()
        def booking():
            for offset in range(75,95):
                day=(date.today()+timedelta(days=offset)).isoformat()
                r=client.post('/api/v1/bookings',json={'destination_id':dest,'visit_date':day,'qty':1},headers=auth)
                if r.status_code==201:
                    return r.json['code']
                assert r.status_code==409, 'Synthetic booking rejected'
            raise AssertionError('No disposable staging inventory available')
        def checkout(code,fake):
            addons._http=fake.http
            return client.post('/api/v1/bookings/'+code+'/checkout',headers=auth,json={
                'payment':{'method':'qris'},'consent':True,'customer':{'phone':'081234567890'},
                'addons':[{'provider':p,'offerId':'off-'+p,'expectedTotalPrice':fake.price[p]} for p in ('hotel','transport')]})
        good=booking()
        fake=Fake()
        r=checkout(good,fake)
        assert r.status_code==200 and r.json['status']=='CONFIRMED', 'Paid basket did not confirm'
        assert r.json['order']['allocatedTotal']==r.json['order']['totalPrice']
        count=len(fake.calls)
        replay=checkout(good,fake)
        assert replay.status_code==200 and replay.json['status']=='CONFIRMED'
        assert len(fake.calls)==count
        print('PASS remote Turso atomic checkout, allocation and replay (provider fixtures)')
        partial=booking()
        fake=Fake()
        fake.confirm_fail['transport']=(409,'HOLD_EXPIRED')
        r=checkout(partial,fake)
        assert r.status_code==200 and r.json['status']=='PARTIAL'
        failed=next(x for x in r.json['addons'] if x['provider']=='transport')
        fake.holds[failed['holdId']]['reservationState']='expired'
        r=client.post('/api/v1/bookings/'+partial+'/addons/reconcile',headers=auth)
        assert r.status_code==200 and next(x for x in r.json['addons'] if x['provider']=='transport')['refundEligible']
        body={'itemIds':[failed['itemId']],'consent':True}
        r=client.post('/api/v1/bookings/'+partial+'/addons/refund',headers=auth,json=body)
        assert r.status_code==200 and r.json['order']['refundedTotal']==fake.price['transport']
        o=r.json['order']
        assert o['totalPrice']==o['allocatedTotal']+o['pendingAllocation']+o['refundedTotal']
        count=len(fake.calls)
        r=client.post('/api/v1/bookings/'+partial+'/addons/refund',headers=auth,json=body)
        assert r.status_code==200 and len(fake.calls)==count
        print('PASS remote Turso partial refund accounting and replay (provider fixtures)')
        # New interpreter, independent database session. Only synthetic codes are passed.
        # Database credentials stay in the runner environment, never in the command line or logs.
        child_env=dict(os.environ,QA_GOOD=good,QA_PARTIAL=partial)
        child=subprocess.run([sys.executable,'-c',"""
import os
import app
import db_turso
import basket_checkout
assert db_turso.is_durable()
conn=db_turso.connect(os.environ['DB_PATH'])
try:
    good=basket_checkout.result(conn,os.environ['QA_GOOD'])
    partial=basket_checkout.result(conn,os.environ['QA_PARTIAL'])
    assert good['status']=='CONFIRMED'
    assert all(i['voucher'] for i in good['addons'])
    assert partial['status']=='PARTIAL'
    assert partial['order']['refundedTotal']==300000
    assert len(basket_checkout.refunds(conn,os.environ['QA_PARTIAL']))==1
    assert conn.execute('SELECT COUNT(*) FROM interop_trace WHERE operation=?',('confirm',)).fetchone()[0]>0
    assert conn.execute('SELECT COUNT(*) FROM booking_event_outbox WHERE status=?',('PAID',)).fetchone()[0]>0
finally:
    conn.close()
"""],env=child_env,capture_output=True,timeout=180)
        assert child.returncode==0, 'Independent restart persistence failed'
        assert not fallback.exists(), 'Local database fallback detected'
        print('PASS independent process reads persisted vouchers, refunds, event journal and traces; no SQLite fallback')
        print('PASS locked checkout remote-storage acceptance; synthetic staging records retained; not HTTPS or live partner acceptance')

if __name__=='__main__':
    run()

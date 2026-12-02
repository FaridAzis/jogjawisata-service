"""Exercise the real Stay and Trans Worker HTTP APIs from the actual Wisata origin.
Only exact loopback addresses and disposable local credentials/databases are allowed.
No live provider data, no production writes, no fake provider responses.
"""
import os
import sqlite3
import sys
from datetime import date,timedelta,datetime,timezone
from secrets import token_hex

assert not os.environ.get('VERCEL') and not os.environ.get('TURSO_DATABASE_URL') and not os.environ.get('TURSO_AUTH_TOKEN')
assert os.path.isabs(os.environ['DB_PATH'])
token=os.environ['QA_TOKEN']
event=os.environ['QA_EVENT']
reader=os.environ['QA_EVENT_WISATA_READER']
transport_event=os.environ['QA_EVENT_WISATA_TRANSPORT']
assert len({reader,event,transport_event})==3
os.environ.update(SECRET_KEY=token_hex(32),ADMIN_PASSWORD='',ADMIN_TOKEN=token_hex(32),
    ADDON_ENABLED='true',ADDON_ALLOW_LOCAL='1',ADDON_HOTEL_URL='http://127.0.0.1:8781',
    ADDON_TRANSPORT_URL='http://127.0.0.1:8782',ADDON_HOTEL_TOKEN=token,ADDON_TRANSPORT_TOKEN=token,
    BOOKING_EVENT_SCOPE='staging',BOOKING_EVENT_HOTEL_TOKEN=event,BOOKING_EVENT_TRANSPORT_TOKEN=transport_event,
    BOOKING_EVENT_CANONICAL_ENABLED='true',
    BOOKING_EVENT_FEED_KEYS='hotel:'+reader)
import app as wisata
import addons
import booking_events
import basket_checkout

def verify_e1(c, auth, dest):
    # E1 rehearsal: two distinct lines per peer on the same primary ticket.
    # Disposable local state only: this cannot satisfy the real staging gate.
    four_day=(date.today()+timedelta(days=85)).isoformat()
    ticket4=c.post('/api/v1/bookings',json={'destination_id':dest,'visit_date':four_day,'qty':1},headers=auth)
    assert ticket4.status_code==201
    base4='/api/v1/bookings/'+ticket4.json['code']
    picks4=[]
    for peer in ('hotel','transport'):
        offers4=c.get(base4+'/addon-offers?provider='+peer,headers=auth).json['offers']
        selected=[]
        for offer4 in offers4:
            if offer4['remaining']>=1 and offer4['resourceId'] not in [x['resourceId'] for x in selected]:
                selected.append(offer4)
            if len(selected)==2: break
        assert len(selected)==2,peer+' requires two independent fixture resources'
        picks4.extend((peer,o) for o in selected)
    payload4={'payment':{'method':'qris'},'consent':True,'customer':{'phone':'081234567890'},
        'addons':[{'provider':p,'offerId':o['offerId'],'expectedTotalPrice':o['totalPrice']} for p,o in picks4]}
    result4=c.post(base4+'/checkout',json=payload4,headers=auth)
    data4=result4.json or {}
    assert result4.status_code==200 and data4.get('status')=='CONFIRMED', ('four-line checkout',result4.status_code,data4.get('status'))
    order4=data4['order']; lines4=data4['addons']
    assert len(lines4)==4 and all(sum(i['provider']==p for i in lines4)==2 for p in ('hotel','transport'))
    assert order4['paymentState']=='paid' and order4['allocatedTotal']==order4['totalPrice']==ticket4.json['total']+sum(o['totalPrice'] for _,o in picks4)
    assert order4['pendingAllocation']==0 and order4['paymentReference']
    for item in lines4:
        assert item['paymentState']=='paid' and item['voucher']['code']
        persisted=addons._call(item['provider'],'GET','/holds/'+item['holdId'])
        receipt=persisted['payment']
        assert persisted['reservationState']=='reserved' and persisted['paymentState']=='paid'
        assert receipt['reference']==order4['paymentReference'] and receipt['method']=='simulated'
        assert receipt['amount']==item['totalPrice']
    def stock4():
        for peer,selected in picks4:
            fresh=c.get(base4+'/addon-offers?provider='+peer,headers=auth).json['offers']
            item=next((o for o in fresh if o['resourceId']==selected['resourceId']),None)
            assert (item['remaining'] if item else 0)==selected['remaining']-1
    stock4()
    replay4=c.post(base4+'/checkout',json=payload4,headers=auth)
    assert replay4.status_code==200 and replay4.json['addons']==lines4
    assert replay4.json['order']['paymentReference']==order4['paymentReference']
    stock4()
    print('PASS E1 LOCAL WIS: primary ticket + two hotel + two transport lines; exact receipt allocation, stock, replay')

def run():
    # Only override the event origin map in this isolated test interpreter.
    booking_events._ORIGINS['staging']={'hotel':'http://127.0.0.1:8781','transport':'http://127.0.0.1:8782'}
    assert addons.check_ready('transport') is True
    assert addons.check_ready('hotel') is True
    print('PASS both actual providers advertise simulated paid confirmation')
    c=wisata.app.test_client()
    a=c.post('/api/v1/auth/register',json={'name':'Synthetic QA','email':'qa-'+token_hex(8)+'@example.test','password':'Synthetic-'+token_hex(12)})
    assert a.status_code in (200,201)
    auth={'Authorization':'Bearer '+a.json['token']}
    day=(date.today()+timedelta(days=45)).isoformat()
    with sqlite3.connect(wisata.DB) as db:
        db.row_factory=sqlite3.Row
        dest=db.execute("SELECT id FROM destinations WHERE region='kabupaten-sleman' ORDER BY id LIMIT 1").fetchone()['id']
    if '--e1-only' in sys.argv:
        verify_e1(c, auth, dest)
        return
    ticket=c.post('/api/v1/bookings',json={'destination_id':dest,'visit_date':day,'qty':1},headers=auth)
    assert ticket.status_code==201
    code=ticket.json['code']
    base=f'/api/v1/bookings/{code}'
    hotel=c.get(base+'/addon-offers?provider=hotel',headers=auth).json
    assert hotel['available'] and hotel['offers'], 'Actual hotel offers unavailable'
    room=hotel['offers'][0]
    assert room['locationVerified']
    before=c.get(base+'/addon-offers?provider=transport',headers=auth).json
    assert before['available'] and before['offers'], 'Actual transport offers unavailable'
    offer=before['offers'][0]
    assert not offer['locationVerified'], 'Unknown region must not be advertised as verified'
    payload={'payment':{'method':'qris'},'consent':True,'customer':{'phone':'081234567890'},
        'addons':[{'provider':'hotel','offerId':room['offerId'],'expectedTotalPrice':room['totalPrice']},{'provider':'transport','offerId':offer['offerId'],'expectedTotalPrice':offer['totalPrice']}]}
    result=c.post(base+'/checkout',json=payload,headers=auth)
    # Only safe diagnostic states, never contact or token values.
    data=result.json or {}
    print('Actual checkout status:',result.status_code,data.get('status'),[(i.get('provider'),i.get('state'),i.get('paymentState'),i.get('errorCode')) for i in data.get('addons',[])])
    assert result.status_code==200 and data.get('status')=='CONFIRMED', 'Actual three-service paid confirmation not verified'
    lines={item['provider']:item for item in result.json['addons']}
    assert set(lines)=={'hotel','transport'}
    order=result.json['order']
    assert order['allocatedTotal']==order['totalPrice']==ticket.json['total']+room['totalPrice']+offer['totalPrice']
    assert order['pendingAllocation']==0
    receipts={}
    for peer,selected in [('hotel',room),('transport',offer)]:
        item=lines[peer]
        assert item['paymentState']=='paid' and item['voucher']['code']
        persisted=addons._call(peer,'GET','/holds/'+item['holdId'])
        receipt=persisted.get('payment')
        assert isinstance(receipt,dict) and set(receipt)=={'method','reference','amount','paidAt'}, (peer,'payment schema mismatch')
        assert {k:receipt[k] for k in ('method','reference','amount')}=={'method':'simulated','reference':order['paymentReference'],'amount':selected['totalPrice']}
        assert isinstance(receipt['paidAt'],str) and receipt['paidAt'].endswith('Z')
        assert datetime.fromisoformat(receipt['paidAt'].replace('Z','+00:00')).utcoffset()==timedelta(0)
        receipts[peer]=receipt
        assert persisted['reservationState']=='reserved' and persisted['paymentState']=='paid'
    def assert_stock():
        for peer,selected in [('hotel',room),('transport',offer)]:
            after=c.get(base+'/addon-offers?provider='+peer,headers=auth).json
            fresh=next((o for o in after['offers'] if o['resourceId']==selected['resourceId']),None)
            assert (fresh['remaining'] if fresh else 0)==selected['remaining']-1, peer+' stock must decrease exactly once'
    assert_stock()
    replay=c.post(base+'/checkout',json=payload,headers=auth)
    assert replay.status_code==200 and replay.json['addons']==result.json['addons']
    assert replay.json['order']['paymentReference']==order['paymentReference']
    for peer,item in lines.items():
        assert addons._call(peer,'GET','/holds/'+item['holdId'])['payment']==receipts[peer], (peer,'receipt changed after replay')
    assert_stock()
    print('PASS actual three-service origin checkout, common payment reference, exact allocation, both vouchers, stock and replay')
    # Contract 0.2 release cannot undo a confirmed paid reservation.
    for peer,item in lines.items():
        try:
            addons._call(peer,'POST','/holds/'+item['holdId']+'/release',key='qa-release-'+token_hex(16))
        except addons.Rejected as exc:
            assert exc.status==409 and exc.code=='ALREADY_CONFIRMED', (peer,exc.status,exc.code)
        else:
            raise AssertionError(peer+' accepted release of a confirmed hold')
        persisted=addons._call(peer,'GET','/holds/'+item['holdId'])
        assert persisted['reservationState']=='reserved' and persisted['paymentState']=='paid'
        assert persisted['payment']==receipts[peer], (peer,'receipt changed after rejected release')
    for route,body in [('/cancel',{}),('/refund',{}),('/addons/refund',{'itemIds':[lines['hotel']['itemId']],'consent':True})]:
        denied=c.post(base+route,json=body,headers=auth)
        assert denied.status_code==409, (route,denied.status_code)
    assert_stock()
    unchanged=c.get(base+'/addons',headers=auth).json
    assert unchanged['order']['refundedTotal']==0 and unchanged['addons']==result.json['addons']
    print('PASS confirmed release and refund bypass rejected, no stock restoration or ledger changes')

    # A distinct disposable booking with a deliberately stale expected price must
    # compensate its actual unpaid hold, not charge or restore inventory twice.
    other_day=(date.today()+timedelta(days=55)).isoformat()
    for peer in ('hotel','transport'):
        other=c.post('/api/v1/bookings',json={'destination_id':dest,'visit_date':other_day,'qty':1},headers=auth)
        assert other.status_code==201
        other_base='/api/v1/bookings/'+other.json['code']
        available=c.get(other_base+'/addon-offers?provider='+peer,headers=auth).json
        selected=available['offers'][0]
        wrong={'payment':{'method':'qris'},'consent':True,'customer':{'phone':'081234567890'},
               'addons':[{'provider':peer,'offerId':selected['offerId'],'expectedTotalPrice':selected['totalPrice']+1}]}
        aborted=c.post(other_base+'/checkout',json=wrong,headers=auth)
        assert aborted.status_code==409 and aborted.json['status']=='REVIEW_REQUIRED', (peer,aborted.status_code,aborted.json.get('status'))
        line=aborted.json['addons'][0]
        assert line['state']=='RELEASED' and aborted.json['order']['paymentState']=='unpaid'
        held=addons._call(peer,'GET','/holds/'+line['holdId'])
        assert held['reservationState'] in ('cancelled','expired') and held['paymentState']=='unpaid'
        def restored():
            offers=c.get(other_base+'/addon-offers?provider='+peer,headers=auth).json['offers']
            fresh=next(o for o in offers if o['resourceId']==selected['resourceId'])
            assert fresh['remaining']==selected['remaining'], peer+' stock compensation must be exact'
        restored()
        retry=c.post(other_base+'/checkout',json=wrong,headers=auth)
        assert retry.status_code==409 and retry.json['addons']==aborted.json['addons']
        restored()
        assert c.post(other_base+'/cancel',headers=auth).status_code==200
    print('PASS actual unpaid hold compensation, authoritative read, no charge and replay preserves stock')

    import json
    with sqlite3.connect(wisata.DB) as db:
        db.row_factory=sqlite3.Row
        for peer in ('hotel','transport'):
            synced=booking_events.sync_peer(db,peer)
            assert synced['status']=='ok' and synced['received']>0
            assert booking_events.revisions(db)[peer]>0
            assert booking_events.sync_peer(db,peer)['received']==0
            events=[json.loads(row[0]) for row in db.execute('SELECT payload FROM booking_event_inbox WHERE provider=? ORDER BY sequence',(peer,))]
            assert events and all(e['schemaVersion']=='1' and e['sequence']>=1000000000000 for e in events), peer
            assert {'awaiting_payment','reserved','released'} <= {e['status'] for e in events}, peer
            assert any(e['status']=='reserved' and e['paymentState']=='paid' for e in events), peer
            print('PASS canonical v1 hold, release and paid events from '+peer+' -> Wisata')
    # Exercise a real staff stock change on the disposable Transport instance.
    # Restore the original stock before other origin checkout scenarios.
    import urllib.request
    import json
    origin='http://127.0.0.1:8782'
    def staff_call(path,body=None,cookie=None):
        headers={'Origin':origin,'Content-Type':'application/json'}
        if cookie: headers['Cookie']=cookie
        req=urllib.request.Request(origin+path,data=json.dumps(body).encode() if body is not None else None,headers=headers)
        with urllib.request.build_opener(booking_events._NoRedirect()).open(req,timeout=10) as response:
            return json.loads(response.read()),response.headers
    password=os.environ['QA_EVENT_STAFF_PASSWORD']
    assert password.startswith('local-event-fixture-')
    _,headers=staff_call('/api/v1/staff/login',{'username':'admin','password':password})
    cookie=headers['Set-Cookie'].split(';',1)[0]
    inventory,_=staff_call('/api/v1/staff/inventory?startDate='+day+'&endDate='+day,cookie=cookie)
    vehicle=next(v for v in inventory['vehicles'] if v['id']==offer['resourceId'])
    assert vehicle['stock']<999
    os.environ['CATALOG_EVENT_SYNC_ENABLED']='true'
    with sqlite3.connect(wisata.DB) as db:
        db.row_factory=sqlite3.Row
        booking_before=booking_events.revisions(db)
        for _ in range(100):
            page=booking_events.sync_catalog_peer(db,'hotel')
            assert page['status']=='ok'
            if not page['hasMore']: break
        else: raise AssertionError('Hotel catalogue exceeds bounded test pages')
        assert booking_events.catalog_revisions(db)['hotel']>0
        assert booking_events.sync_catalog_peer(db,'hotel')['received']==0
        assert booking_events.catalog_revisions(db)['transport']==0
        path='/api/v1/staff/inventory/'+vehicle['id']
        try:
            changed,_=staff_call(path,{'stock':vehicle['stock']+1},cookie)
            assert changed['stock']==vehicle['stock']+1
            synced=booking_events.sync_catalog_peer(db,'transport')
            assert synced['status']=='ok' and synced['received']>0
            assert booking_events.sync_catalog_peer(db,'transport')['received']==0
            fresh=c.get(base+'/addon-offers?provider=transport',headers=auth).json
            assert fresh['catalogRevision']==booking_events.catalog_revisions(db)['transport']
            assert next(o for o in fresh['offers'] if o['resourceId']==vehicle['id'])['remaining']==vehicle['unitsAvailable']+1
            assert booking_events.revisions(db)==booking_before
        finally:
            staff_call(path,{'stock':vehicle['stock']},cookie)
        assert booking_events.sync_catalog_peer(db,'transport')['received']==1
    assert_stock()
    print('PASS actual Hotel catalogue and Transport staff stock invalidations -> Wisata scoped inbox and authoritative offers')
    assert c.get('/api/v1/interop/booking-events',headers={'Authorization':'Bearer '+event}).status_code==401
    feed=c.get('/api/v1/interop/booking-events',headers={'Authorization':'Bearer '+reader})
    assert feed.status_code==200 and any(e['status']=='reserved' and e['paymentState']=='paid' and e['resourceId']==str(dest) for e in feed.json['events'])
    assert all(e['schemaVersion']=='1' for e in feed.json['events'])
    print('PASS actual Hotel and Transport HTTP event feeds -> Wisata persistent inbox, cursor replay; Wisata committed outbox')
    verify_e1(c, auth, dest)
    print('LIMIT: canonical local event verification; actual scheduler lag and remote HTTPS acceptance not established')

if __name__=='__main__':
    run()

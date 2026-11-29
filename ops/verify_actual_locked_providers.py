"""Exercise the real Stay and Trans Worker HTTP APIs from the actual Wisata origin.
Only exact loopback addresses and disposable local credentials/databases are allowed.
No live provider data, no production writes, no fake provider responses.
"""
import os
import sqlite3
from datetime import date,timedelta
from secrets import token_hex

assert not os.environ.get('VERCEL') and not os.environ.get('TURSO_DATABASE_URL') and not os.environ.get('TURSO_AUTH_TOKEN')
assert os.path.isabs(os.environ['DB_PATH'])
token=os.environ['QA_TOKEN']
event=os.environ['QA_EVENT']
os.environ.update(SECRET_KEY=token_hex(32),ADMIN_PASSWORD='',ADMIN_TOKEN=token_hex(32),
    ADDON_ENABLED='true',ADDON_ALLOW_LOCAL='1',ADDON_HOTEL_URL='http://127.0.0.1:8781',
    ADDON_TRANSPORT_URL='http://127.0.0.1:8782',ADDON_HOTEL_TOKEN=token,ADDON_TRANSPORT_TOKEN=token,
    BOOKING_EVENT_SCOPE='staging',BOOKING_EVENT_HOTEL_TOKEN=event,BOOKING_EVENT_TRANSPORT_TOKEN=event,
    BOOKING_EVENT_FEED_KEYS='hotel:'+event)
import app as wisata
import addons
import booking_events
import basket_checkout

def run():
    # Only override the event origin map in this isolated test interpreter.
    booking_events._ORIGINS['staging']={'hotel':'http://127.0.0.1:8781','transport':'http://127.0.0.1:8782'}
    assert addons.check_ready('transport') is True
    assert addons.check_ready('hotel') is False
    print('PASS actual provider capability negotiation; hotel paid confirm unavailable, native checkout fails closed')
    c=wisata.app.test_client()
    a=c.post('/api/v1/auth/register',json={'name':'Synthetic QA','email':'qa-'+token_hex(8)+'@example.test','password':'Synthetic-'+token_hex(12)})
    assert a.status_code in (200,201)
    auth={'Authorization':'Bearer '+a.json['token']}
    day=(date.today()+timedelta(days=45)).isoformat()
    with sqlite3.connect(wisata.DB) as db:
        db.row_factory=sqlite3.Row
        dest=db.execute("SELECT id FROM destinations WHERE region='kabupaten-sleman' ORDER BY id LIMIT 1").fetchone()['id']
    ticket=c.post('/api/v1/bookings',json={'destination_id':dest,'visit_date':day,'qty':1},headers=auth)
    assert ticket.status_code==201
    code=ticket.json['code']
    base=f'/api/v1/bookings/{code}'
    hotel=c.get(base+'/addon-offers?provider=hotel',headers=auth).json
    assert not hotel['available'] and hotel['offers']==[]
    before=c.get(base+'/addon-offers?provider=transport',headers=auth).json
    assert before['available'] and before['offers'], 'Actual transport offers unavailable'
    offer=before['offers'][0]
    assert not offer['locationVerified'], 'Unknown region must not be advertised as verified'
    payload={'payment':{'method':'qris'},'consent':True,'customer':{'phone':'081234567890'},
        'addons':[{'provider':'transport','offerId':offer['offerId'],'expectedTotalPrice':offer['totalPrice']}]}
    result=c.post(base+'/checkout',json=payload,headers=auth)
    # Only safe diagnostic states, never contact or token values.
    data=result.json or {}
    print('Actual checkout status:',result.status_code,data.get('status'),[(i.get('provider'),i.get('state'),i.get('paymentState'),i.get('errorCode')) for i in data.get('addons',[])])
    assert result.status_code==200 and data.get('status')=='CONFIRMED', 'Actual transport paid confirmation not verified'
    item=result.json['addons'][0]
    assert item['paymentState']=='paid' and item['voucher']['code']
    persisted=addons._call('transport','GET','/holds/'+item['holdId'])
    assert persisted.get('payment')=={'method':'simulated','reference':result.json['order']['paymentReference'],'amount':offer['totalPrice']}
    assert persisted['reservationState']=='reserved' and persisted['paymentState']=='paid'
    assert result.json['order']['allocatedTotal']==result.json['order']['totalPrice']
    after=c.get(base+'/addon-offers?provider=transport',headers=auth).json
    fresh=next((o for o in after['offers'] if o['resourceId']==offer['resourceId']),None)
    assert (fresh['remaining'] if fresh else 0)==offer['remaining']-1, 'Actual stock must decrease exactly once'
    replay=c.post(base+'/checkout',json=payload,headers=auth)
    assert replay.status_code==200 and replay.json['addons'][0]['voucher']==item['voucher']
    again=c.get(base+'/addon-offers?provider=transport',headers=auth).json
    next_offer=next((o for o in again['offers'] if o['resourceId']==offer['resourceId']),None)
    assert (next_offer['remaining'] if next_offer else 0)==offer['remaining']-1
    print('PASS actual Rust Transport native checkout from Wisata, verified paid voucher, stock and replay')
    with sqlite3.connect(wisata.DB) as db:
        db.row_factory=sqlite3.Row
        synced=booking_events.sync_peer(db,'transport')
        assert synced['status']=='ok' and synced['received']>0
        assert booking_events.revisions(db)['transport']>0
        assert booking_events.sync_peer(db,'transport')['received']==0
        assert db.execute("SELECT COUNT(*) FROM booking_event_inbox WHERE provider='transport'").fetchone()[0]>0
    feed=c.get('/api/v1/interop/booking-events',headers={'Authorization':'Bearer '+event})
    assert feed.status_code==200 and any(e['status']=='PAID' and e['resourceId']==str(dest) for e in feed.json['events'])
    print('PASS actual Transport event HTTP feed -> Wisata persistent inbox, cursor replay; Wisata committed outbox')
    print('LIMIT: Hotel payment unsupported; pre-confirm hold event coverage and reverse consumer paths not established')

if __name__=='__main__':
    run()

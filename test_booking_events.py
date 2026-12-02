import os
import sqlite3
import unittest
from unittest.mock import patch
from flask import Flask, Blueprint
import booking_events

class TestBookingEventFeed(unittest.TestCase):
    def test_peer_http_uses_explicit_service_identity_and_no_redirect(self):
        from unittest.mock import MagicMock
        token='test-reader-token-'+'x'*40
        response=MagicMock()
        response.status=200
        response.read.return_value=b'{"events":[],"nextCursor":0,"hasMore":false}'
        with patch('booking_events.urllib.request.build_opener') as build:
            opener=build.return_value
            opener.open.return_value.__enter__.return_value=response
            for stream in ('booking-events','catalog-events'):
                self.assertEqual(booking_events._read_stream_page(
                    'https://jogjastay-interop-02.jogjawisata.workers.dev',
                    token,0,stream)['nextCursor'],0)
                req=opener.open.call_args.args[0]
                self.assertEqual(req.get_header('User-agent'),'WisataJogja/1.0 (interoperabilitas; layanan Wisata)')
                self.assertEqual(req.get_header('Authorization'),'Bearer '+token)
                self.assertEqual(req.get_header('Accept'),'application/json')
                self.assertTrue(req.full_url.endswith('/'+stream+'?limit=50&after=0'))
                self.assertEqual(opener.open.call_args.kwargs['timeout'],10)
            self.assertIsInstance(build.call_args.args[0],booking_events._NoRedirect)
            self.assertIsNone(build.call_args.args[0].redirect_request(None,None,302,None,{},'https://other.invalid'))


    def test_addon_http_uses_same_service_identity_and_keeps_auth(self):
        import addons
        from unittest.mock import MagicMock
        response=MagicMock()
        response.status=200
        response.read.return_value=b'{}'
        headers={'Authorization':'Bearer fake-test-only','Accept':'application/json'}
        with patch('addons.urllib.request.build_opener') as build:
            build.return_value.open.return_value.__enter__.return_value=response
            self.assertEqual(addons._http('GET','https://jogjatrans-interop-02.jogjawisata.workers.dev/api/v1/interop/capabilities',headers,None,10),(200,{}))
            req=build.return_value.open.call_args.args[0]
            self.assertEqual(req.get_header('User-agent'),'WisataJogja/1.0 (interoperabilitas; layanan Wisata)')
            self.assertEqual(req.get_header('Authorization'),headers['Authorization'])
            self.assertNotIn('User-Agent',headers)
            self.assertIs(build.call_args.args[0],addons._NoRedirect)
            self.assertIsNone(addons._NoRedirect().redirect_request(None,None,302,None,{},'https://other.invalid'))

    def test_staging_failure_diagnostics_redacted_and_opt_in(self):
        from urllib.error import HTTPError, URLError
        flags={'BOOKING_EVENT_SCOPE':'staging','WISATA_STAGING_ONLY':'true',
               'BOOKING_EVENT_STAGING_DIAGNOSTICS':'true'}
        with patch.dict(os.environ,flags):
            with self.assertLogs('booking_events',level='WARNING') as logs:
                booking_events._staging_sync_diagnostic('hotel','SYNC',
                    HTTPError('https://example.invalid/private-token',401,'private body',{},None))
                booking_events._staging_sync_diagnostic('transport','SYNC',
                    URLError('private-url-and-token'))
                booking_events._staging_sync_diagnostic('hotel','SYNC',
                    sqlite3.OperationalError('secret database connection'))
                booking_events._staging_sync_diagnostic('hotel','SYNC',ValueError('Invalid identity'))
            self.assertEqual(len(logs.output),4)
            self.assertIn('code=HTTP_401',logs.output[0])
            self.assertIn('code=NETWORK',logs.output[1])
            self.assertIn('code=DB_OPERATION',logs.output[2])
            self.assertIn('code=EVENT_IDENTITY',logs.output[3])
            self.assertNotIn('private',str(logs.output))
            self.assertNotIn('secret',str(logs.output))
            with patch.dict(os.environ,{'BOOKING_EVENT_SCOPE':'production'}):
                with patch('booking_events.logging.getLogger') as logger:
                    booking_events._staging_sync_diagnostic('hotel','SYNC',ValueError('Invalid identity'))
                    logger.assert_not_called()

    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('CREATE TABLE bookings(code TEXT PRIMARY KEY,destination_id INTEGER,visit_date TEXT,qty INTEGER,status TEXT,name TEXT,email TEXT,phone TEXT)')
        booking_events.install(self.conn)
        booking_events.install(self.conn)
        self.conn.execute('CREATE TABLE catalog_event_inbox(scope TEXT NOT NULL,provider TEXT NOT NULL,sequence INTEGER NOT NULL,payload TEXT NOT NULL,received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(scope,provider,sequence))')
        booking_events.interop_monitor.install(self.conn)
        self.conn.commit()
        app = Flask(__name__)
        bp = Blueprint('events', __name__)
        booking_events.register(bp, lambda: self.conn, lambda: booking_events.request.headers.get('X-Test-Staff')=='yes')
        app.register_blueprint(bp, url_prefix='/api/v1')
        self.client = app.test_client()
        self.token = 'local-event-fixture-only-hotel-123456789'
        self.config = patch.dict(os.environ, {'BOOKING_EVENT_FEED_KEYS': 'hotel:' + self.token})
        self.config.start()
    def tearDown(self):
        self.config.stop()
        self.conn.close()
    def feed(self, query=''):
        return self.client.get('/api/v1/interop/booking-events' + query, headers={'Authorization': 'Bearer ' + self.token})
    def insert(self, code='BOOK-1'):
        self.conn.execute('INSERT INTO bookings VALUES(?,?,?,?,?,?,?,?)',
            (code, 12, '2027-01-01', 2, 'PENDING', 'Private name', 'private@example.test', '08000000000'))
    def test_catalog_feed_is_transactional_and_separate_from_booking_feed(self):
        self.conn.execute("CREATE TABLE destinations(id INTEGER PRIMARY KEY,region TEXT,name TEXT,description TEXT,photos TEXT,price_label TEXT,price INTEGER,price_max INTEGER,price_weekend INTEGER,daily_quota INTEGER)")
        booking_events.install_catalog(self.conn)
        booking_events.install_catalog(self.conn)
        self.conn.commit()
        path='/api/v1/interop/catalog-events'
        headers={'Authorization':'Bearer '+self.token}
        def catalog(query=''):
            return self.client.get(path+query,headers=headers)
        self.assertEqual(self.client.get(path).status_code,401)
        for q in ('?after=-1','?limit=101','?after=+1','?after=9007199254740992'):
            self.assertEqual(catalog(q).status_code,400)
        sql="INSERT INTO destinations VALUES(1,'sleman','Test','Private detail','[]','label',100,200,150,50)"
        self.conn.execute(sql)
        self.conn.rollback()
        self.assertEqual(catalog().json['events'],[])
        self.conn.execute(sql)
        self.conn.commit()
        self.conn.execute("UPDATE destinations SET price=125 WHERE id=1")
        self.conn.execute("UPDATE destinations SET daily_quota=40 WHERE id=1")
        self.conn.execute("UPDATE destinations SET name='Changed' WHERE id=1")
        self.conn.execute("UPDATE destinations SET price=125 WHERE id=1")
        self.conn.commit()
        self.conn.execute("UPDATE destinations SET price=999 WHERE id=1")
        self.conn.rollback()
        self.conn.execute("DELETE FROM destinations WHERE id=1")
        self.conn.commit()
        first=catalog('?limit=2')
        self.assertEqual(first.headers.get('Cache-Control'),'no-store')
        self.assertTrue(first.json['hasMore'])
        second=catalog('?after='+str(first.json['nextCursor'])).json
        self.assertFalse(second['hasMore'])
        events=first.json['events']+second['events']
        self.assertEqual([e['type'] for e in events],['catalog.created','catalog.changed','catalog.changed','catalog.changed','catalog.deleted'])
        self.assertEqual([(e['priceChanged'],e['capacityChanged']) for e in events],[(True,True),(True,False),(False,True),(False,False),(True,True)])
        self.assertTrue(all(e['eventId']=='wisata:catalog:'+str(e['sequence']) for e in events))
        self.assertNotIn('Private detail',str(events))
        self.assertEqual(catalog('?after='+str(second['nextCursor'])).json['events'],[])
        self.assertEqual(catalog().json['events'],events)
        self.assertEqual(self.feed().json['events'],[])
        self.insert()
        self.conn.commit()
        self.assertEqual(len(self.feed().json['events']),1)
        self.assertEqual(catalog().json['events'],events)

    def test_catalog_consumer_independent_cursor_and_validation(self):
        event={'eventId':'hotel:catalog:1','sequence':1,'provider':'hotel','type':'catalog.changed',
               'resourceId':'R1','priceChanged':True,'capacityChanged':False,
               'occurredAt':'2026-11-29T06:00:00.000Z','private':'discard'}
        path='/api/v1/admin/catalog-events/sync'
        staff={'X-Test-Staff':'yes'}
        self.assertEqual(self.client.post(path).status_code,401)
        with patch.dict(os.environ,{'BOOKING_EVENT_SCOPE':'staging','BOOKING_EVENT_HOTEL_TOKEN':self.token,
                                   'BOOKING_EVENT_TRANSPORT_TOKEN':'','CATALOG_EVENT_SYNC_ENABLED':'true'}):
            with patch.object(booking_events,'_read_catalog_page',return_value={'events':[event],'nextCursor':1,'hasMore':False}):
                self.assertEqual(self.client.post(path,headers=staff).json['peers']['hotel']['status'],'ok')
            self.assertEqual(booking_events.catalog_revisions(self.conn)['hotel'],1)
            self.assertEqual(booking_events.revisions(self.conn)['hotel'],0)
            self.assertNotIn('discard',self.conn.execute('SELECT payload FROM catalog_event_inbox').fetchone()[0])
            with patch.object(booking_events,'_read_catalog_page',return_value={'events':[],'nextCursor':1,'hasMore':False}) as read:
                self.assertEqual(booking_events.sync_catalog_peer(self.conn,'hotel')['received'],0)
                self.assertEqual(read.call_args.args[2],1)
            invalid={**event,'sequence':2,'eventId':'hotel:catalog:2','priceChanged':1}
            with patch.object(booking_events,'_read_catalog_page',return_value={'events':[invalid],'nextCursor':2,'hasMore':False}):
                self.assertEqual(self.client.post(path,headers=staff).json['peers']['hotel']['status'],'unavailable')
            self.assertEqual(booking_events.catalog_revisions(self.conn)['hotel'],1)
            monitor=self.client.get('/api/v1/admin/interop-monitor',headers=staff).json
            self.assertEqual(monitor['catalogRevisions']['hotel'],1)
            self.assertEqual(len(monitor['incomingCatalogEvents']),1)
            self.assertEqual(monitor['incomingCatalogEvents'][0]['eventId'],'hotel:catalog:1')
            self.assertNotIn('discard',str(monitor['incomingCatalogEvents']))
        with patch.dict(os.environ,{'BOOKING_EVENT_SCOPE':'production','CATALOG_EVENT_SYNC_ENABLED':'false'}):
            self.assertEqual(booking_events.catalog_revisions(self.conn)['hotel'],0)
            self.assertEqual(booking_events.sync_catalog_peer(self.conn,'hotel')['status'],'disabled')

    def test_transaction_rollback_and_replay(self):
        self.insert()
        self.conn.rollback()
        self.assertEqual(self.feed().json['events'], [])
        self.insert()
        self.conn.commit()
        self.conn.execute("UPDATE bookings SET status='PAID' WHERE code='BOOK-1'")
        self.conn.commit()
        self.conn.execute("UPDATE bookings SET status='PAID' WHERE code='BOOK-1'")
        self.conn.commit()
        events = self.feed().json['events']
        self.assertEqual([e['status'] for e in events], ['PENDING','PAID'])
        self.assertEqual(self.feed().json['events'], events)
        self.assertEqual(self.feed('?after='+str(events[-1]['sequence'])).json['events'], [])
        self.assertNotIn('Private name', str(events))
        self.assertNotIn('private@example.test', str(events))
        self.assertNotIn('08000000000', str(events))
        self.assertNotIn('BOOK-1', str(events))
    def test_auth_and_cursor(self):
        self.assertEqual(self.client.get('/api/v1/interop/booking-events').status_code,401)
        self.assertEqual(self.feed('?after=-1').status_code,400)
        self.assertEqual(self.feed('?limit=101').status_code,400)
        self.insert()
        self.insert('BOOK-2')
        self.conn.commit()
        first = self.feed('?limit=1').json
        self.assertTrue(first['hasMore'])
        second = self.feed('?limit=1&after='+str(first['nextCursor'])).json
        self.assertFalse(second['hasMore'])
        self.assertNotEqual(first['events'][0]['eventId'],second['events'][0]['eventId'])
        with patch.dict(os.environ, {'BOOKING_EVENT_FEED_KEYS':''}):
            self.assertEqual(self.feed().status_code,401)

    def test_inbox_peer_sync_replay_and_failed_page(self):
        event={'eventId':'hotel:1','sequence':1,'provider':'hotel','type':'booking.created','resourceId':'R1',
               'visitDate':'2027-01-01','endDate':'2027-01-03','quantity':1,'status':'confirmed',
               'occurredAt':'2026-11-29T06:00:00.000Z','customerName':'Must not be retained'}
        page={'events':[event],'nextCursor':1,'hasMore':False}
        self.assertEqual(self.client.get('/api/v1/admin/booking-events').status_code,401)
        staff={'X-Test-Staff':'yes'}
        with patch.dict(os.environ,{'BOOKING_EVENT_SCOPE':'staging','BOOKING_EVENT_HOTEL_TOKEN':self.token,'BOOKING_EVENT_TRANSPORT_TOKEN':''}):
            with patch.object(booking_events,'_read_page',return_value=page) as fetch:
                result=self.client.post('/api/v1/admin/booking-events/sync',headers=staff).json
                self.assertEqual(result['peers']['hotel']['status'],'ok')
                self.assertEqual(fetch.call_args.args[0],booking_events._ORIGINS['staging']['hotel'])
            with patch.object(booking_events,'_read_page',return_value={'events':[],'nextCursor':1,'hasMore':False}):
                self.assertEqual(self.client.post('/api/v1/admin/booking-events/sync',headers=staff).json['peers']['hotel']['status'],'ok')
            with patch.object(booking_events,'_read_page',return_value={'events':[{**event,'sequence':2,'eventId':'transport:2'}],'nextCursor':2,'hasMore':False}):
                self.assertEqual(self.client.post('/api/v1/admin/booking-events/sync',headers=staff).json['peers']['hotel']['status'],'unavailable')
        with patch.dict(os.environ, {'BOOKING_EVENT_SCOPE':'staging'}):
            data=self.client.get('/api/v1/admin/booking-events',headers=staff).json
        with patch.dict(os.environ, {'BOOKING_EVENT_SCOPE':'production'}):
            self.assertEqual(self.client.get('/api/v1/admin/booking-events',headers=staff).json['events'], [])
        self.assertEqual(len(data['events']),1)
        self.assertNotIn('Must not be retained',str(data))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM bookings').fetchone()[0],0)


    def test_scheduled_sync_backoff_and_request_fallback(self):
        now=1000000
        clock=lambda:now
        page={'events':[],'nextCursor':0,'hasMore':False}
        with patch.dict(os.environ,{'BOOKING_EVENT_SCOPE':'staging','BOOKING_EVENT_HOTEL_TOKEN':self.token,
                                   'BOOKING_EVENT_TRANSPORT_TOKEN':'','BOOKING_EVENT_SYNC_ENABLED':'false'}):
            with patch.object(booking_events,'_read_page') as read:
                self.assertEqual(booking_events.scheduled_sync(self.conn,clock=clock)['status'],'disabled')
                read.assert_not_called()
            with patch.dict(os.environ,{'BOOKING_EVENT_SYNC_ENABLED':'true'}):
                with patch.object(booking_events,'_read_page',side_effect=OSError('offline')) as read:
                    self.assertEqual(booking_events.scheduled_sync(self.conn,clock=clock)['peers']['hotel']['syncState'],'failed')
                    self.assertEqual(booking_events.scheduled_sync(self.conn,clock=clock,force=True)['peers']['hotel']['status'],'deferred')
                    self.assertEqual(read.call_count,1)
                now+=booking_events.event_sync_delay(1)
                with patch.object(booking_events,'_read_page',return_value=page) as read:
                    self.assertEqual(booking_events.scheduled_sync(self.conn,clock=clock)['peers']['hotel']['syncState'],'current')
                    self.assertEqual(booking_events.scheduled_sync(self.conn,clock=clock)['peers']['hotel']['status'],'deferred')
                    self.assertEqual(booking_events.scheduled_sync(self.conn,clock=clock,force=True)['peers']['hotel']['syncState'],'current')
                    self.assertEqual(read.call_count,2)
                self.assertEqual(booking_events.revisions(self.conn)['hotel'],0)
                self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM bookings').fetchone()[0],0)
                self.assertEqual(booking_events.event_sync_delay(30),900000)

    def test_scheduler_success_does_not_skip_next_two_minute_slot(self):
        now=1200000
        clock=lambda:now
        page={'events':[],'nextCursor':0,'hasMore':False}
        def read(*args,**kwargs):
            nonlocal now
            now+=5000
            return page
        with patch.dict(os.environ,{'BOOKING_EVENT_SCOPE':'staging','BOOKING_EVENT_HOTEL_TOKEN':self.token,
                                   'BOOKING_EVENT_TRANSPORT_TOKEN':'','BOOKING_EVENT_SYNC_ENABLED':'true'}):
            with patch.object(booking_events,'_read_page',side_effect=read) as mock_read:
                self.assertEqual(booking_events.scheduled_sync(self.conn,clock=clock)['peers']['hotel']['syncState'],'current')
                row=self.conn.execute("SELECT next_attempt_ms FROM booking_event_sync_state WHERE scope='staging' AND provider='hotel'").fetchone()
                self.assertEqual(row['next_attempt_ms'],1320000)
                now=1319999
                self.assertEqual(booking_events.scheduled_sync(self.conn,clock=clock)['peers']['hotel']['status'],'deferred')
                now=1320000
                self.assertEqual(booking_events.scheduled_sync(self.conn,clock=clock)['peers']['hotel']['syncState'],'current')
                self.assertEqual(mock_read.call_count,2)

    def test_canonical_event_schema_is_distinct_from_legacy(self):
        e={'eventId':'hotel:1','sequence':1,'provider':'hotel','type':'booking.changed',
           'resourceId':'R1','visitDate':'2027-01-01','quantity':1,'schemaVersion':'1',
           'status':'cancelled','previousStatus':'reserved','paymentState':'partially_refunded',
           'occurredAt':'2026-11-29T06:00:00.000Z','customerName':'private'}
        cleaned=booking_events._clean_event(e,'hotel',0)
        self.assertEqual(cleaned['schemaVersion'],'1')
        self.assertEqual(cleaned['paymentState'],'partially_refunded')
        self.assertNotIn('customerName',cleaned)
        for invalid in ({'schemaVersion':'2'},{'status':'confirmed'},{'paymentState':'reserved'}):
            with self.assertRaises(ValueError):
                booking_events._clean_event({**e,**invalid},'hotel',0)
        legacy={**e,'status':'confirmed','previousStatus':None,'paymentState':'unpaid'}
        del legacy['schemaVersion']
        self.assertEqual(booking_events._clean_event(legacy,'hotel',0)['status'],'confirmed')

    def test_concurrent_event_replay_rejects_conflict_without_partial_page(self):
        import json
        def event(seq, status='confirmed'):
            return {'eventId':'hotel:'+str(seq),'sequence':seq,'provider':'hotel',
                    'type':'booking.changed','resourceId':'R1','visitDate':'2027-01-01',
                    'quantity':1,'status':status,'occurredAt':'2026-11-29T06:00:00.000Z'}

        with patch.dict(os.environ,{'BOOKING_EVENT_SCOPE':'staging',
                                   'BOOKING_EVENT_HOTEL_TOKEN':self.token}):
            def conflicting_page(origin, token, after):
                self.assertEqual(after,0)
                # Simulate a competing sync committing the same sequences
                # after this sync read its cursor but before its HTTP returned.
                for seq in (1,2):
                    self.conn.execute('INSERT INTO booking_event_inbox(scope,provider,sequence,payload) VALUES(?,?,?,?)',
                        ('staging','hotel',seq,json.dumps(event(seq))))
                self.conn.commit()
                return {'events':[event(1),event(2,'cancelled'),event(3)],
                        'nextCursor':3,'hasMore':False}
            with patch.object(booking_events,'_read_page',side_effect=conflicting_page):
                with self.assertRaisesRegex(ValueError,'Conflicting event replay'):
                    booking_events.sync_peer(self.conn,'hotel')
            self.assertEqual(booking_events.revisions(self.conn)['hotel'],2)
            rows=self.conn.execute('SELECT payload FROM booking_event_inbox ORDER BY sequence').fetchall()
            self.assertEqual([json.loads(r['payload']) for r in rows],[event(1),event(2)])

            def identical_page(origin, token, after):
                self.assertEqual(after,2)
                self.conn.execute('INSERT INTO booking_event_inbox(scope,provider,sequence,payload) VALUES(?,?,?,?)',
                    ('staging','hotel',3,json.dumps(event(3))))
                self.conn.commit()
                return {'events':[event(3),event(4)],'nextCursor':4,'hasMore':False}
            with patch.object(booking_events,'_read_page',side_effect=identical_page):
                result=booking_events.sync_peer(self.conn,'hotel')
            self.assertEqual(result['nextCursor'],4)
            self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM booking_event_inbox').fetchone()[0],4)

    def test_scheduler_has_separate_auth_and_revision_is_scope_isolated(self):
        secret='scheduler-local-only-test-key-123456789'
        event={'eventId':'transport:3','sequence':3,'provider':'transport','type':'booking.changed','resourceId':'V-1',
               'visitDate':'2027-01-01','quantity':1,'status':'cancelled','occurredAt':'2026-11-29T06:00:00.000Z'}
        path='/api/v1/internal/booking-events/sync'
        with patch.dict(os.environ,{'BOOKING_EVENT_SCOPE':'staging','BOOKING_EVENT_SYNC_SECRET':secret,'BOOKING_EVENT_TRANSPORT_TOKEN':self.token,'BOOKING_EVENT_HOTEL_TOKEN':''}):
            self.assertEqual(self.client.post(path,headers={'Authorization':'Bearer '+self.token}).status_code,401)
            with patch.object(booking_events,'_read_page',return_value={'events':[event],'nextCursor':3,'hasMore':False}):
                self.assertEqual(self.client.post(path,headers={'Authorization':'Bearer '+secret}).json['peers']['transport']['status'],'ok')
            self.assertEqual(booking_events.revisions(self.conn),{'hotel':0,'transport':3})
            self.assertEqual(self.client.get('/api/v1/admin/interop-monitor').status_code,401)
            snapshot=self.client.get('/api/v1/admin/interop-monitor',headers={'X-Test-Staff':'yes'}).json
            self.assertEqual(snapshot['revisions']['transport'],3)
            self.assertEqual(len(snapshot['incomingEvents']),1)
        with patch.dict(os.environ,{'BOOKING_EVENT_SCOPE':'production'}):
            self.assertEqual(booking_events.revisions(self.conn),{'hotel':0,'transport':0})

    def test_vercel_cron_rejects_reused_reader_and_partner_secret(self):
        path='/api/v1/internal/booking-events/cron'
        secret='fixture-shared-secret-012345678901234'
        headers={'Authorization':'Bearer '+secret}
        with patch.dict(os.environ,{'CRON_SECRET':secret,'PARTNER_KEYS':'hotel:'+secret}):
            self.assertEqual(self.client.get(path,headers=headers).status_code,401)
        with patch.dict(os.environ,{'CRON_SECRET':secret,'BOOKING_EVENT_FEED_KEYS':'hotel:'+secret}):
            self.assertEqual(self.client.get(path,headers=headers).status_code,401)

    def test_vercel_cron_requires_separate_secret_and_opt_in(self):
        secret='cron-fixture-only-secret-123456789'
        path='/api/v1/internal/booking-events/cron'
        with patch.dict(os.environ,{'CRON_SECRET':secret,'BOOKING_EVENT_SYNC_ENABLED':'false'}):
            self.assertEqual(self.client.get(path,headers={'Authorization':'Bearer '+self.token}).status_code,401)
            self.assertEqual(self.client.get(path,headers={'Authorization':'Bearer '+secret}).json['status'],'disabled')

    def test_itinerary_feed_auth_and_delete_event(self):
        other='local-itinerary-event-token-123456789'
        with patch.dict(os.environ,{'BOOKING_EVENT_FEED_KEYS':'hotel:'+self.token+',itinerary:'+other}):
            self.insert()
            self.conn.commit()
            self.conn.execute("DELETE FROM bookings WHERE code='BOOK-1'")
            self.conn.commit()
            r=self.client.get('/api/v1/interop/booking-events',headers={'Authorization':'Bearer '+other})
            self.assertEqual(r.status_code,200)
            self.assertEqual([e['status'] for e in r.json['events']],['PENDING','CANCELLED'])
            self.assertEqual(r.json['events'][-1]['previousStatus'],'PENDING')


class TestCanonicalBookingJournal(unittest.TestCase):
    def test_atomic_provider_transitions_and_legacy_unpaid(self):
        import interop
        c=sqlite3.connect(':memory:')
        self.addCleanup(c.close)
        c.execute("""CREATE TABLE bookings(code TEXT PRIMARY KEY,destination_id INTEGER,visit_date TEXT,qty INTEGER,
            status TEXT,source TEXT,paid_at TEXT,payment_reference TEXT,refund_amount INTEGER,total INTEGER,
            expires_at TEXT,updated_at TEXT)""")
        interop.install_cancel(c)
        booking_events.install_canonical(c)
        booking_events.install_canonical(c)
        c.commit()
        def hold(code):
            c.execute("INSERT INTO bookings VALUES(?,12,'2027-01-01',1,'PENDING','interop:hotel',NULL,NULL,0,100,'2026-12-01','2026-11-30')",(code,))
        def states():
            return c.execute('SELECT status,previous_status,payment_state FROM canonical_booking_event_outbox ORDER BY sequence').fetchall()
        hold('rollback');c.rollback();self.assertEqual(states(),[])
        for code in ('release','expire','legacy','paid'): hold(code)
        c.execute("UPDATE bookings SET status='CANCELLED' WHERE code='release'")
        c.execute("UPDATE bookings SET status='EXPIRED' WHERE code='expire'")
        c.execute("UPDATE bookings SET status='PAID',paid_at='2026-11-30' WHERE code='legacy'")
        c.execute("UPDATE bookings SET status='PAID',paid_at='2026-11-30',payment_reference='PAY' WHERE code='paid'")
        c.commit()
        c.execute("UPDATE bookings SET status='REFUNDED',refund_amount=50 WHERE code='paid'")
        c.execute("INSERT INTO interop_cancellations VALUES('hotel','c1','paid','fp',50,'partially_refunded','now')")
        c.rollback()
        self.assertEqual(len(states()),8)
        c.execute("UPDATE bookings SET status='REFUNDED',refund_amount=50 WHERE code='paid'")
        c.execute("INSERT INTO interop_cancellations VALUES('hotel','c1','paid','fp',50,'partially_refunded','now')")
        c.execute("UPDATE bookings SET status='CANCELLED' WHERE code='legacy'")
        c.execute("INSERT INTO interop_cancellations VALUES('hotel','c2','legacy','fp',0,'not_applicable','now')")
        c.commit()
        self.assertEqual(states()[4:],[('released','awaiting_payment','unpaid'),('expired','awaiting_payment','unpaid'),
          ('reserved','awaiting_payment','not_applicable'),('reserved','awaiting_payment','paid'),
          ('cancelled','reserved','partially_refunded'),('cancelled','reserved','not_applicable')])

    def test_canonical_feed_cursor_band_and_legacy_rollback_guard(self):
        c=sqlite3.connect(':memory:')
        c.row_factory=sqlite3.Row
        self.addCleanup(c.close)
        c.execute("""CREATE TABLE bookings(code TEXT PRIMARY KEY,destination_id INTEGER,visit_date TEXT,qty INTEGER,
            status TEXT,source TEXT,paid_at TEXT,payment_reference TEXT,refund_amount INTEGER,total INTEGER,
            expires_at TEXT,updated_at TEXT)""")
        import interop
        interop.install_cancel(c)
        booking_events.install(c)
        booking_events.install_canonical(c)
        c.execute("INSERT INTO bookings VALUES('x',12,'2027-01-01',1,'PENDING','web',NULL,NULL,0,100,'2026-12-01','2026-11-30')")
        app=Flask(__name__);bp=Blueprint('canonical_events',__name__)
        booking_events.register(bp,lambda:c);app.register_blueprint(bp,url_prefix='/api/v1')
        token='local-canonical-event-test-credential-123456789'
        client=app.test_client()
        def feed(after):return client.get('/api/v1/interop/booking-events?after='+str(after),headers={'Authorization':'Bearer '+token})
        with patch.dict(os.environ,{'BOOKING_EVENT_FEED_KEYS':'hotel:'+token,'BOOKING_EVENT_CANONICAL_ENABLED':'true'}):
            page=feed(1).json
            self.assertEqual(page['events'][0]['schemaVersion'],'1')
            self.assertEqual(page['nextCursor'],1000000000001)
            self.assertEqual(feed(page['nextCursor']).json['events'],[])
        with patch.dict(os.environ,{'BOOKING_EVENT_FEED_KEYS':'hotel:'+token,'BOOKING_EVENT_CANONICAL_ENABLED':'false'}):
            self.assertEqual(feed(1000000000001).status_code,503)
            self.assertEqual(feed(0).json['events'][0]['status'],'PENDING')


class TestDedicatedItineraryReader(unittest.TestCase):
    def test_scoped_canonical_reader_preserves_map(self):
        import time
        app = Flask(__name__)
        now = int(time.time())
        original = 'hotel:local-hotel-reader-fixture-123456789,transport:local-transport-reader-fixture-123456789'
        token = 'a' * 64
        settings = {'BOOKING_EVENT_FEED_KEYS': original, 'BOOKING_EVENT_SCOPE': 'staging', 'WISATA_STAGING_ONLY': 'true', 'BOOKING_EVENT_CANONICAL_ENABLED': 'true', 'BOOKING_EVENT_ITINERARY_READER_TOKEN': token, 'BOOKING_EVENT_ITINERARY_READER_START_AT': str(now-60), 'BOOKING_EVENT_ITINERARY_READER_EXPIRES_AT': str(now+60)}
        base = 'https://jogjawisata-interop-staging.vercel.app'
        path = '/api/v1/interop/booking-events'
        def auth(key=token, url=base, route=path, method='GET'):
            with app.test_request_context(route, base_url=url, method=method, headers={'Authorization': 'Bearer '+key}):
                return booking_events._authorized()
        with patch.dict(os.environ, settings):
            self.assertEqual(auth(), 'itinerary')
            self.assertEqual(auth('local-hotel-reader-fixture-123456789'), 'hotel')
            self.assertFalse(auth('b'*64))
            self.assertFalse(auth(url='https://example.com'))
            self.assertFalse(auth(route='/api/v1/interop/catalog-events'))
            self.assertFalse(auth(method='POST'))
            for change in ({'BOOKING_EVENT_SCOPE':'production'}, {'BOOKING_EVENT_CANONICAL_ENABLED':'false'}, {'BOOKING_EVENT_ITINERARY_READER_EXPIRES_AT':str(now)}, {'BOOKING_EVENT_ITINERARY_READER_START_AT':str(now+1)}, {'INTEROP_LOG_READ_TOKEN':token}, {'BOOKING_EVENT_FEED_KEYS':original+',itinerary:'+'b'*64}):
                with patch.dict(os.environ, change):
                    self.assertFalse(auth())
            self.assertEqual(os.environ['BOOKING_EVENT_FEED_KEYS'], original)

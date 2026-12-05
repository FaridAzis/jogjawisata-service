// Actual Hotel worker + isolated file-backed D1 adapter + real loopback provider APIs.
// Service bindings forward to exact loopback ports, never external hosts.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import worker from '../../hotel/src/worker.mjs';
import {syncPeerEvents,syncPeerCatalog} from '../../hotel/src/booking-events.mjs';
const file=process.env.HOTEL_QA_DB;
assert.ok(file?.startsWith('/tmp/')||file?.startsWith('/home/runner/'));
assert.ok(process.env.QA_OTHER?.startsWith('local-saga-fixture-only-'));
const token=process.env.QA_OTHER,transport='http://127.0.0.1:8782',wisata='http://127.0.0.1:8783';
let db=new DatabaseSync(file);
db.exec(readFileSync('db/schema.sql','utf8'));db.exec(readFileSync('db/seed.sql','utf8'));
const D1={prepare(sql){return{bind(...args){const s=db.prepare(sql);return{first:async()=>s.get(...args)||null,all:async()=>({results:s.all(...args)}),run:async()=>{const r=s.run(...args);return{meta:{changes:Number(r.changes),last_row_id:Number(r.lastInsertRowid)}};}};}};},async batch(stmts){db.exec('BEGIN');try{const out=[];for(const s of stmts)out.push(await s.run());db.exec('COMMIT');return out;}catch(e){db.exec('ROLLBACK');throw e;}}};
const trace=[];let expireWisataBeforeConfirm=false;
const binding=(peer,expected,local)=>({async fetch(req){
 const u=new URL(req.url);assert.equal(u.origin,expected);assert.ok(u.pathname.startsWith('/api/v1/interop/'));
 if(expireWisataBeforeConfirm&&peer==='wisata'&&req.method==='POST'&&u.pathname.endsWith('/confirm')){
  expireWisataBeforeConfirm=false;
  const release=await fetch(local+u.pathname.replace(/confirm$/,'release'),{method:'POST',headers:{Authorization:'Bearer '+token,'Idempotency-Key':'qa-release-'+crypto.randomUUID()},redirect:'error'});
  assert.equal(release.status,200);
 }
 const r=await fetch(local+u.pathname+u.search,{method:req.method,headers:req.headers,body:req.method==='POST'&&req.body?await req.text():undefined,redirect:'error',signal:AbortSignal.timeout(10000)});
 trace.push({peer,method:req.method,path:u.pathname,status:r.status});return r;
}});
const env={DB:D1,ASSETS:{fetch:async()=>new Response('asset')},HOTEL_ORIGIN_CHECKOUT_ENABLED:'true',
 TRANSPORT_INTEROP_ENABLED:'true',TRANSPORT_SIMULATED_PAYMENT_ENABLED:'true',TRANSPORT_PARTNER_TOKEN:token,TRANSPORT_ORIGIN:transport,
 TRANSPORT_SERVICE:binding('transport',transport,transport),
 WISATA_INTEROP_CHECKOUT_ENABLED:'true',WISATA_PARTNER_TOKEN:token,WISATA_INTEROP_ORIGIN:'https://wisata.fixture.invalid',
 WISATA_SERVICE:binding('wisata','https://wisata.fixture.invalid',wisata)};
const email='hotel-origin-local@example.test',headers={'X-Booking-Email':encodeURIComponent(email)};
const day=n=>new Date(Date.now()+n*86400000).toISOString().slice(0,10);
async function call(path,{method='GET',body,auth=true,key}={}){
 const r=await worker.fetch(new Request('http://127.0.0.1/api/v1'+path,{method,headers:{...(auth?headers:{}),...(body?{'Content-Type':'application/json'}:{}),...(key?{'Idempotency-Key':key}:{})},...(body?{body:JSON.stringify(body)}:{})}),env,{waitUntil:p=>p.catch(()=>{})});
 const data=await r.json();return {status:r.status,data};
}
async function provider(base,path){
 const r=await fetch(base+'/api/v1/interop/'+path,{headers:{Authorization:'Bearer '+token},redirect:'error',signal:AbortSignal.timeout(10000)});
 assert.equal(r.status,200);return r.json();
}
const room=db.prepare('SELECT id,hotel_id FROM rooms WHERE capacity>=1 AND total_units>0 LIMIT 1').get();
async function prepare(offset){
 const checkIn=day(offset),checkOut=day(offset+2),visit=day(offset+1);
 const tquery='/interop/rental/offers?'+new URLSearchParams({checkIn,checkOut,type:'mobil',withDriver:'false'});
 const t=await call(tquery);assert.equal(t.status,200,JSON.stringify(t.data));const vehicle=t.data.vehicles[0];assert.ok(vehicle);
 const wquery='offers?'+new URLSearchParams({startDate:visit,endDate:visit,quantity:'2',entityType:'tourist_attraction',limit:'100'});
 const catalogue=await provider(wisata,wquery);const dest=catalogue.offers[0];assert.ok(dest);
 const offer=await call('/interop/origin/wisata-offer?'+new URLSearchParams({destinationId:dest.resourceId,date:visit,qty:'2'}));
 assert.equal(offer.status,200,JSON.stringify(offer.data));assert.ok(offer.data.offer);
 const b=await call('/hotel-bookings',{method:'POST',key:crypto.randomUUID(),auth:false,body:{hotelId:room.hotel_id,roomId:room.id,guestName:'Synthetic Local QA',guestEmail:email,guestPhone:'0800000000',guests:1,checkIn,checkOut,paymentMethod:'qris',lookupMode:'email'}});
 assert.equal(b.status,201,JSON.stringify(b.data));assert.ok(b.data.bookingId);
 return {base:'/hotel-bookings/'+b.data.bookingId,id:b.data.bookingId,roomTotal:b.data.totalPrice,vehicle,dest,tquery,wquery,
  payload:{method:'qris',consent:true,addons:[{provider:'transport',offerId:vehicle.offerId,resourceId:vehicle.id,startDate:vehicle.startDate,endDate:vehicle.endDate,quantity:1,expectedTotalPrice:vehicle.totalPrice},offer.data.offer]}};
}
async function stock(x,delta){
 const t=await call(x.tquery);assert.equal(t.status,200);
 assert.equal(t.data.vehicles.find(v=>v.id===x.vehicle.id)?.unitsAvailable??0,x.vehicle.unitsAvailable-delta);
 const w=await provider(wisata,x.wquery);
 assert.equal(w.offers.find(v=>v.resourceId===x.dest.resourceId)?.remaining??0,x.dest.remaining-2*delta);
}
async function verifyE1(){
 // E1 rehearsal with exactly two distinct resource lines from each peer.
 const four=await prepare(85);
 const vehicles=(await call(four.tquery)).data.vehicles;
 const second=vehicles.find(v=>v.id!==four.vehicle.id&&v.offerId&&v.unitsAvailable>=1);
 assert.ok(second,'second independent transport fixture');
 const catalog=await provider(wisata,four.wquery);
 const secondDest=catalog.offers.find(o=>o.resourceId!==four.dest.resourceId&&o.remaining>=2);
 assert.ok(secondDest,'second independent Wisata fixture');
 const visit=secondDest.startDate??four.dest.startDate??day(86);
 const secondOffer=await call('/interop/origin/wisata-offer?'+new URLSearchParams({destinationId:secondDest.resourceId,date:visit,qty:'2'}));
 assert.equal(secondOffer.status,200);assert.ok(secondOffer.data.offer);
 four.payload.addons.push({provider:'transport',offerId:second.offerId,resourceId:second.id,startDate:second.startDate,endDate:second.endDate,quantity:1,expectedTotalPrice:second.totalPrice},secondOffer.data.offer);
 const result4=await call(four.base+'/origin-checkout',{method:'POST',body:four.payload}),d4=result4.data;
 assert.equal(result4.status,200);assert.equal(d4.status,'CONFIRMED');assert.equal(d4.addons.length,4);
 for(const p of ['transport','wisata'])assert.equal(d4.addons.filter(i=>i.provider===p).length,2);
 assert.equal(d4.order.paymentState,'paid');assert.equal(d4.order.allocatedTotal,d4.order.totalPrice);assert.equal(d4.order.pendingAllocation,0);
 assert.equal(d4.order.totalPrice,four.roomTotal+four.payload.addons.reduce((n,i)=>n+i.expectedTotalPrice,0));
 assert.ok(d4.addons.every(i=>i.paymentState==='paid'&&i.voucher?.code));
 const rows4=db.prepare('SELECT * FROM hotel_origin_items WHERE booking_id=?').all(four.id);
 assert.equal(rows4.length,4);
 for(const i of rows4){const p=await provider(i.provider==='transport'?transport:wisata,'holds/'+i.hold_id);assert.equal(p.payment.reference,d4.order.paymentReference);assert.equal(p.payment.amount,i.amount);assert.equal(p.paymentState,'paid');}
 async function stock4(){
  await stock(four,1);
  const vv=(await call(four.tquery)).data.vehicles;assert.equal(vv.find(v=>v.id===second.id)?.unitsAvailable??0,second.unitsAvailable-1);
  const ww=await provider(wisata,four.wquery);assert.equal(ww.offers.find(o=>o.resourceId===secondDest.resourceId)?.remaining??0,secondDest.remaining-2);
 }
 await stock4();
 assert.deepEqual((await call(four.base+'/origin-checkout',{method:'POST',body:{...four.payload,addons:[...four.payload.addons].reverse()}})).data,d4);
 await stock4();
 console.log('PASS E1 LOCAL STY: primary room + two transport + two Wisata lines; exact receipt allocation, stock, replay');
}
try{
 const cap=await provider(wisata,'capabilities');
 assert.equal(cap.durableStorage,true,'Workspace-backed local provider must advertise process-persistent storage');
 assert.equal(cap.paymentSupported,true);
 console.log('PASS local Wisata capability with workspace-backed SQLite; remote durability is tested separately');
 if (process.argv.includes('--e1-only')) {
  await verifyE1();
 } else {
  await verifyFullSuite();
 }
}finally{db.close();}

async function verifyFullSuite(){
 const x=await prepare(55);
 assert.equal((await call(x.base+'/origin-checkout',{method:'POST',body:x.payload,auth:false})).status,403);
 const result=await call(x.base+'/origin-checkout',{method:'POST',body:x.payload});
 const d=result.data;
 console.log('Hotel origin checkout:',result.status,d.status,d.addons?.map(i=>[i.provider,i.state,i.errorCode]));
 assert.equal(result.status,200);assert.equal(d.status,'CONFIRMED');
 assert.equal(d.order.paymentState,'paid');assert.equal(d.order.totalPrice,x.roomTotal+x.vehicle.totalPrice+x.payload.addons[1].expectedTotalPrice);assert.equal(d.order.allocatedTotal,d.order.totalPrice);assert.equal(d.order.pendingAllocation,0);
 assert.ok(d.addons.every(i=>i.paymentState==='paid'&&i.voucher?.code));
 const rows=db.prepare('SELECT * FROM hotel_origin_items WHERE booking_id=?').all(x.id);
 for(const i of rows){
  const p=await provider(i.provider==='transport'?transport:wisata,'holds/'+i.hold_id);
  assert.equal(p.payment.reference,d.order.paymentReference);assert.equal(p.payment.amount,i.amount);assert.equal(p.payment.method,'simulated');assert.equal(p.paymentState,'paid');
 }
 await stock(x,1);
 const writes=trace.filter(t=>t.method==='POST').length;
 db.close();db=new DatabaseSync(file);
 const replay=await call(x.base+'/origin-checkout',{method:'POST',body:{...x.payload,addons:[...x.payload.addons].reverse()}});
 assert.deepEqual(replay.data,d);assert.equal(trace.filter(t=>t.method==='POST').length,writes);
 const details=await call(x.base);assert.deepEqual(details.data.originBasket,d);await stock(x,1);
 assert.equal((await call(x.base+'/pay',{method:'POST',body:{method:'qris'}})).status,409);
 console.log('PASS actual Hotel origin + Rust Transport + Flask Wisata: single payment, exact receipts, two provider vouchers, stock, restart and replay');
 const y=await prepare(60);
 y.payload.addons[1].offerId='invalid-local-synthetic-offer';
 const mark=trace.length;
 const failed=await call(y.base+'/origin-checkout',{method:'POST',body:y.payload});
 console.log('Hotel origin rejected basket:',failed.status,failed.data.status,failed.data.addons?.map(i=>[i.provider,i.state,i.errorCode]));
 assert.equal(failed.status,200);assert.equal(failed.data.status,'REVIEW_REQUIRED');assert.equal(failed.data.order.paymentState,'unpaid');
 assert.equal(db.prepare('SELECT payment_status FROM bookings WHERE id=?').get(y.id).payment_status,'unpaid');
 assert.deepEqual(trace.slice(mark).filter(t=>t.method==='POST').map(t=>[t.peer,t.path.split('/').at(-1)]),[['transport','holds'],['wisata','holds'],['transport','release']]);
 await stock(y,0);
 console.log('PASS actual second provider rejects, reverse release restores vehicle stock and room remains unpaid');
 // Actual paid partial basket, induced by releasing the real local Wisata hold
 // immediately before its confirm request. No external payment or live data.
 const z=await prepare(65);expireWisataBeforeConfirm=true;
 const partial=await call(z.base+'/origin-checkout',{method:'POST',body:z.payload});
 assert.equal(partial.status,200,JSON.stringify(partial.data));
 assert.equal(partial.data.status,'PARTIAL');assert.equal(partial.data.order.paymentState,'paid');
 const failedLine=partial.data.addons.find(i=>i.provider==='wisata'),confirmedLine=partial.data.addons.find(i=>i.provider==='transport');
 assert.equal(failedLine.refundEligible,true);assert.equal(confirmedLine.state,'CONFIRMED');
 const refundBody={consent:true,itemIds:[failedLine.itemId]};
 assert.equal((await call(z.base+'/origin-refund',{method:'POST',body:refundBody,auth:false})).status,403);
 assert.equal((await call(z.base+'/origin-refund',{method:'POST',body:{consent:true,itemIds:[confirmedLine.itemId]}})).status,409);
 const markRefund=trace.length;
 const refunded=await call(z.base+'/origin-refund',{method:'POST',body:refundBody});
 assert.equal(refunded.status,200,JSON.stringify(refunded.data));
 assert.equal(refunded.data.order.refundedTotal,failedLine.totalPrice);
 assert.equal(refunded.data.order.netPaid,refunded.data.order.allocatedTotal);
 assert.equal(refunded.data.order.pendingAllocation,0);
 assert.equal(refunded.data.addons.find(i=>i.itemId===failedLine.itemId).paymentState,'refunded');
 assert.deepEqual(refunded.data.addons.find(i=>i.itemId===confirmedLine.itemId).voucher,confirmedLine.voucher);
 assert.ok(trace.slice(markRefund).every(t=>t.method==='GET'));
 const replayMark=trace.length;
 assert.deepEqual((await call(z.base+'/origin-refund',{method:'POST',body:refundBody})).data,refunded.data);
 assert.equal(trace.length,replayMark);
 assert.equal(db.prepare('SELECT COUNT(*) n FROM hotel_origin_refunds WHERE booking_id=?').get(z.id).n,1);
 console.log('PASS Hotel actual partial checkout: verified terminal provider state, exact local simulated refund, protected confirmed voucher, replay and GET-only evidence');
 // Exercise the real Hotel consumer against the real provider HTTP feeds.
 // Only its transport is adapted to exact loopback fixture addresses.
 const eventEnv={DB:D1,BOOKING_EVENT_SCOPE:'staging',
  BOOKING_EVENT_TRANSPORT_TOKEN:process.env.QA_EVENT_HOTEL_TRANSPORT,
  BOOKING_EVENT_WISATA_TOKEN:process.env.QA_EVENT_HOTEL_WISATA};
 const origins={
  'https://jogjatrans-interop-02.jogjawisata.workers.dev':transport,
  'https://jogjawisata-interop-staging.vercel.app':wisata
 };
 const localFetch=async(url,options)=>{
  const u=new URL(url);
  assert.ok(Object.hasOwn(origins,u.origin));
  assert.ok(['/api/v1/interop/booking-events','/api/v1/interop/catalog-events'].includes(u.pathname));
  assert.equal(options.redirect,'error');
  return fetch(origins[u.origin]+u.pathname+u.search,options);
 };
 for(const peer of ['transport','wisata']){
  const credential=eventEnv['BOOKING_EVENT_'+peer.toUpperCase()+'_TOKEN'];
  assert.ok(credential?.startsWith('local-event-fixture-'));
  const base=peer==='transport'?transport:wisata;
  const endpoint=base+'/api/v1/interop/booking-events?limit=1';
  assert.equal((await fetch(endpoint,{redirect:'error'})).status,401);
  assert.equal((await fetch(endpoint,{headers:{Authorization:'Bearer '+token},redirect:'error'})).status,401);
  let last=0;
  for(let page=0;page<10;page++){
   const pulled=await syncPeerEvents(eventEnv,peer,localFetch);
   assert.equal(pulled.status,'ok');
   assert.ok(pulled.nextCursor>=last);
   last=pulled.nextCursor;
   if(!pulled.hasMore)break;
   assert.ok(page<9,'Fixture event backlog exceeds limit');
  }
  assert.ok(last>0);
  const stored=db.prepare('SELECT payload FROM booking_event_inbox WHERE scope=? AND provider=? ORDER BY sequence').all('staging',peer).map(r=>JSON.parse(r.payload));
  assert.ok(stored.length>0);
  assert.ok(stored.every(e=>e.provider===peer&&e.eventId===peer+':'+e.sequence&&e.schemaVersion==='1'&&e.sequence>=1_000_000_000_000));
  assert.ok(stored.some(e=>e.paymentState==='paid'&&e.status==='reserved'),'Expected actual canonical paid booking event');
  const replay=await syncPeerEvents(eventEnv,peer,localFetch);
  assert.equal(replay.received,0);
  assert.equal(replay.nextCursor,last);
  assert.equal(db.prepare('SELECT COUNT(*) AS n FROM booking_event_inbox WHERE scope=? AND provider=?').get('staging',peer).n,stored.length);
  console.log('PASS actual '+peer+' HTTP event feed -> Hotel durable inbox, scoped auth and cursor replay');
 }
 const catalogEnv={...eventEnv,CATALOG_EVENT_SYNC_ENABLED:'true'};
 const bookingCount=db.prepare('SELECT COUNT(*) n FROM booking_event_inbox').get().n;
 for(const peer of ['transport','wisata']){
  let cursor=0,received=0;
  for(let page=0;page<100;page++){
   const pulled=await syncPeerCatalog(catalogEnv,peer,localFetch);
   assert.equal(pulled.status,'ok');assert.ok(pulled.nextCursor>=cursor);
   received+=pulled.received;cursor=pulled.nextCursor;
   if(!pulled.hasMore)break;
   assert.ok(page<99,'Catalogue exceeds bounded test pages');
  }
  assert.ok(received>0);
  const rows=db.prepare('SELECT payload FROM catalog_event_inbox WHERE scope=? AND provider=? ORDER BY sequence').all('staging',peer).map(r=>JSON.parse(r.payload));
  assert.equal(rows.length,received);
  assert.ok(rows.every(e=>e.eventId===peer+':catalog:'+e.sequence));
  assert.ok(rows.some(e=>e.capacityChanged===true));
  const replay=await syncPeerCatalog(catalogEnv,peer,localFetch);
  assert.equal(replay.received,0);assert.equal(replay.nextCursor,cursor);
  console.log('PASS actual '+peer+' catalogue -> Hotel isolated durable inbox');
 }
 assert.equal(db.prepare('SELECT COUNT(*) n FROM booking_event_inbox').get().n,bookingCount);
 await stock(x,1);
 await verifyE1();
}

// Real compiled Transport staff consumer, disposable loopback provider feeds only.
import assert from 'node:assert/strict';
const base='http://127.0.0.1:8782';
const origins={hotel:'http://127.0.0.1:8790',wisata:'http://127.0.0.1:8791'};
const credentials={hotel:process.env.QA_EVENT_TRANS_HOTEL,wisata:process.env.QA_EVENT_TRANS_WISATA};
const password=process.env.QA_EVENT_STAFF_PASSWORD;
assert.ok(password?.startsWith('local-event-fixture-'));
for(const key of Object.values(credentials))assert.ok(key?.startsWith('local-event-fixture-'));
async function call(url,options={}){
 const r=await fetch(url,{redirect:'error',signal:AbortSignal.timeout(30000),...options});
 return {status:r.status,data:await r.json(),cookie:r.headers.get('set-cookie')};
}
const path=base+'/api/v1/staff/catalog-events',booking=base+'/api/v1/staff/booking-events';
assert.equal((await call(path)).status,401);
const login=await call(base+'/api/v1/staff/login',{method:'POST',headers:{Origin:base,'Content-Type':'application/json'},body:JSON.stringify({username:'admin',password})});
assert.equal(login.status,200);
const cookie=login.cookie?.split(';')[0];assert.match(cookie??'',/^jt_staff=[a-f0-9]{64}$/);
const headers={Cookie:cookie,Origin:base};
assert.equal((await call(path+'/sync',{method:'POST',headers:{...headers,Origin:'https://invalid.example'}})).status,403);
assert.deepEqual((await call(path,{headers})).data.events,[]);
const before=(await call(booking,{headers})).data;
const expected={};
for(const peer of Object.keys(origins)){
 let cursor=0,count=0;
 for(let i=0;i<100;i++){
  const r=await call(origins[peer]+'/api/v1/interop/catalog-events?limit=50&after='+cursor,{headers:{Authorization:'Bearer '+credentials[peer]}});
  assert.equal(r.status,200);assert.ok(r.data.nextCursor>=cursor);
  assert.ok(r.data.events.every(e=>e.provider===peer&&e.eventId===peer+':catalog:'+e.sequence));
  count+=r.data.events.length;cursor=r.data.nextCursor;
  if(!r.data.hasMore)break;
  assert.ok(i<99,'Catalogue exceeds bounded test pages');
 }
 assert.ok(count>0);expected[peer]={cursor,count};
}
const total={hotel:0,wisata:0};
for(let i=0;i<100;i++){
 const r=await call(path+'/sync',{method:'POST',headers});assert.equal(r.status,200);
 for(const peer of Object.keys(origins)){
  const result=r.data.peers[peer];assert.equal(result.status,'ok');total[peer]+=result.received;
  assert.ok(result.nextCursor<=expected[peer].cursor);
  if(!result.hasMore)assert.equal(result.nextCursor,expected[peer].cursor);
 }
 if(Object.values(r.data.peers).every(p=>!p.hasMore))break;
 assert.ok(i<99);
}
for(const peer of Object.keys(origins)){assert.equal(total[peer],expected[peer].count);console.log('PASS actual '+peer+' catalogue -> Transport durable inbox');}
const inbox=await call(path,{headers});assert.equal(inbox.status,200);assert.ok(inbox.data.events.length>0);
assert.ok(inbox.data.events.every(e=>e.eventId===e.provider+':catalog:'+e.sequence));
const replay=await call(path+'/sync',{method:'POST',headers});
assert.equal(replay.status,200);
for(const peer of Object.keys(origins)){assert.equal(replay.data.peers[peer].received,0);assert.equal(replay.data.peers[peer].nextCursor,expected[peer].cursor);}
assert.deepEqual((await call(path,{headers})).data,inbox.data);
assert.deepEqual((await call(booking,{headers})).data,before);
console.log('PASS Transport catalogue pagination, independent booking cursor, staff authentication and replay');

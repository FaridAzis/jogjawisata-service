// Actual compiled Rust origin and actual Hotel/Flask providers, disposable loopback only.
import assert from 'node:assert/strict';
const base='http://127.0.0.1:8782',providers={hotel:'http://127.0.0.1:8790',wisata:'http://127.0.0.1:8791'};
const token=process.env.QA_TRANS;assert.ok(token?.startsWith('local-saga-fixture-only-'));
const day=n=>new Date(Date.now()+n*86400000).toISOString().slice(0,10);
async function call(path,{method='GET',body,access,key}={}){
 const r=await fetch(base+'/api/v1'+path,{method,headers:{Origin:base,...(body?{'Content-Type':'application/json'}:{}),...(access?{'X-Booking-Token':access}:{}),...(key?{'Idempotency-Key':key}:{})},...(body?{body:JSON.stringify(body)}:{}),redirect:'error',signal:AbortSignal.timeout(30000)});
 return {status:r.status,data:await r.json()};
}
async function provider(p,path){
 const r=await fetch(providers[p]+'/api/v1/interop/'+path,{headers:{Authorization:'Bearer '+token},redirect:'error',signal:AbortSignal.timeout(10000)});
 assert.equal(r.status,200);return r.json();
}
for(const p of Object.keys(providers)){const c=await provider(p,'capabilities');assert.equal(c.durableStorage,true);assert.equal(c.paymentSupported,true);assert.equal(c.paymentMode,'simulated');}
const start=day(70),end=day(72),visit=day(71),region='Sleman',regionId='diy:kabupaten-sleman';
const q='/rentals/vehicles?'+new URLSearchParams({startDate:start,endDate:end,type:'motor',withDriver:'false'});
const v=(await call(q)).data.vehicles.find(x=>x.available);assert.ok(v);
const b=await call('/rentals/bookings',{method:'POST',key:crypto.randomUUID(),body:{vehicleId:v.id,startDate:start,endDate:end,withDriver:false,customerName:'Synthetic Origin QA',customerPhone:'080000000000',paymentMethod:'cash_on_pickup',expectedTotalPrice:v.totalPrice}});
assert.equal(b.status,201);assert.equal(b.data.originCheckout,true);assert.deepEqual(b.data.directBookingProviders,['hotel','wisata']);
const access=b.data.accessToken,path='/rentals/bookings/'+b.data.bookingId;
const direct=(p,action,extra={})=>call(path+'/options',{method:'POST',access,body:{provider:p,directAction:action,...extra}});
const picks=[];
for(const [p,a,z,qty] of [['hotel',start,end,1],['hotel',start,end,1],['wisata',start,start,1],['wisata',visit,visit,2]]){
 const query='offers?'+new URLSearchParams({startDate:a,endDate:z,regionId,quantity:String(qty),entityType:p==='hotel'?'lodging':'tourist_attraction',limit:'40'});
 const before=await provider(p,query);
 const r=await direct(p,'offers',{region,startDate:a,endDate:z,quantity:qty});
 assert.equal(r.status,200,JSON.stringify(r.data));const o=r.data.offers.find(o=>p!=='hotel'||!picks.some(x=>x.p===p&&x.o.resourceId===o.resourceId));assert.ok(o,'distinct fixture offer');
 const original=before.offers.find(x=>x.resourceId===o.resourceId);assert.ok(original);assert.equal(original.totalPrice,o.totalPrice);
 picks.push({p,query,o,remaining:original.remaining,qty});
}
const payload={method:'cash_on_pickup',consent:true,email:'synthetic-origin@example.test',addons:picks.map(({p,o})=>({provider:p,offerKey:o.offerKey,expectedTotalPrice:o.totalPrice}))};
assert.equal((await call(path+'/origin-checkout',{method:'POST',body:payload,access:'wrong-token-long-enough'})).status,404);
const result=await call(path+'/origin-checkout',{method:'POST',body:payload,access});
const d=result.data;console.log('Actual Transport origin checkout:',result.status,d.status,d.addons?.map(x=>[x.provider,x.state,x.errorCode]));
assert.equal(result.status,200);assert.equal(d.status,'CONFIRMED');assert.equal(d.order.paymentState,'paid');
assert.equal(d.order.totalPrice,b.data.totalPrice+picks.reduce((n,x)=>n+x.o.totalPrice,0));assert.equal(d.order.allocatedTotal,d.order.totalPrice);assert.equal(d.order.pendingAllocation,0);assert.ok(d.order.paymentReference);
assert.equal(d.addons.length,4);for(const p of ['hotel','wisata'])assert.equal(d.addons.filter(i=>i.provider===p).length,2);assert.ok(d.addons.every(x=>x.state==='CONFIRMED'&&x.paymentState==='paid'&&x.voucherCode));
async function stock(){
 for(const x of picks){const fresh=await provider(x.p,x.query);assert.equal(fresh.offers.find(o=>o.resourceId===x.o.resourceId)?.remaining??0,x.remaining-x.qty);}
 const fresh=(await call(q)).data.vehicles.find(x=>x.id===v.id);assert.equal(fresh?.unitsAvailable??0,v.unitsAvailable-1);
}
await stock();
assert.deepEqual((await call(path+'/origin-checkout',{method:'POST',access,body:{...payload,addons:[...payload.addons].reverse()}})).data,d);
assert.deepEqual((await call(path+'/origin-checkout',{access})).data,d);
const lookup=await call('/rentals/lookup',{method:'POST',body:{bookingId:b.data.bookingId,customerPhone:'080000000000'}});
assert.equal(lookup.status,200);assert.equal(lookup.data.paymentChannel,'origin_simulated');assert.deepEqual(lookup.data.originBasket,d);assert.equal(lookup.data.accessToken,undefined);await stock();
console.log('PASS E1 LOCAL TRN: primary rental + two hotel + two Wisata lines; verified paid receipts, exact allocation, stock, replay and masked invoice lookup');

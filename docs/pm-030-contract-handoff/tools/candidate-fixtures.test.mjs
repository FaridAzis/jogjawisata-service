// Synthetic, disposable test provider; never a deployed service.
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test} from 'node:test';
const TOKEN='fixture-partner-token-1234567890',OTHER='fixture-other-token-1234567890',FEED='fixture-event-reader-token-1234567890';
const CHECKER=fileURLToPath(new URL('./interop-contract-check.mjs',import.meta.url));
async function fixture(version){
 const modern=version==='0.3.0',holds=new Map(),offers=new Set(),keys=new Map(),events=[];
 let counter=0,optionalCalls=0;
 const snapshot=h=>({holdId:h.holdId,offerId:h.offerId,externalRef:h.externalRef,reservationState:h.state,paymentState:h.paymentState,totalPrice:10000,currency:'IDR',expiresAt:h.expiresAt,...(h.voucher?{voucher:h.voucher}:{}),...(h.payment?{payment:h.payment}:{})});
 const remaining=()=>2-[...holds.values()].filter(h=>['awaiting_payment','reserved'].includes(h.state)).length;
 const emit=h=>events.push({eventId:'hotel:'+(events.length+1),sequence:events.length+1,provider:'hotel',type:events.length?'booking.changed':'booking.created',schemaVersion:'1',resourceId:'R1',visitDate:h.date,quantity:1,status:h.state,paymentState:h.paymentState,occurredAt:new Date().toISOString()});
 const server=createServer(async(req,res)=>{
  const send=(status,data)=>{res.writeHead(status,{'Content-Type':'application/json'});res.end(JSON.stringify(data));};
  const error=(status,code)=>send(status,{code,message:'Synthetic fixture rejection'});
  try{
   const u=new URL(req.url,'http://127.0.0.1'),p=u.pathname.replace('/api/v1/interop',''),token=req.headers.authorization,key=req.headers['idempotency-key'];
   if(p==='/booking-events'){
    optionalCalls++;
    if(!modern||token!=='Bearer '+FEED)return error(401,'UNAUTHORIZED');
    const after=Number(u.searchParams.get('after')),limit=Number(u.searchParams.get('limit')),rows=events.filter(e=>e.sequence>after);
    const page=rows.slice(0,limit);return send(200,{events:page,nextCursor:page.at(-1)?.sequence??after,hasMore:rows.length>limit});
   }
   if(![TOKEN,OTHER].map(x=>'Bearer '+x).includes(token))return error(401,'UNAUTHORIZED');
   if(p==='/capabilities')return send(200,{contract:version,provider:'hotel',entityTypes:['lodging'],holds:true,holdTtlMinutes:15,durableStorage:true,location:'region',...(modern?{paymentSupported:true,paymentMode:'simulated',bookingEvents:true,cancelSupported:true}:{})});
   if(p==='/offers'){
    const date=u.searchParams.get('startDate'),end=u.searchParams.get('endDate');
    if(!/^\d{4}-\d{2}-\d{2}$/.test(date||''))return error(400,'INVALID_DATES');
    const id='offer-fixture-'+(++counter);offers.add(id);
    return send(200,{provider:'hotel',generatedAt:new Date().toISOString(),offers:remaining()>0?[{offerId:id,provider:'hotel',entityType:'lodging',resourceId:'R1',regionId:'diy:kabupaten-sleman',name:'Fixture',description:'',imageUrl:null,price:10000,priceUnit:'night',currency:'IDR',period:{startDate:date,endDate:end},totalPrice:10000,available:true,remaining:remaining(),location:{lat:null,lng:null},attributes:{}}]:[]});
   }
   let b={};
   if(req.method==='POST'){let raw='';for await(const c of req)raw+=c;b=raw?JSON.parse(raw):{};if(!/^[A-Za-z0-9_-]{16,100}$/.test(key||''))return error(400,'IDEMPOTENCY_REQUIRED');}
   if(p==='/holds'&&req.method==='POST'){
    if(b.consent!==true)return error(400,'CONSENT_REQUIRED');
    if(!/^[A-Za-z0-9_-]{1,64}$/.test(b.externalRef||''))return error(400,'INVALID_HOLD');
    const scope=token+':'+p+':'+key,old=keys.get(scope),body=JSON.stringify(b);
    if(old)return old.body===body?send(200,old.data):error(409,'IDEMPOTENCY_CONFLICT');
    if(!offers.has(b.offerId))return error(422,'INVALID_OFFER');
    if(remaining()<1)return error(409,'NOT_AVAILABLE');
    const h={holdId:'H-'+(++counter),offerId:b.offerId,externalRef:b.externalRef,state:'awaiting_payment',paymentState:'unpaid',expiresAt:new Date(Date.now()+900000).toISOString(),token,date:'2027-01-05'};
    holds.set(h.holdId,h);emit(h);const data=snapshot(h);keys.set(scope,{body,data});return send(201,data);
   }
   const m=/^\/holds\/([^/]+)(?:\/(confirm|release|cancel))?$/.exec(p);
   const h=m&&holds.get(m[1]);
   if(!h||h.token!==token)return error(404,'NOT_FOUND');
   if(!m[2]&&req.method==='GET')return send(200,snapshot(h));
   if(req.method!=='POST')return error(404,'NOT_FOUND');
   const scope=token+':'+p+':'+key,body=JSON.stringify(b),old=keys.get(scope);
   if(old)return old.body===body?send(200,old.data):error(409,'IDEMPOTENCY_CONFLICT');
   if(m[2]==='release'){
    if(h.state==='reserved')return error(409,'ALREADY_CONFIRMED');
    if(h.state!=='cancelled'){h.state='cancelled';emit(h);}return send(200,snapshot(h));
   }
   if(m[2]==='confirm'){
    if(h.state==='cancelled')return error(409,'HOLD_RELEASED');
    if(b.payment){
     optionalCalls++;
     if(!modern||b.payment.amount!==10000)return error(400,'INVALID_PAYMENT');
     h.paymentState='paid';h.payment={method:'simulated',reference:b.payment.reference,paidAt:new Date().toISOString()};
    }
    if(h.state!=='reserved'){h.state='reserved';h.voucher={code:'V-'+h.holdId,note:'Synthetic voucher'};emit(h);}
    const data=snapshot(h);keys.set(scope,{body,data});return send(200,data);
   }
   optionalCalls++;
   if(!modern||h.state!=='reserved'||h.paymentState!=='paid')return error(409,'CANCEL_NOT_ALLOWED');
   h.state='cancelled';h.paymentState='refunded';emit(h);
   const data={reservationState:'cancelled',paymentState:'refunded',refundAmount:10000};
   keys.set(scope,{body,data});return send(200,data);
  }catch(e){console.error(e.message);return error(500,'FIXTURE_FAILURE');}
 });
 await new Promise((resolve,reject)=>server.listen(0,'127.0.0.1',resolve).on('error',reject));
 return {server,base:'http://127.0.0.1:'+server.address().port,optionalCalls:()=>optionalCalls};
}
async function run(f,modern,confirm=true){
 return await new Promise((resolve,reject)=>{
  const args=[CHECKER,'--base',f.base,'--token',TOKEN,'--token2',OTHER,'--start','2027-01-05',...(confirm?['--confirm']:[]),...(modern?['--event-token',FEED]:[])];
  const p=spawn(process.execPath,args,{stdio:['ignore','pipe','pipe']});let out='';
  p.stdout.on('data',x=>out+=x);p.stderr.on('data',x=>out+=x);p.on('error',reject);p.on('close',code=>resolve({code,out}));
 });
}
for(const version of ['0.2.0','0.3.0'])test('candidate checker against disposable '+version+' fixture',async()=>{
 const f=await fixture(version);
 try{
  const result=await run(f,version==='0.3.0');
  console.log(result.out);
  assert.equal(result.code,0,result.out);assert.match(result.out,/0 failed/);
  if(version==='0.2.0'){assert.match(result.out,/SKIP  11 booking events/);assert.match(result.out,/SKIP  12 simulated payment/);assert.match(result.out,/SKIP  13 cancellation/);assert.equal(f.optionalCalls(),0);}
  else{assert.match(result.out,/PASS  11 next page monotonic/);assert.match(result.out,/PASS  12 wrong amount leaves hold unpaid/);assert.match(result.out,/PASS  13 identical cancellation replay/);assert.ok(f.optionalCalls()>0);}
 }finally{await new Promise(resolve=>f.server.close(resolve));}
});

// Review-only candidate. New operations are capability-gated and mutation checks opt in.
// The caller restricts HTTP to a disposable local provider; no deployed transactions.
import {randomUUID} from 'node:crypto';
export async function checkOptional({caps,call,check,rec,newKey,customer,qs,token2,eventToken,mutations,validateEvent,validateCancel,validateHold,cleanup}){
 const skip=(name,why)=>rec(name,null,why);
 const path='/booking-events?after=0&limit=1';
 if(caps.bookingEvents!==true)skip('11 booking events','not advertised');
 else {
   check('11 transaction credential cannot read feed',(await call(path)).status===401,'expected separate reader credential');
   check('11 missing reader credential rejected',(await call(path,{token:null})).status===401,'expected 401');
   if(!eventToken)check('11 configured reader credential',false,'advertised feed requires --event-token');
   else {
     const response=await call(path,{token:eventToken});
     const p=response.data;
     const valid=response.status===200&&validateEvent(p)&&p.events.length<=1&&p.events.every(e=>e.provider===caps.provider&&e.eventId===caps.provider+':'+e.sequence)&&p.nextCursor===(p.events.at(-1)?.sequence??0)&&(!p.hasMore||p.events.length>0);
     check('11 valid event page and cursor',valid,'invalid event response');
     if(valid){
       const next=await call('/booking-events?after='+p.nextCursor+'&limit=1',{token:eventToken});
       const n=next.data;
       check('11 next page monotonic',next.status===200&&validateEvent(n)&&n.events.length<=1&&n.events.every(e=>e.provider===caps.provider&&e.eventId===caps.provider+':'+e.sequence&&e.sequence>p.nextCursor)&&n.nextCursor===(n.events.at(-1)?.sequence??p.nextCursor)&&(!n.hasMore||n.events.length>0),'invalid next page');
     }
   }
 }
 const pay=caps.paymentSupported===true;
 const cancel=caps.cancelSupported===true;
 if(!pay)skip('12 simulated payment','not advertised');
 if(!cancel)skip('13 cancellation','not advertised');
 if(!pay&&!cancel)return;
 if(!mutations){if(pay)skip('12 simulated payment','requires --confirm on disposable local fixture');if(cancel)skip('13 cancellation','requires --confirm on disposable local fixture');return;}
 if(!pay||caps.paymentMode!=='simulated'){
   if(pay)check('12 supported mode',false,'expected simulated');
   if(cancel)check('13 paid cancellation prerequisite',false,'paid cancellation requires simulated payment fixture');
   return;
 }
 const o=(await call('/offers?'+qs)).data?.offers?.find(x=>x.available&&x.remaining>=1);
 if(!o){check('12 available test offer',false,'no fixture offer');return;}
 const stock=async()=>{const x=await call('/offers?'+qs);if(x.status!==200||!Array.isArray(x.data?.offers))throw Error('stock read failed');return x.data.offers.find(y=>y.resourceId===o.resourceId)?.remaining??0};
 const created=await call('/holds',{method:'POST',key:newKey(),body:{offerId:o.offerId,externalRef:'CT-'+randomUUID(),consent:true,customer}});
 const h=created.data;
 if(created.status!==201||!validateHold(h)||h.reservationState!=='awaiting_payment'){check('12 test hold created',false,'invalid hold');return;}
 cleanup.push(h.holdId);
 const base='/holds/'+encodeURIComponent(h.holdId);
 const ref='PAY-'+randomUUID();
 const cancelBody={reason:'customer_request',refund:{method:'simulated',reference:'REF-'+randomUUID()}};
 if(cancel){
   const before=await call(base);
   const x=await call(base+'/cancel',{method:'POST',key:newKey(),body:cancelBody});
   const after=await call(base);
   check('13 cannot cancel unpaid hold',x.status===409&&x.data?.code==='CANCEL_NOT_ALLOWED'&&before.status===200&&after.status===200&&after.data?.reservationState==='awaiting_payment'&&after.data?.paymentState==='unpaid','invalid unpaid cancellation');
 }
 const wrong=await call(base+'/confirm',{method:'POST',key:newKey(),body:{payment:{method:'simulated',reference:ref,amount:h.totalPrice+1}}});
 const read=await call(base);
 const unchanged=wrong.status===400&&wrong.data?.code==='INVALID_PAYMENT'&&read.status===200&&validateHold(read.data)&&read.data.holdId===h.holdId&&read.data.reservationState==='awaiting_payment'&&read.data.paymentState==='unpaid'&&read.data.totalPrice===h.totalPrice;
 check('12 wrong amount leaves hold unpaid',unchanged,'expected 400 INVALID_PAYMENT and unchanged hold');
 if(!unchanged)return;
 const key=newKey(),body={payment:{method:'simulated',reference:ref,amount:h.totalPrice}};
 const confirmed=await call(base+'/confirm',{method:'POST',key,body});
 const paid=confirmed.status===200&&confirmed.data?.holdId===h.holdId&&confirmed.data?.reservationState==='reserved'&&confirmed.data?.paymentState==='paid'&&confirmed.data?.payment?.reference===ref&&!!confirmed.data?.voucher?.code;
 check('12 simulated payment exact reference and voucher',paid,'invalid payment proof');
 if(!paid)return;
 const replay=await call(base+'/confirm',{method:'POST',key,body});
 check('12 identical confirm replay',replay.status===200&&replay.data?.holdId===h.holdId&&replay.data?.payment?.reference===ref&&replay.data?.voucher?.code===confirmed.data.voucher.code,'replay changed proof');
 const changed=await call(base+'/confirm',{method:'POST',key,body:{payment:{...body.payment,reference:'PAY-'+randomUUID()}}});
 check('12 changed confirm replay rejected',changed.status===409&&changed.data?.code==='IDEMPOTENCY_CONFLICT','expected conflict');
 if(!cancel)return;
 if(token2){
   const x=await call(base+'/cancel',{method:'POST',key:newKey(),body:cancelBody,token:token2});
   check('13 other partner cannot cancel',x.status===404,'expected 404');
 }else skip('13 other partner cannot cancel','pass --token2');
 const beforeStock=await stock(),ck=newKey();
 const c=await call(base+'/cancel',{method:'POST',key:ck,body:cancelBody});
 const valid=c.status===200&&validateCancel(c.data)&&c.data.refundAmount<=h.totalPrice;
 check('13 provider cancellation and refund amount',valid,'invalid cancellation result');
 if(!valid)return;
 const afterStock=await stock();
 const current=await call(base);
 check('13 cancellation persists and stock restored once',current.status===200&&current.data?.reservationState==='cancelled'&&current.data?.paymentState===c.data.paymentState&&afterStock===beforeStock+1,'invalid stock or terminal state');
 const again=await call(base+'/cancel',{method:'POST',key:ck,body:cancelBody});
 check('13 identical cancellation replay',again.status===200&&again.data?.refundAmount===c.data.refundAmount&&again.data?.paymentState===c.data.paymentState&&await stock()===afterStock,'replay changed refund or stock');
 const conflict=await call(base+'/cancel',{method:'POST',key:ck,body:{...cancelBody,refund:{...cancelBody.refund,reference:'REF-'+randomUUID()}}});
 check('13 changed cancellation replay rejected',conflict.status===409&&conflict.data?.code==='IDEMPOTENCY_CONFLICT'&&await stock()===afterStock,'expected conflict, no extra stock');
}

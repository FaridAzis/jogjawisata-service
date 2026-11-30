// Read-only ingress check. No credentials, redirects, mutation, or production host.
import {writeFileSync} from 'node:fs';
const providers = [
  {name:'JogjaStay',origin:'https://jogjastay-interop-02.jogjawisata.workers.dev'},
  {name:'JogjaTrans',origin:'https://jogjatrans-interop-02.jogjawisata.workers.dev'},
  {name:'JogjaWisata',origin:'https://jogjawisata-interop-staging.vercel.app'}
];
const checks = [
  {name:'health',path:'/api/v1/health',expected:200},
  {name:'missing partner token',path:'/api/v1/interop/capabilities',expected:401},
  {name:'invalid partner token',path:'/api/v1/interop/capabilities',expected:401,invalid:true}
];
async function probe(provider,check) {
  const result={provider:provider.name,origin:provider.origin,check:check.name,expected:check.expected,pass:false};
  const start=Date.now();
  try {
    const response=await fetch(provider.origin+check.path,{
      method:'GET',redirect:'error',signal:AbortSignal.timeout(45000),
      headers:{Accept:'application/json',...(check.invalid?{Authorization:'Bearer invalid-readonly-ci-credential'}:{})}
    });
    result.status=response.status;
    result.json=response.headers.get('content-type')?.includes('application/json')===true;
    let body;
    if(result.json) body=await response.json();
    result.pass=response.status===check.expected && result.json && !!body && typeof body==='object';
    // Require an application-generated JSON authentication error, not an edge login.
    if(check.expected===401) {
      result.applicationCode=typeof body?.code==='string' && /^[A-Z_]{1,80}$/.test(body.code)?body.code:null;
      // Contract 0.2 checker requires HTTP 401 for missing/wrong token;
      // canonical error.schema.json permits stable uppercase codes and requires message.
      // Preserve the observed legacy JogjaStay INVALID_TOKEN code for invalid credentials only.
      const allowedCode=result.applicationCode==='UNAUTHORIZED' ||
        (provider.name==='JogjaStay' && check.invalid===true && result.applicationCode==='INVALID_TOKEN');
      result.pass &&= allowedCode && typeof body?.message==='string' && body.message.length>0;
    }
    if(check.name==='readiness') {
      result.durableStorage=body?.durableStorage===true;
      result.simulation=body?.simulation===true;
      result.contract=body?.contract==='0.2.0'?'0.2.0':body?.contract==='0.3.0'?'0.3.0':null;
      result.pass &&= body?.ready===true && result.durableStorage && result.simulation && !!result.contract;
    }
  } catch(e) {
    result.error=e.name;
  }
  result.latencyMs=Date.now()-start;
  return result;
}
const results=await Promise.all(providers.map(async p=>{
  const out=[];
  for(const c of checks)out.push(await probe(p,c));
  if(p.name==='JogjaWisata')out.push(await probe(p,{name:'readiness',path:'/api/v1/readiness',expected:200}));
  return out;
})).then(groups=>groups.flat());
const summary={timestamp:new Date().toISOString(),candidateSource:process.env.GITHUB_SHA||null,scope:'public ingress only; no valid credentials; no booking mutations; not canonical checker acceptance',passed:results.filter(r=>r.pass).length,failed:results.filter(r=>!r.pass).length,results};
writeFileSync('staging-ingress-evidence.json',JSON.stringify(summary,null,2)+'\n');
console.log(JSON.stringify(summary,null,2));
if(summary.failed)process.exitCode=1;

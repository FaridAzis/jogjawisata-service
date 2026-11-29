#!/usr/bin/env node
// Operator-run HTTPS acceptance. Never point at a production service.
import { execFileSync } from 'node:child_process';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
const origin = 'https://jogjawisata-interop-staging.vercel.app';
const canonical = 'b269f1b2e53d032ab3bb4b97796aa2bccb157fe5';
const primary = process.env.WISATA_STAGING_PARTNER_TOKEN;
const second = process.env.WISATA_STAGING_SECOND_PARTNER_TOKEN;
const bypass = process.env.VERCEL_AUTOMATION_BYPASS_SECRET;
if (!primary || !second || primary === second || primary.length < 24 || second.length < 24) {
  throw new Error('Two distinct authorized staging partner tokens required via environment');
}
const rawFetch = globalThis.fetch;
globalThis.fetch = (input, init = {}) => {
  const url = new URL(typeof input === 'string' || input instanceof URL ? input : input.url);
  if (url.origin !== origin) throw new Error('Unexpected origin; refusing network request');
  const headers = new Headers(init.headers);
  if (bypass) headers.set('x-vercel-protection-bypass', bypass);
  return rawFetch(input, {...init, headers, redirect: 'error', signal: AbortSignal.timeout(45000)});
};
async function get(path, token) {
  const r = await fetch(origin + path, {headers: {Accept:'application/json', ...(token ? {Authorization:'Bearer '+token} : {})}});
  let body;
  try { body = await r.json(); } catch { throw new Error('Non-JSON response: check Vercel deployment access'); }
  return {status:r.status, body};
}
function requireCondition(ok, message) { if (!ok) throw new Error(message); }
const ready = await get('/api/v1/readiness');
requireCondition(ready.status === 200 && ready.body.ready === true && ready.body.durableStorage === true && ready.body.simulation === true && ready.body.contract === '0.2.0', 'Staging not ready, aborting');
const capPath = '/api/v1/interop/capabilities';
for (const token of [undefined,'invalid-test-token-do-not-use-000000']) {
  const r = await get(capPath,token);
  requireCondition(r.status === 401 && r.body.code === 'UNAUTHORIZED','Anonymous or invalid token was not rejected by application');
}
for (const token of [primary, second]) {
  const r = await get(capPath,token), c = r.body;
  requireCondition(r.status === 200 && c.provider === 'wisata' && c.contract === '0.2.0' && c.durableStorage === true && c.holds === true && c.holdTtlMinutes === 15 && c.paymentSupported === true && c.paymentMode === 'simulated', 'Authenticated capabilities check failed');
}
console.log('PASS HTTPS readiness, unauthorized rejection, two independent partner credentials and simulated payment capabilities');
if (!process.argv.includes('--execute-approved-fixture')) {
  console.log('READ-ONLY: canonical mutation checker not executed'); process.exit(0);
}
const root = resolve(process.env.CANONICAL_CHECKER_DIR || '');
requireCondition(!!process.env.CANONICAL_CHECKER_DIR && execFileSync('git',['-C',root,'rev-parse','HEAD'],{encoding:'utf8'}).trim() === canonical, 'Canonical checkout must be pinned to approved baseline');
requireCondition(execFileSync('git',['-C',root,'status','--porcelain','--untracked-files=no'],{encoding:'utf8'}).trim() === '', 'Canonical checkout has modified tracked files');
const date = process.env.WISATA_QA_DATE, region = process.env.WISATA_QA_REGION;
requireCondition(/^\d{4}-\d{2}-\d{2}$/.test(date || '') && Date.parse(date) > Date.now() && /^diy:[a-z0-9-]+$/.test(region || ''), 'Explicit approved future fixture date and region required');
const checker = resolve(root,'tools/interop-contract-check.mjs');
// Keep credentials out of shell arguments, URLs, and the repository.
process.argv = [process.execPath,checker,'--base',origin,'--token',primary,'--token2',second,'--entity','tourist_attraction','--region',region,'--start',date];
if (process.env.WISATA_QA_CONFIRM === 'true') process.argv.push('--confirm');
await import(pathToFileURL(checker).href);

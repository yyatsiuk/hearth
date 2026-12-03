// Exercise the extension's request-stage decisions without sending a network request.
import assert from 'node:assert/strict';
import {OwnedTab} from '../../src/hearth/connected_browser/extension/owned-tab.js';

const urls = ['https://app.example', 'https://granted.private.example:9000'];
const policy = {domains: ['private.example'], labels: ['portal'], allow: ['docs.private.example'], per_site:true};
const owner = new OwnedTab({resource_policy: policy}, {}, origin => urls.includes(origin));
let patterns;
globalThis.chrome = {
  windows: {getAll: () => [{id:5, focused:true}]},
  tabs: {create: () => ({id:12})},
  debugger: {attach() {}},
  storage: {session:{set() {}}},
  declarativeNetRequest: {updateSessionRules() {}},
};
owner.command = (method, params) => {
  if (method === 'Page.getFrameTree') return {frameTree:{frame:{id:'root'}}};
  if (method === 'Fetch.enable') patterns = params.patterns;
};
await owner.open();
assert.deepEqual(patterns.filter(p => p.urlPattern), [
  {urlPattern:'*private.example*', requestStage:'Request'},
  {urlPattern:'*portal*', requestStage:'Request'},
]);
for (const [url, allowed] of [
  ['https://assets.private.example/style.css', false],
  ['https://accounts.portal.example./style.css', false],
  ['https://docs.private.example/style.css', true],
  ['https://child.docs.private.example/style.css', false],
  ['https://granted.private.example:9000/style.css', true],
  ['https://granted.private.example:9001/style.css', false],
  ['https://api.app.example/v1/items', true],
  ['https://cdn.example/private.example/style.css', true],
]) {
  let decision;
  owner.command = (method, params) => { decision = {method, params}; };
  await owner.paused({requestId:'sample', resourceType:'Stylesheet', request:{url, method:'GET'}, frameId:'root'});
  assert.equal(decision?.method, allowed ? 'Fetch.continueRequest' : 'Fetch.failRequest', url);
}
// In any-site mode, access to the whole web is never a per-site exception.
owner.resourcePolicy = {...policy, per_site:false};
let method;
owner.command = command => { method = command; };
await owner.paused({requestId:'any', resourceType:'Fetch', request:{url:urls[1], method:'GET'}, frameId:'root'});
assert.equal(method, 'Fetch.failRequest');
owner.pending.set('legacy', {requestId:'legacy', origin:urls[0]});
owner.cancel = reason => { owner.reason = reason; };
await owner.decision({request:'legacy', allowed:true});
assert.equal(owner.reason, 'policy_denied');
console.log('9 owned-tab resource authorization decisions passed');

// A GET form navigates like a link; any other main-frame request stays in the browser.
import assert from 'node:assert/strict';
import {OwnedTab} from '../../src/hearth/connected_browser/extension/owned-tab.js';

const policy = {domains: [], labels: [], allow: [], per_site: true};
let rules;
globalThis.chrome = {
  windows: {getAll: () => [{id: 5, focused: true}]},
  tabs: {create: () => ({id: 12})},
  debugger: {attach() {}},
  storage: {session: {set() {}}},
  declarativeNetRequest: {updateSessionRules(update) { rules = update; }},
};
const owner = new OwnedTab({resource_policy: policy}, {}, () => true);
owner.command = method => method === 'Page.getFrameTree' ? {frameTree: {frame: {id: 'root'}}} : undefined;
await owner.open();
// Reddit's visitor check submits a hidden GET form; the sandbox must let it run.
const csp = rules.addRules[0].action.responseHeaders[0].value;
assert.match(csp, /\bsandbox allow-scripts allow-same-origin allow-forms;/);
for (const kept of ['allow-popups', 'allow-downloads', 'allow-top-navigation', 'allow-modals']) {
  assert.ok(!csp.includes(kept), kept);
}

let calls = [];
let reason = null;
owner.cancel = value => { reason = value; };
owner.command = (method, params) => { calls.push({method, params}); };
owner.port = {postMessage(message) { calls.push({method: 'authorize', params: message}); }};
const before = owner.navigation;
// The page under way has its response; Chrome stops its parser when the form request starts.
owner.response = {status: 200, headers: {}};
owner.domAt = 0;
await owner.paused({requestId: 'post', resourceType: 'Document', frameId: 'root',
  request: {url: 'https://example.com/post', method: 'POST'}});
assert.equal(reason, null);
assert.deepEqual(calls, [{method: 'Fetch.fulfillRequest', params: {requestId: 'post', responseCode: 204}}]);
assert.equal(owner.navigation, before);
// DOMContentLoaded will never fire for a stopped parser: the page as parsed is ready to settle.
assert.ok(owner.domAt > 0);

calls = [];
await owner.paused({requestId: 'get', resourceType: 'Document', frameId: 'root',
  request: {url: 'https://example.com/a?solution=1', method: 'GET'}});
assert.equal(reason, null);
assert.equal(calls[0].method, 'authorize');
assert.equal(calls[0].params.url, 'https://example.com/a?solution=1');

// The 204 never replaces the page: its status and headers are not the document's.
owner.response = {status: 200, headers: {}};
await owner.event('Network.responseReceived', {type: 'Document', frameId: 'root',
  requestId: 'post', response: {status: 204, headers: {}}});
assert.equal(owner.response.status, 200);
console.log('owned-tab form navigation decisions passed');

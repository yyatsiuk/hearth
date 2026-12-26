// What the extension tells its window, with Chrome's APIs stubbed.
import assert from 'node:assert/strict';

const session = {};
const tabs = [];
let colour;
globalThis.chrome = {
  runtime: {getManifest: () => ({version: '9.9.9'}), getURL: path => 'chrome-extension://x/' + path},
  storage: {session: {
    get: async () => ({...session}),
    set: async values => { Object.assign(session, values); },
  }},
  action: {
    setBadgeBackgroundColor: async value => { colour = value.color; },
  },
  tabs: {create: async value => { tabs.push(value.url); }},
};
const situation = await import('../../src/hearth/connected_browser/extension/situation.js');
await situation.load();
assert.equal(colour, '#EA580C');

const state = {paused: false, resuming: false, protectedRules: null, reading: undefined};
const problem = () => situation.fields(state).problem;
for (const [error, expected] of [
  ['Specified native messaging host not found.', 'missing'],
  ['Access to the specified native messaging host is forbidden.', 'missing'],
  ['Native host has exited.', 'silent'],
  ['Error when communicating with the native messaging host.', 'silent'],
  [undefined, 'silent'],
]) {
  situation.failed(error);
  assert.equal(problem(), expected, String(error));
}
assert.equal(session.problem, 'silent'); // A suspended worker keeps it.
assert.equal(situation.fields({...state, paused: true}).problem, '');
assert.equal(situation.fields({...state, resuming: true}).problem, '');

assert.deepEqual(situation.fields({...state, protectedRules: 3, reading: 'http://a.example:81/private?q=1'}), {
  paused: false, problem: 'silent', anySite: true, reading: 'a.example', lastAttempt: null, version: '9.9.9',
});
assert.equal(situation.fields({...state, stuck: true, resuming: true}).problem, 'stuck');
assert.equal(situation.fields({...state, stuck: true, paused: true}).problem, '');

const url = 'https://b.example/private/page?token=1';
function outcome(result, read = {}, paused = false) {
  situation.attempted({url, ...read}, result, paused);
  const {at, host, ...rest} = session.lastAttempt;
  assert.equal(host, 'b.example');
  assert(Date.now() - at < 1000);
  assert.deepEqual(situation.fields(state).lastAttempt, session.lastAttempt);
  return rest.ok ? 'ok' : rest.reason;
}
const ready = {type: 'capture_ready'};
const error = reason => ({type: 'error', reason});
assert.equal(outcome(ready, {response: {status: 200}}), 'ok');
assert.equal(outcome(ready, {response: {status: 200}, checkShown: true}), 'check');
assert.equal(outcome(ready, {response: {status: 403}}), 'refused');
assert.equal(outcome(ready, {response: {status: 500}}), 'failed');
assert.equal(outcome(error('timeout'), {checkShown: true}), 'check');
assert.equal(outcome(error('cancelled'), {checkShown: true}), 'cancelled');
assert.equal(outcome(error('disconnected'), {}, true), 'cancelled');
for (const [reason, expected] of [
  ['timeout', 'slow'], ['rate_limited', 'refused'], ['origin_not_granted', 'not_allowed'],
  ['policy_denied', 'blocked'], ['cancelled', 'cancelled'], ['disconnected', 'failed'],
  ['navigation_failed', 'failed'], ['unsupported_document', 'failed'], ['capture_failed', 'failed'],
  ['frame_isolation_failed', 'failed'], ['too_large', 'failed'], ['browser_unavailable', 'failed'],
]) assert.equal(outcome(error(reason)), expected, reason);

// The refused origin names the site shown, after a redirect too. Never a path, and only when known.
const refused = 'http://c.example:81';
situation.attempted({url, refused}, error('origin_not_granted'), false);
assert.equal(session.lastAttempt.origin, refused);
assert.equal(session.lastAttempt.host, 'c.example');
for (const [read, reason] of [[{}, 'origin_not_granted'], [{refused}, 'policy_denied'], [{refused}, 'timeout']]) {
  situation.attempted({url, ...read}, error(reason), false);
  assert(!('origin' in session.lastAttempt), reason);
  assert.equal(session.lastAttempt.host, 'b.example');
}
// A redirect also names the site that was asked for.
situation.attempted({url, refused}, error('origin_not_granted'), false);
assert.equal(session.lastAttempt.asked, 'b.example');
situation.attempted({url, refused: 'https://b.example'}, error('origin_not_granted'), false);
assert(!('asked' in session.lastAttempt));
// hearth refused a site before any read reached this Chrome.
situation.refused('https://d.example:8443');
{
  const {at, ...rest} = session.lastAttempt;
  assert(Date.now() - at < 1000);
  assert.deepEqual(rest, {host: 'd.example', ok: false, reason: 'not_allowed', origin: 'https://d.example:8443'});
}
assert(!JSON.stringify(session).includes('private'));

situation.welcome({reason: 'update'}, true);
situation.welcome({reason: 'install'}, false);
assert.deepEqual(tabs, []);
situation.welcome({reason: 'install'}, true);
assert.deepEqual(tabs, ['chrome-extension://x/popup.html?welcome']);

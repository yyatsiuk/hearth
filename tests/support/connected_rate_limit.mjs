// Exercise the extension's response-stage rate-limit decision without a network request.
import assert from 'node:assert/strict';
import {OwnedTab} from '../../src/hearth/connected_browser/extension/owned-tab.js';

const policy = {domains: [], labels: [], allow: [], per_site: true};
const later = new Date(Date.now() + 3600_000).toUTCString();
const earlier = new Date(Date.now() - 3600_000).toUTCString();
const cases = [
  // Reddit sends `retry-after: 0` on its ordinary pages and on its 301 and 302 redirects.
  [200, '0', null],
  [200, '120', null],
  [204, later, null],
  [301, '0', null],
  [302, earlier, null],
  [302, 'soon', null],
  [302, '60', 'rate_limited'],
  [307, later, 'rate_limited'],
  [429, undefined, 'rate_limited'],
  [429, '0', 'rate_limited'],
  [503, '30', 'rate_limited'],
  [503, '0', 'rate_limited'],
  [503, undefined, null],
  // GitHub's secondary rate limit answers 403 with Retry-After.
  [403, '60', 'rate_limited'],
];
for (const [status, retry, expected] of cases) {
  const owner = new OwnedTab({resource_policy: policy}, {}, () => true);
  owner.mainFrame = 'root';
  let reason = null;
  let method = null;
  owner.cancel = value => { reason = value; };
  owner.command = name => { method = name; };
  const responseHeaders = [{name: 'Content-Type', value: 'text/html; charset=utf-8'}];
  if (retry !== undefined) responseHeaders.push({name: 'Retry-After', value: retry});
  await owner.paused({
    requestId: 'sample', resourceType: 'Document', frameId: 'root',
    request: {url: 'https://example.com/a', method: 'GET'},
    responseStatusCode: status, responseHeaders,
  });
  const label = `HTTP ${status} Retry-After ${retry}`;
  assert.equal(reason, expected, label);
  assert.equal(method, expected ? null : 'Fetch.continueRequest', label);
  if (expected) assert.deepEqual(owner.rate, {http_status: status, retry_after: retry ?? null}, label);
}
console.log(`${cases.length} owned-tab rate-limit decisions passed`);

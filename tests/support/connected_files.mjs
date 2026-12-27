// Which answers leave Chrome as a file, and what ends one, with a fake debugger.
import assert from 'node:assert/strict';
import {OwnedTab} from '../../src/hearth/connected_browser/extension/owned-tab.js';
import {readsFile} from '../../src/hearth/connected_browser/extension/tab-file.js';

const site = 'https://example.com';
const reads = [
  ['application/pdf', '', '/a'], ['text/csv', 'attachment; filename="a.csv"', '/a'],
  ['text/plain', '', '/a'], ['application/json', '', '/a'], ['application/vnd.api+json', '', '/a'],
  ['application/xml', '', '/a'], ['application/vnd.ms-excel', '', '/a'],
  ['application/vnd.openxmlformats-officedocument.wordprocessingml.document', '', '/a'],
  ['application/octet-stream', 'attachment; filename="Year 1.XLSX"', '/a'],
  ['application/octet-stream', "attachment; filename*=UTF-8''r%C3%A9sum%C3%A9.pdf", '/a'],
  ['application/force-download', '', '/files/report.pdf'], ['', '', '/files/report.pdf'],
];
const refuses = [
  ['text/html', 'attachment; filename="a.html"', '/a.pdf'], ['application/xhtml+xml', '', '/a'],
  ['application/zip', 'attachment; filename="a.zip"', '/a.pdf'], ['application/zip', '', '/a'],
  ['application/octet-stream', 'attachment; filename="setup.exe"', '/a.pdf'],
  ['application/octet-stream', '', '/a'], ['video/mp4', '', '/a.pdf'], ['image/png', '', '/a'],
  ['image/svg+xml', '', '/a'], ['text/event-stream', '', '/a'], ['', '', '/a'],
];
for (const [mime, disposition, path] of reads) {
  assert.ok(readsFile(mime, disposition, site + path), `${mime} ${disposition} ${path}`);
}
for (const [mime, disposition, path] of refuses) {
  assert.ok(!readsFile(mime, disposition, site + path), `${mime} ${disposition} ${path}`);
}

async function answer({status = 200, headers = {}, parts = [], files = {max_bytes: 100},
  granted = () => true, used = true}) {
  const sent = [];
  const commands = [];
  const owner = new OwnedTab({id: 'one', url: site + '/start', files, resource_policy: {}},
    {postMessage: message => sent.push(message)}, granted);
  owner.captureDeadline = Date.now() + 5000;
  owner.mainFrame = 'root';
  if (used) owner.used.add(site);
  owner.command = async method => {
    commands.push(method);
    if (method === 'Fetch.takeResponseBodyAsStream') return {stream: 's'};
    if (method === 'IO.read') return parts.shift() ?? {data: '', eof: true};
  };
  await owner.paused({requestId: 'r', resourceType: 'Document', frameId: 'root',
    request: {url: site + '/report', urlFragment: '#page=2', method: 'GET'},
    responseStatusCode: status,
    responseHeaders: Object.entries(headers).map(([name, value]) => ({name, value}))});
  return {sent, commands, reason: owner.reason, ...owner.fileEnd};
}

const pdf = {'Content-Type': 'application/pdf'};
const bytes = Buffer.from([0x25, 0xff, 0x00, 0x41]);
// Chrome sends valid UTF-8 as text and any other bytes as base64; hearth gets the bytes.
let result = await answer({headers: {...pdf, 'Set-Cookie': 'private=1'}, parts: [
  {data: bytes.toString('base64'), base64Encoded: true, eof: false},
  {data: 'plain é\u0000', base64Encoded: false, eof: false}]});
assert.equal(result.reason, 'file_sent');
const [start, ...parts] = result.sent;
assert.deepEqual(start, {type: 'file_start', id: 'one', url: site + '/start', http_status: 200,
  headers: {'content-type': 'application/pdf'}, final_url: site + '/report#page=2', body_taken: true});
const body = Buffer.concat(parts.map(part => Buffer.from(part.data, 'base64')));
assert.deepEqual(body, Buffer.concat([bytes, Buffer.from('plain é\u0000')]));
assert.deepEqual([result.size, result.sized], [body.length, false]); // No length was given.
assert.ok(!result.commands.includes('Fetch.continueRequest')); // Never shown or downloaded.

// An older daemon does not ask: today's refusal, and not a byte or a message.
result = await answer({headers: pdf, files: null});
assert.deepEqual([result.reason, result.sent, result.commands], ['unsupported_document', [], []]);
result = await answer({headers: {'Content-Type': 'application/zip'}});
assert.deepEqual([result.reason, result.sent, result.commands], ['unsupported_document', [], []]);
// A redirect that is also an attachment, and one that is not.
result = await answer({status: 302, headers: {...pdf, 'Content-Disposition': 'attachment'}});
assert.deepEqual([result.reason, result.sent], ['unsupported_document', []]);

// An error is sent as that error; a type hearth does not read keeps its body.
result = await answer({status: 404, headers: {'Content-Type': 'image/png'}});
assert.deepEqual([result.reason, result.sent[0].http_status, result.sent[0].body_taken,
  result.commands], ['file_sent', 404, false, []]);
result = await answer({status: 429, headers: pdf});
assert.deepEqual([result.reason, result.sent], ['rate_limited', []]);

// Limits: the announced size, the size that came, and a connection that dropped.
result = await answer({headers: {...pdf, 'Content-Length': '101'}});
assert.deepEqual([result.reason, result.commands], ['too_large', []]);
result = await answer({headers: pdf, parts: [{data: 'x'.repeat(101), eof: false}]});
assert.deepEqual([result.reason, result.sent.length], ['too_large', 1]);
result = await answer({headers: {...pdf, 'Content-Length': '9'}, parts: [{data: 'abc', eof: false}]});
assert.equal(result.reason, 'navigation_failed');
result = await answer({headers: {...pdf, 'Content-Length': '9', 'Content-Encoding': 'gzip'},
  parts: [{data: 'abc', eof: false}]});
assert.deepEqual([result.reason, result.sized], ['file_sent', false]);
result = await answer({headers: {...pdf, 'Content-Length': '3'}, parts: [{data: 'abc', eof: false}]});
assert.deepEqual([result.reason, result.sized], ['file_sent', true]);

// Access: none, or taken away while the file arrives.
result = await answer({headers: pdf, granted: () => false});
assert.deepEqual([result.reason, result.sent, result.commands], ['origin_not_granted', [], []]);
result = await answer({headers: pdf, used: false});
assert.deepEqual([result.reason, result.sent], ['origin_not_granted', []]);
let checks = 0;
result = await answer({headers: pdf, granted: () => ++checks < 2, parts: [{data: 'abc', eof: false}]});
assert.deepEqual([result.reason, result.sent.length], ['origin_not_granted', 1]);
console.log('connected file decisions passed');

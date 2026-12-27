// Ownership follows Playwright's Apache-2.0 extension design: only this object sends
// debugger commands, and only to the tab it created. No caller can supply a CDP command.
import {webOrigin} from './origins.js';
import {projectMainDocument} from './main-document.js';
import {RequestLog} from './request-log.js';
import {OwnerCheck} from './owner-check.js';
import {takeFile} from './tab-file.js';

const STYLES = ['display', 'visibility', 'opacity', 'position', 'font-size', 'font-weight',
  'white-space', 'content-visibility']; // hearth.engine.snapshot.STYLES, in column order
const QUIET_MS = 500;
const SETTLE_CAP_MS = 4500;
// The measured page's data request took 2.1 s (the fixture's 2.2 s). A data request
// younger than this keeps the read waiting past the 2 s mark; a long poll ages out.
const FRESH_MS = 3000;
// That page drew its data 0.6 s after the answer, from a timer. In the background tab
// a 600 ms timer fired after 718-786 ms, so unchanged text counts only after this.
const RENDER_MS = 1000;
// The cap for a page still loading data at the 2 s mark. The fixture shows its answer
// near 4.5 s, and settling needs two more samples.
const DATA_CAP_MS = 6000;
const RULE_ID = 1;
// `allow-forms` lets a GET form navigate like a link; the navigation is paused and authorized
// like any other, and paused() answers every non-GET one in Chrome, so no form data is sent.
// Reddit's visitor check submits a hidden GET form on load (2026-12-19); without it the
// read stayed on the empty check page.
const CSP = "sandbox allow-scripts allow-same-origin allow-forms; frame-src 'none'; object-src 'none'";
// A clicked check needs the Cloudflare Turnstile frame; every other frame stays blocked.
const CHECK_FRAME = /^https:\/\/challenges\.cloudflare\.com(?::\d+)?\//;
const CHECK_CSP = "sandbox allow-scripts allow-same-origin allow-forms; frame-src https://challenges.cloudflare.com:*; object-src 'none'";
const CHECK_BOX = `(() => {
  const nodes = [...document.querySelectorAll('input[type="checkbox"], [role="checkbox"], label')];
  for (const node of nodes) {
    const box = node.getBoundingClientRect();
    if (box.width > 0 && box.height > 0) return {x: box.left + box.width / 2, y: box.top + box.height / 2};
  }
  return null;
})()`;
const CHECK_FRAME_RECT = `(() => {
  const frame = [...document.querySelectorAll('iframe')].find(el => {
    try { return new URL(el.src).hostname === 'challenges.cloudflare.com'; } catch { return false; }
  });
  if (!frame) return null;
  const box = frame.getBoundingClientRect();
  return {x: box.left, y: box.top, width: box.width, height: box.height};
})()`;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

// A returned heading or navigation can be the entire first paint of a loading page.
// A short paragraph is real content even when it contains fewer words than the heading.
function renderedText(doc, strings) {
  const runs = [];
  let hasBodyText = false;
  const {nodeName, parentIndex} = doc.nodes;
  for (const [i, index] of doc.layout.text.entries()) {
    if (index < 0) continue;
    const run = strings[index].trim();
    if (!run) continue;
    runs.push(run);
    if (!hasBodyText && !/^loading(?:[. …]*|\s+.{0,60})$/i.test(run)) {
      let node = doc.layout.nodeIndex[i];
      while (node >= 0 && !/^(?:H[1-6]|NAV|HEADER)$/i.test(strings[nodeName[node]])) {
        node = parentIndex[node];
      }
      hasBodyText = node < 0;
    }
  }
  return {text: runs.join('\n'), shell: !hasBodyText};
}

function findFrame(tree, match) {
  if (match(tree.frame)) return tree.frame;
  for (const child of tree.childFrames ?? []) {
    const found = findFrame(child, match);
    if (found) return found;
  }
  return null;
}

async function removeTab(id) {
  try {
    await chrome.tabs.remove(id);
  } catch (error) {
    // The person may have closed our tab already.
    if (!/No tab with id/.test(error.message)) throw error;
  }
}

// A rate limit is a 429, or a Retry-After that asks for a wait (RFC 9110 10.2.3, RFC 6585).
// Reddit sends `retry-after: 0` on ordinary 200 pages and on 301 and 302 redirects, so a 2xx is
// never a limit and a redirect is one only when it names a positive wait. Any other error with
// the header stays one: GitHub's secondary limit is a 403. Python: policy/throttle.asks_to_wait.
export function asksToWait(status, retryAfter) {
  if (status === 429) return true;
  if (retryAfter === undefined || status < 300) return false;
  if (status < 400) return retryDelaySeconds(retryAfter) > 0;
  return true;
}

function retryDelaySeconds(value) {
  const text = value.trim();
  const number = Number(text);
  const seconds = text !== '' && !Number.isNaN(number) ? number : (Date.parse(text) - Date.now()) / 1000;
  return Number.isFinite(seconds) && seconds > 0 ? seconds : 0;
}

export async function closeJournaledTab() {
  const {ownedTabId} = await chrome.storage.session.get('ownedTabId');
  if (Number.isInteger(ownedTabId)) await removeTab(ownedTabId);
  await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds: [RULE_ID]});
  await chrome.storage.session.remove('ownedTabId');
}

export class OwnedTab {
  constructor(message, port, granted, checkChanged) {
    this.id = message.id;
    this.url = message.url;
    this.timeout = message.timeout_ms;
    this.port = port;
    this.granted = granted;
    this.checkChanged = checkChanged;
    this.resourcePolicy = message.resource_policy;
    this.used = new Set();
    this.pending = new Map();
    this.navigation = 0;
    this.contentRequests = new Map();
    this.dataAt = 0;
    this.lateData = false;
    // Only a daemon that validates the record asks for it.
    this.requests = message.trace === true ? new RequestLog() : null;
    // The daemon asked for a Cloudflare checkbox click, and it happens at most once.
    this.clickCheck = message.click_check === true;
    this.clicked = false;
    // Only a daemon that knows the report asks for it.
    this.reportClick = message.click_report === true;
    // The most bytes of a file the daemon takes; an older one does not ask for files.
    this.files = Number.isSafeInteger(message.files?.max_bytes) ? message.files : null;
  }

  command(method, params = {}) {
    if (this.reason) throw Error(this.reason);
    return chrome.debugger.sendCommand({tabId: this.tabId}, method, params);
  }

  cancel(reason, refused) {
    if (!this.reason) this.refused = refused; // The origin a missing grant stopped, when known.
    this.reason ??= reason;
    this.reviewed?.(false);
    this.navigationChanged?.();
    if (this.tabId !== undefined && !this.closing) {
      // Closing wakes a Page.navigate blocked waiting for headers or a host decision.
      this.startClose().catch(() => {}); // run() also awaits this promise before replying.
    }
  }

  startClose() {
    this.closing ??= removeTab(this.tabId);
    return this.closing;
  }

  async open() {
    const windows = await chrome.windows.getAll({windowTypes: ['normal'], populate: false});
    const normal = windows.filter(w => !w.incognito);
    const window = normal.find(w => w.focused) ?? normal[0];
    if (!window) return this.cancel('browser_unavailable');
    if (this.reason) return;
    const tab = await chrome.tabs.create({windowId: window.id, url: 'about:blank', active: false});
    this.tabId = tab.id;
    await chrome.storage.session.set({ownedTabId: tab.id});
    if (this.reason) return;
    await chrome.debugger.attach({tabId: tab.id}, '1.3');
    // The policy adds to the site's existing CSP. Prevent page-initiated popups, downloads
    // and embedded documents while letting ordinary JS run and GET forms navigate.
    await chrome.declarativeNetRequest.updateSessionRules({addRules: [{
      id: RULE_ID, priority: 1,
      action: {type: 'modifyHeaders', responseHeaders: [
        {header: 'Content-Security-Policy', operation: 'append', value: this.clickCheck ? CHECK_CSP : CSP},
      ]},
      condition: {tabIds: [tab.id], resourceTypes: ['main_frame']},
    }]});
    await this.command('Page.enable');
    await this.command('Network.enable');
    // Service-worker synthesized navigations can bypass response-header rules.
    await this.command('Network.setBypassServiceWorker', {bypass: true});
    // An inactive tab normally suspends rAF. This affects the owned DOM, not Chrome focus.
    await this.command('Emulation.setFocusEmulationEnabled', {enabled: true});
    const {frameTree} = await this.command('Page.getFrameTree');
    this.mainFrame = frameTree.frame.id;
    // Pause candidate names only. Recheck the parsed hostname below because a glob
    // can also match an unrelated URL's path, query or a longer hostname label.
    const {domains, labels} = this.resourcePolicy;
    await this.command('Fetch.enable', {patterns: [
      ...[...domains, ...labels].map(name => ({urlPattern: '*' + name + '*', requestStage: 'Request'})),
      {resourceType: 'Document', requestStage: 'Request'},
      {resourceType: 'Document', requestStage: 'Response'},
    ]});
  }

  async resourceAllowed(address) {
    const url = new URL(address);
    const host = url.hostname.toLowerCase().replace(/\.+$/, '');
    const {domains, labels, allow, per_site} = this.resourcePolicy;
    if (allow.includes(host)) return true;
    const protectedHost = domains.some(domain => host === domain || host.endsWith('.' + domain))
      || host.split('.').some(label => labels.includes(label));
    return !protectedHost || (per_site && await this.granted(url.origin));
  }

  async paused(event) {
    const {requestId, request, frameId} = event;
    if (event.resourceType !== 'Document') {
      if (await this.resourceAllowed(request.url)) {
        await this.command('Fetch.continueRequest', {requestId});
      } else {
        await this.command('Fetch.failRequest', {requestId, errorReason: 'BlockedByClient'});
      }
      return;
    }
    if (frameId !== this.mainFrame) {
      if (this.clickCheck && CHECK_FRAME.test(request.url)) {
        // The Cloudflare challenge frame is the one frame a clicked check needs.
        await this.command('Fetch.continueRequest', {requestId});
        return;
      }
      await this.command('Fetch.failRequest', {requestId, errorReason: 'BlockedByClient'});
      return;
    }
    if (event.responseErrorReason) return this.cancel('navigation_failed');
    if (event.responseStatusCode !== undefined) {
      // A direct attachment or a binary top-level URL has no HTML document to sandbox.
      const header = name => event.responseHeaders?.find(h => h.name.toLowerCase() === name)?.value;
      const retry = header('retry-after');
      if (asksToWait(event.responseStatusCode, retry)) {
        this.rate = {http_status: event.responseStatusCode, retry_after: retry?.slice(0, 1024) ?? null};
        return this.cancel('rate_limited');
      }
      const mime = (header('content-type') ?? '').split(';')[0].trim().toLowerCase();
      if (/^\s*attachment\b/i.test(header('content-disposition') ?? '') ||
          (Math.floor(event.responseStatusCode / 100) !== 3 &&
           !['text/html', 'application/xhtml+xml'].includes(mime))) {
        if (await takeFile(this, event, header, webOrigin(request.url))) return;
        return this.cancel('unsupported_document');
      }
      await this.command('Fetch.continueRequest', {requestId});
      return;
    }
    if (request.method !== 'GET') {
      // A submitted form's request never leaves Chrome. A 204 answer to a navigation keeps
      // the current page (HTML navigation), so the read goes on with the page it has.
      await this.command('Fetch.fulfillRequest', {requestId, responseCode: 204});
      // Starting the form's navigation stopped the parser of a page still loading, so its
      // DOMContentLoaded never fires; settle on what it parsed (measured in Chromium).
      if (this.response) this.domAt ||= Date.now();
      return;
    }
    const origin = webOrigin(request.url);
    if (!origin || request.url.length > 8192) return this.cancel('policy_denied');
    this.used.add(origin);
    if (!await this.granted(origin)) return this.cancel('origin_not_granted', origin);
    if (this.reason) return;
    this.navigation++;
    this.navigationChanged?.();
    this.loadedAt = 0;
    this.domAt = 0;
    this.dataAt = 0;
    this.lateData = false;
    this.contentRequests.clear();
    this.response = null;
    const token = crypto.randomUUID();
    this.pending.set(token, {requestId, origin});
    this.port.postMessage({type: 'authorize', id: this.id, request: token, url: request.url + (request.url.includes('#') ? '' : (request.urlFragment ?? '')),
      method: 'GET'});
  }

  async decision(message) {
    const paused = this.pending.get(message.request);
    if (!paused || this.reason || this.closing) return;
    this.pending.delete(message.request);
    if (message.allow_filtered !== true) return this.cancel('policy_denied');
    if (!await this.granted(paused.origin)) return this.cancel('origin_not_granted', paused.origin);
    await this.command('Fetch.continueRequest', {requestId: paused.requestId});
  }

  async event(method, event) {
    if (this.reason || this.closing) return;
    if (method === 'Fetch.requestPaused') return this.paused(event);
    // The 204 that answers a kept form request never becomes the document.
    if (method === 'Network.responseReceived' && event.type === 'Document' &&
        event.frameId === this.mainFrame && event.response.status !== 204) this.response = event.response;
    if (method === 'Page.domContentEventFired' && this.response) this.domAt = Date.now();
    if (method === 'Network.requestWillBeSent' && event.type === 'Document' &&
        event.frameId === this.mainFrame && !event.redirectResponse && event.request.method === 'GET') {
      this.requests?.reset(event.timestamp);
    }
    if (method === 'Network.requestWillBeSent' && event.frameId === this.mainFrame &&
        ['Script', 'Stylesheet', 'XHR', 'Fetch'].includes(event.type)) {
      const accept = Object.entries(event.request.headers)
        .find(([key]) => key.toLowerCase() === 'accept')?.[1] ?? '';
      // Chrome's load event can precede a product-data fetch. An explicit data request
      // gets the same bounded chance to finish as a response already carrying text.
      const data = /json|xml|text\//i.test(accept);
      this.contentRequests.set(event.requestId, {data, since: Date.now()});
      this.requests?.start(event, data);
    }
    if (method === 'Network.responseReceived' && this.contentRequests.has(event.requestId)) {
      const mime = event.response.mimeType;
      this.requests?.update(event.requestId, {status: event.response.status});
      if (/^(text\/event-stream|(?:image|video|audio|font)\/)/i.test(mime)) {
        this.contentRequests.delete(event.requestId);
        this.requests?.forget(event.requestId);
      } else if (/json|xml|javascript|^text\//i.test(mime)) {
        this.contentRequests.set(event.requestId, {...this.contentRequests.get(event.requestId), data: true});
        this.requests?.update(event.requestId, {data: true});
      }
    }
    if (['Network.loadingFinished', 'Network.loadingFailed'].includes(method)) {
      if (method === 'Network.loadingFinished' && this.contentRequests.get(event.requestId)?.data) {
        this.dataAt = Date.now();
      }
      this.contentRequests.delete(event.requestId);
      this.requests?.update(event.requestId,
        {end: event.timestamp, failed: method === 'Network.loadingFailed'});
    }
    if (method === 'Page.loadEventFired' && this.response) this.loadedAt = Date.now();
  }

  // A long poll or a stream stays in flight. Only a young data request holds the read.
  dataRequests(now) {
    const data = Array.from(this.contentRequests.values()).filter(request => request.data);
    return {waiting: data.length > 0, fresh: data.some(request => now - request.since < FRESH_MS)};
  }

  async settledCapture(afterCheck) {
    let previous;
    let sampledNavigation;
    let sampleTime;
    let changedAt = 0;
    while (!this.reason) {
      if (afterCheck && !this.file && Date.now() >= this.captureDeadline) return;
      if (!this.domAt) { await sleep(50); continue; }
      const version = this.navigation;
      const snapshot = await this.command('DOMSnapshot.captureSnapshot', {computedStyles: STYLES});
      if (version !== this.navigation || !this.domAt) continue;
      // A document written by its parent can have the same URL. Only Chrome's frame
      // identity binds the capture to the main frame whose navigation we admitted.
      const roots = snapshot.documents.filter(d => snapshot.strings[d.frameId] === this.mainFrame);
      if (!this.mainFrame || roots.length !== 1) return this.cancel('frame_isolation_failed');
      const [doc] = roots;
      // Layout.text contains rendered text runs. Moving a carousel or loading a pixel
      // need not change a single word. Reuse the last sample as the actual capture.
      const {text, shell} = renderedText(doc, snapshot.strings);
      const now = Date.now();
      const age = now - this.domAt;
      // A title-only shell can look stable until hydration starts (1.5 s fixture).
      const {waiting: waitingForData, fresh} = this.dataRequests(now);
      const loadReady = this.loadedAt || !this.contentRequests.size || age >= 1000;
      const ready = loadReady && ((!waitingForData && !shell) || (age >= 2000 && !fresh));
      this.lateData ||= age >= 2000 && fresh;
      if (version !== sampledNavigation || previous !== text) changedAt = now;
      // Text unchanged since a data response may only mean the page has yet to draw it.
      const drawn = changedAt > this.dataAt || now - this.dataAt >= RENDER_MS;
      const settled = ready && drawn && version === sampledNavigation && previous === text
        && now - sampleTime >= QUIET_MS;
      // The growth fixture changes for 3 s. Leave time for another matching sample,
      // and preserve the caller's shorter capture/cleanup deadline.
      const cap = this.lateData ? 'data_cap' : 'settle_cap';
      const deadline = Math.min(this.captureDeadline,
        this.domAt + (this.lateData ? DATA_CAP_MS : SETTLE_CAP_MS));
      if (!settled && now < deadline) {
        sampledNavigation = version;
        previous = text;
        sampleTime = now;
        await sleep(Math.min(QUIET_MS, deadline - now));
        continue;
      }
      const finalUrl = snapshot.strings[doc.documentURL];
      const origin = webOrigin(finalUrl);
      if (!origin || finalUrl.length > 8192 || !this.used.has(origin) || !await this.granted(origin)) {
        return this.cancel('origin_not_granted', origin ?? undefined);
      }
      if (version !== this.navigation || !this.response) continue;
      const headers = {};
      for (const [key, value] of Object.entries(this.response.headers)) {
        if (['content-type', 'retry-after'].includes(key.toLowerCase())) {
          headers[key.toLowerCase()] = value;
        }
        if (key.toLowerCase() === 'cf-mitigated' && value.toLowerCase() === 'challenge') {
          headers['cf-mitigated'] = 'challenge';
        }
      }
      const result = {type: 'result', id: this.id, url: this.url, final_url: finalUrl,
        title: (snapshot.strings[doc.title] ?? '').slice(0, 8192), http_status: this.response.status,
        headers, incomplete: !settled || waitingForData,
        ...projectMainDocument(doc, snapshot.strings, snapshot.documents.length > 1),
        ...(this.requests && {trace: this.requests.report(settled ? 'settled'
          : deadline === this.captureDeadline ? 'deadline' : cap, settled)})};
      return {result, version};
    }
  }

  async review(result) {
    const message = {type: 'capture_candidate', capture: result};
    if (this.ownerChecks) message.owner_check = true;
    if (new TextEncoder().encode(JSON.stringify(message)).length > 16 * 1024 * 1024) {
      this.cancel('too_large');
      return false;
    }
    try {
      return await new Promise(resolve => {
        this.reviewed = resolve;
        this.port.postMessage(message);
      });
    } finally {
      this.reviewed = null;
    }
  }

  async nextNavigation(version, offerAfter) {
    if (this.navigation !== version) return true;
    if (this.reason || Date.now() >= this.captureDeadline) return false;
    const result = await new Promise(resolve => {
      const finish = reason => {
        clearTimeout(timer);
        clearTimeout(offer);
        this.navigationChanged = null;
        if (this.check) {
          if (reason === 'changed') this.ownerChecks = false;
          this.check = null;
          this.checkChanged();
        }
        resolve(reason);
      };
      const timer = setTimeout(() => finish('timeout'), this.captureDeadline - Date.now());
      let offer;
      if (this.ownerChecks && Number.isSafeInteger(offerAfter)) {
        offer = setTimeout(() => {
          if (!this.ownerChecks || this.reason) return finish('disabled');
          this.check = new OwnerCheck(this, this.checkChanged, finish);
          this.checkChanged();
        }, offerAfter);
      }
      this.navigationChanged = () => finish('changed');
    });
    if (this.reason || Date.now() >= this.captureDeadline) return false;
    if (this.navigation !== version) return true;
    if (result !== 'retry' || !this.ownerChecks) return false;
    // Use only the original address. Fetch.requestPaused reauthorizes this GET.
    this.ownerChecks = false;
    const nav = await this.command('Page.navigate', {url: this.url});
    if (nav.errorText || nav.isDownload) this.cancel('navigation_failed');
    return !this.reason && this.navigation !== version;
  }

  async capture() {
    const navigation = await this.command('Page.navigate', {url: this.url});
    if (navigation.errorText || navigation.isDownload) return this.cancel('navigation_failed');
    let sawCheck = false;
    while (!this.reason) {
      const capture = await this.settledCapture(sawCheck);
      if (!capture) break;
      const review = await this.review(capture.result);
      if (!review?.wait) break;
      sawCheck = true;
      if (review.click && this.clickCheck && !this.clicked) {
        this.clicked = true;
        if (await this.clickCheckBox() && this.reportClick) {
          this.port.postMessage({type: 'check_clicked', id: this.id});
        }
      }
      if (!await this.nextNavigation(capture.version, review.offer_after_ms)) break;
    }
    return {type: 'capture_ready', id: this.id};
  }

  // The Cloudflare Turnstile checkbox lives in a challenges.cloudflare.com frame. Click it
  // with a trusted mouse event; the check then reloads the page, which the loop captures.
  async clickCheckBox() {
    for (let attempt = 0; attempt < 20 && !this.reason; attempt++) {
      let found;
      try {
        found = await this.checkPoint();
      } catch {
        found = {point: null, present: true}; // the frame navigated or was not ready yet
      }
      if (found.point) {
        const {x, y} = found.point;
        await this.command('Input.dispatchMouseEvent', {type: 'mouseMoved', x, y});
        await this.command('Input.dispatchMouseEvent', {type: 'mousePressed', x, y, button: 'left', clickCount: 1});
        await this.command('Input.dispatchMouseEvent', {type: 'mouseReleased', x, y, button: 'left', clickCount: 1});
        return true;
      }
      if (!found.present) return false; // no Cloudflare frame on this page
      await sleep(250);
    }
    return false;
  }

  async checkPoint() {
    // The frame element is in the main document, so its box is readable even when the
    // challenge frame is cross-process and absent from this target's frame tree. An isolated
    // world keeps page JavaScript from replacing the DOM APIs used to find that element.
    const box = await this.evaluateIn(this.mainFrame, CHECK_FRAME_RECT);
    if (!box) return {point: null, present: false};
    const inner = await this.checkBoxIn();
    if (inner) return {point: {x: box.x + inner.x, y: box.y + inner.y}, present: true};
    // The checkbox sits at the left of the Turnstile widget.
    return {
      point: {x: box.x + Math.min(30, box.width / 2), y: box.y + Math.min(box.height / 2, 32)},
      present: true,
    };
  }

  async evaluateIn(frameId, expression) {
    const {executionContextId} = await this.command('Page.createIsolatedWorld', {
      frameId, worldName: 'hearth-check', grantUniveralAccess: true,
    });
    const reply = await this.command('Runtime.evaluate', {
      contextId: executionContextId, returnByValue: true, expression,
    });
    return reply?.result?.value ?? null;
  }

  async checkBoxIn() {
    try {
      const {frameTree} = await this.command('Page.getFrameTree');
      const frame = findFrame(frameTree, candidate => CHECK_FRAME.test(candidate.url ?? ''));
      if (!frame) return null;
      return await this.evaluateIn(frame.id, CHECK_BOX);
    } catch {
      return null;
    }
  }

  async run() {
    this.captureDeadline = Date.now() + Math.max(this.timeout / 2, this.timeout - 3000);
    const timer = setTimeout(() => this.cancel('timeout'), this.timeout);
    let result;
    try {
      const origin = webOrigin(this.url);
      if (!origin || !await this.granted(origin)) this.cancel('origin_not_granted', origin ?? undefined);
      if (!this.reason) await this.open();
      if (!this.reason) result = await this.capture();
    } catch (error) {
      // Dismissing Chrome's debugger infobar can reject a pending command before onDetach.
      this.reason ??= /detach|debugger cancel|target closed/i.test(error.message)
        ? 'cancelled' : 'capture_failed';
    } finally {
      clearTimeout(timer);
      if (this.tabId !== undefined) {
        await this.startClose();
        await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds: [RULE_ID]});
        await chrome.storage.session.remove('ownedTabId');
      }
    }
    if (this.reason === 'file_sent') return {type: 'file_ready', id: this.id, ...this.fileEnd};
    return this.reason ? {type: 'error', id: this.id, reason: this.reason, ...this.rate} : result;
  }
}

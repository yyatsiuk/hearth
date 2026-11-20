// Ownership follows Playwright's Apache-2.0 extension design: only this object sends
// debugger commands, and only to the tab it created. No caller can supply a CDP command.
import {webOrigin} from './origins.js';

const STYLES = ['display', 'visibility', 'opacity', 'position', 'font-size', 'font-weight',
  'white-space', 'content-visibility']; // hearth.engine.snapshot.STYLES, in column order
const RULE_ID = 1;
const CSP = "sandbox allow-scripts allow-same-origin; frame-src 'none'; object-src 'none'";
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function removeTab(id) {
  try {
    await chrome.tabs.remove(id);
  } catch (error) {
    // The person may have closed our tab already.
    if (!/No tab with id/.test(error.message)) throw error;
  }
}

export async function closeJournaledTab() {
  const {ownedTabId} = await chrome.storage.session.get('ownedTabId');
  if (Number.isInteger(ownedTabId)) await removeTab(ownedTabId);
  await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds: [RULE_ID]});
  await chrome.storage.session.remove('ownedTabId');
}

export class OwnedTab {
  constructor(message, port, granted) {
    this.id = message.id;
    this.url = message.url;
    this.timeout = message.timeout_ms;
    this.port = port;
    this.granted = granted;
    this.used = new Set();
    this.pending = new Map();
    this.lastActivity = 0;
    this.navigation = 0;
    this.inflight = new Set();
  }

  command(method, params = {}) {
    if (this.reason) throw Error(this.reason);
    return chrome.debugger.sendCommand({tabId: this.tabId}, method, params);
  }

  cancel(reason) {
    this.reason ??= reason;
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
    // The policy adds to the site's existing CSP. Prevent page-initiated popups,
    // downloads, form submissions and embedded documents while letting ordinary JS run.
    await chrome.declarativeNetRequest.updateSessionRules({addRules: [{
      id: RULE_ID, priority: 1,
      action: {type: 'modifyHeaders', responseHeaders: [
        {header: 'Content-Security-Policy', operation: 'append', value: CSP},
      ]},
      condition: {tabIds: [tab.id], resourceTypes: ['main_frame']},
    }]});
    await this.command('Page.enable');
    await this.command('Network.enable');
    await this.command('Performance.enable');
    // Service-worker synthesized navigations can bypass response-header rules.
    await this.command('Network.setBypassServiceWorker', {bypass: true});
    // An inactive tab normally suspends rAF. This affects the owned DOM, not Chrome focus.
    await this.command('Emulation.setFocusEmulationEnabled', {enabled: true});
    const {frameTree} = await this.command('Page.getFrameTree');
    this.mainFrame = frameTree.frame.id;
    await this.command('Fetch.enable', {patterns: [
      {resourceType: 'Document', requestStage: 'Request'},
      {resourceType: 'Document', requestStage: 'Response'},
    ]});
  }

  async paused(event) {
    const {requestId, request, frameId} = event;
    if (frameId !== this.mainFrame) {
      await this.command('Fetch.failRequest', {requestId, errorReason: 'BlockedByClient'});
      return;
    }
    if (event.responseErrorReason) return this.cancel('navigation_failed');
    if (event.responseStatusCode !== undefined) {
      // A direct attachment or a binary top-level URL has no HTML document to sandbox.
      const header = name => event.responseHeaders?.find(h => h.name.toLowerCase() === name)?.value;
      const retry = header('retry-after');
      if (event.responseStatusCode === 429 || retry !== undefined) {
        this.rate = {http_status: event.responseStatusCode, retry_after: retry?.slice(0, 1024) ?? null};
        return this.cancel('rate_limited');
      }
      const mime = (header('content-type') ?? '').split(';')[0].trim().toLowerCase();
      if (/^\s*attachment\b/i.test(header('content-disposition') ?? '') ||
          (Math.floor(event.responseStatusCode / 100) !== 3 &&
           !['text/html', 'application/xhtml+xml'].includes(mime))) {
        return this.cancel('unsupported_document');
      }
      await this.command('Fetch.continueRequest', {requestId});
      return;
    }
    const origin = webOrigin(request.url);
    if (!origin || request.method !== 'GET' || request.url.length > 8192) return this.cancel('policy_denied');
    this.used.add(origin);
    if (!await this.granted(origin)) return this.cancel('origin_not_granted');
    if (this.reason) return;
    this.navigation++;
    this.loadedAt = 0;
    this.domAt = 0;
    this.stableAt = 0;
    this.metrics = null;
    this.inflight.clear();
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
    if (message.allowed !== true) return this.cancel('policy_denied');
    if (!await this.granted(paused.origin)) return this.cancel('origin_not_granted');
    await this.command('Fetch.continueRequest', {requestId: paused.requestId});
  }

  async event(method, event) {
    if (this.reason || this.closing) return;
    if (method === 'Fetch.requestPaused') return this.paused(event);
    if (method === 'Network.responseReceived' && event.type === 'Document' &&
        event.frameId === this.mainFrame) this.response = event.response;
    if (method === 'Page.domContentEventFired' && this.response) this.domAt = Date.now();
    if (method === 'Network.requestWillBeSent') this.inflight.add(event.requestId);
    if (['Network.loadingFinished', 'Network.loadingFailed'].includes(method)) {
      this.inflight.delete(event.requestId);
    }
    if (method === 'Page.loadEventFired' && this.response) this.loadedAt = Date.now();
    if (['Network.requestWillBeSent', 'Network.loadingFinished', 'Network.loadingFailed']
      .includes(method)) this.lastActivity = Date.now();
  }

  async capture() {
    const navigation = await this.command('Page.navigate', {url: this.url});
    if (navigation.errorText || navigation.isDownload) return this.cancel('navigation_failed');
    while (!this.reason) {
      // DOM readiness avoids waiting forever on an image or analytics request.
      // Reserve up to three seconds for capture and cleanup inside the caller's budget.
      const now = Date.now();
      const forced = now >= Math.min(this.captureDeadline, (this.domAt || now) + 8000);
      if (!this.domAt) { await sleep(50); continue; }
      const measured = await this.command('Performance.getMetrics');
      const metrics = measured.metrics.filter(m => ['Nodes', 'LayoutCount'].includes(m.name))
        .map(m => m.name + ':' + m.value).sort().join(',');
      if (metrics !== this.metrics) { this.metrics = metrics; this.stableAt = now; }
      const settled = this.inflight.size === 0 && now - this.stableAt >= 500 &&
        now - Math.max(this.domAt, this.lastActivity) >= 500;
      if (!settled && !forced) { await sleep(100); continue; }
      const version = this.navigation;
      const snapshot = await this.command('DOMSnapshot.captureSnapshot', {computedStyles: STYLES});
      if (version !== this.navigation) continue;
      const doc = snapshot.documents[0];
      const finalUrl = snapshot.strings[doc.documentURL];
      const origin = webOrigin(finalUrl);
      if (!origin || finalUrl.length > 8192 || !this.used.has(origin) || !await this.granted(origin)) {
        return this.cancel('origin_not_granted');
      }
      // Blocked/inline frames have no foreign network document. Drop their nodes;
      // a real child document still refuses the entire capture and shared string table.
      const extra = snapshot.documents.slice(1);
      if (extra.some(frame => !['about:blank', 'about:srcdoc', 'chrome-error://chromewebdata/']
        .includes(snapshot.strings[frame.documentURL]))) return this.cancel('unsupported_document');
      doc.nodes.contentDocumentIndex = {index: [], value: []};
      snapshot.documents = [doc];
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
        title: (snapshot.strings[doc.title] ?? '').slice(0, 8192), http_status: this.response.status, headers, snapshot, incomplete: !settled || !this.loadedAt, frames_omitted: extra.length > 0};
      if (new TextEncoder().encode(JSON.stringify(result)).length > 16 * 1024 * 1024) {
        return this.cancel('too_large');
      }
      return result;
    }
  }

  async run() {
    this.captureDeadline = Date.now() + Math.max(this.timeout / 2, this.timeout - 3000);
    const timer = setTimeout(() => this.cancel('timeout'), this.timeout);
    let result;
    try {
      const origin = webOrigin(this.url);
      if (!origin || !await this.granted(origin)) this.cancel('origin_not_granted');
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
    return this.reason ? {type: 'error', id: this.id, reason: this.reason, ...this.rate} : result;
  }
}

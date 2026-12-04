// Browser-level discovery observes background tabs without attaching to their workers.
import {appendFileSync} from 'node:fs';
import path from 'node:path';

let generation = 0;

function urlKind(value) {
  try {
    const url = new URL(value);
    if (url.protocol === 'chrome-extension:') return 'extension';
    if (['http:', 'https:'].includes(url.protocol) &&
        ['127.0.0.1', '127.0.0.2', 'localhost'].includes(url.hostname)) return 'fixture';
  } catch {} // Chrome can publish a target before assigning its URL.
  return 'other';
}

export function chromeTrace(relaunch, extensionId) {
  const file = process.env.HEARTH_TEST_TRACE;
  const session = `driver-${process.pid}-${++generation}`;
  const pages = new Map();
  const workers = new Set();
  const fixtureOrigin = 'chrome-extension://' + extensionId + '/';
  let initial = true;
  let pid = null;
  let pids = [];
  function record(event, fields = {}) {
    if (file) appendFileSync(file, JSON.stringify({
      time: new Date().toISOString(), source: 'driver', session, pid, event, ...fields,
    }) + '\n', {mode: 0o600});
  }
  function observe({method, params}) {
    const info = params?.targetInfo;
    if (info?.type === 'service_worker' && info.url.startsWith(fixtureOrigin)) {
      if (!workers.has(info.targetId)) {
        workers.add(info.targetId);
        record('worker-target-start', {target:info.targetId, via:initial ? 'initial-discovery' : 'target-reported'});
      }
    } else if (method === 'Target.targetDestroyed' && workers.delete(params.targetId)) {
      record('worker-target-end', {target:params.targetId, via:'target-destroyed'});
    } else if (info?.type === 'page') {
      const target = info.targetId, kind = urlKind(info.url);
      if (!pages.has(target)) record('tab-created', {target, kind, via:initial ? 'initial-discovery' : 'target-created'});
      else if (kind !== pages.get(target)) record('tab-kind', {target, kind});
      pages.set(target, kind);
    } else if (method === 'Target.targetDestroyed' && pages.has(params.targetId)) {
      const target = params.targetId;
      record('tab-removed', {target, kind: pages.get(target), via: 'target-destroyed'});
      pages.delete(target);
    }
  }
  record('chrome-launch', {relaunch});
  return {
    enabled: Boolean(file),
    flags: file ? ['--enable-logging', '--log-file=' +
      path.join(path.dirname(file), 'connected-chrome-' + session + '.log')] : [],
    record,
    async start(browser) {
      const {processInfo} = await browser.send('SystemInfo.getProcessInfo');
      pid = processInfo.find(p => p.type === 'browser').id;
      if (file) {
        pids = processInfo.map(p => p.id);
        record('chrome-start', {pids});
        browser.listeners.add(observe);
        await browser.send('Target.setDiscoverTargets', {discover:true});
        initial = false;
      }
      return pid;
    },
    async watchRemovals(popup) {
      if (!file) return;
      const name = 'hearthFixtureTabRemoved';
      popup.listeners.add(({method, params}) => {
        if (method !== 'Runtime.bindingCalled' || params.name !== name) return;
        let fields;
        try { fields = JSON.parse(params.payload); } catch { return; }
        const {tabId, windowId, isWindowClosing} = fields ?? {};
        if (Number.isInteger(tabId) && Number.isInteger(windowId) && typeof isWindowClosing === 'boolean') {
          record('popup-tab-removed', {popupTarget:popup.targetId, tabId, windowId, isWindowClosing});
        }
      });
      await popup.send('Runtime.enable');
      await popup.send('Runtime.addBinding', {name});
      await popup.evaluate(`chrome.tabs.onRemoved.addListener((tabId, {windowId, isWindowClosing}) =>
        globalThis.hearthFixtureTabRemoved(JSON.stringify({tabId, windowId, isWindowClosing})))`);
    },
    async closing(browser, reason) {
      if (!file) return;
      const result = await browser.send('SystemInfo.getProcessInfo').catch(() => null);
      if (result) pids = result.processInfo.map(p => p.id);
      record('chrome-closing', {reason, pids});
    },
    ended() {
      if (!file) return;
      // Browser.close can disconnect CDP before the final targetDestroyed events.
      for (const [target, kind] of pages) record('tab-removed', {target, kind, via:'browser-exit'});
      pages.clear();
      for (const target of workers) record('worker-target-end', {target, via:'browser-exit'});
      workers.clear();
      const livePids = pids.filter(id => {
        try { process.kill(id, 0); return true; }
        catch (err) { if (err.code !== 'ESRCH') throw err; return false; }
      });
      record('chrome-end', {pids:livePids});
    },
  };
}

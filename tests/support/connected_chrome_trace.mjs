// Observe targets from the browser and tab removals from an existing fixture popup.
import {execFileSync} from 'node:child_process';
import {appendFileSync} from 'node:fs';

let generation = 0;

function urlKind(value) {
  try {
    const url = new URL(value);
    if (url.protocol === 'chrome-extension:') return 'extension';
    if (['http:', 'https:'].includes(url.protocol) &&
        ['127.0.0.1', '127.0.0.2', 'localhost'].includes(url.hostname)) return 'fixture';
  } catch {} // A new target may not have a URL yet.
  return 'other';
}

function inputIdleSeconds() {
  try {
    const output = execFileSync('/usr/sbin/ioreg', ['-r', '-c', 'IOHIDSystem', '-d', '1'],
      {encoding:'utf8', timeout:1500, stdio:['ignore', 'pipe', 'ignore']});
    const match = /"HIDIdleTime"\s*=\s*(\d+)/.exec(output);
    if (match) return Number(match[1]) / 1e9;
  } catch {} // The Chrome event still counts if macOS cannot supply an idle time.
  return null;
}

export function chromeTrace(relaunch, extensionId) {
  const file = process.env.HEARTH_TEST_TRACE;
  const session = `driver-${process.pid}-${++generation}`;
  const targets = new Map(), closedWindows = new Set();
  let pid = null, closing = false, initial = true;
  function record(event, fields = {}) {
    if (file) appendFileSync(file, JSON.stringify({
      time:new Date().toISOString(), source:'driver', session, pid, event, ...fields,
    }) + '\n', {mode:0o600});
  }
  function observe({method, params}) {
    const info = params?.targetInfo;
    if (method === 'Target.targetDestroyed') {
      const target = params.targetId, kind = targets.get(target);
      if (targets.delete(target)) {
        record(kind === 'worker' ? 'worker-target-end' : 'tab-removed', {target, kind});
      }
    } else if (info?.type === 'page' || (info?.type === 'service_worker' &&
        info.url.startsWith('chrome-extension://' + extensionId + '/'))) {
      const target = info.targetId, kind = info.type === 'page' ? urlKind(info.url) : 'worker';
      if (!targets.has(target)) {
        record(kind === 'worker' ? 'worker-target-start' : 'tab-created', {target, kind, initial});
      } else if (targets.get(target) !== kind) record('tab-kind', {target, kind});
      targets.set(target, kind);
    }
  }
  return {
    enabled:Boolean(file), record,
    async start(browser) {
      const {processInfo} = await browser.send('SystemInfo.getProcessInfo');
      pid = processInfo.find(p => p.type === 'browser').id;
      if (file) {
        record('chrome-start', {relaunch});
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
        let values;
        try { values = JSON.parse(params.payload); } catch { return; }
        if (!Array.isArray(values)) return;
        const [tabId, windowId, isWindowClosing] = values;
        if (!Number.isInteger(tabId) || !Number.isInteger(windowId) || typeof isWindowClosing !== 'boolean') return;
        record('popup-tab-removed', {popupTarget:popup.targetId, tabId, windowId, isWindowClosing});
        // Target.closeTarget removes a tab. The driver's only whole-window shutdown is Browser.close.
        if (isWindowClosing && !closing && !closedWindows.has(windowId)) {
          closedWindows.add(windowId);
          record('unexpected-window-close', {windowId, tabId, inputIdleSeconds:inputIdleSeconds()});
        }
      });
      await popup.send('Runtime.enable');
      await popup.send('Runtime.addBinding', {name});
      const source = `if (location.protocol === 'chrome-extension:' && globalThis.chrome?.tabs &&
          !globalThis.hearthFixtureWatchesTabs) {
        chrome.tabs.onRemoved.addListener((tabId, {windowId, isWindowClosing}) =>
          globalThis.hearthFixtureTabRemoved(JSON.stringify([tabId, windowId, isWindowClosing])));
        globalThis.hearthFixtureWatchesTabs = true;
      }`;
      await popup.send('Page.addScriptToEvaluateOnNewDocument', {source});
      await popup.evaluate(source);
    },
    closing(reason) { closing = true; record('chrome-closing', {reason}); },
    ended() {
      // Chrome may close the discovery socket before its last targetDestroyed event.
      for (const [target, kind] of targets) {
        record(kind === 'worker' ? 'worker-target-end' : 'tab-removed', {target, kind, via:'browser-exit'});
      }
      record('chrome-end');
    },
  };
}

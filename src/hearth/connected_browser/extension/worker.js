import {permissionFor, webOrigin} from './origins.js';
import {closeJournaledTab, OwnedTab} from './owned-tab.js';

let port = null;
let read = null;
let origins = [];
let connectionError = '';
let cleanupFailed = false;
const startup = (async () => {
  await closeJournaledTab();
  const values = await chrome.storage.local.get('origins');
  for (const value of values.origins ?? []) {
    if (typeof value === 'string' && webOrigin(value) === value &&
        await chrome.permissions.contains(permissionFor(value))) origins.push(value);
  }
})();
const state = () => ({connected: port !== null, origins, connectionError});
const granted = origin => origins.includes(origin) && chrome.permissions.contains(permissionFor(origin));
const refreshPopup = () => {
  // Normal while the popup is closed.
  chrome.runtime.sendMessage({type: 'changed'}).catch(() => {});
};
function announce() {
  port?.postMessage({type: 'hello', version: 1, connected: true, origins});
  refreshPopup();
}

async function updateOrigins(values) {
  const removed = origins.filter(origin => !values.includes(origin));
  origins = values;
  if (removed.some(origin => read?.used.has(origin))) read.cancel('origin_not_granted');
  await chrome.storage.local.set({origins});
  announce();
}

function disconnect(report) {
  if (!port) return;
  const previous = port;
  port = null;
  read?.cancel('disconnected');
  if (report) previous.postMessage({type: 'hello', version: 1, connected: false, origins});
  previous.disconnect();
  refreshPopup();
}

function receive(source, message) {
  if (source !== port) return;
  if (message?.type === 'disconnect') {
    connectionError = message.reason === 'idle' ? 'Disconnected after the idle limit without a read.' : '';
    disconnect(false);
    return;
  }
  if (message?.type === 'update_required') {
    connectionError = 'Browser protocol mismatch. Run hearth browser install and reload the extension.';
    disconnect(false);
    return;
  }
  if (typeof message?.id !== 'string') return;
  if (message.type === 'decision' && read?.id === message.id) {
    const current = read;
    current.decision(message).catch(() => current.cancel('navigation_failed'));
  }
  if (message.type === 'cancel' && read?.id === message.id) read.cancel('cancelled');
  if (message.type !== 'read') return;
  if (read || cleanupFailed) {
    port.postMessage({type: 'error', id: message.id, reason: read ? 'busy' : 'browser_unavailable'});
    return;
  }
  if (typeof message.url !== 'string' || !Number.isSafeInteger(message.timeout_ms) ||
      message.timeout_ms <= 0 || message.timeout_ms > 2147483647) {
    port.postMessage({type: 'error', id: message.id, reason: 'navigation_failed'});
    return;
  }
  const current = new OwnedTab(message, source, granted);
  read = current;
  void (async () => {
    let result;
    try {
      result = await current.run();
    } catch {
      // Keep the journal and refuse more tabs if closure failed. Startup retries cleanup.
      cleanupFailed = true;
      result = {type: 'error', id: message.id, reason: 'browser_unavailable'};
    } finally {
      read = null;
    }
    if (source === port) source.postMessage(result);
  })();
}

async function connect() {
  if (port) return;
  const {host} = await (await fetch(chrome.runtime.getURL('binding.json'))).json();
  if (typeof host !== 'string' || !/^[a-z0-9_]+(?:\.[a-z0-9_]+)*$/.test(host)) {
    throw Error('Install the extension with hearth browser install.');
  }
  const source = chrome.runtime.connectNative(host);
  port = source;
  connectionError = '';
  source.onMessage.addListener(message => receive(source, message));
  source.onDisconnect.addListener(() => {
    // Chrome exposes the native messaging error as lastError only inside this callback.
    const failed = chrome.runtime.lastError;
    if (port !== source) return;
    port = null;
    connectionError = failed ? 'Hearth is unavailable. Start the daemon and reconnect.' : '';
    read?.cancel('disconnected');
    refreshPopup();
  });
  announce();
}

let changes = startup;
function serial(action) {
  const next = changes.then(action);
  changes = next.catch(() => {});
  return next;
}

async function fromPopup({type, origin}) {
  await startup;
  if (type === 'connect') await connect();
  else if (type === 'disconnect') disconnect(true);
  else if (type === 'grant' && typeof origin === 'string' && webOrigin(origin) === origin) {
    if (!await chrome.permissions.contains(permissionFor(origin))) throw Error('Grant Chrome site access first.');
    if (!origins.includes(origin)) {
      if (origins.length >= 100) throw Error('Remove a site before adding another (100 maximum).');
      await updateOrigins([...origins, origin]);
    }
  } else if (type === 'revoke' && origins.includes(origin)) {
    await updateOrigins(origins.filter(value => value !== origin));
    // Other explicitly granted ports may share Chrome's broader host permission.
    const pattern = permissionFor(origin).origins[0];
    if (!origins.some(value => permissionFor(value).origins[0] === pattern)) {
      await chrome.permissions.remove({origins: [pattern]});
    }
  } else if (type !== 'status') throw Error('Unknown popup command.');
  return state();
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL('popup.html')) return;
  serial(() => fromPopup(msg)).then(reply, error => reply({error: error.message}));
  return true;
});
chrome.permissions.onRemoved.addListener(() => {
  void serial(async () => {
    await startup;
    const valid = [];
    for (const origin of origins) if (await granted(origin)) valid.push(origin);
    if (valid.length !== origins.length) await updateOrigins(valid);
  });
});
chrome.debugger.onEvent.addListener((source, method, event) => {
  const current = read;
  if (current && source.tabId === current.tabId && !source.sessionId) {
    current.event(method, event).catch(() => current.cancel('navigation_failed'));
  }
});
chrome.debugger.onDetach.addListener(source => {
  if (read && source.tabId === read.tabId && !read.closing) read.cancel('cancelled');
});

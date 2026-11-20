import {permissionFor, webOrigin} from './origins.js';
import {closeJournaledTab, OwnedTab} from './owned-tab.js';

let port = null;
let read = null;
let origins = [];
let suggestedSites = [];
let connectOnStartup = false;
let connectionError = '';
let cleanupFailed = false;
const startup = (async () => {
  await closeJournaledTab();
  const {origins: saved = [], connectOnStartup: preference} =
    await chrome.storage.local.get(['origins', 'connectOnStartup']);
  connectOnStartup = preference === true;
  origins = saved.filter(exactOrigin);
  await reconcileGrants();
})();
const state = () => ({
  connected: port !== null, origins, suggestedSites: port ? suggestedSites : [],
  connectOnStartup, connectionError,
});
const granted = origin => origins.includes(origin) && chrome.permissions.contains(permissionFor(origin));
const refreshPopup = () => {
  // Normal while the popup is closed.
  chrome.runtime.sendMessage({type: 'changed'}).catch(() => {});
};
function announce() {
  port?.postMessage({type: 'hello', version: 1, connected: true, origins});
  refreshPopup();
}

function exactOrigin(value) {
  return typeof value === 'string' && webOrigin(value) === value;
}

// Chrome permissions cover a whole hostname. Only the exact sites chosen in Hearth's
// popup (including the port) are candidates, even after a crash or extension update.
async function reconcileGrants() {
  const {pendingOrigin} = await chrome.storage.local.get('pendingOrigin');
  const candidates = new Set(origins);
  if (exactOrigin(pendingOrigin) && candidates.size < 100) candidates.add(pendingOrigin);
  const valid = [];
  for (const origin of candidates) {
    if (await chrome.permissions.contains(permissionFor(origin))) valid.push(origin);
  }
  if (valid.length !== origins.length || valid.some((origin, i) => origin !== origins[i])) {
    await updateOrigins(valid);
  }
  // The approval is saved. Retire its journal so removing the permission later cannot
  // resurrect a previously completed choice.
  if (valid.includes(pendingOrigin)) await chrome.storage.local.remove('pendingOrigin');
}

// The popup asks Chrome for the permission, inside the person's click, and tells the worker
// first which exact site it is asking for. Chrome's prompt can close the popup before its
// request resolves (the first grant on the owner's machine was lost that way, 2026-11-20);
// the worker outlives it and saves the site when Chrome reports the permission.
async function journalRequest(origin) {
  if (!exactOrigin(origin)) throw Error('Enter an exact site origin.');
  if (origins.length >= 100 && !origins.includes(origin)) {
    throw Error('Remove a site before adding another (100 maximum).');
  }
  await chrome.storage.local.set({pendingOrigin: origin});
  // Chrome may already hold the host permission; then no prompt and no event follow.
  await reconcileGrants();
}

async function dropRequest(origin) {
  const {pendingOrigin} = await chrome.storage.local.get('pendingOrigin');
  if (pendingOrigin === origin) await chrome.storage.local.remove('pendingOrigin');
}

// A prompt dismissed while the popup was closed leaves a journal nobody answered.
async function dropUnansweredRequest() {
  const {pendingOrigin} = await chrome.storage.local.get('pendingOrigin');
  if (exactOrigin(pendingOrigin) && !await chrome.permissions.contains(permissionFor(pendingOrigin))) {
    await chrome.storage.local.remove('pendingOrigin');
  }
}

async function updateOrigins(values) {
  const removed = origins.filter(origin => !values.includes(origin));
  await chrome.storage.local.set({origins: values});
  origins = values;
  if (removed.some(origin => read?.used.has(origin))) read.cancel('origin_not_granted');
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
  if (message?.type === 'configured_sites' && Array.isArray(message.origins)) {
    suggestedSites = message.origins.filter(exactOrigin);
    refreshPopup();
    return;
  }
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
  suggestedSites = [];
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

async function fromPopup({type, origin, enabled}) {
  await startup;
  if (type === 'connect') await connect();
  else if (type === 'disconnect') disconnect(true);
  else if (type === 'startupPreference' && typeof enabled === 'boolean') {
    await chrome.storage.local.set({connectOnStartup: enabled});
    connectOnStartup = enabled;
  } else if (type === 'status') {
    await reconcileGrants();
    await dropUnansweredRequest();
  } else if (type === 'pending') await journalRequest(origin);
  else if (type === 'declined') await dropRequest(origin);
  else if (type === 'grant') {
    await reconcileGrants();
    if (!origins.includes(origin)) {
      throw Error('Site access is unavailable. Check the site permission and the 100-site limit.');
    }
  } else if (type === 'revoke' && origins.includes(origin)) {
    await dropRequest(origin);
    await updateOrigins(origins.filter(value => value !== origin));
    // Other explicitly granted ports may share Chrome's broader host permission.
    const pattern = permissionFor(origin).origins[0];
    if (!origins.some(value => permissionFor(value).origins[0] === pattern)) {
      await chrome.permissions.remove({origins: [pattern]});
    }
  } else throw Error('Unknown popup command.');
  return state();
}

// Only a profile startup starts an opted-in session. Worker wakes, popup opens and
// native disconnects (including idle expiry) must never reconnect by themselves.
chrome.runtime.onStartup.addListener(() => {
  void serial(async () => {
    if (connectOnStartup) await connect();
  }).catch(error => {
    connectionError = error.message;
    refreshPopup();
  });
});

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL('popup.html')) return;
  serial(() => fromPopup(msg)).then(reply, error => reply({error: error.message}));
  return true;
});
chrome.permissions.onAdded.addListener(() => { void serial(reconcileGrants); });
chrome.permissions.onRemoved.addListener(() => { void serial(reconcileGrants); });
chrome.debugger.onEvent.addListener((source, method, event) => {
  const current = read;
  if (current && source.tabId === current.tabId && !source.sessionId) {
    current.event(method, event).catch(() => current.cancel('navigation_failed'));
  }
});
chrome.debugger.onDetach.addListener(source => {
  if (read && source.tabId === read.tabId && !read.closing) read.cancel('cancelled');
});

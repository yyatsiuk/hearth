import * as activation from './activation.js';
import * as reconnect from './reconnect.js';
import * as situation from './situation.js';
import {webHosts} from './situation.js';
import {permissionFor, permissionsFor, webOrigin} from './origins.js';
import {closeJournaledTab, OwnedTab} from './owned-tab.js';

// On the first restart after the entry-point rename, Chrome can leave the new
// worker waiting behind the old registration even after native messaging connects.
function takeOverLegacyRegistration() {
  const previous = self.registration.active;
  if (!previous || previous.scriptURL === self.location.href) return Promise.resolve();
  self.addEventListener('install', event => event.waitUntil(self.skipWaiting()), {once: true});
  // A waiting worker can open a native port before Chrome routes debugger events
  // to it. Advertise the connection only after this worker becomes active.
  return new Promise(resolve => self.addEventListener('activate', resolve, {once: true}));
}

const runningBuild = 'HEARTH_STAGED_BUILD';
const manifestBuild = chrome.runtime.getManifest().version_name;
const loaded = build => build === runningBuild && build === manifestBuild;
// Staging writes a build number into the folder copy. The Chrome Web Store copy has none:
// the store updates it, and Chrome gives it all sites when it is installed.
const storeCopy = !/^[0-9a-f]{64}$/.test(runningBuild);
let attemptedBuild;
let reportedPort;
let updateNotice = '';
let port = null;
let answered = false; // hearth has sent its session message on this port.
let paused = false;
let kept = false;
// Chrome never lets an extension give back what its manifest requires. A copy that requires all
// sites limits itself with `sitesChosen` instead.
const requiresAllSites = webHosts.every(pattern =>
  chrome.runtime.getManifest().host_permissions?.includes(pattern));
let sitesChosen = false;
let protectedRules = null;
let allHosts = false;
let siteAccessReported;
let keepaliveAttempt = false;
let supportsKeepalive = false;
let resuming = false;
let read = null;
let origins = [];
let suggestedSites = [];
let connectOnStartup = false;
let ownerChecks = false;
let connectionError = '';
let cleanupFailed = false;
const startup = (async () => {
  await takeOverLegacyRegistration();
  await closeJournaledTab();
  await chrome.action.setBadgeText({text: ''});
  await situation.load();
  ownerChecks = (await chrome.storage.local.get('ownerChecks')).ownerChecks === true;
  const {origins: saved = [], connectOnStartup: preference, ownerPaused, sitesChosen: chosen} =
    await chrome.storage.local.get(['origins', 'connectOnStartup', 'ownerPaused', 'sitesChosen']);
  sitesChosen = requiresAllSites && chosen === true;
  // Turning any-site mode on again later starts with all sites.
  if (chosen && !requiresAllSites) await chrome.storage.local.remove('sitesChosen');
  paused = ownerPaused === true;
  resuming = Boolean(await reconnect.pending());
  connectOnStartup = preference === true;
  origins = saved.filter(exactOrigin);
  // A new manifest-wide permission cannot complete an unanswered per-site request.
  if (requiresAllSites && !storeCopy) await chrome.storage.local.remove(journalKeys);
  await reconcileGrants();
})();
const state = () => ({
  ownerChecks, check: read?.check?.state() ?? null,
  connected: port !== null && !resuming && !activation.isWaiting(),
  connecting: port !== null && !answered,
  resuming: resuming || activation.isWaiting(), origins, suggestedSites: port ? suggestedSites : [],
  connectOnStartup, connectionError, runningBuild, updateNotice, kept, protectedRules, allHosts,
  storeCopy, sitesChosen, canLimit: requiresAllSites,
  ...situation.fields({paused, resuming: resuming || activation.isWaiting(), protectedRules,
    reading: read?.url, stuck: cleanupFailed}),
});
const granted = origin => origins.includes(origin) && chrome.permissions.contains(permissionFor(origin));
async function reportSiteAccess() {
  if (!port || protectedRules === null) return;
  allHosts = requiresAllSites && !sitesChosen && await chrome.permissions.contains({origins: webHosts});
  if (siteAccessReported !== allHosts) {
    port.postMessage({type: 'site_access', all_hosts: allHosts});
    siteAccessReported = allHosts;
  }
  if (read?.anySite && !allHosts) read.cancel('origin_not_granted');
  refreshPopup();
}

const refreshPopup = () => {
  // Normal while the popup is closed.
  chrome.runtime.sendMessage({type: 'changed'}).catch(() => {});
};
function checkChanged() {
  void chrome.action.setBadgeText({text: read?.check ? '!' : ''});
  refreshPopup();
}
function announce() {
  if (!keepaliveAttempt) port?.postMessage({type: 'hello', version: 1, connected: true, origins});
  refreshPopup();
}

function exactOrigin(value) {
  return typeof value === 'string' && webOrigin(value) === value;
}

// Read the previous extension's single-site journal after an in-place upgrade.
const journalKeys = ['pendingOrigins', 'pendingOrigin'];
async function pendingSites() {
  const {pendingOrigins, pendingOrigin} = await chrome.storage.local.get(journalKeys);
  if (Array.isArray(pendingOrigins) && pendingOrigins.length <= 100 && pendingOrigins.every(exactOrigin)) {
    return pendingOrigins;
  }
  return exactOrigin(pendingOrigin) ? [pendingOrigin] : [];
}

async function reconcileGrants() {
  const pending = await pendingSites();
  const valid = [];
  for (const origin of origins) {
    if (await chrome.permissions.contains(permissionFor(origin))) valid.push(origin);
  }
  const combined = [...new Set([...valid, ...pending])];
  // A pre-existing Chrome permission for one host cannot authorize a declined batch.
  const approved = pending.length && combined.length <= 100 &&
    await chrome.permissions.contains(permissionsFor(pending));
  const next = approved ? combined : valid;
  if (next.length !== origins.length || next.some((origin, i) => origin !== origins[i])) {
    await updateOrigins(next);
  }
  // Save exact grants first. Restarting between writes repeats the same union.
  if (approved) await chrome.storage.local.remove(journalKeys);
}

async function journalRequest(sites, configured) {
  if (!Array.isArray(sites) || !sites.length || !sites.every(exactOrigin) ||
      (!configured && sites.length !== 1) ||
      (configured && (!port || !sites.every(site => suggestedSites.includes(site))))) {
    throw Error('Choose a configured site or enter one exact origin.');
  }
  if (new Set([...origins, ...sites]).size > 100) {
    throw Error('Remove a site before adding another (100 maximum).');
  }
  await chrome.storage.local.set({pendingOrigins: sites, pendingOrigin: null});
  // Covers onAdded racing the journal, and hosts whose permissions are already held.
  await reconcileGrants();
}

async function dropRequest(sites) {
  const pending = await pendingSites();
  if (pending.length && pending.every(origin => sites.includes(origin))) {
    await chrome.storage.local.remove(journalKeys);
  }
}

async function updateOrigins(values) {
  const removed = origins.filter(origin => !values.includes(origin));
  await chrome.storage.local.set({origins: values});
  origins = values;
  const used = removed.find(origin => read?.used.has(origin));
  if (used) read.cancel('origin_not_granted', used);
  announce();
}

async function chooseSites(chosen) {
  // Refuse at once. All sites come back only after the change is saved.
  if (chosen) sitesChosen = true;
  await chrome.storage.local.set({sitesChosen: chosen});
  sitesChosen = chosen;
  await reportSiteAccess();
}

async function pause(report) {
  paused = true;
  const saved = chrome.storage.local.set({ownerPaused: true});
  try {
    await disconnect(report);
  } finally {
    await saved;
    // The local veto already holds. An older or missing native host may not acknowledge
    // the diagnostic, including when the owner cancels a reconnect during an outage.
    if (report) await activation.reportPause().catch(() => {});
  }
}

async function disconnect(report) {
  const previous = port;
  port = null;
  kept = keepaliveAttempt = supportsKeepalive = false;
  resuming = false;
  read?.cancel('disconnected');
  try {
    if (report) previous?.postMessage({type: 'hello', version: 1, connected: false, origins});
  } finally {
    previous?.disconnect();
    await reconnect.ended();
    await activation.end();
    if (paused) await reconnect.unwatch(); else await reconnect.watch();
    refreshPopup();
  }
}

function retry() {
  void serial(async () => {
    if (port) return;
    const lease = await reconnect.pending();
    if (lease && !paused) await connect(lease.resume, lease.kept);
    else { resuming = false; refreshPopup(); }
  });
}

async function lost(source) {
  if (port !== source) return;
  port = null;
  read?.cancel('disconnected');
  if (keepaliveAttempt || kept) {
    const ticket = reconnect.reloadTicket();
    const wasKept = kept;
    await disconnect(false);
    if (wasKept && !paused) await recover(ticket?.resume);
    return;
  }
  if (!paused) await reconnect.watch();
  if (await activation.retry(startupRetry)) { refreshPopup(); return; }
  await reconnect.interrupted(retry);
  resuming = Boolean(await reconnect.pending());
  connectionError = resuming ? '' : 'Hearth is unavailable. Start the daemon and reconnect.';
  refreshPopup();
}

async function receive(source, message) {
  if (source !== port) return;
  if (message?.type === 'session' && /^[0-9a-f]{32}$/.test(message.resume)
      && Number.isSafeInteger(message.expires)) {
    answered = true;
    situation.set('');
    resuming = false;
    await activation.end();
    await reconnect.accepted(message);
    if (keepaliveAttempt) {
      // Grants may have changed while the native host waited for the socket.
      source.postMessage({type: 'hello', version: 1, connected: true, origins});
    }
    keepaliveAttempt = false;
    kept = message.keepalive === true;
    if (!supportsKeepalive && typeof message.keepalive === 'boolean') {
      supportsKeepalive = true;
      source.postMessage({type: 'profile', startup: connectOnStartup});
    }
    protectedRules = Number.isSafeInteger(message.protected_rules) ? message.protected_rules : null;
    if (protectedRules === null) {
      allHosts = false;
      siteAccessReported = undefined;
      if (read?.anySite) read.cancel('origin_not_granted');
    } else await reportSiteAccess();
    if (message.updates === true) setUpdateNotice(message.staged);
    if (message.updates === true && reportedPort !== source && /^[0-9a-f]{64}$/.test(runningBuild)) {
      reportedPort = source;
      source.postMessage({type: 'build', running: runningBuild, attempted: attemptedBuild ?? null,
        ...(message.resource_filter === true && {resource_filter: true}),
        manifest: /^[0-9a-f]{64}$/.test(manifestBuild) ? manifestBuild : null});
    }
    refreshPopup();
    return;
  }
  if (message?.type === 'reload' && /^[0-9a-f]{64}$/.test(message.build)) {
    const ticket = reconnect.reloadTicket();
    if (!read && ticket && !loaded(message.build) && message.build !== attemptedBuild) {
      attemptedBuild = message.build;
      await chrome.storage.local.set({attemptedBuild, reloadTicket: ticket});
      setUpdateNotice();
      refreshPopup();
      chrome.runtime.reload();
    }
    return;
  }
  if (message?.type === 'configured_sites' && Array.isArray(message.origins)) {
    suggestedSites = message.origins.filter(exactOrigin);
    refreshPopup();
    return;
  }
  if (message?.type === 'not_allowed' && exactOrigin(message.origin)) {
    situation.refused(message.origin);
    refreshPopup();
    return;
  }
  if (message?.type === 'disconnect') {
    if (message.reason === 'transport') {
      situation.set('silent');
      source.disconnect();
      await lost(source);
      return;
    }
    if (!message.reason || message.reason === 'owner') { await pause(false); return; }
    connectionError = message.reason === 'idle' ? 'Disconnected after the idle limit without a read.' : '';
    situation.set(message.reason === 'idle' ? 'idle' : '');
    await disconnect(false);
    return;
  }
  if (message?.type === 'update_required') {
    situation.set(message.update === 'extension' ? 'update_extension' : 'update_hearth');
    if (storeCopy) {
      connectionError = message.update === 'extension'
        ? 'Update the Hearth extension: it is older than hearth on this computer.'
        : 'Update hearth on this computer: it is older than this extension.';
    }
    if (keepaliveAttempt) { await disconnect(false); return; }
    if (!storeCopy) connectionError = 'Browser protocol mismatch. Run hearth browser install and reload the extension.';
    await disconnect(false);
    return;
  }
  if (typeof message?.id !== 'string') return;
  if (message.type === 'capture_review' && read?.id === message.id) {
    read.checkShown = message.wait === true;
    read.reviewed?.(message.wait === true ? message : false);
  }
  if (message.type === 'decision' && read?.id === message.id) {
    const current = read;
    current.decision(message).catch(() => current.cancel('navigation_failed'));
  }
  if (message.type === 'cancel' && read?.id === message.id) read.cancel('cancelled');
  if (message.type !== 'read') return;
  if (!message.resource_policy) {
    situation.set('update_hearth');
    connectionError = storeCopy ? 'Update hearth on this computer: it is older than this extension.'
      : 'Update the Hearth daemon, run hearth browser install and reload the extension.';
    refreshPopup();
    source.postMessage({type: 'error', id: message.id, reason: 'policy_denied'});
    return;
  }
  if (read || cleanupFailed) {
    port.postMessage({type: 'error', id: message.id, reason: read ? 'busy' : 'browser_unavailable'});
    return;
  }
  if (typeof message.url !== 'string' || !Number.isSafeInteger(message.timeout_ms) ||
      message.timeout_ms <= 0 || message.timeout_ms > 2147483647) {
    port.postMessage({type: 'error', id: message.id, reason: 'navigation_failed'});
    return;
  }
  const anySite = message.any_site === true && allHosts;
  const current = new OwnedTab(message, source, anySite
    ? origin => allHosts && chrome.permissions.contains(permissionFor(origin)) : granted, checkChanged);
  // Older daemons accept only the original capture fields.
  current.ownerChecks = ownerChecks && message.owner_check === true;
  current.anySite = anySite;
  read = current;
  refreshPopup();
  void (async () => {
    let result;
    try {
      result = await current.run();
      // Older daemons validate a closed list of reasons. They omit this read capability.
      if (result.reason === 'frame_isolation_failed' && message.frame_errors !== true) {
        result = {...result, reason: 'capture_failed'};
      }
    } catch {
      // Keep the journal and refuse more tabs if closure failed. Startup retries cleanup.
      cleanupFailed = true;
      result = {type: 'error', id: message.id, reason: 'browser_unavailable'};
    } finally {
      read = null;
    }
    situation.attempted(current, result, paused);
    refreshPopup();
    if (source === port) source.postMessage(result);
  })();
}

async function recover(resume) {
  if (port || paused || activation.isWaiting()) return;
  await reconnect.backoff();
  await connect(resume, true);
}

async function connect(resume, automatic = false) {
  if (port) return;
  const source = await activation.nativePort();
  port = source;
  answered = false;
  keepaliveAttempt = automatic;
  supportsKeepalive = kept = allHosts = false;
  protectedRules = null;
  siteAccessReported = undefined;
  suggestedSites = [];
  connectionError = '';
  source.onMessage.addListener(message => { void serial(() => receive(source, message)); });
  source.onDisconnect.addListener(() => {
    // Chrome exposes the native messaging error as lastError only inside this callback.
    const error = chrome.runtime.lastError?.message;
    void serial(() => {
      if (port === source) situation.failed(error);
      return lost(source);
    });
  });
  resuming = Boolean(resume || automatic);
  const hello = {type: 'hello', version: 1, connected: true, origins, ...(resume && {resume})};
  source.postMessage(automatic ? {type: 'keepalive', profile: connectOnStartup, hello} : hello);
  refreshPopup();
}

let changes = startup;
function serial(action) {
  const next = changes.then(action);
  changes = next.catch(() => {});
  return next;
}

// The window asks on opening and while setup is unfinished: connect now, unless the person
// paused or an attempt or a reconnect is already under way.
async function look() {
  if (paused || port || resuming || activation.isWaiting() || activation.isProbing() ||
      await reconnect.pending()) return;
  await activation.end();
  await reconnect.ended();
  await connect();
}

async function fromPopup({type, origin, enabled, sites = [origin], configured = false, id}) {
  await startup;
  if (type === 'connect') {
    paused = false;
    await chrome.storage.local.remove('ownerPaused');
    await activation.end();
    await reconnect.ended();
    await connect();
  } else if (type === 'disconnect') await pause(true);
  else if (type === 'look') await look();
  else if (type === 'ownerPreference' && typeof enabled === 'boolean') {
    await chrome.storage.local.set({ownerChecks: enabled});
    ownerChecks = enabled;
    if (!enabled && read?.ownerChecks) {
      read.ownerChecks = false;
      read.check?.finish('disabled');
    }
  } else if (type === 'chooseSites' && requiresAllSites && typeof enabled === 'boolean') {
    await chooseSites(enabled);
  } else if (type === 'openCheck') {
    if (!read?.check) throw Error('This check is no longer available.');
    await read.check.open(id);
  } else if (type === 'skipCheck') {
    if (read?.check && read.check.id === id) read.check.finish('skipped');
  } else if (type === 'startupPreference' && typeof enabled === 'boolean') {
    await chrome.storage.local.set({connectOnStartup: enabled});
    connectOnStartup = enabled;
    // A waiting host has the old checkbox value. Cancel that admission before a
    // later daemon start can complete it, then recheck the install-wide opt-in.
    if (keepaliveAttempt) {
      await disconnect(false);
      await recover();
    } else if (supportsKeepalive) port?.postMessage({type:'profile', startup: enabled});
    if (enabled && !paused && !port) await recover();
  } else if (type === 'status' || type === 'opened') {
    await reconcileGrants();
    // A new popup after a dismissed prompt retires unanswered intent. Status refreshes
    // in an already-open popup must leave the outstanding Chrome request alone.
    if (type === 'opened') await chrome.storage.local.remove(journalKeys);
  } else if (type === 'pending') await journalRequest(sites, configured);
  else if (type === 'declined') await dropRequest(sites);
  else if (type === 'grant') {
    await reconcileGrants();
    if (!sites.every(site => origins.includes(site))) {
      throw Error('Site access is unavailable. Check the site permission and the 100-site limit.');
    }
  } else if (type === 'revoke' && origins.includes(origin)) {
    if ((await pendingSites()).includes(origin)) await chrome.storage.local.remove(journalKeys);
    await updateOrigins(origins.filter(value => value !== origin));
    // Other explicitly granted ports may share Chrome's broader host permission.
    const pattern = permissionFor(origin).origins[0];
    if (!requiresAllSites && !origins.some(value => permissionFor(value).origins[0] === pattern)) {
      await chrome.permissions.remove({origins: [pattern]});
    }
  } else throw Error('Unknown popup command.');
  const held = await chrome.permissions.contains({origins: webHosts});
  return {...state(), allSites: held && !sitesChosen, chromeLimits: requiresAllSites && !held};
}

reconnect.onRetry(retry);
reconnect.onWatch(() => { void serial(() => recover()); });
function setUpdateNotice(staged = attemptedBuild) {
  updateNotice = attemptedBuild && attemptedBuild === staged && !loaded(attemptedBuild)
    ? 'Chrome has not confirmed the staged extension build. Check the loaded folder and errors on the Hearth card in chrome://extensions.'
    : '';
}

function checkStartup() {
  if (!port) return activation.check({
    preference: () => connectOnStartup, paused: () => paused, serial, changed: refreshPopup,
    ended: situation.failed, answered: () => situation.set(''),
    connect: async () => {
      paused = false;
      await chrome.storage.local.remove('ownerPaused');
      await connect();
    },
  });
}
function startupRetry() { void serial(checkStartup); }
activation.onRetry(startupRetry);

async function activate() {
  const saved = await chrome.storage.local.get(['attemptedBuild', 'reloadTicket']);
  attemptedBuild = saved.attemptedBuild;
  setUpdateNotice();
  const {activated} = await chrome.storage.session.get('activated');
  if (!paused) await reconnect.watch();
  if (!activated) {
    await chrome.storage.session.set({activated: true});
    if (saved.reloadTicket) {
      await chrome.storage.local.remove('reloadTicket');
      // While this handoff is fresh, even an expired lease cannot become a new
      // connection. A stale marker from a failed reload has no say on a later launch.
      if (!paused && Number.isSafeInteger(saved.reloadTicket.validUntil) && saved.reloadTicket.validUntil > Date.now()) {
        if (await reconnect.restore(saved.reloadTicket)) { resuming = true; retry(); }
        return;
      }
    }
    await chrome.storage.session.set({startupAttempts: 0});
  }
  if (resuming) retry();
  else await checkStartup();
}

// These events wake MV3 without a popup. activate() runs on worker initialization;
// the session flag distinguishes a new load from an ordinary worker wake.
chrome.runtime.onStartup.addListener(() => { void serial(async () => {
  if (!paused) return;
  paused = false;
  await chrome.storage.local.remove('ownerPaused');
  await reconnect.watch();
  if (!port) {
    await chrome.storage.session.set({startupAttempts: 0});
    await checkStartup();
  }
}); });
chrome.runtime.onInstalled.addListener(details => situation.welcome(details, storeCopy));
void serial(activate).catch(error => {
  connectionError = error.message;
  refreshPopup();
});

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  const windows = ['popup.html', 'popup.html?welcome'].map(path => chrome.runtime.getURL(path));
  if (sender.id !== chrome.runtime.id || !windows.includes(sender.url)) return;
  let answer = serial(() => fromPopup(msg));
  // Outside the queue: the host's answer is handled on it.
  if (msg.type === 'look') {
    answer = answer.then(() => situation.settled(() => port !== null && !answered && !resuming))
      .then(() => serial(() => fromPopup({type: 'status'})));
  }
  answer.then(reply, error => reply({error: error.message}));
  return true;
});
async function permissionsChanged() {
  await reportSiteAccess();
  await reconcileGrants();
  refreshPopup();
}
chrome.permissions.onAdded.addListener(() => { void serial(permissionsChanged); });
chrome.permissions.onRemoved.addListener(() => { void serial(permissionsChanged); });
chrome.tabs.onRemoved.addListener(id => read?.check?.closed(id));
chrome.debugger.onEvent.addListener((source, method, event) => {
  const current = read;
  if (current && source.tabId === current.tabId && !source.sessionId) {
    current.event(method, event).catch(() => current.cancel('navigation_failed'));
  }
});
chrome.debugger.onDetach.addListener(source => {
  if (read && source.tabId === read.tabId && !read.closing) read.cancel('cancelled');
});

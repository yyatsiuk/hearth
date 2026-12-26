// Chrome for Testing driver for the connected-reader integration test, on macOS and Linux.
// It talks CDP only to the disposable profile's browser and fixture UI. Playwright's
// automatic attachment to every tab would itself enable focus emulation on the read tab.
import assert from 'node:assert/strict';
import {execFileSync, spawn} from 'node:child_process';
import {randomBytes} from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import {createInterface} from 'node:readline';
import {setTimeout as sleep} from 'node:timers/promises';
import {fileURLToPath} from 'node:url';
import {chromeTrace} from './connected_chrome_trace.mjs';

// A store copy has no `key`, so Chrome derives its ID from the folder and the test passes it.
const [extensionDir, profileDir, initialOrigin, python = 'python3',
  id = 'lohdnmdblhefccmhplgieblkhpcegohe'] = process.argv.slice(2);
const extension = path.resolve(extensionDir);
const profile = path.resolve(profileDir);
const origin = new URL(initialOrigin);
assert.equal(origin.hostname, '127.0.0.1');
const linux = process.platform === 'linux';
const popupUrl = 'chrome-extension://' + id + '/popup.html';
let tabSample = 0; // One sequence across this driver's Chrome restarts.

// Observe Chrome's input and the native port's output in the disposable worker.
// Keep only counts, document kinds and whether the fixture marker was present.
function observeFrameRead() {
  const probe = globalThis.frameProbe = {children: [], captures: []};
  const command = chrome.debugger.sendCommand.bind(chrome.debugger);
  chrome.debugger.sendCommand = async (...args) => {
    const reply = await command(...args);
    if (args[1] === 'DOMSnapshot.captureSnapshot') {
      const {strings, documents: [root, ...children]} = reply;
      probe.children = children.map(child => {
        const url = strings[child.documentURL];
        if (url === strings[root.documentURL]) return 'parent URL';
        if (url === 'chrome-error://chromewebdata/') return 'blocked';
        if (url === 'about:blank' || url === 'about:srcdoc') return url;
        return new URL(url).protocol;
      });
      // A same-URL child is indistinguishable by URL if the root is misidentified.
      if (probe.dropRoot && children.length) reply.documents = children;
    }
    return reply;
  };
  const connect = chrome.runtime.connectNative.bind(chrome.runtime);
  chrome.runtime.connectNative = (...args) => {
    const port = connect(...args);
    const listen = port.onMessage.addListener.bind(port.onMessage);
    port.onMessage.addListener = listener => listen(message => {
      if (probe.legacy && message.type === 'read') delete message.frame_errors;
      listener(message);
    });
    const send = port.postMessage.bind(port);
    port.postMessage = message => {
      const capture = message.capture ?? message;
      if (capture.snapshot) probe.captures.push({
        documents: capture.snapshot.documents.length,
        marker: /FRAME_PRIVATE_|chrome-error:\/\/chromewebdata\//.test(JSON.stringify(message)),
      });
      return send(message);
    };
    return port;
  };
}

async function waitFor(check, label) {
  for (let n = 0; n < 200; n++) {
    const value = await check();
    if (value) return value;
    await sleep(40);
  }
  throw Error('Timed out waiting for ' + label);
}

// What a person can do in the window: see a control and click it. A hidden one is not there.
const shows = (page, selector) => page.evaluate(
  `document.querySelector(${JSON.stringify(selector)})?.checkVisibility() === true`);
async function press(page, selector) {
  const node = `document.querySelector(${JSON.stringify(selector)})`;
  await waitFor(() => page.evaluate(`Boolean(${node}?.checkVisibility() && !${node}.disabled)`), selector);
  await page.evaluate(`${node}.click()`);
}
// Back from Settings or the sites view.
async function mainView(page) {
  const view = await page.evaluate('document.body.dataset.view');
  if (view !== 'main') await press(page, '#' + view + ' .back');
}
// The site field: in the main view until a site is chosen, then behind "Add a site".
async function revealSiteField(page) {
  await mainView(page);
  await waitFor(async () => {
    for (const way of ['#origin', '#choose-sites', '#more-sites', '#manage']) {
      if (!await shows(page, way)) continue;
      if (way === '#origin') return true;
      await press(page, way);
      return shows(page, '#origin');
    }
  }, 'a way to add a site');
}

async function chromeApp() {
  if (process.env.HEARTH_CONNECTED_TEST_CHROME_APP) return process.env.HEARTH_CONNECTED_TEST_CHROME_APP;
  const cache = path.join(process.env.HOME, linux ? '.cache/ms-playwright' : 'Library/Caches/ms-playwright');
  const places = linux ? ['chrome-linux64/chrome', 'chrome-linux/chrome']
    : ['arm64', 'x64'].map(arch => 'chrome-mac-' + arch + '/Google Chrome for Testing.app');
  const builds = (await fs.readdir(cache)).filter(name => /^chromium-\d+$/.test(name))
    .sort((a,b) => Number(b.slice(9)) - Number(a.slice(9)));
  for (const build of builds) {
    for (const place of places) {
      const app = path.join(cache, build, place);
      if (await fs.stat(app).catch(() => null)) return app;
    }
  }
  throw Error('Set HEARTH_CONNECTED_TEST_CHROME_APP to a Chrome for Testing app.');
}

async function cdp(address, disconnected) {
  const socket = new WebSocket(address);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let serial = 0;
  const pending = new Map();
  const listeners = new Set();
  socket.onmessage = ({data}) => {
    const msg = JSON.parse(data);
    if (msg.id === undefined) { for (const listener of listeners) listener(msg); return; }
    const {resolve, reject} = pending.get(msg.id);
    pending.delete(msg.id);
    if (msg.error) reject(Error(msg.error.message)); else resolve(msg.result);
  };
  socket.onclose = event => {
    disconnected?.(event.code);
    for (const call of pending.values()) call.reject(Error('CDP closed'));
    pending.clear();
  };
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    if (socket.readyState !== WebSocket.OPEN) { reject(Error('CDP closed')); return; }
    pending.set(++serial, {resolve, reject});
    socket.send(JSON.stringify({id: serial, method, params}));
  });
  const evaluate = async expression => {
    const reply = await send('Runtime.evaluate', {expression, awaitPromise: true, returnByValue: true, userGesture: true});
    if (reply.exceptionDetails) throw Error(reply.exceptionDetails.exception?.description ?? reply.exceptionDetails.text);
    return reply.result.value;
  };
  return {send, evaluate, listeners, close: () => socket.close()};
}

async function start({relaunch = false, withoutPopup = false} = {}) {
  const app = await chromeApp();
  await fs.mkdir(profile, {recursive: true});
  // An existing Chrome profile has Local State. Permit only the fixture's pre-staged
  // native host and optional download preferences, before Chrome's first-ever launch.
  assert.equal(await fs.realpath(profile), profile);
  if (!relaunch) {
    assert((await fs.readdir(profile)).every(f => ['Default', 'NativeMessagingHosts'].includes(f)));
    const defaults = await fs.readdir(path.join(profile, 'Default')).catch(() => []);
    assert(defaults.every(f => f === 'Preferences'));
    // --load-extension registers a fresh command-line install on each launch. Use a
    // persistent unpacked install so an actual profile restart delivers runtime.onStartup.
    // The installer quits its Chrome, so the launch below is already a real restart.
    const setup = fileURLToPath(new URL('./install_fixture_extension.py', import.meta.url));
    execFileSync(python, [setup, linux ? app : path.join(app, 'Contents/MacOS/Google Chrome for Testing'),
      profile, extension, id], {timeout: 25000});
  } else {
    // Only the profile this process created and just finished closing can be relaunched.
    await fs.rm(path.join(profile, 'DevToolsActivePort'), {force:true});
  }
  const trace = chromeTrace(relaunch, id);
  const nonce = randomBytes(16).toString('hex');
  // The click test serves a Cloudflare-shaped check frame from a local TLS server under
  // the real challenges.cloudflare.com name; no other test resolves that host.
  const challenge = process.env.HEARTH_CONNECTED_TEST_CHALLENGE === '1'
    ? ['--host-resolver-rules=MAP challenges.cloudflare.com 127.0.0.1', '--ignore-certificate-errors']
    : [];
  const args = ['--user-data-dir=' + profile, '--remote-debugging-port=0', '--no-startup-window',
    '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
    '--disable-component-update', '--use-mock-keychain', '--hearth-fixture-instance=' + nonce,
    ...challenge];
  // No window: a developer's own screen must never show or lose focus to a test.
  if (linux) spawn(app, [...args, '--password-store=basic'], {stdio: 'ignore'});
  else spawn(path.join(app, 'Contents/MacOS/Google Chrome for Testing'), ['--headless=new', ...args],
    {stdio: 'ignore'});
  const port = await waitFor(async () => {
    const contents = await fs.readFile(path.join(profile, 'DevToolsActivePort'), 'utf8').catch(() => '');
    return contents.split('\n')[0];
  }, 'disposable Chrome');
  const base = 'http://127.0.0.1:' + port;
  const version = await (await fetch(base + '/json/version')).json();
  const browser = await cdp(version.webSocketDebuggerUrl,
    code => trace.record('browser-disconnected', {code}));
  const pid = await trace.start(browser);
  await fs.writeFile(path.join(path.dirname(profile), 'hearth-connected-chrome.json'),
    JSON.stringify({pid, nonce}), {mode:0o600});
  const targets = async () => (await (await fetch(base + '/json/list')).json());
  const target = async (url, role, newWindow = false) => {
    const {targetId} = await browser.send('Target.createTarget', {url, background: true, newWindow});
    trace.record('driver-created-target', {target:targetId, role});
    const info = await waitFor(async () => (await targets()).find(t => t.id === targetId), 'fixture target');
    return {targetId, role, ...await cdp(info.webSocketDebuggerUrl)};
  };
  const closeTarget = async t => {
    trace.record('driver-close-target', {target:t.targetId, role:t.role});
    t.close();
    await browser.send('Target.closeTarget', {targetId:t.targetId});
  };
  let popup;
  async function openPopup() {
    const bootstrap = await target(popupUrl, 'bootstrap-popup', true);
    // A background CDP target alone may have no macOS window. Open a regular, unfocused
    // fixture window before testing, so Chrome can display its actual debugger infobar.
    await waitFor(() => bootstrap.evaluate('document.readyState === "complete"'), 'bootstrap popup');
    // A previous popup may survive a reload with the same URL.
    const existing = new Set((await targets()).map(t => t.id));
    const windowId = await bootstrap.evaluate(`chrome.windows.create({
      url:${JSON.stringify(popupUrl)}, type:'normal', focused:false}).then(w => w.id)`);
    const info = await waitFor(async () => (await targets())
      .find(t => t.url === popupUrl && !existing.has(t.id)), 'new fixture popup');
    popup?.close();
    popup = {targetId: info.id, ...await cdp(info.webSocketDebuggerUrl)};
    trace.record('popup-current', {windowId, target:popup.targetId, bootstrapTarget:bootstrap.targetId});
    await trace.watchRemovals(popup);
    await closeTarget(bootstrap);
    await waitFor(() => popup.evaluate('!!document.querySelector("#connect:not([hidden]), #disconnect:not([hidden])")'), 'initialized popup');
  }
  // Chrome 149+ drops CDP and command-line installs when it starts. Name that failure here
  // instead of timing out in a popup that has no extension behind it.
  async function expectPersistentInstall() {
    const settings = await target('chrome://extensions/', 'extension-settings');
    try {
      await waitFor(() => settings.evaluate(
        "location.href === 'chrome://extensions/' && document.readyState === 'complete'"), 'extension settings');
      const location = await settings.evaluate(`chrome.developerPrivate.getExtensionsInfo(
        {includeDisabled:true, includeTerminated:true})
        .then(items => items.find(item => item.id === ${JSON.stringify(id)})?.location ?? 'missing')`);
      assert.equal(location, 'UNPACKED', 'The fixture extension did not survive the installer quit');
    } finally { await closeTarget(settings); }
  }
  let closed = false;
  async function close(reason = 'driver-exit') {
    if (closed) return;
    closed = true;
    try {
      trace.closing(reason);
      popup?.close();
      await browser.send('Browser.close');
    } finally {
      browser.close();
      // Browser.close acknowledges before the profile database finishes flushing to disk.
      await waitFor(() => {
        try { process.kill(pid, 0); } catch (error) { if (error.code === 'ESRCH') return true; throw error; }
        return false;
      }, 'Chrome process exit');
      trace.ended();
    }
  }
  try {
    // Keep an ordinary window across extension reloads. For startup tests nothing
    // opens or sends an extension message until the daemon has confirmed connection.
    const userTab = await target('about:blank', 'ordinary-window', true);
    userTab.close();
    if (!relaunch) await expectPersistentInstall();
    if (!withoutPopup) await openPopup();
  } catch (error) {
    await close('startup-failure');
    throw error;
  }
  const status = () => popup.evaluate("chrome.runtime.sendMessage({type:'status'})");
  async function tabs(phase = 'command') {
    if (!trace.enabled) return popup.evaluate("chrome.tabs.query({}).then(tabs=>tabs.map(({id,active})=>({id,active})))");
    // getTargets maps the extension's numeric tab IDs to the browser's CDP IDs without
    // attaching to a page or sending a message to the service worker.
    const rows = await popup.evaluate(`(async () => {
      const [tabs, targets] = await Promise.all([chrome.tabs.query({}), chrome.debugger.getTargets()]);
      return tabs.map(({id, active, windowId}) => ({id, active, windowId,
        target: targets.find(t => t.type === 'page' && t.tabId === id)?.id ?? null}));
    })()`);
    trace.record('tabs', {sample:++tabSample, phase, popupTarget:popup.targetId, tabs:rows});
    return rows.map(({id, active}) => ({id, active}));
  }
  async function allowChromeHost(site) {
    assert(['127.0.0.1', '127.0.0.2', 'localhost'].includes(site.hostname));
    const settings = await target('chrome://extensions/', 'extension-settings');
    try {
      await settings.evaluate(`new Promise((r,j)=>chrome.developerPrivate.addHostPermission(
        ${JSON.stringify(id)}, ${JSON.stringify(site.protocol + '//' + site.hostname + '/*')},
        ()=>chrome.runtime.lastError?j(Error(chrome.runtime.lastError.message)):r()))`);
    } finally { await closeTarget(settings); }
  }

  // "Site access" on Chrome's own page of the extension, as the person would set it.
  async function chromeSiteAccess(hostAccess) {
    const settings = await target('chrome://extensions/', 'extension-settings');
    try {
      await settings.evaluate(`new Promise((r,j)=>chrome.developerPrivate.updateExtensionConfiguration(
        {extensionId: ${JSON.stringify(id)}, hostAccess: ${JSON.stringify(hostAccess)}},
        ()=>chrome.runtime.lastError?j(Error(chrome.runtime.lastError.message)):r()))`);
    } finally { await closeTarget(settings); }
  }
  // The person's own choice on the Site access page.
  async function pressAccess(button, chosen) {
    await mainView(popup);
    await waitFor(async () => {
      if (await shows(popup, button) && await popup.evaluate("document.body.dataset.view") === 'access') return true;
      for (const way of ['#manage', '#all-instead', '#choose-sites']) {
        if (await shows(popup, way)) { await press(popup, way); break; }
      }
    }, button);
    // What the person can read beside the button.
    assert(await shows(popup, '#points'), 'the consent text is not shown');
    const sentence = await popup.evaluate("document.querySelector('#points').textContent");
    await popup.evaluate(`const ask = chrome.permissions.request.bind(chrome.permissions);
      window.asked = null; chrome.permissions.request = value => { window.asked = value; return ask(value); };`);
    await press(popup, button);
    await waitFor(() => popup.evaluate(`chrome.runtime.sendMessage({type:'status'})
      .then(s => s.sitesChosen === ${chosen})`), 'choice kept');
    const asked = await popup.evaluate('window.asked');
    await mainView(popup);
    return {asked, sentence};
  }

  async function lostPopup() {
    const transient = await target(popupUrl, 'transient-popup');
    try {
      await waitFor(() => transient.evaluate('!!document.querySelector("#connect:not([hidden]), #disconnect:not([hidden])")'), 'popup initialization');
      // The order of the owner's first grant: the popup asks, Chrome's prompt takes focus,
      // the popup's context is destroyed with its request unanswered, and only then does
      // the person approve. The stub stands for the prompt that never answers this popup.
      await revealSiteField(transient);
      await transient.evaluate(`
        chrome.permissions.request = () => new Promise(() => {});
        document.querySelector('#origin').value = ${JSON.stringify(origin.origin)};
      `);
      await press(transient, '#grant');
      await waitFor(() => popup.evaluate(`chrome.storage.local.get('pendingOrigins').then(
        s => s.pendingOrigins?.includes(${JSON.stringify(origin.origin)}))`), 'worker to note the requested site');
    } finally { await closeTarget(transient); }
    assert.deepEqual((await popup.evaluate(`chrome.storage.local.get('origins')`)).origins ?? [], []);
    // The approval arrives with that popup gone. The native button cannot be driven, so the
    // host is allowed in Chrome's settings and activated by a request that Hearth's own
    // grant code does not see; only the worker's permission listener can save the site.
    await allowChromeHost(origin);
    const permission = JSON.stringify({origins: [origin.protocol + '//' + origin.hostname + '/*']});
    assert(await popup.evaluate(`chrome.permissions.request(${permission})`));
    await waitFor(() => popup.evaluate(`chrome.storage.local.get('origins').then(
      s => s.origins?.includes(${JSON.stringify(origin.origin)}))`), 'worker to save the exact grant after popup closure');
    const current = await status();
    assert.deepEqual(current.origins, [origin.origin]); // No other port on the host.
    return current;
  }

  async function lostBatchPopup() {
    const sites = ['http://127.0.0.2:18081', 'http://localhost:18082'];
    const patterns = sites.map(site => new URL(site).protocol + '//' + new URL(site).hostname + '/*');
    const transient = await target(popupUrl, 'transient-popup');
    try {
      await waitFor(() => transient.evaluate("document.querySelectorAll('#suggestions li').length === 2"), 'two configured sites');
      await transient.evaluate(`
        window.requests = [];
        chrome.permissions.request = spec => { requests.push(spec); return new Promise(() => {}); };
      `);
      if (!await shows(transient, '#allow-all')) await press(transient, '#manage');
      await press(transient, '#allow-all');
      const calls = await transient.evaluate('window.requests');
      assert.deepEqual(calls, [{origins: patterns}]);
      await waitFor(() => popup.evaluate(`chrome.storage.local.get('pendingOrigins').then(
        s => s.pendingOrigins?.length === 2)`), 'both exact origins journaled');
    } finally { await closeTarget(transient); }
    // A status refresh between popup closure and Chrome approval must preserve the request.
    assert.deepEqual((await status()).origins, [origin.origin]);
    for (const site of sites) await allowChromeHost(new URL(site));
    assert(await popup.evaluate(`chrome.permissions.request(${JSON.stringify({origins: patterns})})`));
    await waitFor(() => popup.evaluate("chrome.storage.local.get('origins').then(s => s.origins?.length === 3)"), 'both new grants saved by worker');
    assert.deepEqual((await status()).origins.sort(), [origin.origin, ...sites].sort());
    for (const site of sites) {
      await popup.evaluate(`chrome.runtime.sendMessage({type:'revoke',origin:${JSON.stringify(site)}})`);
    }
    assert.deepEqual((await status()).origins, [origin.origin]);
    return true;
  }
  async function grant(value) {
    const site = new URL(value ?? origin.origin);
    // The store copy holds every site from its installation: there is no prompt to answer.
    if (!await popup.evaluate("chrome.permissions.contains({origins: ['http://*/*', 'https://*/*']})")) {
      await allowChromeHost(site);
    }
    await revealSiteField(popup);
    await popup.evaluate(`document.getElementById('origin').value=${JSON.stringify(site.origin)}`);
    await press(popup, '#grant');
    await waitFor(() => popup.evaluate(`Array.from(document.querySelectorAll('#sites li')).some(row => row.firstChild.textContent === ${JSON.stringify(site.origin)})`), 'exact grant');
    await mainView(popup);
    return status();
  }
  async function restart(interruptedGrant, waitForAlarm = false) {
    const before = await tabs('worker-restart-before');
    const leftover = await popup.evaluate(`(async()=>{
      const tab=await chrome.tabs.create({url:'about:blank',active:false});
      await chrome.storage.session.set({ownedTabId:tab.id});return tab.id;
    })()`);
    trace.record('driver-created-tab', {tab: leftover, role:'interrupted-read'});
    const workerUrl = await popup.evaluate("chrome.runtime.getURL(chrome.runtime.getManifest().background.service_worker)");
    let workerVersion;
    const track = msg => {
      if (msg.method !== 'ServiceWorker.workerVersionUpdated') return;
      for (const record of msg.params.versions) {
        if (record.scriptURL === workerUrl) workerVersion = record;
      }
    };
    popup.listeners.add(track);
    try {
      await popup.send('ServiceWorker.enable');
      await waitFor(() => workerVersion?.runningStatus === 'running', 'running worker');
      if (interruptedGrant) {
        // The worker died after Chrome granted access and before the exact site was saved.
        await popup.evaluate(`chrome.storage.local.set({origins: [], pendingOrigin: ${JSON.stringify(origin.origin)}})`);
      }
      if (waitForAlarm) {
        // Deliver the existing watchdog after termination. No popup message wakes the worker.
        assert(await popup.evaluate("chrome.alarms.get('hearth-keepalive')"));
        await popup.evaluate("chrome.alarms.create('hearth-keepalive', {when:Date.now()+2000})");
      }
      trace.record('driver-stop-worker', {reason:'fixture-restart', version:workerVersion.versionId});
      await popup.send('ServiceWorker.stopWorker', {versionId: workerVersion.versionId});
      await waitFor(() => workerVersion?.runningStatus === 'stopped', 'worker to stop');
      if (waitForAlarm) return true;
      const afterRestart = await status(); // wakes a new worker that reads storage.session
      assert.equal(afterRestart.connected, false);
      assert.deepEqual(await tabs('worker-restart-after'), before);
      return {closed: leftover, tabs: before};
    } finally {
      popup.listeners.delete(track);
      await popup.send('ServiceWorker.disable');
    }
  }
  const handle = async request => {
    switch (request.cmd) {
      case 'grant': return grant(request.origin);
      case 'unansweredGrant': {
        const pending = 'http://127.0.0.2:18081';
        return popup.evaluate(`chrome.runtime.sendMessage({type:'pending', sites:[${JSON.stringify(pending)}]})`);
      }
      case 'allowAllInstead': return pressAccess('#every-site', false);
      case 'chooseSitesInstead': return pressAccess('#only-chosen', true);
      case 'chromeSiteAccess': await chromeSiteAccess(request.access); return true;
      case 'lostPopup': return lostPopup();
      case 'lostBatchPopup': return lostBatchPopup();
      case 'allowSuggested': {
        const button = `Array.from(document.querySelectorAll('#suggestions button')).find(b =>
          b.getAttribute('aria-label') === ${JSON.stringify('Allow ' + origin.origin)})`;
        await waitFor(() => popup.evaluate(`Boolean(${button})`), 'configured site button');
        assert(!(await status()).origins.includes(origin.origin));
        await allowChromeHost(origin);
        // Old installs can already have Chrome's broad permission but no Hearth intent.
        assert(await popup.evaluate("chrome.permissions.request({origins:['http://127.0.0.1/*']})"));
        assert.deepEqual((await status()).origins, []);
        await mainView(popup);
        const seen = `(${button})?.checkVisibility() === true`;
        if (!await popup.evaluate(seen)) await press(popup, '#manage');
        await waitFor(() => popup.evaluate(seen), 'visible configured site button');
        await popup.evaluate(`(${button}).click()`);
        await waitFor(async () => (await status()).origins.includes(origin.origin), 'suggested grant');
        await mainView(popup);
        return status();
      }
      case 'connect':
      case 'disconnect': {
        const expected = request.cmd === 'connect';
        await mainView(popup);
        if (!expected) await press(popup, '#disconnect');
        else {
          // Opening the window already connects, so there may be nothing to press.
          let connected = false;
          await waitFor(async () => {
            const state = await status();
            connected = state.connected && !state.resuming;
            return connected || popup.evaluate("!document.querySelector('#connect').hidden");
          }, 'a way to connect');
          if (!connected) {
            // Settings holds the button when connecting is not the main action.
            if (!await shows(popup, '#connect')) await press(popup, '#open-settings');
            await press(popup, '#connect');
            await mainView(popup);
          }
        }
        await waitFor(async () => {
          const state = await status();
          return !state.resuming && state.connected === expected;
        }, request.cmd);
        return status();
      }
      case 'revoke': return popup.evaluate(`chrome.runtime.sendMessage({type:'revoke',origin:${JSON.stringify(request.origin ?? origin.origin)}})`);
      case 'enableOwnerCheck':
        assert.equal((await status()).ownerChecks, false);
        await mainView(popup);
        await press(popup, '#open-settings');
        await press(popup, '#owner-checks');
        await waitFor(async () => (await status()).ownerChecks, 'owner check preference');
        await mainView(popup);
        return true;
      case 'openOwnerCheck': {
        assert.equal(new URL(request.url).origin, origin.origin);
        assert.equal(await popup.evaluate("chrome.action.getBadgeText({})"), '!');
        const existing = new Set((await tabs()).map(t => t.id));
        await mainView(popup);
        await press(popup, '#open-check');
        const tab = await waitFor(async () => (await tabs()).find(t => !existing.has(t.id)), 'ordinary tab');
        await waitFor(() => popup.evaluate(`chrome.tabs.get(${tab.id}).then(t =>
          t.url === ${JSON.stringify(request.url)} && t.status === 'complete')`), 'original address');
        assert.equal(await popup.evaluate(`chrome.debugger.getTargets().then(
          targets => targets.find(t => t.tabId === ${tab.id}).attached)`), false);
        return tab.id;
      }
      case 'skip':
        await mainView(popup);
        return press(popup, '#skip-check');
      case 'closeOwnerCheck':
        assert(Number.isInteger(request.tab));
        return popup.evaluate(`chrome.tabs.remove(${request.tab})`);
      case 'tabs': return tabs();
      case 'watchTabs': return popup.evaluate(`{
        globalThis.fixtureTabs = {created: [], activated: []};
        chrome.tabs.onCreated.addListener(({id, active}) => fixtureTabs.created.push({id, active}));
        chrome.tabs.onActivated.addListener(({tabId}) => fixtureTabs.activated.push(tabId));
        true;
      }`);
      case 'tabEvents': return popup.evaluate('fixtureTabs');
      case 'seed': {
        const url = new URL(request.url);
        assert.equal(url.origin, origin.origin);
        const seed = await target(url.href, 'seed');
        try {
          await waitFor(() => seed.evaluate(`location.href === ${JSON.stringify(url.href)} && document.readyState === 'complete'`), 'fixture session cookie');
        } finally { await closeTarget(seed); }
        return true;
      }
      case 'openPopup': await openPopup(); return true;
      case 'waitForStartupCheck':
        return waitFor(() => popup.evaluate(`chrome.storage.session.get(['activated','startupAttempts'])
          .then(s => s.activated === true && s.startupAttempts === undefined)`), 'completed startup check');
      case 'startupPreference': {
        const enabled = Boolean(request.enabled);
        await mainView(popup);
        await press(popup, '#open-settings');
        await waitFor(() => popup.evaluate("!document.querySelector('#auto-connect').disabled"), 'startup preference');
        if (await popup.evaluate("document.querySelector('#auto-connect').checked") !== enabled) {
          await press(popup, '#auto-connect');
        }
        await waitFor(async () => (await status()).connectOnStartup === enabled, 'saved startup preference');
        await mainView(popup);
        return true;
      }
      case 'setupLine':
        await mainView(popup);
        return waitFor(() => popup.evaluate(`document.querySelector('#status').textContent === ${JSON.stringify(request.text)} &&
          document.querySelector('#status').checkVisibility()`), 'setup instruction ' + request.text);
      case 'worker': {
        const info = (await targets()).find(t => t.type === 'service_worker' &&
          t.url.startsWith('chrome-extension://' + id + '/'));
        if (!info) return null;
        const worker = await cdp(info.webSocketDebuggerUrl);
        try {
          // A worker that is only starting has no extension API yet.
          return await worker.evaluate(`typeof chrome === 'undefined' ? null : (async () => ({epoch: performance.timeOrigin, script: self.location.pathname,
            manifest: chrome.runtime.getManifest().version_name, idleAPI: typeof chrome.idle?.queryState,
            startup: await chrome.storage.session.get(['activated','startupAttempts'])}))()`);
        } finally { worker.close(); }
      }
      case 'observeFrames':
      case 'dropFrameRoot':
      case 'frameReport': {
        const info = (await targets()).find(t => t.type === 'service_worker' &&
          t.url.startsWith('chrome-extension://' + id + '/'));
        const worker = await cdp(info.webSocketDebuggerUrl);
        try {
          if (request.cmd === 'observeFrames') return await worker.evaluate(`(${observeFrameRead})()`);
          if (request.cmd === 'dropFrameRoot') {
            return await worker.evaluate(`Object.assign(frameProbe, {dropRoot:true, legacy:${request.legacy === true}}); true`);
          }
          return await worker.evaluate('({children:frameProbe.children, captures:frameProbe.captures.splice(0)})');
        } finally { worker.close(); }
      }
      case 'registration': {
        // A stale worker may never answer a message. Read Chrome's manifest, the
        // registration and the saved exact grant independently of worker startup.
        const page = await target(popupUrl, 'registration');
        try {
          await waitFor(() => page.evaluate("document.readyState === 'complete'"), 'extension page');
          return await page.evaluate(`(async () => {
            const manifest = chrome.runtime.getManifest();
            const registration = await navigator.serviceWorker.getRegistration();
            return {version: manifest.version, build: manifest.version_name,
              hostAccess: (await chrome.permissions.getAll()).origins,
              declared: manifest.background.service_worker, active: registration?.active?.scriptURL,
              waiting: registration?.waiting?.scriptURL,
              origins: (await chrome.storage.local.get('origins')).origins,
              permissions: (await chrome.permissions.getAll()).permissions};
          })()`);
        } finally { await closeTarget(page); }
      }
      case 'build': {
        // An extension reload invalidates every old popup context. Observe from a new one.
        const fresh = await target(popupUrl, 'build');
        try {
          await waitFor(() => fresh.evaluate("document.readyState === 'complete'"), 'fresh popup');
          // The popup draws its notice after an asynchronous message from the worker.
          if (request.notice) {
            await press(fresh, '#open-settings');
            await waitFor(() => fresh.evaluate(
              `document.querySelector('#update-notice').textContent.includes(${JSON.stringify(request.notice)})`
            ), 'rendered extension update notice');
          }
          return await fresh.evaluate(`(async () => ({
            state: await chrome.runtime.sendMessage({type:'status'}),
            manifest: chrome.runtime.getManifest().version_name,
            permissions: (await chrome.permissions.getAll()).permissions,
            idleAPI: typeof chrome.idle?.queryState,
            notice: document.querySelector('#update-notice')?.textContent,
            probing: (await chrome.storage.session.get('startupAttempts')).startupAttempts !== undefined,
          }))()`);
        } finally { await closeTarget(fresh); }
      }
      case 'reloadCard': {
        const settings = await target('chrome://extensions/', 'extension-settings');
        try {
          trace.record('driver-reload-card', {reason:'fixture-extension-settings'});
          await settings.evaluate(`new Promise((r,j)=>chrome.developerPrivate.reload(
            ${JSON.stringify(id)}, {}, ()=>chrome.runtime.lastError?j(Error(chrome.runtime.lastError.message)):r()))`);
        } finally { await closeTarget(settings); }
        return true;
      }
      case 'alarm': {
        // Deliver an existing production alarm early, including to a suspended worker.
        const alarm = await popup.evaluate("chrome.alarms.get('hearth-keepalive')");
        if (alarm && request.fire) {
          await popup.evaluate("chrome.alarms.create('hearth-keepalive', {when:Date.now()+50})");
        }
        return alarm ? Math.round((alarm.scheduledTime - Date.now()) / 1000) : null;
      }
      case 'state': return status();
      // What the window sends and what the person sees on the toolbar.
      case 'message': return popup.evaluate(`chrome.runtime.sendMessage(${JSON.stringify(request.message)})`);
      case 'badge': return popup.evaluate('chrome.action.getBadgeText({})');
      case 'stored': return popup.evaluate(
        'Promise.all([chrome.storage.local.get(null), chrome.storage.session.get(null)])');
      case 'restart': return restart(request.interruptedGrant, request.waitForAlarm);
      case 'close': return true;
      default: throw Error('Unknown fixture command');
    }
  };
  return {handle, version: version.Browser, close};

}

const emit = value => process.stdout.write(JSON.stringify(value) + '\n');
let driver = await start();
const input = createInterface({input: process.stdin});
let exitReason = 'input-end';
try {
  emit({ready: true, version: driver.version});
  for await (const line of input) {
    try {
      const request = JSON.parse(line);
      if (request.cmd === 'restartBrowser') {
        await driver.close('restart');
        driver = await start({relaunch:true, withoutPopup:request.withoutPopup});
        if (request.expectConnected) {
          await waitFor(async () => (await driver.handle({cmd:'state'})).connected, 'startup connection');
        }
        emit({ok:true, value: request.withoutPopup ? true : await driver.handle({cmd:'state'})});
      } else {
        emit({ok: true, value: await driver.handle(request)});
      }
      if (request.cmd === 'close') { exitReason = 'close-command'; break; }
    } catch (error) { emit({ok: false, error: error.message}); }
  }
} finally {
  input.close();
  process.stdin.destroy();
  await driver.close(exitReason);
}

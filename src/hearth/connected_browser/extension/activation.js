// One startup intent per Chrome session or extension load. A suspended worker uses the
// same storage.session; a profile restart or extension reload receives a fresh one.
const ALARM = 'hearth-startup';
const MAX_ATTEMPTS = 5;
let probe;
let timer;
let waiting = false;

export const isWaiting = () => waiting;

export async function nativePort() {
  const {host} = await (await fetch(chrome.runtime.getURL('binding.json'))).json();
  if (typeof host !== 'string' || !/^[a-z0-9_]+(?:\.[a-z0-9_]+)*$/.test(host)) {
    throw Error('Install the extension with hearth browser install.');
  }
  return chrome.runtime.connectNative(host);
}

export async function end() {
  probe?.disconnect();
  probe = null;
  waiting = false;
  clearTimeout(timer);
  await chrome.storage.session.remove('startupAttempts');
  await chrome.alarms.clear(ALARM);
}

export async function retry(schedule) {
  const {startupAttempts} = await chrome.storage.session.get('startupAttempts');
  if (!Number.isInteger(startupAttempts)) return false;
  if (startupAttempts >= MAX_ATTEMPTS) { await end(); return false; }
  waiting = true;
  const delay = 500 * 2 ** startupAttempts;
  await chrome.alarms.create(ALARM, {when: Date.now() + Math.max(30000, delay)});
  clearTimeout(timer);
  timer = setTimeout(schedule, delay);
  return true;
}

export function onRetry(handler) {
  chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === ALARM) handler(); });
}

export async function check({preference, serial, connect, changed}) {
  const {startupAttempts} = await chrome.storage.session.get('startupAttempts');
  if (probe || !Number.isInteger(startupAttempts)) return;
  if (startupAttempts >= MAX_ATTEMPTS) { await end(); return; }
  clearTimeout(timer);
  await chrome.alarms.clear(ALARM);
  await chrome.storage.session.set({startupAttempts: startupAttempts + 1});
  const source = await nativePort();
  probe = source;
  source.onMessage.addListener(message => { void serial(async () => {
    if (probe !== source) return;
    if (message?.type === 'startup_waiting') {
      waiting = true;
    } else {
      probe = null;
      source.disconnect();
      // Older native hosts answer an unfamiliar first frame with update_required.
      if ((message?.type === 'startup_ready' && message.enabled === true) || preference()) {
        waiting = true;
        await connect();
      } else await end();
    }
    changed();
  }); });
  source.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;
    void serial(async () => {
      if (probe !== source) return;
      probe = null;
      await end();
      changed();
    });
  });
  source.postMessage({type: 'startup', profile: preference()});
}

// Only an interrupted, acknowledged connection survives a worker suspension. Chrome
// clears storage.session on profile restart. A manual/idle disconnect clears it here.
const ALARM = 'resume-native-port';
let lease;
let timer;
let delay = 500;

export async function accepted(message) {
  lease = {resume: message.resume, expires: message.expires};
  delay = 500;
  clearTimeout(timer);
  await chrome.storage.session.remove('interrupted');
  await chrome.alarms.clear(ALARM);
}

export async function ended() {
  lease = null;
  clearTimeout(timer);
  await chrome.storage.session.remove('interrupted');
  await chrome.alarms.clear(ALARM);
}

// Fast retry during an update. A one-shot alarm also wakes a suspended MV3 worker.
export async function interrupted(retry) {
  if (!lease || lease.expires <= Date.now()) return ended();
  await chrome.storage.session.set({interrupted: lease});
  await chrome.alarms.create(ALARM, {when: Date.now() + 30000});
  clearTimeout(timer);
  timer = setTimeout(retry, delay);
  delay = Math.min(delay * 2, 30000);
}

export async function pending() {
  const {interrupted: saved} = await chrome.storage.session.get('interrupted');
  if (!saved) return null;
  if (saved.expires <= Date.now()) { await ended(); return null; }
  lease = saved;
  return lease;
}

export function onRetry(retry) {
  chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === ALARM) retry(); });
}

// storage.session is cleared by runtime.reload(). Carry the already issued lease across
// that one boundary without extending its original deadline or making it a startup opt-in.
export function reloadTicket() {
  if (!lease) return null;
  return {...lease, validUntil: Date.now() + 60000};
}

export async function restore(ticket) {
  if (!/^[0-9a-f]{32}$/.test(ticket?.resume) || !Number.isSafeInteger(ticket.expires)
      || Date.now() >= ticket.expires) return false;
  lease = {resume: ticket.resume, expires: ticket.expires};
  await chrome.storage.session.set({interrupted: lease});
  return true;
}

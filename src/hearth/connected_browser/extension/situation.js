// What the window is told about the person's situation, and the welcome tab.
export const webHosts = ['http://*/*', 'https://*/*'];
// Chrome's words when it started no host: none is registered for this name (or its launcher is
// gone), or the registration does not list this extension. Any other end means a host ran.
const NO_HOST = [
  'Specified native messaging host not found.',
  'Access to the specified native messaging host is forbidden.',
];
// How long 'look' waits for a new port's first answer or its end. A host took about 1.5 s to
// report that no daemon answered.
const ANSWER_MS = 3000;
// The worker's reasons in the window's words; any other one is 'failed'.
const REASONS = {
  cancelled: 'cancelled', origin_not_granted: 'not_allowed', policy_denied: 'blocked',
  rate_limited: 'refused', timeout: 'slow',
};
const REFUSALS = [401, 403, 429];
let problem = '';
let lastAttempt = null;

// storage.session: it outlives a suspended worker and ends with the Chrome session.
export async function load() {
  ({problem = '', lastAttempt = null} =
    await chrome.storage.session.get(['problem', 'lastAttempt']));
  await chrome.action.setBadgeBackgroundColor({color: '#EA580C'});
}

export function set(value) {
  if (value === problem) return;
  problem = value;
  void chrome.storage.session.set({problem});
}

export const failed = error => set(NO_HOST.includes(error) ? 'missing' : 'silent');

// A check still shown when the read ended explains a timeout or a page that "arrived".
function failure(read, result, paused) {
  if (result.reason === 'disconnected' && paused) return 'cancelled';
  if (result.reason && result.reason !== 'timeout') return REASONS[result.reason] ?? 'failed';
  if (read.checkShown) return 'check';
  if (result.reason) return REASONS[result.reason];
  const status = read.response?.status;
  if (REFUSALS.includes(status)) return 'refused';
  return status >= 400 ? 'failed' : '';
}

// The host name, the time and the outcome only, never the address. For a site not allowed, also
// the refused origin; `asked` is the host a redirect to it started from.
export function attempted(read, result, paused) {
  const reason = failure(read, result, paused);
  const origin = reason === 'not_allowed' ? read.refused : undefined;
  const asked = new URL(read.url).hostname;
  const host = origin ? new URL(origin).hostname : asked;
  remember({host, ok: !reason, ...(reason && {reason}), ...(origin && {origin}),
    ...(host !== asked && {asked})});
}

// hearth refused the site before any read reached this Chrome.
export const refused = origin =>
  remember({host: new URL(origin).hostname, ok: false, reason: 'not_allowed', origin});

function remember(attempt) {
  lastAttempt = {...attempt, at: Date.now()};
  void chrome.storage.session.set({lastAttempt});
}

// 'stuck': a read's tab could not be closed, so every later read is refused.
const shown = (paused, stuck, resuming) => {
  if (paused) return '';
  if (stuck) return 'stuck';
  return resuming ? '' : problem;
};

export const fields = ({paused, resuming, protectedRules, reading, stuck}) => ({
  paused,
  problem: shown(paused, stuck, resuming),
  anySite: Number.isSafeInteger(protectedRules),
  reading: reading ? new URL(reading).hostname : null,
  lastAttempt,
  version: chrome.runtime.getManifest().version,
});

export async function settled(unanswered) {
  const deadline = Date.now() + ANSWER_MS;
  while (unanswered() && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 50));
}

export function welcome({reason}, storeCopy) {
  if (reason !== 'install' || !storeCopy) return;
  void chrome.tabs.create({url: chrome.runtime.getURL('popup.html?welcome')});
}

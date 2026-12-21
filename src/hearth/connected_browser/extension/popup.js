import {permissionsFor, webOrigin} from './origins.js';

const element = id => document.getElementById(id);
const message = (type, origin) => chrome.runtime.sendMessage({type, origin});
let updating = false;
let countdown;

function showCheck(check) {
  clearInterval(countdown);
  element('check').hidden = !check;
  element('check-url').textContent = check?.url ?? '';
  if (!check) return;
  const send = type => act(() => chrome.runtime.sendMessage({type, id: check.id}));
  element('open-check').hidden = check.opened;
  element('open-check').onclick = () => send('openCheck');
  element('skip-check').onclick = () => send('skipCheck');
  const tick = () => {
    const left = Math.max(0, Math.ceil((check.until - Date.now()) / 1000));
    element('check-time').textContent = left + ' seconds left to finish and retry.';
    element('open-check').disabled = !left;
  };
  tick();
  countdown = setInterval(tick, 1000);
}

async function draw(type = 'status') {
  const state = await message(type);
  showCheck(state.check);
  element('owner-checks').checked = state.ownerChecks;
  element('owner-checks').disabled = false;
  const count = state.origins.length;
  let status;
  if (state.resuming) {
    status = 'Waiting for Hearth to reconnect. Click Disconnect to stop.';
  } else if (state.connected) {
    status = count ? `Connected. ${count} ${count === 1 ? 'site' : 'sites'} allowed.`
      : 'Connected. No site allowed yet. Allow or add a site below.';
  } else {
    status = count ? 'Disconnected. Click Connect to read your allowed sites.'
      : 'Disconnected. Click Connect to see configured sites, or add a site below.';
  }
  const anySite = state.protectedRules !== null && state.protectedRules !== undefined;
  element('site-controls').hidden = anySite || (!state.connected && state.stagedAnySite);
  if (state.connected && anySite) {
    status = state.allHosts ? `Connected, reading any site except those covered by ${state.protectedRules} protected-site rules.`
      : state.stagedAnySite ? 'In Chrome extension details, set Hearth site access to On all sites.'
        : 'Run hearth browser install to load the any-site extension.';
  } else if (!state.connected && state.stagedAnySite && !state.resuming) {
    status = 'Disconnected. Click Connect to resume.';
  }
  element('status').textContent = status;
  element('update-notice').textContent = state.updateNotice;
  element('auto-connect').checked = state.connectOnStartup;
  element('auto-connect').disabled = false;
  if (state.connectionError) element('notice').textContent = state.connectionError;
  element('connect').hidden = state.connected || state.resuming;
  element('disconnect').hidden = !state.connected && !state.resuming;
  element('sites').replaceChildren(...state.origins.map(origin => siteButton(origin, 'Remove', 'revoke')));
  const suggestions = state.suggestedSites.filter(origin => !state.origins.includes(origin));
  element('configured').hidden = !suggestions.length;
  element('allow-all').onclick = () => act(() => {
    if (count + suggestions.length > 100) throw Error('Choose individual sites (100 maximum).');
    return allow(suggestions, true);
  });
  element('suggestions').replaceChildren(...suggestions.map(origin => siteButton(origin, 'Allow', 'grant')));
}

function siteButton(origin, label, command) {
  const row = document.createElement('li');
  row.textContent = origin;
  const button = document.createElement('button');
  button.textContent = label;
  button.setAttribute('aria-label', label + ' ' + origin);
  button.onclick = () => act(() => command === 'grant' ? allow([origin]) : message(command, origin));
  row.append(button);
  return row;
}

// Start both operations in the click. Chrome's prompt may destroy this popup.
async function allow(sites, configured = false) {
  const send = type => chrome.runtime.sendMessage({type, sites, configured});
  const journaled = send('pending');
  let approved;
  try {
    approved = await chrome.permissions.request(permissionsFor(sites));
  } catch (error) {
    await send('declined');
    throw error;
  }
  const noted = await journaled;
  if (noted?.error) throw Error(noted.error);
  if (!approved) {
    await send('declined');
    throw Error('Site access declined.');
  }
  return send('grant');
}

async function act(action) {
  if (updating) return;
  updating = true;
  element('notice').textContent = '';
  try {
    const state = await action();
    if (state?.error) throw Error(state.error);
    await draw();
  } catch (error) {
    element('notice').textContent = error.message;
  } finally {
    updating = false;
  }
}

element('owner-checks').onchange = event => {
  const enabled = event.target.checked;
  void act(() => chrome.runtime.sendMessage({type: 'ownerPreference', enabled}));
};
element('auto-connect').onchange = event => {
  const enabled = event.target.checked;
  void act(() => chrome.runtime.sendMessage({type: 'startupPreference', enabled}));
};
element('connect').onclick = () => act(() => message('connect'));
element('disconnect').onclick = () => act(() => message('disconnect'));
element('site-form').onsubmit = event => {
  event.preventDefault();
  void act(async () => {
    const input = element('origin');
    const origin = webOrigin(input.value);
    if (!origin || new URL(input.value).href !== origin + '/') {
      throw Error('Enter a site origin with its scheme and optional port.');
    }
    const result = await allow([origin]);
    if (!result.error) input.value = '';
    return result;
  });
};
// A native host can exit while the popup is open.
chrome.runtime.onMessage.addListener((msg, sender) => {
  if (msg.type === 'changed' && sender.id === chrome.runtime.id) void draw();
});
void draw('opened').catch(error => { element('notice').textContent = error.message; });

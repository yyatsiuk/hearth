// Which sites may be read: the lists, and the requests to Chrome.
import {permissionsFor, webOrigin} from './origins.js';
import {siteName} from './situations.js';

const element = id => document.getElementById(id);
const everywhere = {origins: ['http://*/*', 'https://*/*']};
const drawn = {};
let everySite = false;

function drawExtent() {
  element('every-site').checked = everySite;
  element('only-chosen').checked = !everySite;
}

// Start both operations in the click. Chrome's prompt may destroy this popup.
export async function allow(sites, configured = false) {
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
    throw Error("Chrome didn't allow it. Nothing has changed.");
  }
  return send('grant');
}

// A list is rebuilt only when it changed, so the focus survives a refresh.
function list(id, origins, label, action) {
  const key = origins.join(' ');
  if (drawn[id] === key) return;
  drawn[id] = key;
  const focused = element(id).contains(document.activeElement);
  element(id).replaceChildren(...origins.map(origin => {
    const row = document.createElement('li');
    // The address stays the row's first text node.
    row.append(origin);
    row.title = origin;
    const button = document.createElement('button');
    button.className = 'quiet';
    button.textContent = label;
    button.setAttribute('aria-label', `${label} ${siteName(origin)}`);
    button.onclick = () => action(origin, row.parentElement);
    row.append(button);
    return row;
  }));
  if (focused) (element(id).querySelector('button') ?? element('origin')).focus();
}

export function drawAccess(state, act) {
  const count = state.origins.length;
  const all = state.allSites && (state.anySite || state.storeCopy);
  const {canLimit, chromeLimits} = state;
  const suggestions = state.suggestedSites.filter(origin => !state.origins.includes(origin));
  list('sites', state.origins, 'Remove', (origin, at) =>
    act(() => chrome.runtime.sendMessage({type: 'revoke', origin}), at));
  list('suggestions', suggestions, 'Allow', (origin, at) => act(() => allow([origin]), at));
  element('configured').hidden = !suggestions.length;
  element('configured').parentElement.classList.toggle('suggesting', suggestions.length > 0);
  element('extent').hidden = !canLimit;
  everySite = all;
  drawExtent();
  const note = all ? count ? `Your list: ${count === 1 ? '1 site' : `${count} sites`}. Not used now.` : 'You make a list.'
    : count ? 'hearth refuses every other site.' : 'None yet. Add the first one below.';
  if (element('chosen-note').textContent !== note) element('chosen-note').textContent = note;
  element('all-sites').hidden = !canLimit || state.allSites;
  element('all-sites-note').textContent = chromeLimits ? 'Chrome asks you to confirm' : 'Signed-in pages too';
  // A list beside "All sites" would read as the only sites allowed.
  element('picker').hidden = all;
  element('allow-all').onclick = event => act(() => {
    if (count + suggestions.length > 100) throw Error('Allow them one by one (100 sites at most).');
    return allow(suggestions, true);
  }, event.target);
}

const choose = enabled => chrome.runtime.sendMessage({type: 'chooseSites', enabled});
export const chooseInstead = () => choose(true);

// Chrome asks only inside the click, and only if its own settings limit the extension.
export async function allowAll() {
  if (!await chrome.permissions.request(everywhere)) {
    throw Error("Chrome didn't allow it. You can choose single sites instead.");
  }
  return choose(false);
}

export function wireAccess(act) {
  element('allow-all-sites').onclick = () => act(allowAll, element('all-sites'));
  for (const [id, change] of [['every-site', allowAll], ['only-chosen', chooseInstead]]) {
    // A refused change leaves the mark where it was.
    element(id).onchange = async () => { await act(change, element('extent')); drawExtent(); };
  }
  element('site-form').onsubmit = event => {
    event.preventDefault();
    void act(async () => {
      const input = element('origin');
      const typed = input.value.trim();
      const address = /^[a-z][a-z0-9+.-]*:/i.test(typed) && !/^[^/:]+:\d+$/.test(typed) ? typed : 'https://' + typed;
      const origin = webOrigin(address);
      if (!typed || !origin || new URL(address).href !== origin + '/') {
        input.focus();
        throw Error('Enter only the site, like https://example.com');
      }
      const result = await allow([origin]);
      if (!result?.error) input.value = '';
      return result;
    }, element('site-form'));
  };
}

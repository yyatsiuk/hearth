import {ago, outcome, settled, situation, suggests, wanted, words} from './situations.js';
import {allow, drawAccess, wireAccess} from './access.js';
import {copied, drawSetup, startSetup} from './setup.js';

const element = id => document.getElementById(id);
const send = (type, more) => chrome.runtime.sendMessage({type, ...more});
const welcome = new URLSearchParams(location.search).has('welcome');
let updating = false;
let state;
let countdown;
let poll;
let shown = '';
let heldSince = 0;
let does = '';
let opener;
let asked = 0;
let answered = 0;

// Writing the same words again would make a screen reader repeat them.
function say(node, text = '') {
  if (node.textContent !== text) node.textContent = text;
}

function show(view, focus) {
  if (view !== 'main' && document.body.dataset.view === 'main') opener = document.activeElement;
  document.body.dataset.view = view;
  if (view !== 'access') element('picker').classList.remove('adding');
  scrollTo(0, 0);
  (focus ?? element(view)?.querySelector('.back'))?.focus();
}

function drawCheck(check) {
  clearInterval(countdown);
  element('check').hidden = !check;
  say(element('check-url'), check?.url);
  if (!check) return;
  element('check-url').title = check.url;
  element('open-check').hidden = check.opened;
  element('open-check').onclick = () => act(() => send('openCheck', {id: check.id}), element('check'));
  element('skip-check').onclick = () => act(() => send('skipCheck', {id: check.id}), element('check'));
  const tick = () => {
    const left = Math.max(0, Math.ceil((check.until - Date.now()) / 1000));
    say(element('check-time'), `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')} left`);
    element('open-check').disabled = !left;
  };
  tick();
  countdown = setInterval(tick, 1000);
}

function drawLatest(base) {
  // While hearth comes back the card stays where it was.
  const quiet = !['ready', 'chosen'].includes(base);
  const attempt = state.lastAttempt;
  const latest = element('latest');
  latest.hidden = !attempt || (quiet && !['waiting', 'connecting'].includes(base));
  const example = base === 'chosen' ? state.origins[0] : 'https://example.org';
  // With sites still to allow, the window has something better to say.
  element('try').hidden = quiet || Boolean(attempt) || (!welcome && suggests(state));
  say(element('try').querySelector('code'), `Read ${example} through my Chrome.`);
  if (!attempt) return;
  const {what, hint, button, does: next, good} = outcome(attempt, state);
  latest.classList.toggle('failed', !good);
  say(latest.querySelector('.what'), what);
  latest.querySelector('.what').title = what;
  say(latest.querySelector('.hint'), hint ?? (welcome ? 'It works. You can close this page.' : ago(attempt.at)));
  const fix = latest.querySelector('button');
  fix.hidden = !button;
  say(fix, button);
  fix.onclick = () => {
    if (next === 'checks') void act(() => send('ownerPreference', {enabled: true}), latest);
    // Chrome asks only inside the click.
    else if (attempt.origin) void act(() => allow([attempt.origin]), latest);
    else { element('origin').value = 'https://' + attempt.host; choose(); }
  };
}

function back() {
  show('main', opener?.id && !opener.hidden ? opener : element('open-settings'));
  if (document.activeElement === document.body) element('open-settings').focus();
}

function choose() {
  element('origin').value ||= wanted(state) ?? '';
  element('picker').classList.add('adding');
  if (!welcome) show('access', element('origin'));
  element('origin').focus();
  if (welcome) element('site-form').scrollIntoView({block: 'center'});
}

function placeConnect(name, label) {
  const button = element('connect');
  const slot = element(label ? 'actions' : 'settings-slot');
  if (button.parentElement !== slot) slot.append(button);
  button.className = label && slot.id !== 'settings-slot' ? 'primary' : 'soft';
  say(button, label ?? 'Try again');
  button.hidden = state.connected || state.resuming || Boolean(state.connecting);
  element('disconnect').hidden = !button.hidden;
}

function paint() {
  let name = situation(state);
  // Reading changes the picture and the words, never the layout.
  const base = situation({...state, reading: null});
  // Looking again every 2 seconds must not make the window blink.
  if (name === 'connecting' && ['missing', 'silent'].includes(shown) && !updating) {
    heldSince ||= Date.now();
    if (Date.now() - heldSince < 5000) name = shown;
  } else heldSince = 0;
  const {picture, title, text, command, button, does: next, connect} = words(name, state);
  document.body.dataset.picture = picture;
  document.body.dataset.name = name === 'reading' ? base : name;
  document.body.classList.toggle('limits', state.canLimit);
  say(element('status'), title);
  element('status').title = name === 'reading' ? title : '';
  say(element('explain'), text);
  element('explain').hidden = !text;
  element('command').hidden = !command;
  say(element('command').querySelector('code'), command);
  does = next;
  if (name !== 'update_extension') say(element('update-answer'));
  if (shown !== name) say(element('primary'), button);
  element('primary').hidden = !button;
  placeConnect(name, connect);
  drawCheck(state.check);
  drawAccess(state, act);
  drawLatest(name === 'reading' ? base : name);
  // The main window holds about five rows, fewer beside the latest page.
  const rows = new Set([...state.origins, ...state.suggestedSites]).size;
  const count = state.origins.length;
  const many = count > 4 || rows > (state.lastAttempt ? 3 : 5);
  document.body.classList.toggle('many', many);
  element('manage').hidden = !(base === 'ready' || (base === 'chosen' && many) ||
    (['paused', 'silent', 'idle', 'waiting', 'connecting'].includes(name) && (state.allSites || count)));
  say(element('manage').querySelector('b'), base !== 'chosen' && state.allSites ? 'All sites'
    : count === 1 ? '1 site' : `${count} sites`);
  element('owner-checks').checked = state.ownerChecks;
  element('auto-connect').checked = state.connectOnStartup;
  element('owner-checks').disabled = element('auto-connect').disabled = false;
  element('auto-row').hidden = state.anySite;
  say(element('update-notice'), state.updateNotice);
  say(element('version'), `Hearth connected reader ${state.version ?? chrome.runtime.getManifest().version}`);
  if (welcome) drawSetup(name, state);
  shown = name;
  clearTimeout(poll);
  if (!settled(name)) poll = setTimeout(() => void refresh('look'), 2000);
  // Movement starts only after the first picture is up.
  requestAnimationFrame(() => document.body.classList.add('live'));
}

async function refresh(type = 'status') {
  const turn = ++asked;
  try {
    const next = await send(type);
    // A slow answer must not paint over a newer one.
    if (turn < answered) return;
    answered = turn;
    if (next?.error) throw Error(next.error);
    state = next;
    paint();
  } catch (error) {
    complain(error, element('say'));
    clearTimeout(poll);
    poll = setTimeout(() => void refresh('look'), 2000);
  }
}

// An error stands beside the control it belongs to.
function complain(error, at) {
  const inside = at.matches('section, fieldset, form, li, .detail');
  if (inside) at.append(element('notice')); else at.after(element('notice'));
  say(element('notice'), error.message);
}

async function act(action, at) {
  if (updating) return;
  updating = true;
  const used = document.activeElement;
  say(element('notice'));
  try {
    const result = await action();
    if (result?.error) throw Error(result.error);
    await refresh();
    // A button that did its job may be gone. The focus goes to what took its place.
    if (used !== document.body && !used.checkVisibility()) {
      ['connect', 'primary', 'disconnect', 'open-settings', 'every-site', 'origin'].map(element).find(node => node.checkVisibility())?.focus();
    }
  } catch (error) {
    complain(error, at);
  } finally {
    updating = false;
  }
}

async function copy(button, text) {
  try {
    await navigator.clipboard.writeText(text);
    button.textContent = 'Copied';
    setTimeout(() => { button.textContent = 'Copy'; }, 1800);
  } catch {
    getSelection().selectAllChildren((button.closest('.command') ?? element('command')).querySelector('code'));
    button.textContent = 'Press Cmd or Ctrl+C';
  }
}

// Chrome updates the store copy. This only asks it to look now.
async function update(button) {
  button.disabled = true;
  try {
    const {status} = await chrome.runtime.requestUpdateCheck();
    if (status === 'update_available') { chrome.runtime.reload(); return; }
    say(element('update-answer'), 'Chrome has no update yet. It installs one by itself, usually within a day.');
  } catch (error) {
    complain(error, element('say'));
  } finally {
    button.disabled = false;
  }
}

element('primary').onclick = event => {
  const go = url => chrome.tabs.create({url});
  if (does === 'copy') void copy(event.target, element('command').textContent);
  if (does === 'setup') void go(chrome.runtime.getURL('popup.html') + '?welcome');
  if (does === 'update') void update(event.target);
  if (does === 'details') void go('chrome://extensions/?id=' + chrome.runtime.id);
};
for (const button of document.querySelectorAll('[data-copy]')) {
  button.onclick = () => {
    void copy(button, button.previousElementSibling.textContent);
    copied(button);
  };
}
element('copy-request').onclick = event => copy(event.target, event.target.previousElementSibling.textContent);
element('connect').onclick = event => act(() => send('connect'), event.target);
element('disconnect').onclick = () => act(() => send('disconnect'), element('say'));
element('choose-sites').onclick = choose;
element('more-sites').onclick = choose;
element('manage').onclick = () => show('access');
element('all-instead').onclick = () => show('access');
element('open-settings').onclick = () => show('settings');
element('settings').querySelector('.back').onclick = back;
element('access').querySelector('.back').onclick = back;
element('owner-checks').onchange = ({target}) =>
  act(() => send('ownerPreference', {enabled: target.checked}), target.closest('label'));
element('auto-connect').onchange = ({target}) =>
  act(() => send('startupPreference', {enabled: target.checked}), target.closest('label'));
wireAccess(act);
if (welcome) startSetup(act);
// A native host can exit while the window is open.
chrome.runtime.onMessage.addListener((msg, sender) => {
  if (msg.type === 'changed' && sender.id === chrome.runtime.id) void refresh();
});
// "2 min ago" keeps moving while the window stays open.
setInterval(() => { if (state) drawLatest(document.body.dataset.name); }, 30000);
// Chrome slows the timers of a hidden tab, so coming back looks at once.
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && state) void refresh('look');
});
// Opening retires a request the person dismissed; looking connects if that is possible.
void refresh('opened').then(() => refresh('look'));

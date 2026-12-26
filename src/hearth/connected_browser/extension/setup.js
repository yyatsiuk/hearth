// The steps on the welcome page. They tick by themselves.
import {allowAll, chooseInstead} from './access.js';
import {COMMANDS, reach} from './situations.js';

const element = id => document.getElementById(id);
const rows = () => [...element('steps').children];
let opened = 0;  // A step the person opened by hand, until the current step changes.
let last = 0;
let watching = false;

const steps = {missing: 1, silent: 1, connecting: 1, switch: 1, allow: 2, first: 2, ready: 3, chosen: 3, reading: 3};
const install = {
  missing: 'Open Terminal, paste this and press Return. It asks which of your AI agents may use hearth: answer y. This page moves on by itself.',
  silent: 'hearth is not running. Ask your agent for a page and it starts.',
  connecting: 'hearth is there.',
  switch: "Chrome allows all sites, hearth doesn't yet. Open Terminal, paste this and press Return.",
};

export function startSetup(act) {
  document.body.classList.add('welcome');
  document.title = 'Set up hearth';
  element('hello').hidden = element('steps').hidden = false;
  element('step-sites').append(...['everything', 'points', 'all-sites', 'picker'].map(element));
  element('step-try').append(element('latest'), element('try'), element('pin-tip'));
  rows().forEach((row, index) => {
    row.querySelector('h2 button').onclick = () => { opened = index + 1; open(); };
  });
  const notice = element('reach');
  notice.querySelector('button').onclick = () =>
    act(notice.dataset.chosen === 'true' ? allowAll : chooseInstead, notice);
}

// The page says that it is watching, right under the command that was copied.
export function copied(button) {
  // These two only prepare the Terminal.
  if (['0', '3'].includes(button.dataset.copy)) return;
  watching = true;
  button.parentElement.after(element('watching'));
  say('watching', 'Waiting for hearth\u2026');
}

function say(id, text) {
  if (element(id).textContent !== text) element(id).textContent = text;
}

function open() {
  rows().forEach((row, index) => {
    const isOpen = index + 1 === (opened || last);
    row.classList.toggle('open', isOpen);
    row.querySelector('h2 button').setAttribute('aria-expanded', String(isOpen));
  });
}

function drawReach(name, state) {
  const notice = element('reach');
  const said = name !== 'windows' && reach(state);
  notice.hidden = !said;
  if (!said) return;
  notice.dataset.chosen = state.sitesChosen;
  for (const [part, text] of [['b', said.title], ['.about', said.text], ['button', said.button]]) {
    const node = notice.querySelector(part);
    if (node.textContent !== text) node.textContent = text;
  }
}

export function drawSetup(name, state) {
  const known = name in steps;
  drawReach(name, state);
  // All sites came with the installation, so there is nothing to choose.
  element('steps').querySelector('[data-step="2"]').hidden = state.storeCopy && state.allSites;
  if (state.sitesChosen) {
    // The notice above already offers all sites.
    element('all-sites').hidden = true;
    element('picker').classList.add('adding');
  }
  element('steps').hidden = !known;
  document.body.classList.toggle('stepping', known);
  if (!known) return;
  const step = steps[name];
  const worked = state.lastAttempt?.ok === true;
  if (step !== last) { last = step; opened = 0; }
  rows().forEach((row, index) => {
    const done = index + 1 < step || (index === 2 && step === 3 && worked);
    row.classList.toggle('done', done);
    row.classList.toggle('current', index + 1 === step && !done);
  });
  if (step > 1) watching = false;
  say('step-connect', install[name] ?? 'hearth is installed and connected.');
  const command = {missing: COMMANDS.install, switch: COMMANDS.access}[name];
  element('step-command').hidden = !command;
  const code = element('step-command').querySelector('code');
  if (command && code.textContent !== command) code.textContent = command;
  element('have-hearth').hidden = !['missing', 'silent'].includes(name);
  element('no-path').hidden = element('no-uv').hidden = name !== 'missing';
  say('watching', name === 'connecting' ? 'Connecting\u2026' : watching ? 'Waiting for hearth\u2026' : '');
  open();
}

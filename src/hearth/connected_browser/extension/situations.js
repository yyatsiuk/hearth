// What the window says in every situation. Pure: a state goes in, words and a picture come out.
export const COMMANDS = {
  install: 'uv tool install hearth-reader && hearth setup --from-store',
  access: 'hearth browser access on',
  update: 'uv tool upgrade hearth-reader',
  folder: 'hearth browser install',
};

export const siteName = origin => origin.replace(/^https:\/\//, '');
export const isWindows = () => /^win/i.test(navigator.userAgentData?.platform ?? navigator.platform);
const sites = count => count === 1 ? '1 site' : `${count} sites`;

export function situation(state) {
  if (isWindows()) return 'windows';
  if (state.problem === 'stuck') return 'stuck';
  if (state.check) return 'check';
  if (state.paused) return 'paused';
  if (state.problem) return state.problem;
  if (state.resuming) return 'waiting';
  if (state.connecting) return 'connecting';
  if (!state.connected) return 'silent';
  if (state.reading) return 'reading';
  if (state.anySite && state.allSites) return 'ready';
  if (state.anySite && !state.storeCopy && !state.sitesChosen) return 'folder';
  if (state.allSites && state.storeCopy) return 'switch';
  if (state.origins.length) return 'chosen';
  return state.anySite ? 'allow' : 'first';
}

// What the welcome page says above its steps: how far reading goes. Nothing while Chrome's own
// settings decide it.
export function reach({storeCopy, allSites, sitesChosen}) {
  if (!storeCopy) return;
  if (sitesChosen) return {title: 'Agents that use hearth can read only the sites you choose.',
    text: "Add them in step 2, or later in the extension's window.", button: 'Allow all sites instead'};
  if (allSites) return {title: 'Agents that use hearth can read any site as you.',
    text: 'That includes pages you are signed in to. hearth stays out of banks, mail, health portals and similar sites, but its list cannot know every private site.',
    button: 'Choose sites instead'};
}

const UNREAD = 'Open a new session in your agent, then ask:';
export const suggests = state => state.origins.length > 0 &&
  state.suggestedSites.some(site => !state.origins.includes(site));

// Setup is over once hearth answers and something may be read. An open window must not undo the
// idle limit either.
export const settled = name => ['ready', 'chosen', 'reading', 'check', 'paused', 'idle', 'stuck', 'windows'].includes(name);

// The site an agent asked for and the person has not allowed yet.
export const wanted = ({lastAttempt, origins}) => lastAttempt?.reason === 'not_allowed' &&
  !origins.includes(lastAttempt.origin) ? lastAttempt.origin : undefined;

// picture: which part of the line is whole, cut or faint. See picture.css.
export function words(name, state) {
  switch (name) {
    case 'windows': return {picture: 'absent', title: 'Reading through Chrome needs macOS or Linux for now.'};
    case 'stuck': return {picture: 'stuck', title: 'Quit Chrome completely',
      text: 'On a Mac press Cmd+Q, then open it again. A tab that hearth opened could not be closed, and nothing can be read until then.'};
    case 'check': return {picture: 'check', title: `${host(state.check.url)} wants to know you're human`,
      text: state.check.opened ? 'Finish the check, then close that tab.'
        : 'Open the page, finish the check, then close that tab.'};
    case 'paused': return {picture: 'paused', title: 'Paused', connect: 'Resume',
      text: 'Nothing can be read until you resume or restart Chrome.'};
    case 'missing': return {picture: 'absent', title: "Can't reach hearth", button: 'Continue setup', does: 'setup',
      text: 'Your AI agent can read pages through your Chrome. That needs the free hearth program on this computer.'};
    case 'silent': return {picture: 'silent', title: 'hearth is not running',
      text: 'Ask your agent for a page and it starts.'};
    case 'idle': return {picture: 'silent', title: 'Disconnected', connect: 'Connect',
      text: 'Nothing was read for a while, so hearth let go of this Chrome.'};
    case 'update_hearth': return {picture: 'old-hearth', title: 'Update hearth', command: COMMANDS.update,
      button: 'Copy', does: 'copy',
      text: 'hearth on this computer is older than this extension. Open Terminal, paste this and press Return.'};
    case 'update_extension': return state.storeCopy
      ? {picture: 'old-chrome', title: 'Update this extension', button: 'Update now', does: 'update',
        text: 'It is older than hearth on this computer.'}
      : {picture: 'old-chrome', title: 'Update this extension', command: COMMANDS.folder, button: 'Copy', does: 'copy',
        text: 'It is older than hearth on this computer. Open Terminal, paste this and press Return.'};
    case 'waiting': return {picture: 'waiting', title: 'Waiting for hearth',
      text: 'It continues by itself as soon as hearth is back.'};
    case 'connecting': return {picture: 'waiting', title: 'Connecting to hearth', text: 'This takes a moment.'};
    case 'reading': return {picture: 'reading', title: `Reading ${state.reading}`,
      // As many lines as Ready has, so only the words change.
      text: suggests(state) ? '' : !state.lastAttempt ? 'In a background tab that closes by itself.'
        : "In a background tab that closes by itself. You can cancel in Chrome's banner."};
    case 'ready': return {picture: 'whole', title: 'Ready',
      text: state.lastAttempt ? 'Agents on this computer can read pages through this Chrome.' : UNREAD};
    case 'chosen': return {picture: 'whole', title: `Ready on ${sites(state.origins.length)}`,
      text: suggests(state) ? '' : !state.lastAttempt ? UNREAD : `Agents on this computer can read ${state.origins.length === 1 ? 'it' : 'them'} through this Chrome.`};
    case 'folder': return {picture: 'closed', title: 'One step left', button: 'Open settings', does: 'details',
      text: "In this extension's settings, set Site access to \u201cOn all sites\u201d."};
    case 'switch': return {picture: 'switch', title: 'One step left', command: COMMANDS.access, button: 'Copy', does: 'copy',
      text: "Chrome allows all sites, hearth doesn't yet. Open Terminal, paste this and press Return."};
    case 'allow':
    case 'first': return {picture: 'closed', title: 'Which sites may your agent read?',
      text: wanted(state) ? `Your agent asked for ${siteName(wanted(state))}.`
        : state.chromeLimits ? "Chrome's own settings limit this extension." : undefined};
  }
}

function host(url) {
  try { return new URL(url).host; } catch { return 'A site'; }
}

export function ago(at) {
  const minutes = Math.floor((Date.now() - at) / 60000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  return hours < 24 ? `${hours} h ago` : `${Math.floor(hours / 24)} d ago`;
}

// Allowed since the attempt, by the card's own button or anywhere else.
const allowedNow = ({host: site, origin}, state) => (state.anySite && state.allSites) ||
  state.origins.includes(origin ?? 'https://' + site);

// How the latest page went and, if it failed, what to do about it.
export function outcome(attempt, state) {
  const {host: site, ok, reason, origin, asked} = attempt;
  if (ok) return {what: `Read ${site}`, good: true};
  // After a redirect the refused address is not the one that was asked for.
  const refused = origin ? siteName(origin) : site;
  switch (reason) {
    case 'check': return state.ownerChecks
      ? {what: `${site} wanted to know you're human`,
        hint: 'Ask again and watch for ! on the hearth icon. You have about a minute.'}
      : {what: `${site} wanted to know you're human`, hint: 'Finish checks yourself?', button: 'Turn on', does: 'checks'};
    case 'refused': return {what: `${site} turned hearth away`, hint: 'Ask your agent to try again later.'};
    case 'slow': return {what: `${site} took too long`, hint: 'Ask your agent to try again.'};
    case 'blocked': return {what: `hearth doesn't read ${refused}`, hint: "It is on hearth's list of sensitive sites."};
    case 'not_allowed': return allowedNow(attempt, state)
      ? {what: refused, hint: 'Allowed. Ask your agent again.', good: true}
      : {what: `${refused} is not allowed yet`, button: 'Allow', does: 'site',
        hint: asked ? `${asked} leads there.` : 'Allow it, then ask again.'};
    case 'cancelled': return {what: `${site} was cancelled`, hint: 'Ask your agent again when you like.'};
    default: return {what: `${site} could not be read`, hint: 'Ask your agent to try again.'};
  }
}

import {permissionFor, webOrigin} from './origins.js';

const element = id => document.getElementById(id);
const message = (type, origin) => chrome.runtime.sendMessage({type, origin});
let updating = false;

async function draw() {
  const state = await message('status');
  element('status').textContent = state.connected ? 'Connected' : 'Disconnected';
  if (state.connectionError) element('notice').textContent = state.connectionError;
  element('connect').hidden = state.connected;
  element('disconnect').hidden = !state.connected;
  const sites = state.origins.map(origin => {
    const row = document.createElement('li');
    row.textContent = origin;
    const remove = document.createElement('button');
    remove.textContent = 'Remove';
    remove.onclick = () => act(() => message('revoke', origin));
    row.append(remove);
    return row;
  });
  element('sites').replaceChildren(...sites);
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
    if (!await chrome.permissions.request(permissionFor(origin))) throw Error('Site access declined.');
    const result = await message('grant', origin);
    if (!result.error) input.value = '';
    return result;
  });
};
// A native host can exit while the popup is open.
chrome.runtime.onMessage.addListener((msg, sender) => {
  if (msg.type === 'changed' && sender.id === chrome.runtime.id) void draw();
});
void act(() => Promise.resolve());

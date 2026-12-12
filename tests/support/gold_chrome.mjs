// Parse and run both JXA programs and the nested page scripts without Apple events or a browser.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

const {find, restore, read, url} = JSON.parse(readFileSync(0, 'utf8'));

function simulate(script, {pid, broken, denied, hidden, blank, closed, redirect, minimized} = {}) {
  const events = [];
  const location = {
    current: 'about:blank',
    get href() { return this.current; },
    set href(target) { events.push(target); this.current = redirect || target; },
    replace(target) { events.push(target); this.current = target; },
  };
  const document = {
    get visibilityState() {
      events.push('visibility');
      return minimized || hidden === (location.href === 'about:blank' ? 'before' : 'after')
        ? 'hidden' : 'visible';
    },
    get title() { events.push('extract'); return 'Coat'; },
    body: {innerText: 'Wool', scrollHeight: 500},
    querySelector: () => null,
    querySelectorAll(selector) {
      if (selector === '[aria-expanded=false]') {
        return Array(4).fill({innerText: 'Specifications', click: () => events.push('open')});
      }
      return [];
    },
  };
  const window = {scrollTo: (x, y) => events.push([x, y])};
  function execute(route, id, source) {
    if (source === "'gold'") {
      events.push([route, id]);
      if (denied || id === 4 || (broken && route === 'pid')) throw Error('refused');
    }
    return runInNewContext(source, {document, location, window});
  }
  const ids = closed ? [4, 5] : [4, 5, 7];
  function restore(id, value) {
    events.push(['minimized', id, value]);
    minimized = value;
  }
  const mode = id => id === 5 ? 'incognito' : 'normal';
  const currentURL = () => blank ? 'about:blank' : location.href;
  let pending = Boolean(redirect);
  function loading() {
    const result = pending;
    pending = false;
    return result;
  }
  const named = {
    id: () => ids.map(String),
    byId: id => ({
      mode: () => mode(id),
      get minimized() { return () => Boolean(minimized); },
      set minimized(value) { restore(id, value); },
      activeTab: {
        execute: ({javascript}) => execute('name', id, javascript),
        url: currentURL, loading,
      },
    }),
  };
  const bridge = {
    valueForKey: key => key === 'id' ? ids : undefined,
    objectWithID(id) {
      const tab = {
        executeJavascript: source => execute('pid', id, source),
        valueForKey: key => ({URL: currentURL, loading})[key](),
      };
      return {
        valueForKey: key => ({activeTab: tab, mode: mode(id), minimized: Boolean(minimized)})[key],
        setValueForKey(value, key) {
          assert.equal(key, 'minimized');
          restore(id, value);
        },
      };
    },
  };
  const $ = value => value;
  $.SBApplication = {
    applicationWithProcessIdentifier: id => ({
      valueForKey: key => id === 42 && key === 'windows' ? bridge : undefined,
    }),
  };
  const context = {
    $, ObjC: {import() {}, unwrap: $, deepUnwrap: $},
    Application: name => ({running: () => name === 'Google Chrome', windows: named}),
    delay: seconds => events.push(seconds),
    argv: pid ? ['42'] : [],
  };
  const output = runInNewContext(script + '\nrun(argv)', context);
  return {reply: JSON.parse(output), events};
}

for (const pid of [false, true]) {
  const route = pid ? 'pid' : 'name';
  assert.deepEqual(simulate(find, {pid}), {
    reply: {window: 7}, events: [[route, 4], [route, 7]],
  });
  // A minimized gold window is left alone unless the caller waited for the owner to be idle.
  const left = simulate(find, {pid, minimized: true});
  assert.deepEqual(left.reply, {error: 'minimized'});
  assert.ok(!left.events.some(event => event[0] === 'minimized'));
  assert.deepEqual(simulate(restore, {pid, minimized: true}), {
    reply: {window: 7}, events: [[route, 4], [route, 7], ['minimized', 7, false], 'visibility'],
  });
  const cached = simulate(read, {pid, minimized: true});
  assert.equal(cached.reply.error, 'minimized');
  assert.ok(!cached.events.some(event => event[0] === 'minimized'));
  const {events, reply} = simulate(read, {pid});
  assert.deepEqual(events, [
    [route, 7], 'visibility', url, 0.5, [0, 500], 1.5, [0, 500], 1.5,
    'open', 'open', 'open', 1.5, 'visibility',
    'extract', 'about:blank',
  ]);
  assert.equal(reply.url, url);
  assert.equal(reply.title, 'Coat');
  assert.equal(reply.text, 'Wool');

  // The script must return a redirect intact so Python can apply the caller's follow rule.
  const redirect = 'https://shop.example/login';
  const landed = simulate(read, {pid, redirect});
  assert.equal(landed.reply.url, redirect);
  assert.deepEqual(landed.events.slice(2, 6), [url, 0.5, 0.5, [0, 500]]);
}
for (const script of [find, read]) {
  const {reply, events} = simulate(script, {pid: true, broken: true});
  assert.equal(events[0][0], 'pid');
  assert.ok(events.some(event => event[0] === 'name'));
  assert.equal(script === find ? reply.window : reply.url, script === find ? 7 : url);
}
assert.deepEqual(simulate(find, {denied: true}).reply, {error: 'no window'});
assert.deepEqual(simulate(read, {closed: true}), {reply: {error: 'no window'}, events: []});
assert.deepEqual(simulate(read, {denied: true}), {
  reply: {error: 'wrong profile'}, events: [['name', 7]],
});
assert.deepEqual(simulate(read, {hidden: 'before'}), {
  reply: {error: 'gold window hidden'}, events: [['name', 7], 'visibility'],
});
const late = simulate(read, {hidden: 'after'});
assert.equal(late.reply.error, 'gold window hidden');
assert.ok(!late.events.includes('extract'));
assert.equal(late.events.at(-1), 'about:blank');
const stuck = simulate(read, {blank: true});
assert.equal(stuck.reply.error, 'wrong tab');
assert.equal(stuck.events.filter(event => event === 0.5).length, 40);
assert.equal(stuck.events.at(-1), 'about:blank');

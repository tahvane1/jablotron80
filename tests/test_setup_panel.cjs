// The administrator's setup page: what it shows, what it sends, and that names stay plain text.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

class Node {
  constructor(tag) { this.tag = tag; this.children = []; this.listeners = {}; this.attributes = {}; this.hidden = false; this.disabled = false; this._text = ''; }
  append(...nodes) { for (const node of nodes) this.children.push(typeof node === 'string' ? text(node) : node); }
  replaceChildren(...nodes) { this.children = []; this._text = ''; this.append(...nodes); }
  set textContent(value) { this.children = []; this._text = String(value); }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(' '); }
  set innerHTML(value) { throw new Error('innerHTML must not be used'); }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  attachShadow() { this.shadowRoot = new Node('shadow'); return this.shadowRoot; }
  dispatchEvent(event) { this.events = [...(this.events || []), event.type]; }
  all(match) { return this.children.flatMap(child => [...(match(child) ? [child] : []), ...child.all(match)]); }
  focus() { this.focused = true; }
  click() { if (!this.disabled) return this.listeners.click?.({}); }
}
function text(value) { const node = new Node('#text'); node.textContent = value; return node; }

const classes = new Map(), timers = [];
let confirmed = true, questions = [], backs = 0;
const location = {search: ''};
vm.runInNewContext(fs.readFileSync('custom_components/jablotron80/frontend/jablotron-setup-panel.js', 'utf8'), {
  HTMLElement: class extends Node { constructor() { super('host'); } },
  customElements: {get: name => classes.get(name), define: (name, cls) => classes.set(name, cls)},
  document: {createElement: tag => new Node(tag)},
  window: {confirm: question => { questions.push(question); return confirmed; }, location, history: {back: () => { backs++; }}},
  setTimeout: fn => { timers.push(fn); return timers.length; }, clearTimeout: id => { timers[id - 1] = null; },
  CustomEvent: class { constructor(type) { this.type = type; } }, Date, Intl, URLSearchParams,
});
const pause = () => new Promise(resolve => setImmediate(resolve));
const SNAPSHOT = {
  read_at: '2026-12-29T10:00:00+00:00', wired_inputs: 14,
  settings: [
    {record: '20', group: 'Delays and alarm', name: 'Exit delay', value: 3, text: '30 s', note: 'Told by Home Assistant.'},
    {record: '21', group: 'Delays and alarm', name: 'Entrance delay', value: null, text: null},
    {record: '30', group: 'Arming', name: 'Arm without a code', value: 7, text: null},
  ],
  schedule: [{slot: 2, action: 'Arm all', time: '22:30'}],
  devices: [{id: 5, name: '<img src=x>', model: 'JA-81F', serial: '04743821', reaction: 'Natural', section: 'C'}],
  codes: [{id: 7, name: 'Anna', has_code: true, has_card: false, reaction: null, section: 'A'}],
  unrecognised: ['e6 04 02'], missing: {schedule: [], devices: [], codes: []},
};
const panels = [{entry_id: 'a', title: 'House'}, {entry_id: 'b', title: 'Garage'}];
function hassWith(handlers, calls = []) {
  return {calls, callWS: message => { calls.push(message); return handlers[message.type.split('/')[2]](message); }};
}
async function open(hass) {
  const page = new (classes.get('jablotron-setup-panel'))();
  page.hass = hass; await pause();
  page.text = () => page.shadowRoot.textContent;
  page.button = label => page.shadowRoot.all(node => node.tag === 'button' && node.textContent === label)[0];
  return page;
}
const get = answer => async () => ({panels: panels.slice(0, 1), entry_id: 'a', busy: false, snapshot: null, ...answer});

(async () => {
  // empty state, and one request however often hass changes
  let hass = hassWith({get: get(), read: async () => ({snapshot: SNAPSHOT})});
  let page = await open(hass);
  for (let i = 0; i < 10; i++) page.hass = {...hass, states: {}};
  await pause();
  assert.equal(hass.calls.length, 1);
  assert.match(page.text(), /Alarm panel setup/);
  assert.match(page.text(), /Nothing has been read yet/);
  assert.equal(page.button('Schedule'), undefined);
  assert.equal(page.shadowRoot.all(node => node.tag === 'select').length, 0, 'one panel needs no selector');

  // a declined question sends nothing
  confirmed = false; page.button('Read from panel').click(); await pause();
  assert.equal(hass.calls.length, 1); assert.match(questions[0], /does not protect the house/);
  confirmed = true;

  // a double click sends one request
  let finish;
  hass = hassWith({get: get(), read: () => new Promise(resolve => { finish = resolve; })});
  page = await open(hass);
  const button = page.button('Read from panel'); button.click(); button.click(); await pause();
  assert.equal(hass.calls.filter(call => call.type.endsWith('/read')).length, 1);
  assert.equal(JSON.stringify(hass.calls[1]), JSON.stringify({type: 'jablotron80/setup/read', entry_id: 'a'}));
  assert.equal(page.button('Read from panel').disabled, true); assert.match(page.text(), /Do not use the keypads/);
  finish({snapshot: SNAPSHOT}); await pause();
  assert.equal(page.button('Read from panel').disabled, false);

  // values
  assert.match(page.text(), /Delays and alarm/); assert.match(page.text(), /Exit delay 30 s +Told by Home Assistant/);
  assert.match(page.text(), /Entrance delay Not received/); assert.match(page.text(), /Arm without a code Unknown \(7\)/);
  assert.match(page.text(), /have not been checked against a real panel/);
  page.button('Schedule').click(); assert.match(page.text(), /Arm all 22:30/); assert.equal(page.button('Schedule').focused, true);
  page.button('Devices').click();
  assert.match(page.text(), /Number of wired inputs: +14/);
  assert.match(page.text(), /<img src=x>/); assert.equal(page.shadowRoot.all(node => node.tag === 'img').length, 0);
  page.button('Codes').click(); assert.match(page.text(), /7 Anna Yes – Not received A/);
  assert.equal(page.button('Codes').attributes['aria-selected'], 'true');
  assert.equal(page.button('Devices').attributes['aria-selected'], 'false');
  page.button('Unrecognised records').click(); assert.match(page.text(), /e6 04 02/);

  // an error keeps the values and enables the button
  page.hass = hassWith({get: get(), read: async () => { throw {code: 'not_disarmed', message: 'Disarm the whole system first.'}; }});
  page.button('Read from panel').click(); await pause();
  assert.match(page.text(), /Disarm the whole system first/); assert.match(page.text(), /e6 04 02/);
  assert.equal(page.button('Read from panel').disabled, false);
  page.hass = hassWith({get: get(), read: async () => { throw 3; }});
  page.button('Read from panel').click(); await pause();
  assert.match(page.text(), /Connection to Home Assistant was lost/); assert.doesNotMatch(page.text(), /Disarm the whole/);

  // nothing to show
  page = await open(hassWith({get: get({snapshot: {...SNAPSHOT, wired_inputs: null, schedule: [], devices: [], codes: [], unrecognised: []}})}));
  assert.equal(page.button('Unrecognised records'), undefined);
  page.button('Schedule').click(); assert.match(page.text(), /No schedule is set/);
  page.button('Devices').click(); assert.match(page.text(), /Number of wired inputs: +Not received/); assert.match(page.text(), /No devices/);
  page.button('Codes').click(); assert.match(page.text(), /No user codes/);

  // lost records never look like an empty panel
  page = await open(hassWith({get: get({snapshot: {...SNAPSHOT, schedule: [], devices: [], codes: [],
    missing: {schedule: [2], devices: [1, 2, 3, 7], codes: Array.from({length: 50}, (_, i) => i + 1)}}})}));
  page.button('Schedule').click(); assert.match(page.text(), /Not received: 2\. Read again/); assert.doesNotMatch(page.text(), /No schedule is set/);
  page.button('Devices').click(); assert.match(page.text(), /Not received: 1–3, 7\./); assert.doesNotMatch(page.text(), /No devices/);
  page.button('Codes').click(); assert.match(page.text(), /Not received: 1–50\./); assert.doesNotMatch(page.text(), /No user codes/);

  // two panels: a late answer for the other one is ignored
  const late = [];
  hass = hassWith({
    get: async message => ({panels, entry_id: message.entry_id || 'a', busy: false, snapshot: null}),
    read: () => new Promise(resolve => late.push(resolve)),
  });
  page = await open(hass);
  const select = page.shadowRoot.all(node => node.tag === 'select')[0];
  page.button('Read from panel').click();
  select.value = 'b'; select.listeners.change({target: select}); await pause();
  assert.equal(hass.calls.at(-1).entry_id, 'b');
  late[0]({snapshot: SNAPSHOT}); await pause();
  assert.match(page.text(), /Nothing has been read yet/); assert.equal(page.button('Read from panel').disabled, false);

  // another window is reading: wait for it, do not start a second read
  let busy = true;
  hass = hassWith({get: async () => ({panels, entry_id: 'a', busy, snapshot: busy ? null : SNAPSHOT})});
  page = await open(hass);
  assert.equal(page.button('Read from panel').disabled, true);
  busy = false; timers.filter(Boolean).at(-1)(); await pause();
  assert.match(page.text(), /Exit delay 30 s/); assert.equal(page.button('Read from panel').disabled, false);
  assert.equal(hass.calls.every(call => call.type.endsWith('/get')), true);

  // no loaded panel, and failed loading can be repeated
  page = await open(hassWith({get: get({panels: [], entry_id: null})}));
  assert.match(page.text(), /No alarm panel is loaded/); assert.equal(page.button('Read from panel').disabled, true);
  let fail = true;
  hass = hassWith({get: async () => { if (fail) throw {code: 'x', message: 'Broken'}; return get()(); }});
  page = await open(hass); assert.match(page.text(), /Broken/);
  fail = false; page.button('Try again').click(); await pause();
  assert.match(page.text(), /Nothing has been read yet/); assert.equal(page.button('Try again'), undefined);

  // it is not in the sidebar, so it leads back to where it was opened
  page.button('←').click(); assert.equal(backs, 1);

  // the options of one installation open the page of that installation
  location.search = '?entry_id=b';
  hass = hassWith({get: get()}); page = await open(hass);
  assert.equal(hass.calls[0].entry_id, 'b');
  console.log('setup panel: ok');
})().catch(error => { console.error(error); process.exit(1); });

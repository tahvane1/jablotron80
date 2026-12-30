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
let confirmed = true, questions = [], backs = 0, prompted = null;
const location = {search: ''};
const context = vm.createContext({
  HTMLElement: class extends Node { constructor() { super('host'); } },
  customElements: {get: name => classes.get(name), define: (name, cls) => classes.set(name, cls)},
  document: {createElement: tag => new Node(tag)},
  window: {prompt: () => prompted, confirm: question => { questions.push(question); return confirmed; }, location, history: {back: () => { backs++; }}},
  setTimeout: fn => { timers.push(fn); return timers.length; }, clearTimeout: id => { timers[id - 1] = null; },
  CustomEvent: class { constructor(type) { this.type = type; } }, Date, Intl, URLSearchParams,
});
vm.runInContext(fs.readFileSync('custom_components/jablotron80/frontend/jablotron-setup-panel.js', 'utf8'), context);
const pause = () => new Promise(resolve => setImmediate(resolve));
const SNAPSHOT = {
  read_at: '2026-12-29T10:00:00+00:00', wired_inputs: 14,
  settings: [
    {record: '20', group: 'Delays and alarm', name: 'Exit delay', about: 'Time to <i>leave</i>.', value: 3, text: '30 s', note: 'Told by Home Assistant.', choices: [{value: 3, text: '30 s', about: 'As usual.', warning: null}, {value: 4, text: '40 s', about: 'Longer.', warning: 'Careful.'}]},
    {record: '21', group: 'Delays and alarm', name: 'Entrance delay', about: '', value: null, text: null, note: null, choices: []},
    {record: '30', group: 'Arming', name: 'Arm without a code', about: '', value: 7, text: null, note: null, choices: []},
  ],
  clock: '2026-01-02T18:44', clock_minutes_off: -519618,
  schedule_choices: [{value: 0, text: 'Nothing'}, {value: 1, text: 'Arm all'}, {value: 2, text: 'Disarm all'}],
  schedule: [{slot: 1, value: 0, action: 'Nothing', time: '00:00'}, {slot: 2, value: 1, action: 'Arm all', time: '22:30'}],
  reactions: [{value: 1, text: 'Natural'}, {value: 8, text: 'PG control'}], pg_control: 8, has_sections: {device: true, code: true}, section_lines: {device: 'Sections: for devices.', code: 'Sections: for codes.'},
  help: {device: [{title: 'Reaction', note: null, items: [{text: 'Natural', about: 'Made for it.'}]}, {title: 'Section', note: 'Not split.', items: []}], code: [{title: 'Reaction', note: 'For codes.', items: []}]},
  sections: [{value: 1, text: 'A'}, {value: 3, text: 'C'}], outputs: [{value: 1, text: 'PGX'}, {value: 3, text: 'PGX and PGY'}],
  device_types: [{value: 'keypad', text: 'Keypad'}, {value: 'other', text: 'Other'}],
  devices: [{id: 5, name: '<img src=x>', type: 'keypad', in_ha: true, in_panel: true, model: 'JA-81F', serial: '04743821', reaction: 'Natural', section: 'C', reaction_value: 1, section_value: 3}],
  codes: [{id: 7, name: 'Anna', has_code: true, has_card: false, in_ha: true, in_panel: true, reaction: null, section: 'A', reaction_value: null, section_value: 1}],
  unrecognised: ['e6 04 02'], missing: {schedule: [], devices: [], codes: []},
};
const panels = [{entry_id: 'a', title: 'House'}, {entry_id: 'b', title: 'Garage'}];
function hassWith(handlers, calls = []) {
  return {calls, handlers, callWS: message => { calls.push(message); return handlers[message.type.split('/')[2]](message); }};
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
  assert.match(page.text(), /Jablotron 80 alarm panel setup/);
  assert.match(page.text(), /Nothing has been read yet/);
  assert.equal(page.button('Clock and schedule'), undefined);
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
  assert.match(page.text(), /Delays and alarm/); assert.match(page.text(), /Exit delay Time to <i>leave<\/i>\. 30 s 40 s +As usual\. +Told by Home Assistant/);
  assert.match(page.text(), /Entrance delay +Not received/); assert.match(page.text(), /Arm without a code +Unknown \(7\)/);
  page.button('Clock and schedule').click(); assert.equal(page.button('Clock and schedule').focused, true);
  assert.match(page.text(), /2026-01-02 18:44, 360 d 20 h 18 min behind/);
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

  // choosing the devices of Home Assistant
  const known = SNAPSHOT.devices[0];
  const found = {id: 6, name: 'wired device 6', type: 'other', in_ha: false, in_panel: true, model: 'wired', serial: null, reaction: 'Natural', section: 'A', reaction_value: 1, section_value: 1};
  const gone = {...known, id: 8, name: 'Old', in_panel: false, reaction: null, section: null, reaction_value: null, section_value: null};
  const withDevices = devices => ({...SNAPSHOT, devices});
  hass = hassWith({get: get({snapshot: withDevices([known, found, gone])}), choose: async () => ({results: {choice: 'saved'}, problem: null,
    snapshot: withDevices([known, {...found, in_ha: true, name: 'Hall'}])})});
  page = await open(hass); page.button('Devices').click();
  const node = name => page.shadowRoot.all(item => item.attributes['aria-label'] === name)[0];
  const save = () => page.button('Save to Home Assistant');
  assert.match(page.text(), /1 of these devices is not in Home Assistant/); assert.match(page.text(), /Not in the panel any more/);
  assert.equal(save().disabled, true); assert.equal(node('Name of device 5'), undefined, 'renamed in Home Assistant');
  const tick = (id, checked) => node(`device ${id} in Home Assistant`).listeners.change({target: {checked}});
  tick(6, true); assert.equal(save().disabled, false); assert.equal(node('Name of device 6').disabled, false);
  tick(6, false); assert.equal(save().disabled, true); assert.equal(node('Type of device 6').disabled, true);
  tick(6, true); tick(8, false);
  node('Name of device 6').listeners.input({target: {value: '  '}});
  save().click(); await pause(); assert.match(page.text(), /Enter a name for .*6/);
  node('Name of device 6').listeners.input({target: {value: ' Hall '}});
  confirmed = false; save().click(); await pause(); assert.equal(hass.calls.length, 1); confirmed = true;
  assert.match(questions.at(-1), /Add: Hall \(address 6\)\nRemove: Old \(address 8\)\n\nAutomations/); assert.match(questions.at(-1), /not the panel/);
  save().click(); await pause();
  assert.equal(JSON.stringify(hass.calls[1]), JSON.stringify({entry_id: 'a', type: 'jablotron80/setup/choose', read_at: SNAPSHOT.read_at,
    devices: [{id: 5, name: '<img src=x>', type: 'keypad'}, {id: 6, name: 'Hall', type: 'other'}]}));
  assert.match(page.text(), /Home Assistant: saved/); assert.equal(save().disabled, true); assert.equal(page._choices.size, 0);

  // changing the panel: the edits of all tabs go out together
  hass = hassWith({get: get({snapshot: SNAPSHOT}), panel_code: async () => {}, change: async message => ({problem: null, snapshot: {...SNAPSHOT,
    settings: [{...SNAPSHOT.settings[0], value: 4, text: '40 s'}, ...SNAPSHOT.settings.slice(1)]},
    results: Object.fromEntries(message.changes.map(item => [`${item.kind}:${item.id}`, item.kind === 'device' ? 'not_saved' : 'saved']))})});
  const posts = []; let refusal = null;
  hass.callApi = async (method, path, body) => { posts.push([method, path, body]); if (refusal) throw {status_code: 400, body: refusal}; return {results: {code: 'saved'}, problem: null, snapshot: SNAPSHOT}; };
  page = await open(hass);
  const at = name => page.shadowRoot.all(item => item.attributes['aria-label'] === name)[0];
  const choose = (name, value) => at(name).listeners.change({target: {value: String(value)}});
  const changes = () => hass.calls.filter(call => call.type.endsWith('/change'));
  const toPanel = () => page.shadowRoot.all(item => item.tag === 'button' && /^Write .*to panel$/.test(item.textContent))[0];
  assert.equal(at('Arm without a code'), undefined, 'cannot be changed'); assert.equal(toPanel().disabled, true);
  choose('Exit delay', 4); assert.equal(toPanel().disabled, false); choose('Exit delay', 3); assert.equal(toPanel().disabled, true); choose('Exit delay', 4);
  page.button('Devices').click();
  choose('Reaction of <img src=x> (address 5)', 8); choose('Section of <img src=x> (address 5)', 1);
  assert.equal(toPanel().textContent, 'Write 2 changes to panel');
  toPanel().click(); await pause();
  assert.match(questions.at(-1), /Exit delay: 30 s → 40 s\n   Careful\.\n<img src=x> \(address 5\): Natural, C → PG control, PGX\n\n.*service mode/s);
  assert.equal(JSON.stringify(changes()[0].changes), JSON.stringify([{kind: 'setting', id: '20', value: 4}, {kind: 'device', id: 5, reaction: 8, section: 1}]));
  assert.match(page.text(), /Exit delay: saved/); assert.match(page.text(), /\(address 5\): NOT saved/); assert.equal(page._changes.size, 1);
  // enrolling and removing
  const typed = (name, value) => { at(name).value = value; at(name).listeners.input?.({target: {value}}); };
  typed('Production code', '123'); page.button('Add to panel').click(); assert.match(page.text(), /Enter the 8 digits/); assert.equal(at('Production code').value, '123');
  typed('Production code', '01234567'); page.button('Add to panel').click(); await pause();
  assert.equal(JSON.stringify(changes()[1].changes), JSON.stringify([{kind: 'enrol', id: 15, production_code: '01234567'}]));
  assert.match(page.text(), /Address 15: saved/);
  prompted = '6'; page.button('Remove from panel…').click(); await pause(); assert.match(page.text(), /nothing was removed/); assert.equal(changes().length, 2);
  prompted = null; page.button('Remove from panel…').click(); await pause(); assert.equal(changes().length, 2);
  prompted = '5'; page.button('Remove from panel…').click(); await pause();
  assert.equal(JSON.stringify(changes()[2].changes), JSON.stringify([{kind: 'enrol', id: 5, production_code: '00000000'}]));
  // user codes go by POST, never over the WebSocket, and do not stay in the page
  page.button('Codes').click();
  typed('New code', '7391'); typed('Repeat the code', '7392'); page.button('Set code').click(); await pause(); assert.match(page.text(), /codes are different/);
  typed('New code', '7391'); typed('Repeat the code', '7391'); page.button('Set code').click(); await pause();
  assert.equal(JSON.stringify(posts), JSON.stringify([['POST', 'jablotron80/panel_code', {entry_id: 'a', read_at: SNAPSHOT.read_at, id: 1, code: '7391'}]]));
  assert.match(page.text(), /Code: saved/); assert.equal(at('New code').value, undefined); assert.doesNotMatch(questions.join(), /7391/); assert.doesNotMatch(JSON.stringify(hass.calls), /7391/);
  assert.equal(at('Remove code and card'), undefined);
  confirmed = false; at('Remove Anna (position 7)').click(); await pause(); assert.equal(posts.length, 1); confirmed = true;
  assert.match(questions.at(-1), /^Remove Anna \(position 7\)\.\n\nThe panel forgets the code and the card.*\n\nHome Assistant forgets this user too/);
  refusal = {code: 'x', message: 'Somebody is using a keypad.'};
  at('Remove Anna (position 7)').click(); await pause(); await pause();
  assert.equal(JSON.stringify(posts[1][2]), JSON.stringify({entry_id: 'a', read_at: SNAPSHOT.read_at, id: 7, code: null}));
  assert.match(page.text(), /Somebody is using a keypad/);
  hass.callApi = async () => ({results: {code: 'saved', choice: 'saved'}, problem: null, snapshot: {...SNAPSHOT, codes: []}});
  at('Remove Anna (position 7)').click(); await pause();
  assert.match(page.text(), /Panel: saved.*Home Assistant: saved/); assert.equal(at('Remove Anna (position 7)'), undefined);
  // what the panel lost already is only removed from Home Assistant
  hass = hassWith({get: get({snapshot: {...SNAPSHOT, codes: [SNAPSHOT.codes[0], {...SNAPSHOT.codes[0], id: 9, name: 'Old', in_panel: false}]}}),
    choose: async () => ({results: {choice: 'saved'}, problem: null, snapshot: SNAPSHOT})});
  page = await open(hass); page.button('Codes').click(); at('Remove Old (position 9)').click(); await pause();
  assert.match(questions.at(-1), /The panel is not changed/);
  assert.equal(JSON.stringify(hass.calls.at(-1)), JSON.stringify({entry_id: 'a', type: 'jablotron80/setup/choose', read_at: SNAPSHOT.read_at, codes: [{id: 7, name: 'Anna'}]}));

  // the chosen value is explained, and the list of reactions stays open
  page = await open(hassWith({get: get({snapshot: SNAPSHOT})}));
  assert.doesNotMatch(page.text(), /Careful/);
  page.shadowRoot.all(item => item.attributes?.['aria-label'] === 'Exit delay')[0].listeners.change({target: {value: '4'}});
  assert.match(page.text(), /Longer\. Careful\./); assert.doesNotMatch(page.text(), /As usual/);
  page.button('Devices').click(); assert.match(page.text(), /Sections: for devices\. +What do the reactions and sections mean\?.*Natural Made for it\. +Section Not split\./);
  const help = () => page.shadowRoot.all(item => item.tag === 'details')[0];
  assert.equal(help().open, false); help().listeners.toggle({target: {open: true}});
  page.button('Codes').click(); assert.equal(help().open, true); assert.match(page.text(), /Sections: for codes\. .*For codes\./);

  // sections that do nothing are not offered, only the outputs of PG control
  page = await open(hassWith({get: get({snapshot: {...SNAPSHOT, has_sections: {device: false, code: false},
    devices: [{...SNAPSHOT.devices[0], reaction: 'PG control', section: 'PGX', reaction_value: 8, section_value: 1}],
    codes: [{...SNAPSHOT.codes[0], reaction: 'Natural', reaction_value: 1, section_value: 3, section: 'C'}]}})}));
  const labelled = start => page.shadowRoot.all(item => item.attributes?.['aria-label']?.startsWith(start))[0];
  page.button('Codes').click(); assert.match(page.text(), /PG output/); assert.match(page.text(), /What do the reactions mean/);
  assert.equal(labelled('Section of'), undefined); assert.equal(labelled('Output of'), undefined);
  labelled('Reaction of').listeners.change({target: {value: '8'}}); assert.equal(labelled('Output of').value, '3');
  assert.match(page._changeText('code:7', page._changes.get('code:7'))[0], /: Natural → PG control, PGX and PGY$/);
  labelled('Reaction of').listeners.change({target: {value: '1'}}); assert.equal(labelled('Output of'), undefined); assert.equal(page._changes.size, 0);
  page.button('Devices').click(); assert.equal(labelled('Output of').value, '1');
  labelled('Reaction of').listeners.change({target: {value: '1'}});
  assert.equal(JSON.stringify(page._changes.get('device:5')), JSON.stringify({reaction: 1, section: 3}));
  assert.match(page._changeText('device:5', page._changes.get('device:5'))[0], /: PG control, PGX → Natural$/);

  // the system split is written alone, and the page tells what else it changes
  const splitItem = {record: '66', group: 'Arming', name: 'System split', about: '', value: 1, text: 'Partial arming', note: null, choices: [{value: 0, text: 'Unsplit'}, {value: 1, text: 'Partial arming'}, {value: 2, text: 'Split'}]};
  const withSplit = {...SNAPSHOT, settings: [...SNAPSHOT.settings, splitItem], split_effects: {0: ['zero'], 2: ['Users 7 (Anna): everything → B', 'two alarms']}};
  hass = hassWith({get: get({snapshot: withSplit}), change: async () => ({problem: null, results: {'setting:66': 'saved', choice: 'saved'},
    snapshot: {...withSplit, settings: [...SNAPSHOT.settings, {...splitItem, value: 2, text: 'Split'}]}})});
  page = await open(hass);
  const pick = (name, value) => page.shadowRoot.all(item => item.attributes['aria-label'] === name)[0].listeners.change({target: {value: String(value)}});
  pick('System split', 2); pick('Exit delay', 4); page.button('Write 2 changes to panel').click(); await pause();
  assert.match(page.text(), /Write the system split alone/); assert.equal(hass.calls.length, 1);
  pick('Exit delay', 3); confirmed = false; page.button('Write to panel').click(); await pause(); assert.equal(hass.calls.length, 1); confirmed = true;
  assert.match(questions.at(-1), /^System split: Partial arming → Split\n\nThis also changes:\n• Users 7 \(Anna\): everything → B\n• two alarms\n/); assert.match(questions.at(-1), /service mode/);
  page.button('Write to panel').click(); await pause();
  assert.equal(JSON.stringify(hass.calls.at(-1).changes), JSON.stringify([{kind: 'setting', id: '66', value: 2}]));
  assert.match(page.text(), /System split: saved.*Home Assistant: saved.*Now check the sections/);
  await page._restore(JSON.stringify({format: 'jablotron80-setup', version: 1, settings: [{record: '66', value: 1, text: 'Partial arming'}, {record: '20', value: 4}]}));
  assert.match(page.text(), /another system split \(Partial arming\)/); assert.equal(page._changes.size, 0);

  // the backup holds what the page shows, and loading it only fills the fields
  hass = hassWith({get: get({snapshot: {...SNAPSHOT, settings: [{...SNAPSHOT.settings[0], value: 4, text: '40 s'}, SNAPSHOT.settings[1]],
    schedule: [SNAPSHOT.schedule[0], {...SNAPSHOT.schedule[1], value: 0, action: 'Nothing', time: '00:00'}]}}),
    read_texts: async () => ({texts: {read_at: '2026-12-29T16:00:00+00:00', max_length: 16, texts: [{id: 5, text: '<b>HALL</b>'}, {id: 720, text: 'HOME'}], unrecognised: ['ec 78'], missing: [3]}})});
  page = await open(hass);
  const link = page.shadowRoot.all(item => item.tag === 'a')[0];
  assert.equal(link.download, 'alarm-panel-2026-12-29.json');
  const saved = JSON.parse(decodeURIComponent(link.href.split(',').slice(1).join(',')));
  assert.equal(saved.settings[0].value, 4); assert.equal(saved.format, 'jablotron80-setup');
  const load = text => at('Backup file').listeners.change({target: {files: [{text: async () => text}]}});
  await load('nonsense'); assert.match(page.text(), /not a backup/);
  await load(JSON.stringify({...saved, settings: [{record: '20', value: 3}, {record: '99', value: 1}, {record: '21', value: 3}],
    schedule: [{slot: 2, value: 1, time: '22:30'}, {slot: 1, value: 6, time: '01:00'}],
    devices: [{id: 5, serial: '04743821', reaction_value: 8, section_value: 1}, {id: 6, serial: null, reaction_value: 1, section_value: 1}], codes: []}));
  assert.match(page.text(), /reactions to change: 2, schedule slots to change: 1, keypad texts to change: 0\./); assert.match(page.text(), /do not fit this panel: 2\./);
  assert.equal(at('Exit delay').value, '3'); assert.equal(hass.calls.length, 1, 'nothing was sent');
  // another device at the address does not get the old reaction
  page._changes.clear(); await load(JSON.stringify({...saved, settings: [], schedule: [], devices: [{id: 5, serial: '11111111', reaction_value: 8, section_value: 1}], codes: []}));
  assert.equal(page._changes.size, 0);
  // keypad texts
  page.button('Keypad texts').click(); page.button('Read keypad texts').click(); await pause();
  assert.match(page.text(), /Not received completely: Users/);
  assert.match(page.text(), /Display Number Text +720/); assert.equal(at('Text 5').value, '<b>HALL</b>'); assert.equal(at('Text 720').value, 'HOME'); assert.match(page.text(), /ec 78/);
  assert.equal(page.shadowRoot.all(item => item.tag === 'b').length, 0);

  // changing keypad texts
  const writeTexts = () => page.shadowRoot.all(item => item.tag === 'button' && /^Write .*texts to communicator$/.test(item.textContent))[0];
  assert.equal(writeTexts().disabled, true);
  await load(JSON.stringify({...saved, settings: [], schedule: [], devices: [], codes: [], texts: [{id: 5, text: 'OLD HALL'}, {id: 777, text: 'NO'}]}));
  assert.match(page.text(), /keypad texts to change: 1/); assert.match(page.text(), /do not fit this panel: 1/);
  assert.equal(at('Text 5').value, 'OLD HALL'); page._textEdits.clear(); page._render();
  page._snapshot = {...page._snapshot, devices: [{...page._snapshot.devices[0], id: 5, in_ha: true, name: 'Söögituba – väga pikk'}]};
  page._render(); page.button('Use the names of Home Assistant').click(); assert.equal(at('Text 5').value, 'SOOGITUBA VAGA P');
  const type = (label, value) => at(label).listeners.input({target: {value}});
  for (const bad of ['🏠', 'Ā', 'A\\\\B']) { type('Text 720', bad); writeTexts().click(); assert.match(page.text(), /only letters, digits and common signs: 720/); }
  assert.equal(at('Text 720').maxLength, 16); type('Text 720', 'Я'.repeat(17)); writeTexts().click(); assert.match(page.text(), /too long; 16 characters are possible: 720/);
  const asText = vm.runInContext('keypadText', context), fits = vm.runInContext('sendable', context);
  assert.deepEqual(['Входная дверь, 1-й этаж', 'Ёлка', 'Øst Łódź', 'Κουζίνα', 'Straße 🏠'].map(asText), ['ВХОДНАЯ ДВЕРЬ, 1-Й ЭТАЖ', 'ЁЛКА', 'ØST ŁODZ', 'ΚΟΥΖΊΝΑ', 'STRASSE ']);
  assert.ok(['ДОМ', 'ŽLUTÝ', 'ΚΩΔ', 'Dům №7', '5 €'].every(fits));
  type('Text 720', 'HOME'); type('Text 5', 'STAIRS'); assert.equal(page._textEdits.size, 1);
  hass.handlers.set_texts = async () => ({results: {5: 'saved'}, problem: null, snapshot: page._snapshot,
    texts: {read_at: 'later', max_length: 16, texts: [{id: 5, text: 'STAIRS'}, {id: 720, text: 'HOME'}], unrecognised: [], missing: []}});
  writeTexts().click(); await pause();
  assert.match(questions.at(-1), /5: <b>HALL<\/b> → STAIRS/); assert.match(questions.at(-1), /service mode/);
  assert.deepEqual(JSON.parse(JSON.stringify(hass.calls.at(-1))), {type: 'jablotron80/setup/set_texts', entry_id: 'a', read_at: '2026-12-29T16:00:00+00:00', texts: [{id: 5, text: 'STAIRS'}]});
  assert.match(page.text(), /Text 5: saved/); assert.equal(page._textEdits.size, 0); assert.equal(at('Text 5').value, 'STAIRS');

  // a panel that does not send its texts
  hass.handlers.read_texts = async () => { throw {code: 'no_texts', message: 'The panel did not send them.'}; };
  hass.handlers.get = get({snapshot: page._snapshot, texts: {read_at: 'blind', max_length: 16, blind: true, texts: [{id: 5, text: ''}, {id: 720, text: '', about: 'Display'}], unrecognised: [], missing: []}});
  page.button('Read keypad texts').click(); await pause();
  assert.match(page.text(), /The panel did not send them/); assert.match(page.text(), /do not confirm it/); assert.match(page.text(), /720 Display/);
  type('Text 720', 'HOME'); hass.handlers.set_texts = async () => ({results: {720: 'sent'}, problem: null, snapshot: page._snapshot, texts: {...page._texts, texts: [{id: 5, text: ''}, {id: 720, text: 'HOME'}]}});
  page.button('Send texts to keypads').click(); await pause();
  assert.match(questions.at(-1), /^720: HOME\n/); assert.match(page.text(), /Text 720: sent to the keypads/); assert.equal(page._textEdits.size, 0);

  page.button('Send all again').click(); await pause();
  assert.deepEqual(JSON.parse(JSON.stringify(hass.calls.at(-1).texts)), [{id: 720, text: 'HOME'}]); assert.match(questions.at(-1), /^720: HOME\n/);
  confirmed = false; page.button('Send all again').click(); await pause(); confirmed = true;
  assert.equal(page._textEdits.size, 0); assert.equal(page.button('Send texts to keypads').disabled, true);
  assert.ok(page.button('Try to read the texts'));

  // the buttons are at the same place on every tab
  for (const [tab, first] of [['Settings', 'Write to panel'], ['Clock and schedule', 'Write schedule to panel'], ['Devices', 'Write to panel'], ['Codes', 'Write to panel'], ['Keypad texts', 'Send texts to keypads']]) {
    page.button(tab).click();
    const [bar] = page.shadowRoot.all(node => node.attributes.role === 'tabpanel')[0].children;
    assert.equal(bar.className, 'bar actions', tab); assert.equal(bar.children[0].textContent, first); assert.equal(bar.children[0].className, 'primary');
    assert.equal(page.shadowRoot.all(node => node.className === 'primary').length, 2, 'only this one and Read from panel');
  }

  // changing the schedule
  const answers = [];
  hass = hassWith({get: get({snapshot: SNAPSHOT}), set_schedule: async () => { const next = answers.shift(); if (next.code) throw next; return next; },
    set_clock: async () => ({results: {clock: 'saved'}, problem: null, snapshot: SNAPSHOT})});
  page = await open(hass); page.button('Clock and schedule').click();
  const field = name => page.shadowRoot.all(node => node.attributes['aria-label'] === name)[0];
  const change = (name, value) => { const node = field(name); node.value = value; node.listeners.change({target: node}); };
  const sent = () => hass.calls.filter(call => call.type.endsWith('set_schedule'));
  const write = () => page.button('Write schedule to panel');
  assert.equal(write().disabled, true); assert.equal(field('Time of slot 1').disabled, true);
  change('Action of slot 1', '2'); assert.equal(write().disabled, false); assert.equal(field('Time of slot 1').disabled, false);
  change('Action of slot 1', '0'); assert.equal(write().disabled, true, 'back to the old value is no change');
  change('Action of slot 1', '2'); assert.equal(field('Time of slot 1').value, '', 'midnight is not suggested');
  write().click(); await pause(); assert.match(page.text(), /Enter a time for slot 1/); assert.equal(sent().length, 0);
  change('Time of slot 1', '06:05'); change('Action of slot 2', '0');
  confirmed = false; write().click(); await pause(); assert.equal(sent().length, 0); confirmed = true;
  assert.match(questions.at(-1), /Slot 1: Nothing → Disarm all at 06:05\nSlot 2: Arm all at 22:30 → Nothing\n\nThe alarm will switch itself off/);
  assert.match(questions.at(-1), /does not protect the house/);
  // refused because somebody changed it: the edits stay, the error shows
  answers.push({code: 'changed_meanwhile', message: 'Somebody changed the schedule.'});
  write().click(); await pause(); await pause();
  assert.match(page.text(), /Somebody changed the schedule/); assert.equal(field('Time of slot 1').value, '06:05');
  assert.equal(JSON.stringify(sent()[0]), JSON.stringify({entry_id: 'a', type: 'jablotron80/setup/set_schedule', read_at: SNAPSHOT.read_at,
    slots: [{slot: 1, action: 2, hour: 6, minute: 5}, {slot: 2, action: 0, hour: 0, minute: 0}]}));
  // one saved, one not: only the unsaved edit stays
  answers.push({results: {1: 'saved', 2: 'not_saved'}, problem: null, snapshot: {...SNAPSHOT,
    schedule: [{slot: 1, value: 2, action: 'Disarm all', time: '06:05'}, SNAPSHOT.schedule[1]]}});
  write().click(); await pause();
  assert.match(page.text(), /Slot 1: saved/); assert.match(page.text(), /Slot 2: NOT saved/);
  assert.equal(field('Action of slot 2').value, '0'); assert.equal(page._edits.size, 1);
  // a result together with a problem
  answers.push({results: {2: 'unknown'}, problem: 'The panel may still be in maintenance mode.', snapshot: SNAPSHOT});
  write().click(); await pause();
  assert.match(page.text(), /may still be in maintenance mode/); assert.match(page.text(), /Slot 2: unknown/);
  page.button("Set to Home Assistant's time").click(); await pause();
  assert.match(page.text(), /Clock: saved/); assert.match(questions.at(-1), /Set the clock/);
  // without the system split nothing is offered
  page = await open(hassWith({get: get({snapshot: {...SNAPSHOT, schedule_choices: [], clock: null}})}));
  page.button('Clock and schedule').click(); assert.equal(page.button('Write schedule to panel'), undefined);
  assert.match(page.text(), /Arm all 22:30/); assert.match(page.text(), /cannot be changed/);

  // nothing to show
  page = await open(hassWith({get: get({snapshot: {...SNAPSHOT, wired_inputs: null, schedule: [], devices: [], codes: [], unrecognised: []}})}));
  assert.equal(page.button('Unrecognised records'), undefined);
  page.button('Clock and schedule').click(); assert.match(page.text(), /No schedule is set/);
  page.button('Devices').click(); assert.match(page.text(), /Number of wired inputs: +Not received/); assert.match(page.text(), /No devices/);
  page.button('Codes').click(); assert.match(page.text(), /No user codes/);

  // lost records never look like an empty panel
  page = await open(hassWith({get: get({snapshot: {...SNAPSHOT, schedule: [], devices: [], codes: [],
    missing: {schedule: [2], devices: [1, 2, 3, 7], codes: Array.from({length: 50}, (_, i) => i + 1)}}})}));
  page.button('Clock and schedule').click(); assert.match(page.text(), /Not received: 2\. Read again/); assert.doesNotMatch(page.text(), /No schedule is set/);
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
  assert.match(page.text(), /Exit delay .*30 s/); assert.equal(page.button('Read from panel').disabled, false);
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

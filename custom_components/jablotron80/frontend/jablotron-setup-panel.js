/* Administrator's page: shows and changes what is stored in the control panel, and chooses
   which of its devices and codes Home Assistant has.
   Names are typed by people, so everything is inserted as text, never as HTML. */
const STYLE = `
  :host { display:block; min-height:100vh; background:var(--primary-background-color); color:var(--primary-text-color);
    font-family:var(--paper-font-body1_-_font-family, var(--ha-font-family-body, sans-serif)); }
  header { display:flex; align-items:center; gap:12px; min-height:56px; padding:0 16px; box-sizing:border-box;
    background:var(--app-header-background-color, var(--primary-color)); color:var(--app-header-text-color, #fff); }
  h1 { font-size:20px; font-weight:400; margin:0; } header button { background:none; color:inherit; font-size:20px; }
  main { max-width:1200px; margin:0 auto; padding:16px; box-sizing:border-box; }
  section { background:var(--card-background-color); border:1px solid var(--divider-color);
    border-radius:var(--ha-card-border-radius, 12px); padding:16px; margin-bottom:16px; }
  .bar { display:flex; flex-wrap:wrap; align-items:center; gap:12px; }
  .below { margin-top:16px; }
  .actions { position:sticky; top:0; z-index:1; padding:8px 0; margin-bottom:8px; background:var(--card-background-color, #fff); border-bottom:1px solid var(--divider-color); }
  a.button { display:inline-flex; align-items:center; box-sizing:border-box; text-decoration:none; }
  button, select, a.button { min-height:44px; padding:0 16px; border-radius:8px; border:0; font:inherit; cursor:pointer;
    background:var(--secondary-background-color); color:var(--primary-text-color); }
  button.primary { background:var(--primary-color); color:var(--text-primary-color, #fff); }
  button:disabled { opacity:.5; cursor:default; }
  input { min-height:44px; padding:0 8px; border-radius:8px; border:0; font:inherit; box-sizing:border-box;
    background:var(--secondary-background-color); color:var(--primary-text-color); }
  input:disabled { opacity:.5; } input[type="checkbox"] { width:24px; min-height:24px; accent-color:var(--primary-color); } ul { margin:12px 0 0; padding-inline-start:20px; }
  button:focus-visible, select:focus-visible, input:focus-visible { outline:3px solid var(--primary-color); outline-offset:2px; }
  .tabs { display:flex; flex-wrap:wrap; gap:4px; margin-bottom:16px; }
  .tabs button { background:none; border-radius:0; border-bottom:3px solid transparent; }
  .tabs button[aria-selected="true"] { border-bottom-color:var(--primary-color); color:var(--primary-color); }
  h2 { font-size:16px; font-weight:500; margin:16px 0 4px; } h2:first-child { margin-top:0; }
  .scroll { overflow-x:auto; } table { border-collapse:collapse; width:100%; }
  th, td { text-align:start; vertical-align:middle; padding:8px 12px 8px 0; border-bottom:1px solid var(--divider-color); }
  th { font-weight:500; } thead th { color:var(--secondary-text-color); } .scroll input[type="text"] { width:160px; } .scroll input.keypad { width:calc(18em + 16px); max-width:58vw; } .scroll td select { max-width:190px; }
  .settings th { width:60%; font-weight:400; } .about { margin-top:4px; font-size:.875em; line-height:1.4; } td select { max-width:100%; }
  dl { margin:8px 0 0; display:grid; grid-template-columns:minmax(90px, max-content) 1fr; gap:6px 16px; } dt { font-weight:500; } dd { margin:0; color:var(--secondary-text-color); }
  details { margin:12px 0; } summary { cursor:pointer; min-height:32px; color:var(--primary-color); } h3 { font-size:1em; font-weight:500; margin:16px 0 0; }
  .note, .missing { color:var(--secondary-text-color); } .missing { font-style:italic; }
  .error { color:var(--error-color); } p { margin:12px 0 0; } pre { margin:0; white-space:pre-wrap; }
`;
const UNPROTECTED = 'The panel must be disarmed. It does not protect the house while it is being ';
const QUESTION = `${UNPROTECTED}read, which can take a minute or two. Continue?`;
const WRITE_QUESTION = `${UNPROTECTED}changed and checked, which can take a few minutes. Continue?`;
const READING = 'Reading… Do not use the keypads.';
const SERVICE_QUESTION = 'The panel must be disarmed. It goes into service mode and does not protect the house for a few minutes. ' +
  'If a monitoring centre is connected, it may be told. Continue?';
const RESULTS = {
  sent: 'sent to the keypads. Check it there', saved: 'saved', not_saved: 'NOT saved', not_sent: 'not sent, because an earlier change failed',
  unknown: 'unknown. Read the panel again, or check it at the keypad',
};
const DISARMING = [2, 5, 6];
const BUSY_POLL_MS = 3000;

function el(tag, properties = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(properties)) {
    if (name === 'click' || name === 'toggle' || name === 'change' || name === 'input') node.addEventListener(name, value);
    else if (name.startsWith('aria-') || name === 'role' || name === 'scope') node.setAttribute(name, value);
    else node[name] = value;
  }
  node.append(...children);
  return node;
}
const missing = () => el('span', {className: 'missing', textContent: 'Not received'});
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
function select(label, choices, value, disabled, change) {
  const node = el('select', {'aria-label': label, disabled, change: event => change(Number(event.target.value))},
    ...choices.map(choice => el('option', {value: String(choice.value), textContent: choice.text})));
  node.value = String(value);
  return node;
}
const orMissing = value => value === null || value === undefined ? missing() : String(value);
const yesOrDash = value => value === null || value === undefined ? missing() : value ? 'Yes' : '–';

// Characters that fit into a text: no emoji, and none that ends with a zero byte (see programming/texts.py)
const sendable = text => [...text.normalize('NFC')].every(sign => /^[ -~]$/.test(sign) ? sign !== '\\'
  : /^[\p{L}\p{M}\p{N}\p{P}\p{S}]$/u.test(sign) && sign.length === 1 && sign.charCodeAt(0) & 0x7F);
// "Söögituba" -> "SOOGITUBA", "Кухня" -> "КУХНЯ": a keypad types capital letters. Latin letters lose their accents,
// because every keypad has the plain ones; "Й" is a letter of its own.
const keypadText = name => [...name.toUpperCase().normalize('NFD').replace(/(\p{Script=Latin})\p{M}+/gu, '$1').normalize('NFC')
  .replace(/[^ -~\p{Script=Latin}\p{Script=Greek}\p{Script=Cyrillic}]/gu, '')].filter(sendable).join('').replace(/\s+/g, ' ');

function table(headings, rows) {
  return el('div', {className: 'scroll'}, el('table', {},
    el('thead', {}, el('tr', {}, ...headings.map(text => el('th', {scope: 'col', textContent: text})))),
    el('tbody', {}, ...rows.map(cells => el('tr', {}, ...cells.map(cell => el('td', {}, cell)))))));
}
// [1,2,3,7] -> "1–3, 7"
function ranges(numbers) {
  const parts = [];
  for (const number of numbers) {
    const last = parts[parts.length - 1];
    if (last && last[1] === number - 1) last[1] = number; else parts.push([number, number]);
  }
  return parts.map(([from, to]) => from === to ? `${from}` : `${from}–${to}`).join(', ');
}
// Something lost on the way must not look like "there is none".
function list(rows, lost, empty, headings) {
  return [
    ...(lost.length ? [el('p', {className: 'error', textContent: `Not received: ${ranges(lost)}. Read again to complete the list.`})] : []),
    ...(rows.length ? [table(headings, rows)] : lost.length ? [] : [el('p', {textContent: empty})]),
  ];
}
// "2026-12-29T22:30" is the panel's local time: show it as it is, whatever the time zone of the browser
function clockText(data) {
  const [date, time] = data.clock.split('T'), off = data.clock_minutes_off;
  const days = Math.floor(Math.abs(off) / 1440), hours = Math.floor(Math.abs(off) / 60) % 24, minutes = Math.abs(off) % 60;
  const size = [[days, 'd'], [hours, 'h'], [minutes, 'min']].filter(([n]) => n).map(([n, unit]) => `${n} ${unit}`).join(' ');
  return `${date} ${time}, ` + (Math.abs(off) <= 1 ? 'correct' : `${size} ${off > 0 ? 'ahead' : 'behind'}`) + ' when it was read';
}
const TABS = {
  Settings: (data, page) => page._settings(data),
  'Clock and schedule': (data, page) => page._schedule(data),
  Devices: (data, page) => page._devices(data),
  Codes: (data, page) => page._codes(data),
  'Keypad texts': (data, page) => page._keypadTexts(),
  'Unrecognised records': data => data.unrecognised.length
    ? [el('p', {className: 'note', textContent: 'The panel sent these too, but their meaning is not known.'}),
      el('pre', {textContent: data.unrecognised.join('\n')})]
    : null,
};

class JablotronSetupPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode: 'open'});
    // the options of an installation link to the page of that installation
    this._entry = new URLSearchParams(window.location.search).get('entry_id');
    this._panels = []; this._snapshot = null; this._tab = 'Settings';
    this._reading = false; this._loaded = false; this._error = null;
    this._busyText = READING; this._outcome = null;
    this._choices = new Map();  // "device:5" or "code:7" -> {in_ha, name, type}, only what differs in Home Assistant
    this._draft = {};  // what was typed into the forms, because a message builds them anew. Never a PIN.
    this._changes = new Map();  // "setting:20", "device:5" or "code:7" -> new value(s) for the panel
    this._edits = new Map();  // slot -> {value, time}, only what differs from the panel
    this._textEdits = new Map();  // number of a keypad text -> new text
    this._helpOpen = false;  // the page is built anew after every action
    this._revision = 0;  // answers for an earlier selection are ignored
    this._timer = null;
  }
  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) { this._render(); this._load(); }
  }
  connectedCallback() { if (this._hass && this._reading) this._load(); }
  disconnectedCallback() { clearTimeout(this._timer); }

  async _load() {
    clearTimeout(this._timer);
    const revision = ++this._revision;
    try {
      const message = {type: 'jablotron80/setup/get'};
      if (this._entry) message.entry_id = this._entry;
      const answer = await this._hass.callWS(message);
      if (revision !== this._revision) return;
      this._panels = answer.panels; this._entry = answer.entry_id; this._snapshot = answer.snapshot; this._texts = answer.texts;
      this._reading = answer.busy; this._loaded = true; this._error = null;
      // Another window started it. Asking for a read here could start a second one.
      if (answer.busy) this._timer = setTimeout(() => this._load(), BUSY_POLL_MS);
    } catch (error) {
      if (revision !== this._revision) return;
      this._fail(error); this._loaded = false;
    }
    this._render();
  }
  async _read() {
    if (this._reading || !this._entry || !window.confirm(QUESTION)) return;
    const revision = ++this._revision;
    this._reading = true; this._busyText = READING; this._error = null; this._outcome = null; this._render();
    try {
      const answer = await this._hass.callWS({type: 'jablotron80/setup/read', entry_id: this._entry});
      if (revision !== this._revision) return;
      this._snapshot = answer.snapshot; this._texts = answer.texts; this._reading = false; this._dropEqualEdits();
    } catch (error) {
      if (revision !== this._revision) return;
      this._fail(error);
    }
    this._render();
  }
  async _write(message, names, busyText = 'Changing and checking… Do not use the keypads.', send = body => this._hass.callWS(body)) {
    const revision = ++this._revision;
    this._reading = true; this._busyText = busyText; this._error = null; this._outcome = null; this._render(); this._showStatus();
    try {
      const answer = await send({entry_id: this._entry, ...message});
      if (revision !== this._revision) return;
      this._snapshot = answer.snapshot; this._reading = false; this._error = answer.problem;
      if (answer.texts) this._texts = answer.texts;
      if (Object.values(answer.results).every(result => ['saved', 'sent'].includes(result))) this._draft = {};
      this._outcome = Object.entries(answer.results).map(([key, result]) => `${names(key)}: ${RESULTS[result]}`);
      this._dropEqualEdits();
    } catch (error) {
      if (revision !== this._revision) return;
      // The panel may have been read again before this was refused, so show the latest values.
      await this._load();
      if (revision + 1 !== this._revision) return;
      if (this._loaded) this._dropEqualEdits();
      this._fail(error);
    }
    this._render(); this._showStatus();
  }
  // the buttons of the schedule are far below the messages
  _showStatus() { this._top.scrollIntoView?.({block: 'start'}); }
  _setClock() {
    if (this._reading || !window.confirm(`Set the clock of the panel to the time of Home Assistant.\n\n${WRITE_QUESTION}`)) return;
    this._write({type: 'jablotron80/setup/set_clock'}, () => 'Clock');
  }
  _setSchedule() {
    if (this._reading || !this._edits.size) return;
    const texts = new Map(this._snapshot.schedule_choices.map(item => [item.value, item.text]));
    const edits = [...this._edits].sort(([a], [b]) => a - b), lines = [];
    for (const [slot, edit] of edits) {
      if (edit.value && !/^\d\d:\d\d$/.test(edit.time)) {
        this._complain(`Enter a time for slot ${slot}.`); return;
      }
      const old = this._snapshot.schedule.find(item => item.slot === slot);
      const show = (text, value, time) => value ? `${text} at ${time}` : text;
      lines.push(`Slot ${slot}: ${show(old.action, old.value, old.time)} → ${show(texts.get(edit.value) ?? old.action, edit.value, edit.time)}`);
    }
    if (edits.some(([, edit]) => DISARMING.includes(edit.value))) lines.push('', 'The alarm will switch itself off at these times every day.');
    if (!window.confirm(`${lines.join('\n')}\n\n${WRITE_QUESTION}`)) return;
    this._write({
      type: 'jablotron80/setup/set_schedule', read_at: this._snapshot.read_at,
      slots: edits.map(([slot, edit]) => {
        const [hour, minute] = edit.value ? edit.time.split(':').map(Number) : [0, 0];
        return {slot, action: edit.value, hour, minute};
      }),
    }, slot => `Slot ${slot}`);
  }
  _edit(item, change) {
    // An empty slot has no time. Midnight must not be saved by accident.
    const edit = {value: item.value, time: item.value ? item.time : '', ...this._edits.get(item.slot), ...change};
    if (edit.value === item.value && (!edit.value || edit.time === item.time)) this._edits.delete(item.slot);
    else this._edits.set(item.slot, edit);
  }
  _dropEqualEdits() {
    for (const slot of [...this._edits.keys()]) {
      const item = this._snapshot?.schedule.find(entry => entry.slot === slot);
      if (item) this._edit(item, {}); else this._edits.delete(slot);
    }
    for (const key of [...this._choices.keys()]) {
      const item = this._item(key);
      if (item) this._choose(key, item, {}); else this._choices.delete(key);
    }
    for (const [key, value] of [...this._changes]) {
      const item = this._item(key);
      if (item) this._change(key, item, value); else this._changes.delete(key);
    }
    for (const [id, text] of [...this._textEdits]) {
      const item = this._texts?.texts.find(entry => entry.id === id);
      if (item) this._editText(item, text); else this._textEdits.delete(id);
    }
  }
  _schedule(data) {
    const editable = data.schedule_choices.length > 0;
    const write = el('button', {type: 'button', className: 'primary', textContent: 'Write schedule to panel', click: () => this._setSchedule()});
    const update = () => { write.disabled = this._reading || !this._edits.size; };
    const row = item => {
      if (!editable) return [String(item.slot), orMissing(item.action), item.value ? item.time : '–'];
      const edit = this._edits.get(item.slot) || item;
      const choices = data.schedule_choices.some(choice => choice.value === item.value)
        ? data.schedule_choices : [...data.schedule_choices, {value: item.value, text: item.action}];
      // Nothing is built anew while somebody types, so the keyboard focus stays.
      const time = el('input', {type: 'time', value: edit.value ? edit.time : '', disabled: this._reading || !edit.value, 'aria-label': `Time of slot ${item.slot}`,
        change: event => { this._edit(item, {time: event.target.value}); update(); }});
      const action = el('select', {disabled: this._reading, 'aria-label': `Action of slot ${item.slot}`,
        change: event => { const value = Number(event.target.value); this._edit(item, {value}); time.disabled = !value; time.value = value ? this._edits.get(item.slot)?.time ?? item.time : ''; update(); }},
      ...choices.map(choice => el('option', {value: String(choice.value), textContent: choice.text})));
      action.value = String(edit.value);
      return [String(item.slot), action, time];
    };
    update();
    return [
      ...(editable ? [el('div', {className: 'bar actions'}, write)] : []),
      el('h2', {textContent: 'Clock'}),
      el('div', {className: 'bar'}, el('span', {}, data.clock ? clockText(data) : missing()),
        el('button', {type: 'button', textContent: "Set to Home Assistant's time", disabled: this._reading, click: () => this._setClock()})),
      el('h2', {textContent: 'Schedule, repeated every day'}),
      ...list(data.schedule.map(row), data.missing.schedule, 'No schedule is set.', ['Slot', 'Action', 'Time']),
      ...(editable ? [] : [el('p', {className: 'note', textContent: 'The panel did not send its system split, so the schedule cannot be changed. Read again.'})]),
    ];
  }
  _item(key) {
    const [kind, id] = key.split(':'), data = this._snapshot;
    if (!data) return undefined;
    if (kind === 'setting') return data.settings.find(item => item.record === id);
    return (kind === 'device' ? data.devices : data.codes).find(item => item.id === Number(id));
  }
  _label(key) {
    const [kind, id] = key.split(':'), item = this._item(key);
    if (kind === 'setting') return item.name;
    if (kind === 'enrol') return `Address ${id}`;
    return `${item?.name || ''} (${kind === 'device' ? 'address' : 'position'} ${id})`.trim();
  }

  // What Home Assistant has
  _choose(key, item, change) {
    const edit = {in_ha: item.in_ha, name: item.name, type: item.type, ...this._choices.get(key), ...change};
    if (edit.in_ha === item.in_ha && (!edit.in_ha || (edit.name.trim() === item.name && edit.type === item.type))) this._choices.delete(key);
    else this._choices.set(key, edit);
  }
  _saveChoices() {
    if (this._reading || !this._choices.size) return;
    const wanted = kind => this._snapshot[`${kind}s`].map(item => ({item, key: `${kind}:${item.id}`, ...item, ...this._choices.get(`${kind}:${item.id}`)}));
    const all = [...wanted('device'), ...wanted('code')];
    const nameless = all.find(entry => entry.in_ha && !entry.name.trim());
    if (nameless) { this._complain(`Enter a name for ${this._label(nameless.key)}.`); return; }
    const lines = all.filter(entry => this._choices.has(entry.key)).map(entry =>
      `${!entry.item.in_ha ? 'Add' : entry.in_ha ? 'Change' : 'Remove'}: ${entry.name.trim()} (${entry.key.replace('device:', 'address ').replace('code:', 'position ')})`);
    if (all.some(entry => entry.item.in_ha && !entry.in_ha)) lines.push('', 'Automations and dashboards that use something removed stop working.');
    if (!window.confirm(`${lines.join('\n')}\n\nOnly Home Assistant is changed, not the panel. All entities of the alarm are unavailable for some seconds. Continue?`)) return;
    const message = {type: 'jablotron80/setup/choose', read_at: this._snapshot.read_at};
    const changed = kind => [...this._choices.keys()].some(key => key.startsWith(kind));
    if (changed('device')) message.devices = wanted('device').filter(entry => entry.in_ha).map(({id, name, type}) => ({id, name: name.trim(), type}));
    if (changed('code')) message.codes = wanted('code').filter(entry => entry.in_ha).map(({id, name}) => ({id, name: name.trim()}));
    this._write(message, () => 'Home Assistant', 'Saving, and starting the integration again…');
  }

  // What the panel stores
  _change(key, item, value) {
    const old = key.startsWith('setting:') ? {value: item.value} : {reaction: item.reaction_value, section: item.section_value};
    if (same(old, value)) this._changes.delete(key); else this._changes.set(key, value);
  }
  _changeText(key, value) {
    const item = this._item(key), data = this._snapshot, text = (choices, wanted) => choices.find(choice => choice.value === wanted)?.text;
    if (key.startsWith('setting:')) {
      const choice = item.choices.find(entry => entry.value === value.value);
      return [`${item.name}: ${item.text} → ${choice.text}`, ...(choice.warning ? [`   ${choice.warning}`] : [])];
    }
    const section = text(value.reaction === data.pg_control ? data.outputs : data.sections, value.section);
    const used = reaction => data.has_sections[key.split(':')[0]] || reaction === data.pg_control;
    return [`${this._label(key)}: ${[item.reaction, ...(used(item.reaction_value) ? [item.section] : [])].join(', ')} → ${[text(data.reactions, value.reaction), ...(used(value.reaction) ? [section] : [])].join(', ')}`];
  }
  _writeChanges() {
    if (this._reading || !this._changes.size) return;
    const changes = [...this._changes];
    if (this._changes.has('setting:66')) { this._writeSplit(); return; }
    if (!window.confirm(`${changes.flatMap(([key, value]) => this._changeText(key, value)).join('\n')}\n\n${SERVICE_QUESTION}`)) return;
    this._sendChanges(changes.map(([key, value]) => {
      const [kind, id] = key.split(':');
      return {kind, id: kind === 'setting' ? id : Number(id), ...value};
    }));
  }
  _sendChanges(changes) {
    return this._write({type: 'jablotron80/setup/change', read_at: this._snapshot.read_at, changes}, key => key === 'choice' ? 'Home Assistant' : this._label(key));
  }
  // The system split changes what sections, schedule and outputs mean, so it is written alone and all of that is shown before.
  async _writeSplit() {
    if (this._changes.size > 1 || this._edits.size) { this._complain('Write the system split alone: set the other changes back, or write them first. They can mean something else afterwards.'); return; }
    const value = this._changes.get('setting:66'), {missing, split_effects: effects} = this._snapshot;
    const lines = [...this._changeText('setting:66', value), '', 'This also changes:', ...effects[value.value].map(line => `• ${line}`),
      ...(missing.devices.length || missing.codes.length || missing.schedule.length ? ['Not everything was received, so this list is not complete.'] : []),
      '', 'Fire, panic, tamper and 24-hour alarms work as before. The integration starts again afterwards. Dashboards and automations that use the alarm may need changes.'];
    if (!window.confirm(`${lines.join('\n')}\n\n${SERVICE_QUESTION}`)) return;
    await this._sendChanges([{kind: 'setting', id: '66', ...value}]);
    if (this._item('setting:66')?.value !== value.value || !this._outcome) return;
    this._outcome.push('Now check the sections of all devices and codes and the schedule. Then arm and disarm once, and look whether the right detectors are active.');
    this._render(); this._showStatus();
  }
  _complain(text) { this._error = text; this._outcome = null; this._render(); this._showStatus(); }
  // The buttons at the top of a tab, and what to call after every edit. The edits of all tabs are written together.
  _actions(choices) {
    const write = el('button', {type: 'button', className: 'primary', click: () => this._writeChanges()});
    const save = choices && el('button', {type: 'button', textContent: 'Save to Home Assistant', click: () => this._saveChoices()});
    const update = () => {
      write.textContent = this._changes.size > 1 ? `Write ${this._changes.size} changes to panel` : 'Write to panel';
      write.disabled = this._reading || !this._changes.size;
      if (save) save.disabled = this._reading || !this._choices.size;
    };
    update();
    return [el('div', {className: 'bar actions'}, write, ...(save ? [save] : [])), update];
  }
  _settings(data) {
    const [actions, update] = this._actions(false);
    const value = item => {
      if (item.value === null) return [missing()];
      const text = item.text === null ? `Unknown (${item.value})` : item.text, key = `setting:${item.record}`;
      const known = item.choices.some(choice => choice.value === item.value);
      const note = item.note ? el('p', {className: 'note', textContent: item.note, hidden: this._changes.has(key)}) : null;
      // A closed list has no room for explanations, so the chosen value is explained below it.
      const about = el('p', {className: 'note about', 'aria-live': 'polite'});
      const explain = chosen => {
        const choice = item.choices.find(entry => entry.value === chosen);
        about.textContent = [choice ? choice.about : item.value_about, chosen !== item.value && choice?.warning].filter(Boolean).join(' ');
        about.hidden = !about.textContent;
      };
      explain(this._changes.get(key)?.value ?? item.value);
      const field = item.choices.length < (known ? 2 : 1) ? text : select(item.name, known ? item.choices : [{value: item.value, text}, ...item.choices],
        this._changes.get(key)?.value ?? item.value, this._reading, chosen => {
          this._change(key, item, {value: chosen}); if (note) note.hidden = this._changes.has(key); explain(chosen); update();
        });
      return [field, about, ...(note ? [note] : [])];
    };
    return [
      actions,
      ...[...new Set(data.settings.map(item => item.group))].flatMap(group => [
        el('h2', {textContent: group}),
        el('table', {className: 'settings'}, el('tbody', {}, ...data.settings.filter(item => item.group === group).map(item =>
          el('tr', {}, el('th', {scope: 'row'}, item.name, el('p', {className: 'note about', textContent: item.about})), el('td', {}, ...value(item)))))),
      ]),
    ];
  }
  // Cells for the reaction and the section of a device or code in the panel
  _reaction(key, item, data, update) {
    if (item.reaction_value === null || item.section_value === null) return [orMissing(item.reaction), orMissing(item.section)];
    const now = () => this._changes.get(key) || {reaction: item.reaction_value, section: item.section_value};
    const known = (choices, value, text) => choices.some(choice => choice.value === value) ? choices : [{value, text}, ...choices];
    const section = el('span', {});
    // Where sections do nothing, there is only a choice for PG control: its output.
    const used = data.has_sections[key.split(':')[0]];
    const showSection = () => section.replaceChildren(!used && now().reaction !== data.pg_control ? '–' : select(`${used ? 'Section' : 'Output'} of ${this._label(key)}`,
      known(now().reaction === data.pg_control ? data.outputs : data.sections, now().section, item.section), now().section, this._reading,
      value => { this._change(key, item, {...now(), section: value}); update(); }));
    showSection();
    return [select(`Reaction of ${this._label(key)}`, known(data.reactions, item.reaction_value, item.reaction), now().reaction, this._reading,
      value => {
        // What was an output must not stay behind as a section: C is what the manual tells to use then.
        const left = !used && now().reaction === data.pg_control && value !== data.pg_control;
        this._change(key, item, {reaction: value, section: value === item.reaction_value ? item.section_value : left ? 3 : now().section}); showSection(); update(); }), section];
  }
  // Cells for "is it in Home Assistant" and the name
  _use(key, item, update, chosen = () => {}) {
    const edit = this._choices.get(key) || item;
    // What exists already is renamed in Home Assistant, which keeps that name.
    const name = item.in_ha ? null : el('input', {type: 'text', value: edit.name, maxLength: 100, disabled: this._reading || !edit.in_ha,
      'aria-label': `Name of ${key.replace(':', ' ')}`, input: event => { this._choose(key, item, {name: event.target.value}); update(); }});
    const use = el('input', {type: 'checkbox', checked: edit.in_ha, disabled: this._reading, 'aria-label': `${key.replace(':', ' ')} in Home Assistant`,
      change: event => {
        this._choose(key, item, {in_ha: event.target.checked});
        if (name) name.disabled = !event.target.checked;
        chosen(event.target.checked); update();
      }});
    return [use, name || item.name];
  }
  _help(kind, data) {
    return el('details', {open: this._helpOpen, toggle: event => { this._helpOpen = event.target.open; }},
      el('summary', {textContent: `What do the reactions${data.has_sections[kind] ? ' and sections' : ''} mean?`}),
      ...data.help[kind].flatMap(part => [el('h3', {textContent: part.title}),
        ...(part.note ? [el('p', {className: 'note', textContent: part.note})] : []),
        ...(part.items.length ? [el('dl', {}, ...part.items.flatMap(item => [el('dt', {textContent: item.text}), el('dd', {textContent: item.about})]))] : [])]));
  }
  _hint(items, what) {
    const fresh = items.filter(item => !item.in_ha).length;
    return el('p', {className: 'note', textContent: (fresh ? `${fresh} of these ${what} ${fresh === 1 ? 'is' : 'are'} not in Home Assistant. ` : '') +
      `Tick the ${what} that Home Assistant should have, and save that with "Save to Home Assistant". The other columns belong to the panel: change them, then press "Write to panel".`});
  }
  _devices(data) {
    const [actions, update] = this._actions(true);
    const row = item => {
      const key = `device:${item.id}`, edit = this._choices.get(key) || item;
      const type = el('select', {disabled: this._reading || !edit.in_ha, 'aria-label': `Type of ${key.replace(':', ' ')}`,
        change: event => { this._choose(key, item, {type: event.target.value}); update(); }},
      // older versions stored unused inputs as "empty"
      ...[...data.device_types, ...(item.type === 'empty' ? [{value: 'empty', text: 'Empty'}] : [])].map(option => el('option', {value: option.value, textContent: option.text})));
      type.value = edit.type;
      const [use, name] = this._use(key, item, update, chosen => { type.disabled = !chosen; });
      const gone = !item.in_panel && !data.missing.devices.includes(item.id);
      return [use, String(item.id), name, type, el('span', {}, item.model || '–', ...(item.serial ? [el('div', {className: 'note', textContent: item.serial})] : [])),
        ...(gone ? ['Not in the panel any more', '–'] : this._reaction(key, item, data, update))];
    };
    return [
      actions,
      el('p', {}, 'Number of wired inputs: ', orMissing(data.wired_inputs)),
      this._hint(data.devices, 'devices'),
      el('p', {className: 'note', textContent: data.section_lines.device}),
      this._help('device', data),
      ...list(data.devices.map(row), data.missing.devices, 'No devices are enrolled.',
        ['In HA', 'Address', 'HA name', 'HA type', 'Model', 'Reaction', data.has_sections.device ? 'Section' : 'PG output']),
      ...this._enrolment(data),
    ];
  }
  _enrolment(data) {
    const wireless = data.devices.filter(item => item.in_panel && item.serial), taken = new Set(wireless.map(item => item.id));
    const free = Array.from({length: 50}, (_, index) => index + 1).filter(id => !taken.has(id) && !data.missing.devices.includes(id));
    const number = id => ({value: id, text: String(id)});
    const first = free.find(id => id > (data.wired_inputs ?? 0)) ?? free[0];
    const address = select('Address for the new device', free.map(number), free.includes(this._draft.address) ? this._draft.address : first, this._reading,
      value => { this._draft.address = value; });
    const code = el('input', {type: 'text', inputMode: 'numeric', maxLength: 8, placeholder: '8 digits', disabled: this._reading, 'aria-label': 'Production code',
      value: this._draft.production || '', input: event => { this._draft.production = event.target.value; }});
    const old = select('Device to remove', wireless.map(item => ({value: item.id, text: `${item.id}: ${item.name}`})), wireless[0]?.id, this._reading, () => {});
    const send = (id, digits) => this._sendChanges([{kind: 'enrol', id, production_code: digits}]);
    return [
      el('h2', {textContent: 'Wireless devices of the panel'}),
      el('p', {className: 'note', textContent: 'The production code is the last 8 digits below the bar code on the device. A wireless device at the address of a wired input switches that input off.'}),
      ...(free.length ? [el('div', {className: 'bar below'}, address, code, el('button', {type: 'button', textContent: 'Add to panel', disabled: this._reading, click: () => {
        if (!/^\d{8}$/.test(code.value) || code.value === '00000000') { this._complain('Enter the 8 digits of the production code.'); return; }
        if (window.confirm(`Add the device ${code.value} at address ${address.value} of the panel.\n\n${SERVICE_QUESTION}`)) send(Number(address.value), code.value);
      }}))] : []),
      ...(wireless.length ? [el('div', {className: 'bar below'}, old, el('button', {type: 'button', textContent: 'Remove from panel…', disabled: this._reading, click: () => {
        const answer = window.prompt(`The panel forgets this device, and it does not protect the house any more. Type its address (${old.value}) to remove it.\n\n${SERVICE_QUESTION}`);
        if (answer === null) return;
        if (answer.trim() !== old.value) { this._complain('This was not the address, so nothing was removed.'); return; }
        send(Number(old.value), '00000000');
      }}))] : []),
    ];
  }
  // Longer texts that were read keep their length.
  _longestText(item) { return Math.max(this._texts.max_length, item.text.length); }
  _editText(item, text) {
    if (text === item.text) this._textEdits.delete(item.id); else this._textEdits.set(item.id, text);
  }
  // Devices are 1–50 and users 301–350; the rest has no counterpart in Home Assistant.
  _nameOfText(id) {
    const group = Math.floor(id / 100), number = id % 100, data = this._snapshot;
    if (!number || (group !== 0 && group !== 3)) return undefined;
    const item = (group ? data.codes : data.devices).find(entry => entry.id === number);
    return item?.in_ha ? item.name : undefined;
  }
  _takeNames() {
    let left = 0;
    for (const item of this._texts.texts) {
      const name = this._nameOfText(item.id);
      if (name === undefined) continue;
      const text = keypadText(name).slice(0, this._texts.max_length).trim();
      if (text) this._editText(item, text); else left++;
    }
    this._error = null;
    this._outcome = [`In the fields now: texts to change: ${this._textEdits.size}. Nothing was sent yet. Long names were cut, so check them.`,
      ...(left ? [`Left out, because the keypads cannot show these letters: ${left}.`] : [])];
    this._render(); this._showStatus();
  }
  _writeTexts() {
    if (this._reading || !this._textEdits.size) return;
    const old = new Map(this._texts.texts.map(item => [item.id, item.text])), edits = [...this._textEdits].sort(([a], [b]) => a - b);
    const bad = edits.filter(([, text]) => !text.trim() || !sendable(text)).map(([id]) => id);
    if (bad.length) { this._complain(`A text must not be empty, and can have only letters, digits and common signs: ${bad.join(', ')}.`); return; }
    const long = this._texts.texts.filter(item => (this._textEdits.get(item.id) ?? '').trimEnd().normalize('NFC').length > this._longestText(item)).map(item => item.id);
    if (long.length) { this._complain(`These texts are too long; ${this._texts.max_length} characters are possible: ${long.join(', ')}.`); return; }
    if (!window.confirm(`${edits.map(([id, text]) => old.get(id) && old.get(id) !== text ? `${id}: ${old.get(id)} → ${text}` : `${id}: ${text}`).join('\n')}\n\n${this._texts.blind ? 'Open the covers of all keypads first. Nobody confirms these texts, so check them at the keypads afterwards.' : 'This is new and was not tried on many panels: texts can get lost.'}\n\n${SERVICE_QUESTION}`)) return;
    this._write({type: 'jablotron80/setup/set_texts', read_at: this._texts.read_at, texts: edits.map(([id, text]) => ({id, text}))}, id => `Text ${id}`);
  }
  // For a new keypad, or one that was asleep. The panel cannot tell what the keypads have.
  _sendAllTexts() {
    for (const item of this._texts.texts) if (item.text && !this._textEdits.has(item.id)) this._textEdits.set(item.id, item.text);
    this._writeTexts();
    if (!this._reading) { this._dropEqualEdits(); this._render(); }  // not sent
  }
  _keypadTexts() {
    const names = ['Devices', '', 'Panel, service code and communicator', 'Users', 'Status', 'Events and outputs', 'SMS', 'Display'];
    const texts = this._texts?.texts || [], groups = [...new Set(texts.map(item => Math.floor(item.id / 100)))];
    const write = el('button', {type: 'button', className: 'primary', click: () => this._writeTexts()});
    const update = () => {
      write.textContent = `${this._texts?.blind ? 'Send' : 'Write'} ${this._textEdits.size > 1 ? `${this._textEdits.size} ` : ''}texts to ${this._texts?.blind ? 'keypads' : 'communicator'}`;
      write.disabled = this._reading || !this._textEdits.size;
    };
    update();
    const row = item => {
      const field = el('input', {type: 'text', className: 'keypad', value: this._textEdits.get(item.id) ?? item.text, disabled: this._reading, 'aria-label': `Text ${item.id}`,
        maxLength: this._longestText(item), input: event => { this._editText(item, event.target.value); update(); }});
      return [item.about ? el('span', {}, String(item.id), el('div', {className: 'note about', textContent: item.about})) : String(item.id), field, ...([0, 3].includes(Math.floor(item.id / 100)) ? [this._nameOfText(item.id) ?? '–'] : [])];
    };
    const button = (textContent, click) => el('button', {type: 'button', textContent, disabled: this._reading, click});
    return [
      ...(texts.length ? [el('div', {className: 'bar actions'}, write)] : []),
      // Only the button that sends stays in view: on a phone these would cover much of the screen.
      el('div', {className: 'bar'},
        ...(texts.some(item => this._nameOfText(item.id) !== undefined) ? [button('Use the names of Home Assistant', () => this._takeNames())] : []),
        ...(this._texts?.blind && texts.some(item => item.text) ? [button('Send all again', () => this._sendAllTexts())] : []),
        button(this._texts?.blind ? 'Try to read the texts' : 'Read keypad texts', () => this._readTexts())),
      ...(this._texts?.blind ? [el('p', {textContent: 'Only a GSM or LAN communicator stores the keypad texts, and none answered here. The keypads themselves cannot be read. ' +
        'So the fields show what was sent from here before; an empty field does not mean that the keypad has no text. ' +
        'Open the covers of the keypads so that they are awake, fill in what you want to change, and send it. ' +
        'The keypads do not confirm it, so check the texts there.'})] : [
      el('p', {className: 'note', textContent: 'The texts that the keypads show, as stored in the communicator (GSM or LAN). This is new: please check whether they match your keypad.'}),
      el('p', {className: 'note', textContent: 'A keypad copies the texts while the communicator sends them, and only when it is awake: open its cover, then press "Read keypad texts". Do this after changing texts too.'})]),
      ...(this._texts?.missing.length ? [el('p', {className: 'error', textContent: `Not received completely: ${this._texts.missing.map(group => names[group] || `Group ${group}`).join('; ')}.`})] : []),
      ...groups.flatMap(group => [el('h2', {textContent: names[group] || `Group ${group}`}),
        table(['Number', 'Text', ...([0, 3].includes(group) ? ['HA name'] : [])], texts.filter(item => Math.floor(item.id / 100) === group).map(row))]),
      ...(this._texts?.unrecognised.length ? [el('h2', {textContent: 'Not recognised'}), el('pre', {textContent: this._texts.unrecognised.join('\n')})] : []),
    ];
  }
  async _readTexts() {
    if (this._reading || !window.confirm(QUESTION)) return;
    const revision = ++this._revision;
    this._reading = true; this._busyText = READING; this._error = null; this._outcome = null; this._render(); this._showStatus();
    try {
      const answer = await this._hass.callWS({type: 'jablotron80/setup/read_texts', entry_id: this._entry});
      if (revision !== this._revision) return;
      this._texts = answer.texts; this._reading = false; this._dropEqualEdits();
    } catch (error) {
      if (revision !== this._revision) return;
      await this._load();  // the fields for texts that cannot be read
      if (revision + 1 !== this._revision) return;
      this._fail(error);
    }
    this._render();
  }

  // The backup is what the page shows. It has no codes, card numbers or keys.
  _backup() {
    const {settings, schedule, devices, codes, read_at, clock, wired_inputs} = this._snapshot;
    const file = {format: 'jablotron80-setup', version: 1, read_at, clock, wired_inputs, settings, schedule, devices, codes, texts: this._texts?.texts || [], texts_missing: this._texts?.missing || []};
    return `data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(file, null, 1))}`;
  }
  // Puts the values of a backup into the fields. Nothing is sent before the user writes it.
  _restore(text) {
    let file;
    try { file = JSON.parse(text); } catch { file = null; }
    if (file?.format !== 'jablotron80-setup' || file.version !== 1) { this._complain('This is not a backup of this page.'); return; }
    const data = this._snapshot, number = value => Number.isInteger(value);
    const split = this._item('setting:66'), old = (file.settings || []).find(item => item.record === '66');
    if (split && number(old?.value) && old.value !== split.value) {
      this._complain(`This backup was made with another system split${typeof old.text === 'string' ? ` (${old.text})` : ''}, so its values mean something else. Change the system split first, then load the backup again.`); return;
    }
    let skipped = 0;
    for (const old of file.settings || []) {
      const item = this._item(`setting:${old.record}`);
      if (!item || item.value === null || old.value === null || old.value === item.value) continue;
      if (item.choices.some(choice => choice.value === old.value)) this._change(`setting:${old.record}`, item, {value: old.value}); else skipped++;
    }
    for (const [kind, items] of [['device', file.devices || []], ['code', file.codes || []]]) {
      for (const old of items) {
        const key = `${kind}:${old.id}`, item = this._item(key);
        // A reaction belongs to the device that had it, not to whatever is at this address now.
        if (!item?.in_panel || (kind === 'device' && item.serial !== old.serial) || item.reaction_value === null || item.section_value === null) { skipped++; continue; }
        const choices = old.reaction_value === data.pg_control ? data.outputs : data.sections;
        if (data.reactions.some(entry => entry.value === old.reaction_value) && choices.some(entry => entry.value === old.section_value)) {
          this._change(key, item, {reaction: old.reaction_value, section: old.section_value});
        } else skipped++;
      }
    }
    for (const old of file.schedule || []) {
      const item = data.schedule.find(entry => entry.slot === old.slot);
      if (!item || !number(old.value) || !/^\d\d:\d\d$/.test(old.time)) { skipped++; continue; }
      if (data.schedule_choices.some(choice => choice.value === old.value)) this._edit(item, {value: old.value, time: old.time}); else skipped++;
    }
    for (const old of (this._texts && file.texts) || []) {
      const item = this._texts.texts.find(entry => entry.id === old.id);
      if (item && typeof old.text === 'string' && old.text.trim()) this._editText(item, old.text); else skipped++;
    }
    this._error = null;
    this._outcome = [`In the fields now: settings and reactions to change: ${this._changes.size}, schedule slots to change: ${this._edits.size}, keypad texts to change: ${this._textEdits.size}. Nothing was sent yet.`,
      'Write the settings and reactions with "Write to panel", and the schedule and the keypad texts on their own tabs. Codes and new devices are not restored.',
      ...(file.texts?.length && !this._texts ? ['Read the keypad texts first, then load the backup again to restore them too.'] : []),
      ...(skipped ? [`Left out, because they do not fit this panel: ${skipped}.`] : [])];
    this._render(); this._showStatus();
  }
  _codes(data) {
    const [actions, update] = this._actions(true);
    const row = item => {
      const key = `code:${item.id}`, [use, name] = this._use(key, item, update);
      const gone = !item.in_panel && !data.missing.codes.includes(item.id);
      return [use, String(item.id), name, gone ? 'Not in the panel any more' : yesOrDash(item.has_code), yesOrDash(item.has_card),
        ...(gone ? ['–', '–'] : this._reaction(key, item, data, update)),
        el('button', {type: 'button', textContent: 'Remove…', 'aria-label': `Remove ${this._label(key)}`, disabled: this._reading || (!gone && data.missing.codes.length > 0), click: () => this._removeCode(item, gone)})];
    };
    return [
      actions,
      this._hint(data.codes, 'codes'),
      el('p', {className: 'note', textContent: data.section_lines.code}),
      this._help('code', data),
      ...list(data.codes.map(row), data.missing.codes, 'No user codes are set.', ['In HA', 'Position', 'HA name', 'Code', 'Card', 'Reaction', data.has_sections.code ? 'Section' : 'PG output', '']),
      ...this._codeForm(data),
    ];
  }
  // From the panel, and then from Home Assistant too. What the panel lost already is only removed here.
  _removeCode(item, gone) {
    const inHomeAssistant = item.in_ha ? 'Home Assistant forgets this user too: automations and dashboards that use it stop working, and all entities of the alarm are unavailable for some seconds.\n\n' : '';
    if (this._reading || !window.confirm(`Remove ${this._label(`code:${item.id}`)}.\n\n${gone ? '' : 'The panel forgets the code and the card of this position.\n\n'}${inHomeAssistant}${gone ? 'The panel is not changed. Continue?' : WRITE_QUESTION}`)) return;
    if (gone) {
      const codes = this._snapshot.codes.filter(entry => entry.in_ha && entry.id !== item.id).map(({id, name}) => ({id, name}));
      this._write({type: 'jablotron80/setup/choose', read_at: this._snapshot.read_at, codes}, () => 'Home Assistant', 'Saving, and starting the integration again…');
    } else this._sendCode(item.id, null);
  }
  _sendCode(id, code) {
    // By POST: WebSocket messages can end up in debug logs.
    this._write({read_at: this._snapshot.read_at, id, code}, key => key === 'choice' ? 'Home Assistant' : code === null ? 'Panel' : 'Code', undefined,
      body => this._hass.callApi('POST', 'jablotron80/panel_code', body));
  }
  _codeForm(data) {
    const names = new Map(data.codes.filter(item => item.in_panel).map(item => [item.id, item.name]));
    const lost = data.missing.codes.length > 0;  // nobody knows whether these positions are free
    const positions = Array.from({length: 50}, (_, index) => index + 1).filter(id => !data.missing.codes.includes(id)).map(id => ({value: id, text: names.has(id) ? `${id}: ${names.get(id)}` : `${id}: free`}));
    const position = select('Position of the code', positions, this._draft.position ?? positions.find(item => !names.has(item.value))?.value ?? 1, this._reading,
      value => { this._draft.position = value; });
    const field = label => el('input', {type: 'password', inputMode: 'numeric', maxLength: 4, autocomplete: 'new-password', placeholder: label, disabled: this._reading, 'aria-label': label});
    const code = field('New code'), again = field('Repeat the code');
    const who = () => names.has(Number(position.value)) ? `of ${names.get(Number(position.value))} (position ${position.value})` : `at position ${position.value}`;
    const send = value => {
      if (!window.confirm(`Set the code ${who()}.\n\n` +
        (names.has(Number(position.value)) ? 'If somebody saved the old code in their Home Assistant account, they have to change it there.\n\n' : '') + WRITE_QUESTION)) return;
      code.value = again.value = '';
      this._sendCode(Number(position.value), value);
    };
    return [
      el('h2', {textContent: 'Set a code'}),
      el('p', {className: 'note', textContent: 'The master and the service code can only be changed at the keypad.'}),
      ...(lost ? [el('p', {className: 'error', textContent: 'Not all codes were received, so none can be set. Read again.'})] : []),
      el('div', {className: 'bar below'}, position, code, again,
        el('button', {type: 'button', textContent: 'Set code', disabled: this._reading || lost, click: () => {
          if (!/^\d{4}$/.test(code.value) || code.value === '0000') { this._complain('A code has 4 digits, and must not be 0000.'); return; }
          if (code.value !== again.value) { this._complain('The two codes are different.'); return; }
          send(code.value);
        }})),
    ];
  }
  _fail(error) {
    this._reading = false;
    const text = error?.body?.message ?? error?.message;
    this._error = typeof text === 'string' ? text : 'Connection to Home Assistant was lost. Try again.';
  }
  _select(entry) {
    this._entry = entry; this._snapshot = null; this._texts = null; this._outcome = null; this._edits.clear(); this._choices.clear(); this._changes.clear(); this._textEdits.clear(); this._draft = {}; this._reading = false; this._error = null; this._loaded = false;
    this._render(); this._load();
  }

  _status() {
    if (this._error) return el('p', {className: 'error', role: 'alert', textContent: this._error});
    if (this._reading) return el('p', {role: 'status', textContent: this._busyText});
    if (!this._loaded) return el('p', {role: 'status', textContent: 'Loading…'});
    if (!this._entry) return el('p', {role: 'status', textContent: 'No alarm panel is loaded.'});
    if (!this._snapshot) return el('p', {role: 'status', textContent: 'Nothing has been read yet.'});
    return el('p', {className: 'note', role: 'status', textContent: `Last read: ${new Date(this._snapshot.read_at).toLocaleString()}`});
  }
  _content() {
    const pages = Object.entries(TABS).map(([name, build]) => [name, build(this._snapshot, this)]).filter(([, nodes]) => nodes);
    const [name, nodes] = pages.find(([tab]) => tab === this._tab) || pages[0];
    const tabs = pages.map(([tab]) => el('button', {
      type: 'button', role: 'tab', 'aria-selected': String(tab === name), textContent: tab,
      // the buttons are built anew, so keep the keyboard focus on the chosen one
      click: () => { this._tab = tab; this._render(); this._selectedTab.focus(); },
    }));
    this._selectedTab = tabs[pages.findIndex(([tab]) => tab === name)];
    return el('section', {},
      el('div', {className: 'tabs', role: 'tablist'}, ...tabs),
      el('div', {role: 'tabpanel', 'aria-label': name}, ...nodes));
  }
  _render() {
    if (!this._hass) return;
    const bar = el('div', {className: 'bar'});
    if (this._panels.length > 1) {
      const select = el('select', {'aria-label': 'Alarm panel', change: event => this._select(event.target.value)},
        ...this._panels.map(panel => el('option', {value: panel.entry_id, textContent: panel.title})));
      select.value = this._entry;
      bar.append(select);
    }
    bar.append(el('button', {type: 'button', className: 'primary', textContent: 'Read from panel',
      disabled: this._reading || !this._entry || !this._loaded, click: () => this._read()}));
    if (!this._loaded && this._error) bar.append(el('button', {type: 'button', textContent: 'Try again', click: () => this._load()}));

    if (this._snapshot) {
      bar.append(el('a', {className: 'button', href: this._backup(), download: `alarm-panel-${this._snapshot.read_at.slice(0, 10)}.json`, textContent: 'Download backup'}));
      const file = el('input', {type: 'file', accept: '.json,application/json', hidden: true, 'aria-label': 'Backup file',
        change: async event => { const chosen = event.target.files[0]; if (chosen) this._restore(await chosen.text()); }});
      bar.append(file, el('button', {type: 'button', textContent: 'Load backup…', disabled: this._reading, click: () => file.click()}));
    }
    this._top = el('section', {}, bar, this._status(),
      ...(this._outcome ? [el('ul', {role: 'status'}, ...this._outcome.map(line => el('li', {textContent: line})))] : []));
    const main = el('main', {}, this._top);
    if (this._snapshot) main.append(this._content());
    const header = el('header', {},
      el('button', {type: 'button', 'aria-label': 'Back', textContent: '←', click: () => window.history.back()}),
      el('h1', {textContent: 'Jablotron 80 alarm panel setup'}));
    this.shadowRoot.replaceChildren(el('style', {textContent: STYLE}), header, main);
  }
}
if (!customElements.get('jablotron-setup-panel')) customElements.define('jablotron-setup-panel', JablotronSetupPanel);

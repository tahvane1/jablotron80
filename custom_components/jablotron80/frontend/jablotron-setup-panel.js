/* Administrator's page: shows the settings stored in the control panel, changes its clock and
   schedule, and chooses which of its devices Home Assistant has.
   Names are typed by people, so everything is inserted as text, never as HTML. */
const STYLE = `
  :host { display:block; min-height:100vh; background:var(--primary-background-color); color:var(--primary-text-color);
    font-family:var(--paper-font-body1_-_font-family, var(--ha-font-family-body, sans-serif)); }
  header { display:flex; align-items:center; gap:12px; min-height:56px; padding:0 16px; box-sizing:border-box;
    background:var(--app-header-background-color, var(--primary-color)); color:var(--app-header-text-color, #fff); }
  h1 { font-size:20px; font-weight:400; margin:0; } header button { background:none; color:inherit; font-size:20px; }
  main { max-width:960px; margin:0 auto; padding:16px; box-sizing:border-box; }
  section { background:var(--card-background-color); border:1px solid var(--divider-color);
    border-radius:var(--ha-card-border-radius, 12px); padding:16px; margin-bottom:16px; }
  .bar { display:flex; flex-wrap:wrap; align-items:center; gap:12px; }
  .below { margin-top:16px; }
  button, select { min-height:44px; padding:0 16px; border-radius:8px; border:0; font:inherit; cursor:pointer;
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
  th, td { text-align:start; vertical-align:top; padding:8px 12px 8px 0; border-bottom:1px solid var(--divider-color); }
  th { font-weight:500; } thead th { color:var(--secondary-text-color); } .settings th { width:60%; font-weight:400; }
  .note, .missing { color:var(--secondary-text-color); } .missing { font-style:italic; }
  .error { color:var(--error-color); } p { margin:12px 0 0; } pre { margin:0; white-space:pre-wrap; }
`;
const UNPROTECTED = 'The panel must be disarmed. It does not protect the house while it is being ';
const QUESTION = `${UNPROTECTED}read, which can take a minute or two. Continue?`;
const WRITE_QUESTION = `${UNPROTECTED}changed and checked, which can take a few minutes. Continue?`;
const READING = 'Reading… Do not use the keypads.';
const RESULTS = {
  saved: 'saved', not_saved: 'NOT saved', not_sent: 'not sent, because an earlier change failed',
  unknown: 'unknown. Read the panel again, or check it at the keypad',
};
const DISARMING = [2, 5, 6];
const BUSY_POLL_MS = 3000;

function el(tag, properties = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(properties)) {
    if (name === 'click' || name === 'change' || name === 'input') node.addEventListener(name, value);
    else if (name.startsWith('aria-') || name === 'role' || name === 'scope') node.setAttribute(name, value);
    else node[name] = value;
  }
  node.append(...children);
  return node;
}
const missing = () => el('span', {className: 'missing', textContent: 'Not received'});
const orMissing = value => value === null || value === undefined ? missing() : String(value);
const yesOrDash = value => value === null || value === undefined ? missing() : value ? 'Yes' : '–';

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
function settingValue(item) {
  if (item.value === null) return [missing()];
  return [item.text === null ? `Unknown (${item.value})` : item.text,
    ...(item.note ? [el('p', {className: 'note', textContent: item.note})] : [])];
}
const TABS = {
  Settings: data => [...new Set(data.settings.map(item => item.group))].flatMap(group => [
    el('h2', {textContent: group}),
    el('table', {className: 'settings'}, el('tbody', {}, ...data.settings.filter(item => item.group === group).map(item =>
      el('tr', {}, el('th', {scope: 'row', textContent: item.name}), el('td', {}, ...settingValue(item)))))),
  ]),
  'Clock and schedule': (data, page) => page._schedule(data),
  Devices: (data, page) => page._devices(data),
  Codes: data => list(data.codes.map(item =>
    [String(item.id), item.name, yesOrDash(item.has_code), yesOrDash(item.has_card), orMissing(item.reaction), orMissing(item.section)]),
  data.missing.codes, 'No user codes are set.', ['Position', 'Name', 'Code', 'Card', 'Reaction', 'Section']),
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
    this._deviceEdits = new Map();  // address -> {in_ha, name, type}, only what differs
    this._edits = new Map();  // slot -> {value, time}, only what differs from the panel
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
      this._panels = answer.panels; this._entry = answer.entry_id; this._snapshot = answer.snapshot;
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
      this._snapshot = answer.snapshot; this._reading = false; this._dropEqualEdits();
    } catch (error) {
      if (revision !== this._revision) return;
      this._fail(error);
    }
    this._render();
  }
  async _write(message, names, busyText = 'Changing and checking… Do not use the keypads.') {
    const revision = ++this._revision;
    this._reading = true; this._busyText = busyText; this._error = null; this._outcome = null; this._render(); this._showStatus();
    try {
      const answer = await this._hass.callWS({entry_id: this._entry, ...message});
      if (revision !== this._revision) return;
      this._snapshot = answer.snapshot; this._reading = false; this._error = answer.problem;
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
        this._error = `Enter a time for slot ${slot}.`; this._outcome = null; this._render(); this._showStatus(); return;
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
    for (const id of [...this._deviceEdits.keys()]) {
      const item = this._snapshot?.devices.find(entry => entry.id === id);
      if (item) this._editDevice(item, {}); else this._deviceEdits.delete(id);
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
      el('h2', {textContent: 'Clock'}),
      el('div', {className: 'bar'}, el('span', {}, data.clock ? clockText(data) : missing()),
        el('button', {type: 'button', textContent: "Set to Home Assistant's time", disabled: this._reading, click: () => this._setClock()})),
      el('h2', {textContent: 'Schedule, repeated every day'}),
      ...list(data.schedule.map(row), data.missing.schedule, 'No schedule is set.', ['Slot', 'Action', 'Time']),
      ...(editable ? [el('div', {className: 'bar below'}, write)]
        : [el('p', {className: 'note', textContent: 'The panel did not send its system split, so the schedule cannot be changed. Read again.'})]),
    ];
  }
  _editDevice(item, change) {
    const edit = {in_ha: item.in_ha, name: item.name, type: item.type, ...this._deviceEdits.get(item.id), ...change};
    if (edit.in_ha === item.in_ha && (!edit.in_ha || (edit.name.trim() === item.name && edit.type === item.type))) this._deviceEdits.delete(item.id);
    else this._deviceEdits.set(item.id, edit);
  }
  _setDevices() {
    if (this._reading || !this._deviceEdits.size) return;
    const wanted = this._snapshot.devices.map(item => ({item, ...item, ...this._deviceEdits.get(item.id)}));
    const nameless = wanted.find(entry => entry.in_ha && !entry.name.trim());
    if (nameless) {
      this._error = `Enter a name for address ${nameless.id}.`; this._outcome = null; this._render(); this._showStatus(); return;
    }
    const lines = wanted.filter(entry => this._deviceEdits.has(entry.id)).map(entry =>
      `${!entry.item.in_ha ? 'Add' : entry.in_ha ? 'Change' : 'Remove'}: ${entry.name} (address ${entry.id})`);
    if (wanted.some(entry => entry.item.in_ha && !entry.in_ha)) lines.push('', 'Automations and dashboards that use a removed device stop working.');
    if (!window.confirm(`${lines.join('\n')}\n\nOnly Home Assistant is changed, not the panel. All entities of the alarm are unavailable for some seconds. Continue?`)) return;
    this._write({
      type: 'jablotron80/setup/set_devices', read_at: this._snapshot.read_at,
      devices: wanted.filter(entry => entry.in_ha).map(({id, name, type}) => ({id, name: name.trim(), type})),
    }, () => 'Devices in Home Assistant', 'Saving, and starting the integration again…');
  }
  _devices(data) {
    const save = el('button', {type: 'button', className: 'primary', textContent: 'Save to Home Assistant', click: () => this._setDevices()});
    const update = () => { save.disabled = this._reading || !this._deviceEdits.size; };
    const row = item => {
      const edit = this._deviceEdits.get(item.id) || item;
      // Existing devices are renamed in Home Assistant, which keeps that name.
      const name = item.in_ha ? null : el('input', {type: 'text', value: edit.name, maxLength: 100, disabled: this._reading || !edit.in_ha,
        'aria-label': `Name of address ${item.id}`, input: event => { this._editDevice(item, {name: event.target.value}); update(); }});
      const type = el('select', {disabled: this._reading || !edit.in_ha, 'aria-label': `Type of address ${item.id}`,
        change: event => { this._editDevice(item, {type: event.target.value}); update(); }},
      ...data.device_types.map(option => el('option', {value: option.value, textContent: option.text})));
      type.value = edit.type;
      const use = el('input', {type: 'checkbox', checked: edit.in_ha, disabled: this._reading, 'aria-label': `Address ${item.id} in Home Assistant`,
        change: event => {
          const chosen = event.target.checked;
          this._editDevice(item, {in_ha: chosen}); type.disabled = !chosen; if (name) name.disabled = !chosen; update();
        }});
      const gone = item.in_panel || data.missing.devices.includes(item.id) ? null : 'Not in the panel any more';
      return [use, String(item.id), name || item.name, type, item.model, item.serial || '–', gone || orMissing(item.reaction), gone ? '–' : orMissing(item.section)];
    };
    update();
    const fresh = data.devices.filter(item => !item.in_ha).length;
    return [
      el('p', {}, 'Number of wired inputs: ', orMissing(data.wired_inputs)),
      el('p', {className: 'note', textContent: (fresh ? `${fresh} of these devices ${fresh === 1 ? 'is' : 'are'} not in Home Assistant. ` : '') +
        'Tick the devices that Home Assistant should have. This does not change the panel.'}),
      ...list(data.devices.map(row), data.missing.devices, 'No devices are enrolled.',
        ['In HA', 'Address', 'Name', 'Type', 'Model', 'Serial number', 'Reaction', 'Section']),
      el('div', {className: 'bar below'}, save),
    ];
  }
  _fail(error) {
    this._reading = false;
    this._error = typeof error?.message === 'string' ? error.message : 'Connection to Home Assistant was lost. Try again.';
  }
  _select(entry) {
    this._entry = entry; this._snapshot = null; this._outcome = null; this._edits.clear(); this._deviceEdits.clear(); this._reading = false; this._error = null; this._loaded = false;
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

    this._top = el('section', {}, bar, this._status(),
      ...(this._outcome ? [el('ul', {role: 'status'}, ...this._outcome.map(line => el('li', {textContent: line})))] : []));
    const main = el('main', {}, this._top);
    if (this._snapshot) main.append(this._content());
    const header = el('header', {},
      el('button', {type: 'button', 'aria-label': 'Back', textContent: '←', click: () => window.history.back()}),
      el('h1', {textContent: 'Alarm panel setup'}));
    this.shadowRoot.replaceChildren(el('style', {textContent: STYLE}), header, main);
  }
}
if (!customElements.get('jablotron-setup-panel')) customElements.define('jablotron-setup-panel', JablotronSetupPanel);

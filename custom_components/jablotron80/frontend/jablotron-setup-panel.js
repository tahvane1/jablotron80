/* Administrator's page: shows the settings stored in the control panel. Read-only.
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
  button, select { min-height:44px; padding:0 16px; border-radius:8px; border:0; font:inherit; cursor:pointer;
    background:var(--secondary-background-color); color:var(--primary-text-color); }
  button.primary { background:var(--primary-color); color:var(--text-primary-color, #fff); }
  button:disabled { opacity:.5; cursor:default; }
  button:focus-visible, select:focus-visible { outline:3px solid var(--primary-color); outline-offset:2px; }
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
const QUESTION = 'The panel must be disarmed. It does not protect the house while it is being read, ' +
  'which can take a minute or two. Continue?';
const BUSY_POLL_MS = 3000;

function el(tag, properties = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(properties)) {
    if (name === 'click' || name === 'change') node.addEventListener(name, value);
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
function settingValue(item) {
  if (item.value === null) return missing();
  return item.text === null ? `Unknown (${item.value})` : item.text;
}
const TABS = {
  Settings: data => [...new Set(data.settings.map(item => item.group))].flatMap(group => [
    el('h2', {textContent: group}),
    el('table', {className: 'settings'}, el('tbody', {}, ...data.settings.filter(item => item.group === group).map(item =>
      el('tr', {}, el('th', {scope: 'row', textContent: item.name}), el('td', {}, settingValue(item)))))),
  ]),
  Schedule: data => list(
    data.schedule.map(item => [String(item.slot), orMissing(item.action), item.time]),
    data.missing.schedule, 'No schedule is set.', ['Slot', 'Action', 'Every day at']),
  Devices: data => [
    el('p', {}, 'Number of wired inputs: ', orMissing(data.wired_inputs)),
    ...list(data.devices.map(item =>
      [String(item.id), item.name, item.model, item.serial || '–', orMissing(item.reaction), orMissing(item.section)]),
    data.missing.devices, 'No devices are enrolled.', ['Address', 'Name', 'Model', 'Serial number', 'Reaction', 'Section']),
  ],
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
    this._panels = []; this._entry = null; this._snapshot = null; this._tab = 'Settings';
    this._reading = false; this._loaded = false; this._error = null;
    this._revision = 0;  // answers for an earlier selection are ignored
    this._timer = null;
  }
  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) { this._render(); this._load(); }
  }
  set narrow(narrow) {
    if (this._narrow === narrow) return;
    this._narrow = narrow; this._render();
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
    this._reading = true; this._error = null; this._render();
    try {
      const answer = await this._hass.callWS({type: 'jablotron80/setup/read', entry_id: this._entry});
      if (revision !== this._revision) return;
      this._snapshot = answer.snapshot; this._reading = false;
    } catch (error) {
      if (revision !== this._revision) return;
      this._fail(error);
    }
    this._render();
  }
  _fail(error) {
    this._reading = false;
    this._error = typeof error?.message === 'string' ? error.message : 'Connection to Home Assistant was lost. Try again.';
  }
  _select(entry) {
    this._entry = entry; this._snapshot = null; this._reading = false; this._error = null; this._loaded = false;
    this._render(); this._load();
  }
  _toggleMenu() { this.dispatchEvent(new CustomEvent('hass-toggle-menu', {bubbles: true, composed: true})); }

  _status() {
    if (this._error) return el('p', {className: 'error', role: 'alert', textContent: this._error});
    if (this._reading) return el('p', {role: 'status', textContent: 'Reading… Do not use the keypads.'});
    if (!this._loaded) return el('p', {role: 'status', textContent: 'Loading…'});
    if (!this._entry) return el('p', {role: 'status', textContent: 'No alarm panel is loaded.'});
    if (!this._snapshot) return el('p', {role: 'status', textContent: 'Nothing has been read yet.'});
    return el('p', {className: 'note', role: 'status', textContent: `Last read: ${new Date(this._snapshot.read_at).toLocaleString()}`});
  }
  _content() {
    const pages = Object.entries(TABS).map(([name, build]) => [name, build(this._snapshot)]).filter(([, nodes]) => nodes);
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

    const main = el('main', {}, el('section', {}, bar, this._status(), el('p', {className: 'note', textContent:
      'These values have not been checked against a real panel yet. Compare important ones with your keypad.'})));
    if (this._snapshot) main.append(this._content());
    const header = el('header', {});
    if (this._narrow) header.append(el('button', {type: 'button', 'aria-label': 'Menu', textContent: '☰', click: () => this._toggleMenu()}));
    header.append(el('h1', {textContent: 'Jablotron 80 setup'}));
    this.shadowRoot.replaceChildren(el('style', {textContent: STYLE}), header, main);
  }
}
if (!customElements.get('jablotron-setup-panel')) customElements.define('jablotron-setup-panel', JablotronSetupPanel);

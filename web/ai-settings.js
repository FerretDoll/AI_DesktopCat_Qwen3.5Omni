const api = '/api/ai-settings';
const index = document.querySelector('#index'), panels = document.querySelector('#panels');
const form = document.querySelector('#form'), feedback = document.querySelector('#feedback');
const save = document.querySelector('#save'), reload = document.querySelector('#reload');
const dialog = document.querySelector('#settingsDialog');
const close = document.querySelector('#closeSettings');
let revision = '', busy = false, stale = false, generation = 0;
let selectedGroup = 'access';
const editors = new Map();

function element(tag, text, className) {
  const el = document.createElement(tag);
  if (text) el.textContent = text;
  if (className) el.className = className;
  return el;
}

function changes() {
  const result = {};
  for (const [name, {field, input, clear}] of editors) {
    if (field.managed) continue;
    if (clear?.checked) result[name] = null;
    else if (field.secret ? !!input.value : input.value !== field.value) result[name] = input.value;
  }
  return result;
}

function status(text, error = false) {
  feedback.textContent = text;
  feedback.classList.toggle('error', error);
}

function updateControls() {
  const count = Object.keys(changes()).length;
  save.disabled = !count || busy || stale;
  if (!busy && !stale) status(count ? '有 ' + count + ' 项更改待保存' : '所有更改已保存到本机');
}

function addField(field) {
  const wide = field.secret || field.name.includes('URL') || field.name === 'DASHSCOPE_COMPAT_BASE' || field.name === 'DASHSCOPE_WORKSPACE_ID';
  const row = element('div', '', wide ? 'field wide' : 'field');
  const label = element('label', field.label);
  const input = document.createElement('input');
  input.id = field.name;
  input.spellcheck = false;
  input.disabled = field.managed;
  input.type = field.secret ? 'password' : 'text';
  input.autocomplete = field.secret ? 'new-password' : 'off';
  input.value = field.secret ? '' : field.value;
  label.htmlFor = input.id;
  row.append(label, input);
  let clear;
  let hint = '';
  if (field.secret) {
    input.placeholder = field.configured ? '••••••••（已配置，可输入新 Key）' : '输入 API Key';
    if (field.name === 'QWEN_COMPAT_API_KEY') hint = '百炼接口可使用通用密钥。自定义地址使用该提供商的密钥。';
    else if (!field.configured && field.name !== 'DASHSCOPE_API_KEY') hint = '留空时使用通用密钥。';
    if (field.configured && !field.managed) {
      const clearLabel = element('label', '', 'clear');
      clear = document.createElement('input');
      clear.type = 'checkbox';
      clearLabel.append(clear, document.createTextNode('清除已保存的密钥'));
      clear.onchange = () => { input.disabled = clear.checked; updateControls(); };
      row.append(clearLabel);
    }
  } else {
    input.placeholder = field.placeholder;
    if (field.hidden_value) hint = '当前值已隐藏，可以输入新值替换。';
    else if (field.name === 'DASHSCOPE_COMPAT_BASE') hint = '更换为其他提供商地址时，请同时填写对应的专用 Key。';
  }
  if (field.managed) hint = '由启动环境变量管理。';
  if (hint) {
    const help = element('small', hint);
    help.id = field.name + '-hint';
    input.setAttribute('aria-describedby', help.id);
    row.append(help);
  }
  editors.set(field.name, {field, input, clear});
  return row;
}

function showPanel(group) {
  selectedGroup = group;
  for (const button of index.children) {
    const current = button.dataset.group === group;
    button.setAttribute('aria-pressed', String(current));
    document.getElementById(button.getAttribute('aria-controls')).hidden = !current;
  }
}

function display(data) {
  revision = data.revision;
  editors.clear();
  index.replaceChildren();
  panels.replaceChildren();
  for (const group of data.groups) {
    const panel = document.createElement('section');
    panel.id = 'settings-' + group.id;
    const button = element('button', group.title);
    button.type = 'button';
    button.dataset.group = group.id;
    button.setAttribute('aria-controls', panel.id);
    button.onclick = () => showPanel(group.id);
    index.append(button);
    const title = element('h3', group.title);
    title.id = 'title-' + group.id;
    panel.setAttribute('aria-labelledby', title.id);
    const fields = element('div', '', 'fields');
    fields.append(...group.fields.map(addField));
    panel.append(title, element('p', group.description, 'description'), fields);
    panels.append(panel);
  }
  stale = false;
  reload.hidden = true;
  showPanel(selectedGroup);
}

async function load() {
  const request = ++generation;
  form.inert = true;
  save.disabled = true;
  reload.hidden = true;
  status('正在读取本机配置…');
  try {
    const response = await fetch(api, {cache: 'no-store'});
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (request !== generation) return;
    display(data);
    updateControls();
    status('已读取本机设置');
  } catch {
    if (request !== generation) return;
    stale = true;
    status('未能读取本机配置。', true);
    reload.hidden = false;
  } finally {
    if (request === generation) form.inert = false;
  }
}
form.addEventListener('input', updateControls);
form.addEventListener('submit', async event => {
  event.preventDefault();
  if (save.disabled) return;
  const request = generation;
  const patch = changes();
  busy = true;
  close.disabled = true;
  form.inert = true;
  save.disabled = true;
  status('正在保存…');
  try {
    const response = await fetch(api, {method: 'PATCH', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({revision, changes: patch})});
    if (request !== generation) return;
    if (response.status === 409) {
      stale = true;
      reload.hidden = false;
      throw new Error('其他窗口已修改设置。重新载入会放弃本页的待保存更改。');
    }
    const data = await response.json();
    if (request !== generation) return;
    if (!response.ok) throw new Error(data.error || '保存失败，请重试。');
    display(data);
    status('设置已保存到本机');
    dialog.dispatchEvent(new Event('settingssaved'));
  } catch (error) {
    if (request === generation) status(error.message || '无法连接本机服务。', true);
  } finally {
    if (request === generation) {
      busy = false;
      close.disabled = false;
      form.inert = false;
      save.disabled = stale || !Object.keys(changes()).length;
    }
  }
});
reload.onclick = load;

export function loadSettings() {
  if (!editors.size && !busy) load();
}

export function openSettings() {
  if (!dialog.open) dialog.showModal?.();
  load();
}

close.onclick = () => dialog.close();
dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
dialog.addEventListener('close', () => {
  generation++;
  busy = stale = false;
  close.disabled = false;
  selectedGroup = 'access';
  editors.clear();
  index.replaceChildren();
  panels.replaceChildren();
});

import {downloadPDF} from './report-download.js';

const el = id => document.getElementById(id);
let key = '';
let revision = null;
let working = false;
let dirty = false;
let policyBase = null;
let policyConflict = null;
let household = null;
let policyDevice = '';
let reportPDF;
let safetyDevices;
let safetyRequest = 0;
let safetyPolling = false;
let safetyRendered = '';
const status = text => { el('message').textContent = text; };

async function api(path, method = 'GET', body) {
  const response = await fetch('/api/portal' + path, {
    method, cache: 'no-store', redirect: 'error',
    headers: {'Authorization': 'Bearer ' + key, ...(body ? {'Content-Type': 'application/json'} : {})},
    ...(body ? {body: JSON.stringify(body)} : {}),
  });
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(data.error || '请求失败'),
    {status: response.status, current: data.current});
  return data;
}

function disconnect() {
  key = '';
  revision = null;
  dirty = false;
  policyBase = null;
  showPolicyConflict(null);
  household = null;
  policyDevice = '';
  safetyRequest++;
  showSafety();
  el('workspace').hidden = true;
  el('connection').hidden = false;
  el('report').replaceChildren();
  resetReportPDF();
  el('group').replaceChildren();
  for (const id of ['familyDevice', 'familyChild', 'deviceProfile', 'reportChild']) el(id).replaceChildren();
  for (const id of ['familyDeviceKey', 'newChildName', 'renameChildName']) el(id).value = '';
  el('familyLinkStatus').textContent = '';
  el('words').value = el('minutes').value = '';
  el('device').textContent = '';
  el('token').focus();
}

async function run(action) {
  if (working) return;
  working = true;
  safetyRequest++;
  for (const id of ['connection', 'workspace']) el(id).inert = true;
  status('');
  try { await action(); }
  catch (error) {
    if (error.status === 401) disconnect();
    status(error.message);
  } finally {
    working = false;
    for (const id of ['connection', 'workspace']) el(id).inert = false;
  }
}

function showDeviceStatus(data, safety) {
  el('deviceStatus').textContent = (data.online ? '设备在线' : '设备离线') +
    (data.day ? ' · ' + data.day + ' 已用 ' + Math.floor(data.seconds / 60) + ' 分钟' : ' · 尚未收到设备状态') +
    (data.locked && !safety ? ' · 高风险互动已暂停，需在设备本机验证' : '');
}

function showFamilyStatus(devices, children) {
  el('deviceStatus').textContent =
    `${children} 位儿童 · ${devices.length} 台设备 · ${devices.filter(device => device.online).length} 台在线`;
}

function showState(data, replacePolicy = false) {
  const cohort = data.role === 'cohort_teacher';
  const family = data.role === 'household_guardian';
  const role = {teacher: '教师', guardian: '家长', cohort_teacher: '联合班级 · 教师', household_guardian: '家庭账号'}[data.role];
  el('device').textContent = `${data.label} · ${role}`;
  el('familySection').hidden = el('childFilter').hidden = !family;
  el('groupFilter').hidden = cohort || family;
  if (family) {
    household = data;
    showFamilyStatus(data.devices, data.children.length);
    options(el('familyDevice'), '选择设备', data.devices);
    options(el('familyChild'), '选择儿童', data.children);
    options(el('reportChild'), '全部儿童', data.children);
    showLinks();
  } else {
    household = null;
    if (cohort) {
      el('deviceStatus').textContent =
        `已收到 ${data.coverage.synced}/${data.coverage.devices} 台设备的统计 · ${data.coverage.online} 台在线`;
    } else showDeviceStatus(data, data.safety);
  }
  showPolicy(family ? data.device : data.role === 'guardian' ? data : null, replacePolicy);
  safetyRequest++;
  showSafety(data.safety);
}

function showPolicy(data, replacePolicy = false) {
  el('policySection').hidden = !data;
  policyDevice = household && data ? el('familyDevice').value : '';
  if (!data) {
    policyBase = null;
    showPolicyConflict(null);
    return;
  }
  el('policyHeading').textContent = household ? `家长管控 · ${data.label}` : '家长管控';
  if (!dirty || replacePolicy) {
    revision = data.revision;
    policyBase = data.policy;
    if (el('minutes').value !== String(data.policy.daily_minutes)) el('minutes').value = data.policy.daily_minutes;
    const words = data.policy.words.join('\n');
    if (el('words').value !== words) el('words').value = words;
    dirty = false;
  }
  showPolicyConflict(dirty && data.revision !== revision ? data : null);
  const state = data.pending ? '等待设备确认' : data.last_seen ? '设备已确认当前设置' : '等待设备首次同步';
  const message = household && !data.online ? '设备离线 · ' + state : state;
  if (el('policyStatus').textContent !== message) el('policyStatus').textContent = message;
}

function showPolicyConflict(state) {
  policyConflict = state;
  el('policyConflict').hidden = !state;
  el('policySave').disabled = !!state;
  if (!state) { el('policyConflictDetail').textContent = ''; return; }
  const {daily_minutes: minutes, words} = state.policy;
  const message = '最新设置 · ' + (minutes ? `每日 ${minutes} 分钟` : '每日不限时') +
    ' · 封禁词 ' + (words.join('、') || '无');
  if (el('policyConflictDetail').textContent !== message) el('policyConflictDetail').textContent = message;
}

function resolvePolicyConflict(keepDraft) {
  if (!policyConflict || working) return;
  const minutes = el('minutes').value;
  const words = el('words').value;
  const keepMinutes = keepDraft && minutes !== String(policyBase.daily_minutes);
  const keepWords = keepDraft && words !== policyBase.words.join('\n');
  showPolicy(policyConflict, true);
  if (keepMinutes) el('minutes').value = minutes;
  if (keepWords) el('words').value = words;
  dirty = keepMinutes || keepWords;
  status(keepDraft ? '已保留编辑，请核对后保存。' : '已载入最新设置。');
}

function cell(tag, value) {
  const node = document.createElement(tag);
  node.textContent = value;
  return node;
}

function showSafety(devices) {
  safetyDevices = devices;
  el('safetySection').hidden = !Array.isArray(devices);
  if (!devices) {
    safetyRendered = '';
    el('safetyStatus').textContent = '';
    el('safetyList').replaceChildren();
    return;
  }
  const entries = devices.filter(item => item.locked || (item.incident && !item.incident.seen));
  const offline = devices.filter(item => !item.online).length;
  const message = entries.length ? `${entries.length} 台设备有接管提醒。` : '暂无待处理的接管提醒。';
  const summary = message + (offline ? ` ${offline} 台设备离线或尚未同步。` : '');
  if (el('safetyStatus').textContent !== summary) el('safetyStatus').textContent = summary;
  const signature = JSON.stringify(entries.map(({last_seen, ...entry}) => entry));
  if (signature === safetyRendered) return;
  safetyRendered = signature;
  el('safetyList').replaceChildren(...entries.map(device => {
    const item = document.createElement('li');
    const event = device.incident;
    const state = device.locked ? '互动已暂停，请在设备本机验证后继续。' : '最近同步时，设备互动已恢复。';
    item.append(cell('strong', device.label), cell('p', (device.online ? '' : '设备离线 · ') + state));
    if (event) {
      const when = new Date(event.opened * 1000).toLocaleString();
      item.append(cell('p', `触发于 ${when}${event.seen ? ' · 家长已查看' : ''}`));
      if (!event.seen) {
        const button = cell('button', '确认已查看');
        button.className = 'secondary';
        button.type = 'button';
        button.onclick = () => run(async () => {
          safetyRequest++;
          try {
            const updated = await api('/safety', 'POST', {device: device.id, incident: event.id});
            showSafety(safetyDevices.map(entry => entry.id === updated.id ? updated : entry));
          } catch (error) {
            if (error.status === 409) await refreshSafety();
            throw error;
          }
        });
        item.append(button);
      }
    }
    return item;
  }));
}

async function refreshSafety() {
  if (!key || !safetyDevices) return;
  const request = ++safetyRequest;
  try {
    const selected = household ? el('familyDevice').value : '';
    const data = await api('/safety' + (selected ? '?device=' + encodeURIComponent(selected) : ''));
    if (request !== safetyRequest) return;
    showSafety(data.devices);
    if (household) {
      const ids = new Set(data.devices.map(device => device.id));
      if (ids.size !== household.devices.length || household.devices.some(device => !ids.has(device.id))) {
        await run(() => load());
        return;
      }
      showFamilyStatus(data.devices, household.children.length);
      if (data.device && selected) showPolicy(data.device);
    } else if (data.device) {
      showDeviceStatus(data.device, data.devices);
      if (data.device.role === 'guardian') showPolicy(data.device);
    }
  } catch (error) {
    if (request !== safetyRequest) return;
    if (error.status === 401) { disconnect(); status(error.message); }
    else el('safetyStatus').textContent = '暂时无法更新，以下为上次读取的状态。';
  }
}

async function pollSafety() {
  if (document.hidden || working || safetyPolling || !safetyDevices) return;
  safetyPolling = true;
  try { await refreshSafety(); }
  finally { safetyPolling = false; }
}
setInterval(pollSafety, 10000);
document.addEventListener('visibilitychange', pollSafety);
window.addEventListener('online', pollSafety);

function options(select, placeholder, items) {
  const current = select.value;
  const entries = [{id: '', label: placeholder}, ...items].map(({id, label}) => {
    const option = cell('option', label);
    option.value = id;
    return option;
  });
  select.replaceChildren(...entries);
  select.value = entries.some(item => item.value === current) ? current : '';
}

function showLinks(resetName = false) {
  const device = household.devices.find(item => item.id === el('familyDevice').value);
  const child = household.children.find(item => item.id === el('familyChild').value);
  el('detachDevice').hidden = !device;
  el('renameChild').hidden = !child;
  if (resetName || !el('renameChildName').value) el('renameChildName').value = child?.label || '';
  const code = device && child && Object.keys(device.links).find(alias => device.links[alias] === child.id);
  el('unlinkProfile').hidden = !code;
  const available = device?.profiles.filter(alias => !device.links[alias]) || [];
  el('linkProfile').hidden = !device || !child || !!code || !available.length;
  options(el('deviceProfile'), '选择要关联的档案', available.map(id => ({id, label: id})));
  el('familyLinkStatus').textContent = !device || !child ? ''
    : code ? `已关联 ${code}${device.profiles.includes(code) ? '' : ' · 设备当前未同步此档案'}`
    : !device.synced ? '等待设备首次同步。'
    : available.length ? '请对照设备管理页显示的档案代号。' : '该设备暂无可关联的档案。';
}

const reportMetrics = [['completed', '完成'], ['correct', '首次答对'], ['hints', '提示'], ['unclear', '未听清']];

function table(title, label, rows, metrics = reportMetrics) {
  const result = document.createDocumentFragment();
  result.append(cell('h3', title));
  if (!rows.length) {
    result.append(cell('p', '这个周期暂无记录。'));
    return result;
  }
  const table = document.createElement('table');
  const header = table.createTHead().insertRow();
  for (const value of [label, ...metrics.map(([, heading]) => heading)]) {
    const item = cell('th', value);
    item.scope = 'col';
    header.append(item);
  }
  const body = table.createTBody();
  for (const row of rows) {
    const heading = cell('th', row.label);
    heading.scope = 'row';
    body.insertRow().append(heading, ...metrics.map(([field]) => cell('td', row[field])));
  }
  result.append(table);
  return result;
}

function showReport(report, role) {
  options(el('group'), '全部班级', (report?.groups || []).map(id => ({id, label: id})));
  const coverage = report?.coverage;
  if (coverage?.available === 0) {
    el('reportStatus').textContent = coverage.notice;
    el('report').replaceChildren();
    return;
  }
  const unit = role === 'cohort_teacher' ? '份档案' : '人';
  const taskLabel = report?.materials ? '题卡与辨色 ' : '';
  el('reportStatus').textContent = report ? `${taskLabel}${report.participated}/${report.learners.length} ${unit}参与 · 完成 ${report.completed} 次任务`
    : '设备完成首次同步后可查看。';
  const learnerLabel = role === 'household_guardian' ? '学习称呼' : '档案代号';
  const sections = report ? [table('按档案', learnerLabel, report.learners), table('按知识点', '知识点', report.skills)] : [];
  if (coverage) sections.unshift(cell('p', coverage.notice));
  if (report?.materials) {
    const {participated, learners, book, stroke, partial} = report.materials;
    sections.push(table('绘本与笔画', learnerLabel, learners, [['book', '跟读完成页数'], ['stroke', '笔画完成字数']]),
      cell('p', `绘本与笔画 ${participated}/${learners.length} 份档案参与 · 跟读 ${book} 页 · 描写 ${stroke} 字` +
        (role === 'household_guardian' ? ' · 按关联设备累计' : '') +
        (partial ? ' · 部分设备尚未同步练习统计' : '')));
  }
  el('report').replaceChildren(...sections);
}

function setDate(day) {
  const monthly = el('period').value === 'month';
  el('reportDate').type = monthly ? 'month' : 'date';
  el('dateLabel').textContent = monthly ? '月份' : '周内任一天';
  el('reportDate').value = monthly ? day.slice(0, 7) : day;
}

function resetReportPDF() {
  reportPDF = undefined;
  el('reportPDF').disabled = true;
}

function clearFilteredReport() {
  resetReportPDF();
  el('report').replaceChildren();
  el('reportStatus').textContent = '请选择「查看报告」读取当前筛选。';
}

async function load(initial = false) {
  resetReportPDF();
  const params = new URLSearchParams({period: el('period').value});
  if (!initial && el('reportDate').value) params.set('date', el('reportDate').value);
  if (el('group').value) params.set('group', el('group').value);
  if (el('familyDevice').value) params.set('device', el('familyDevice').value);
  if (el('reportChild').value) params.set('child', el('reportChild').value);
  let data;
  try {
    data = await api('?' + params);
  } catch (error) {
    if (error.status !== 404 || (!params.has('device') && !params.has('child'))) throw error;
    el('familyDevice').value = el('reportChild').value = '';
    dirty = false;
    showPolicy(null);
    params.delete('device');
    params.delete('child');
    data = await api('?' + params);
    status('已清除失效的设备或儿童筛选。');
  }
  el('connection').hidden = true;
  el('workspace').hidden = false;
  if (initial && data.day) setDate(data.day);
  showState(data);
  showReport(data.report, data.role);
  if (data.report) {
    const start = data.report.start;
    params.set('date', params.get('period') === 'month' ? start.slice(0, 7) : start);
    reportPDF = '/api/portal/report.pdf?' + params;
    el('reportPDF').disabled = false;
  }
}

el('signIn').onsubmit = event => {
  event.preventDefault();
  run(async () => {
    key = el('token').value.trim();
    el('token').value = '';
    await load(true);
  });
};
el('disconnect').onclick = () => { disconnect(); status('已退出。'); };
el('refresh').onclick = () => run(() => load());
el('policy').oninput = () => { dirty = true; };
el('keepPolicyDraft').onclick = () => resolvePolicyConflict(true);
el('useLatestPolicy').onclick = () => resolvePolicyConflict(false);
el('policy').onsubmit = event => {
  event.preventDefault();
  if (policyConflict) return;
  run(async () => {
    const update = {revision, daily_minutes: Number(el('minutes').value),
      words: el('words').value.split('\n').map(word => word.trim()).filter(Boolean)};
    try {
      if (household && (!policyDevice || policyDevice !== el('familyDevice').value)) {
        status('请重新选择要管理的设备。');
        return;
      }
      const route = household ? '/policy?device=' + encodeURIComponent(policyDevice) : '/policy';
      showPolicy(await api(route, 'POST', update), true);
      status('设置已保存。');
    } catch (error) {
      if (error.status === 409) {
        if (error.current) showPolicy(error.current);
        else await load();
      }
      throw error;
    }
  });
};
el('familyDevice').onchange = () => run(async () => {
  dirty = false;
  clearFilteredReport();
  showPolicy(null);
  showLinks();
  await load();
});
el('familyChild').onchange = () => showLinks(true);
el('reportChild').onchange = () => run(async () => {
  clearFilteredReport();
  await load();
});

async function changeFamily(action, fields, message, after = () => {}) {
  await api('/family', 'POST', {action, ...fields});
  after();
  await load();
  status(message);
}

el('attachDevice').onsubmit = event => {
  event.preventDefault();
  const key = el('familyDeviceKey').value.trim();
  el('familyDeviceKey').value = '';
  run(() => changeFamily('attach_device', {key}, '设备已加入家庭。'));
};
el('addChild').onsubmit = event => {
  event.preventDefault();
  run(() => changeFamily('add_child', {label: el('newChildName').value}, '儿童档案已保存。', () => {
    el('newChildName').value = '';
  }));
};
el('detachDevice').onclick = () => {
  if (!confirm('移出设备会解除该设备在此家庭的档案关联。继续吗？')) return;
  run(() => changeFamily('detach_device', {device: el('familyDevice').value}, '设备已移出家庭。', () => {
    dirty = false;
    el('familyDevice').value = '';
    showPolicy(null);
    showLinks();
  }));
};
el('renameChild').onsubmit = event => {
  event.preventDefault();
  run(() => changeFamily('rename_child', {child: el('familyChild').value, label: el('renameChildName').value}, '称呼已保存。'));
};
el('removeChild').onclick = () => {
  if (!confirm('移除家庭档案会解除其跨设备关联，设备上的学习记录仍会保留。继续吗？')) return;
  run(() => changeFamily('remove_child', {child: el('familyChild').value}, '家庭档案已移除。', () => {
    if (el('reportChild').value === el('familyChild').value) el('reportChild').value = '';
    el('familyChild').value = '';
    el('renameChildName').value = '';
    showLinks();
  }));
};
el('linkProfile').onsubmit = event => {
  event.preventDefault();
  run(() => changeFamily('link_profile', {child: el('familyChild').value, device: el('familyDevice').value,
    profile: el('deviceProfile').value}, '儿童档案已关联。'));
};
el('unlinkProfile').onclick = () => {
  if (!confirm('解除后，该设备档案会退出此儿童的跨设备报告。继续吗？')) return;
  run(() => changeFamily('unlink_profile', {child: el('familyChild').value, device: el('familyDevice').value}, '已解除档案关联。'));
};
el('reportForm').onsubmit = event => { event.preventDefault(); run(() => load()); };
el('reportPDF').onclick = () => run(async () => {
  await downloadPDF(reportPDF, {Authorization: 'Bearer ' + key});
  status('已生成 PDF。');
});
el('reportDate').oninput = el('group').onchange = clearFilteredReport;
el('period').onchange = () => {
  clearFilteredReport();
  const date = el('reportDate').value;
  setDate(date.length === 7 ? date + '-01' : date);
};

import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {createContext, runInContext, runInNewContext} from 'node:vm';

const source = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const origin = 'https://relay.example';
const device = {label: '远程伙伴', online: true, day: '2026-12-03', seconds: 20, locked: false};
const report = {groups: ['1'.repeat(20)], participated: 1, completed: 1, learners: [{label: '2'.repeat(20)}], skills: []};

test('each declared mini program page has a JSON configuration for registration', () => {
  const {pages} = JSON.parse(source('../miniprogram/app.json'));
  for (const path of pages) {
    const config = JSON.parse(source(`../miniprogram/${path}.json`));
    assert.ok(config && typeof config === 'object' && !Array.isArray(config), path);
  }
});

function app(respond, confirm = () => true, platform = 'ios') {
  let page;
  const requests = [];
  const downloads = [];
  const documents = [];
  const navigations = [];
  const timers = new Set();
  const vm = createContext({
    Page(definition) { page = definition; },
    setInterval(fn) { timers.add(fn); return fn; },
    clearInterval(fn) { timers.delete(fn); },
    wx: {getDeviceInfo: () => ({platform}), navigateTo: ({url}) => navigations.push(url), request(options) {
      requests.push(options);
      queueMicrotask(async () => options.success(await respond(options)));
    }, downloadFile(options) {
      downloads.push(options);
      options.success({statusCode: 200, tempFilePath: '/test/learning-report.pdf'});
    }, openDocument(options) {
      documents.push(options);
      options.success();
    }, showModal(options) {
      options.success({confirm: confirm(options)});
    }},
  });
  const service = {exports: {}};
  runInContext(`(function(module) {\n${source('../miniprogram/services/remote.js')}\n})`, vm)(service);
  runInContext(`(function(require) {\n${source('../miniprogram/pages/index/index.js')}\n})`, vm)(name => {
    assert.equal(name, '../../services/remote');
    return service.exports;
  });
  page.setData = changes => Object.assign(page.data, changes);
  return {page, requests, timers, downloads, documents, navigations};
}

test('only the developer simulator can open the fixed local USB workbench', () => {
  for (const platform of ['devtools', 'ios']) {
    const {page, navigations} = app(null, undefined, platform);
    page.onLoad();
    page.openLocalDebug();
    const inSimulator = platform === 'devtools';
    assert.deepEqual(navigations, inSimulator ? ['/pages/connect/index'] : []);
    let workbench;
    runInNewContext(source('../miniprogram/pages/connect/index.js'), {
      Page: definition => { workbench = definition; },
      wx: {getDeviceInfo: () => ({platform})},
    });
    workbench.setData = patch => Object.assign(workbench.data, patch);
    workbench.onLoad({url: 'https://unrelated.example'});
    const expected = inSimulator ? 'http://127.0.0.1:8081/?tab=hardware#usbPortSelect' : '';
    assert.equal(workbench.data.url, expected);
    workbench.handleLoadError();
    assert.equal(workbench.data.url, '');
    workbench.openWorkbench();
    assert.equal(workbench.data.url, expected);
  }
});

test('mini program guardian loads live status, saves policy and reads the selected report', async () => {
  const {page, requests} = app(options => {
    const guardian = {...device, role: 'guardian', pending: false, revision: 1,
      policy: {daily_minutes: 10, words: ['示例词']}, report};
    if (options.method === 'POST') {
      assert.equal(options.url, origin + '/api/portal/policy');
      assert.equal(JSON.stringify(options.data), '{"revision":1,"daily_minutes":18,"words":["新词"]}');
      return {statusCode: 200, data: {...guardian, pending: true, revision: 2, policy: options.data}};
    }
    return {statusCode: 200, data: guardian};
  });
  page.setData({origin, token: 'G'.repeat(43)});
  await page.signIn();
  assert.equal(requests[0].header.Authorization, 'Bearer ' + 'G'.repeat(43));
  assert.equal(page.data.connected, true);
  assert.equal(page.data.guardian, true);
  assert.equal(page.data.token, '');
  page.updateMinutes({detail: {value: '18'}});
  page.updateWords({detail: {value: '新词\n'}});
  await page.savePolicy();
  assert.equal(page.data.policyStatus, '等待设备确认');
  page.updatePeriod({detail: {value: '1'}});
  page.updateGroup({detail: {value: '1'}});
  await page.refresh();
  assert.equal(requests.at(-1).url, origin + '/api/portal?period=month&date=2026-12&group=' + report.groups[0]);
  assert.equal(page.data.report.completed, 1);
});

test('report filters and PDF stay on the same selection across a delayed response', async () => {
  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  const shown = {...device, role: 'teacher', report: {...report, start: '2026-11-30'}};
  let requests = 0;
  const {page, downloads} = app(async options => {
    requests++;
    if (requests === 2) await delayed;
    const start = new URL(options.url).searchParams.get('period') === 'month' ? '2026-12-01' : '2026-11-30';
    return {statusCode: 200, data: {...shown, report: {...shown.report, start}}};
  });
  page.setData({origin, token: 'T'.repeat(43)});
  await page.signIn();
  const inFlight = page.refresh();
  page.updatePeriod({detail: {value: '1'}});
  page.updateDate({detail: {value: '2026-11-17'}});
  page.updateGroup({detail: {value: '1'}});
  release();
  await inFlight;
  assert.equal(page.data.period, 0);
  assert.equal(page.data.date, device.day);
  assert.equal(page.data.groupIndex, 0);
  assert.equal(page.data.report.start, '2026-11-30');
  page.updatePeriod({detail: {value: '1'}});
  assert.equal(page.data.report, null);
  assert.equal(page.data.reportPDFReady, false);
  assert.equal(page.reportQuery, '');
  await page.openReport();
  assert.equal(downloads.length, 0);
  await page.refresh();
  await page.openReport();
  assert.match(downloads[0].url, /period=month&date=2026-12$/);
});

test('mini program teacher has read-only status and revoked credentials clear the active view', async () => {
  let revoked = false;
  const {page, requests} = app(() => revoked
    ? {statusCode: 401, data: {error: '凭据已撤销'}}
    : {statusCode: 200, data: {...device, role: 'teacher', report}});
  page.setData({origin: 'http://relay.example', token: 'T'.repeat(43)});
  await page.signIn();
  assert.equal(requests.length, 0);
  page.setData({origin, token: 'T'.repeat(43)});
  await page.signIn();
  assert.equal(page.data.guardian, false);
  assert.equal(page.data.report.participated, 1);
  revoked = true;
  await page.refresh();
  assert.equal(page.data.connected, false);
  assert.equal(page.data.report, null);
  assert.equal(page.data.message, '凭据已撤销');
});

test('foreground status confirms a saved policy without resetting a policy draft or report', async () => {
  const id = 'a'.repeat(32);
  const shownReport = {...report, start: '2026-12-01'};
  let pending = false, online = true, revision = 0, minutes = 10;
  const {page, requests} = app(options => {
    if (options.method === 'POST') {
      assert.equal(options.data.revision, 0);
      revision = 1;
      pending = true;
      online = false;
      minutes = options.data.daily_minutes;
    }
    const state = {...device, role: 'guardian', online, last_seen: 1796245800,
      revision, pending, policy: {daily_minutes: minutes, words: []}};
    const safety = [{...device, id, online}];
    if (options.url.endsWith('/safety')) return {statusCode: 200, data: {devices: safety, device: state}};
    return {statusCode: 200, data: options.method === 'POST' ? state : {...state, safety, report: shownReport}};
  });
  page.setData({origin, token: 'G'.repeat(43)});
  await page.signIn();
  page.updateMinutes({detail: {value: '18'}});
  await page.savePolicy();
  assert.equal(page.data.policyStatus, '等待设备确认');
  await page.refreshSafety();
  assert.match(page.data.status, /设备离线/);
  const reportQuery = page.reportQuery;
  page.updateMinutes({detail: {value: '22'}});
  page.updateWords({detail: {value: '正在编辑的词'}});
  online = true;
  pending = false;
  revision = 2;
  minutes = 15;
  await page.refreshSafety();
  assert.equal(page.data.policyStatus, '设备已确认当前设置');
  assert.match(page.data.status, /设备在线/);
  assert.equal(page.data.minutes, '22');
  assert.equal(page.data.words, '正在编辑的词');
  assert.equal(page.revision, 1);
  assert.equal(page.data.report, shownReport);
  assert.equal(page.reportQuery, reportQuery);
  assert.equal(requests.filter(request => request.url.includes('?period')).length, 1);
});

test('concurrent policy saves keep the draft until the guardian reviews the new settings', async () => {
  const idle = {...device, id: 'a'.repeat(32)};
  let state = {...device, role: 'guardian', last_seen: 1796245800, revision: 0, pending: false,
    policy: {daily_minutes: 10, words: ['原设置']}};
  const writes = [];
  const {page, requests} = app(options => {
    if (options.method === 'POST') {
      writes.push(options.data);
      if (state.revision !== options.data.revision) {
        return {statusCode: 409, data: {error: '设置已有更新，请核对后再保存。', current: state}};
      }
      state = {...state, revision: state.revision + 1, pending: true,
        policy: {daily_minutes: options.data.daily_minutes, words: options.data.words}};
      return {statusCode: 200, data: state};
    }
    return {statusCode: 200, data: options.url.endsWith('/safety') ? {devices: [idle], device: state}
      : {...state, safety: [idle], report}};
  });
  page.setData({origin, token: 'G'.repeat(43)});
  await page.signIn();
  page.updateMinutes({detail: {value: '18'}});
  state = {...state, revision: 1, policy: {daily_minutes: 12, words: ['另一位家长更新的词']}};
  await page.savePolicy();
  assert.equal(page.data.minutes, '18');
  assert.equal(page.data.words, '原设置');
  assert.match(page.data.policyConflict, /12 分钟.*另一位家长更新的词/s);
  assert.equal(page.revision, 0);
  await page.savePolicy();
  assert.equal(writes.length, 1);
  page.keepPolicyDraft();
  assert.equal(page.data.minutes, '18');
  assert.equal(page.data.words, '另一位家长更新的词');
  assert.equal(writes.length, 1);
  await page.savePolicy();
  assert.equal(JSON.stringify(writes.at(-1)),
    '{"revision":1,"daily_minutes":18,"words":["另一位家长更新的词"]}');

  page.updateWords({detail: {value: '第二份草稿'}});
  state = {...state, revision: 3, policy: {daily_minutes: 25, words: ['最新设置']}};
  await page.refreshSafety();
  page.useLatestPolicy();
  assert.equal(page.data.minutes, '25');
  assert.equal(page.data.words, '最新设置');
  assert.equal(page.data.policyConflict, '');
  assert.equal(requests.filter(request => request.url.includes('?period')).length, 1);
});

test('mini program cohort credential displays device coverage and a read-only class report', async () => {
  const {page, requests} = app(() => ({statusCode: 200, data: {role: 'cohort_teacher', label: '跨设备星星班',
    coverage: {devices: 3, synced: 2, online: 1}, day: device.day, report: {...report, groups: []}}}));
  page.setData({origin, token: 'C'.repeat(43)});
  await page.signIn();
  assert.equal(page.data.cohort, true);
  assert.equal(page.data.guardian, false);
  assert.match(page.data.status, /2\/3 台设备/);
  page.updatePeriod({detail: {value: '1'}});
  await page.refresh();
  assert.equal(requests.at(-1).url, origin + '/api/portal?period=month&date=2026-12');
  page.disconnect();
  assert.equal(page.data.cohort, false);
});

test('mini program household scopes reports, linking and policy saves to the selected device and child', async () => {
  const first = 'a'.repeat(32), second = 'b'.repeat(32), child = 'c'.repeat(32), profile = 'f'.repeat(20);
  let linked = false, retired = false;
  const {page, requests} = app(options => {
    const path = new URL(options.url);
    const active = path.searchParams.get('device');
    const policy = {...device, label: active === first ? '家庭设备一' : '家庭设备二', role: 'guardian', revision: 0,
      policy: {daily_minutes: active === first ? 10 : 20, words: []}};
    const devices = [{id: first, label: '家庭设备一', online: true, synced: true, profiles: [], links: {}}];
    if (!retired) devices.push({id: second, label: '家庭设备二', online: false, synced: true,
      profiles: [profile], links: linked ? {[profile]: child} : {}});
    if (path.pathname.endsWith('/safety')) return {statusCode: 200, data: {devices}};
    if (retired && active === second) return {statusCode: 404, data: {error: '设备不在此家庭'}};
    if (options.method === 'POST' && path.pathname.endsWith('/family')) {
      assert.equal(options.data.child, child);
      assert.equal(options.data.device, second);
      if (options.data.action === 'link_profile') assert.equal(options.data.profile, profile);
      linked = options.data.action === 'link_profile';
      return {statusCode: 200, data: {ok: true}};
    }
    if (options.method === 'POST') {
      assert.equal(active, second);
      assert.equal(options.data.daily_minutes, 25);
      return {statusCode: 200, data: {...policy, policy: {...policy.policy, daily_minutes: 25}, pending: true}};
    }
    return {statusCode: 200, data: {label: '测试家庭', role: 'household_guardian', day: device.day,
      devices, safety: devices, children: [{id: child, label: '孩子 A'}], device: active ? policy : null,
      report: {...report, groups: [], completed: retired ? 0 : report.completed}}};
  });
  page.setData({origin, token: 'F'.repeat(43)});
  await page.signIn();
  assert.equal(page.data.family, true);
  assert.equal(page.data.guardian, false);
  await page.updateDevice({detail: {value: '1'}});
  assert.equal(page.data.minutes, '10');
  await page.updateDevice({detail: {value: '2'}});
  await page.updateChild({detail: {value: '1'}});
  assert.equal(page.data.minutes, '20');
  assert.equal(new URL(requests.at(-1).url).searchParams.get('child'), child);
  page.updateManagedChild({detail: {value: '1'}});
  page.updateProfileIndex({detail: {value: '1'}});
  await page.linkProfile();
  assert.equal(page.data.linked, true);
  page.updateMinutes({detail: {value: '25'}});
  await page.savePolicy();
  assert.equal(page.data.family, true);
  assert.equal(page.data.policyStatus, '等待设备确认');
  assert.equal(page.data.deviceLabel, '家庭设备二');
  retired = true;
  await page.refreshSafety();
  assert.equal(page.data.householdDevices.some(device => device.id === second), false);
  assert.equal(page.data.deviceIndex, 0);
  assert.equal(page.data.guardian, false);
  assert.equal(page.data.report.completed, 0);
  page.disconnect();
  assert.equal(page.data.family, false);
  assert.equal(page.data.householdChildren.length, 0);
});

test('household edits keep management and report selections separate and confirm removals', async () => {
  const deviceId = 'a'.repeat(32), first = 'b'.repeat(32), second = 'c'.repeat(32);
  let devices = [{id: deviceId, label: '家庭设备', online: true, synced: true, links: {}, profiles: []}];
  let children = [{id: first, label: 'A'}, {id: second, label: 'B'}];
  let confirmed = false;
  const writes = [];
  const {page, requests, downloads} = app(options => {
    const path = new URL(options.url);
    if (options.method === 'POST') {
      const data = {...options.data};
      writes.push(data);
      if (data.action === 'rename_child') {
        children = children.map(child => child.id === data.child ? {...child, label: data.label} : child)
          .sort((a, b) => a.label.localeCompare(b.label));
      }
      if (data.action === 'remove_child') children = children.filter(child => child.id !== data.child);
      if (data.action === 'detach_device') devices = devices.filter(item => item.id !== data.device);
      return {statusCode: 200, data: {ok: true}};
    }
    return {statusCode: 200, data: {role: 'household_guardian', label: '家庭', day: device.day,
      safety: devices, devices, children, device: path.searchParams.has('device') ? {...device, revision: 0,
        policy: {daily_minutes: 10, words: []}} : null, report: {...report, start: '2026-11-30', groups: []}}};
  }, () => confirmed);
  const selector = index => ({detail: {value: String(index)}});
  page.setData({origin, token: 'F'.repeat(43)});
  await page.signIn();
  await page.updateDevice(selector(1));
  await page.updateChild(selector(2));
  const requestCount = requests.length;
  page.updateManagedChild(selector(1));
  assert.equal(requests.length, requestCount);
  assert.equal(page.data.renameName, 'A');
  page.updateRenameName({detail: {value: ' Z '}});
  await page.renameChild();
  assert.deepEqual(writes[0], {action: 'rename_child', child: first, label: 'Z'});
  assert.equal(page.data.managedChildIndex, 2);
  assert.equal(page.data.renameName, 'Z');
  assert.equal(page.data.householdChildren[page.data.childIndex].id, second);
  await page.openReport();
  assert.equal(new URL(downloads.at(-1).url).searchParams.get('child'), second);

  await page.removeChild();
  await page.detachDevice();
  assert.equal(writes.length, 1);
  confirmed = true;
  await page.removeChild();
  assert.deepEqual(writes[1], {action: 'remove_child', child: first});
  assert.equal(page.data.managedChildIndex, 0);
  assert.equal(page.data.householdChildren[page.data.childIndex].id, second);
  page.updateManagedChild(selector(1));
  await page.removeChild();
  assert.equal(page.data.childIndex, 0);
  assert.equal(new URL(requests.at(-1).url).searchParams.has('child'), false);
  await page.detachDevice();
  assert.deepEqual(writes.at(-1), {action: 'detach_device', device: deviceId});
  assert.equal(page.data.deviceIndex, 0);
  assert.equal(page.data.guardian, false);
  assert.equal(new URL(requests.at(-1).url).searchParams.has('device'), false);
});

test('mini program safety alerts update in the foreground and acknowledgment leaves the device paused', async () => {
  const id = 'a'.repeat(32), incident = 'b'.repeat(32);
  let locked = false;
  let seen = null;
  const current = () => ({...device, id, locked, incident: locked ? {id: incident, opened: 1796226632, seen} : null});
  const {page, requests, timers} = app(options => {
    if (options.url.endsWith('/safety') && options.method === 'POST') {
      assert.deepEqual({...options.data}, {device: id, incident});
      seen = 1796226640;
      return {statusCode: 200, data: current()};
    }
    const data = options.url.endsWith('/safety') ? {devices: [current()]} : {
      ...device, role: 'guardian', safety: [current()], revision: 0, policy: {daily_minutes: 0, words: []}, report,
    };
    return {statusCode: 200, data};
  });
  page.setData({origin, token: 'G'.repeat(43)});
  await page.signIn();
  assert.equal(page.data.safetyAlerts.length, 0);
  page.onShow();
  assert.equal(timers.size, 1);
  await new Promise(resolve => setImmediate(resolve));
  locked = true;
  for (const trigger of timers) trigger();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(page.data.safetyAlerts[0].state, /互动已暂停/);
  assert.equal(page.data.safetyAlerts[0].canSee, true);
  await page.markSafetySeen({currentTarget: {dataset: {device: id, incident}}});
  assert.equal(page.data.safetyAlerts[0].canSee, false);
  assert.match(page.data.safetyAlerts[0].state, /在设备本机验证/);
  assert.match(page.data.safetyAlerts[0].notice, /家长已查看/);
  page.onHide();
  assert.equal(timers.size, 0);
  locked = false;
  page.onShow();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page.data.safetyAlerts.length, 0);
  assert.equal(requests.at(-1).url, origin + '/api/portal/safety');
  page.onUnload();
  assert.equal(timers.size, 0);
});

test('a delayed household status response cannot replace another selected device', async () => {
  const first = 'a'.repeat(32), second = 'b'.repeat(32);
  const devices = [{id: first, label: '家庭设备一', online: true, profiles: [], links: {}},
    {id: second, label: '家庭设备二', online: false, profiles: [], links: {}}];
  let deliverFirst;
  const {page} = app(options => {
    const path = new URL(options.url);
    const selected = path.searchParams.get('device');
    const current = devices.find(item => item.id === selected);
    const policy = current ? {...current, role: 'guardian', revision: 1, pending: !current.online, last_seen: 1,
      policy: {daily_minutes: selected === first ? 10 : 20, words: []}} : null;
    if (path.pathname.endsWith('/safety')) {
      if (selected === first) return new Promise(resolve => {
        deliverFirst = () => resolve({statusCode: 200, data: {devices, device: policy}});
      });
      assert.equal(selected, second);
      return {statusCode: 200, data: {devices, device: {...policy, online: true, pending: false}}};
    }
    return {statusCode: 200, data: {label: '家庭', role: 'household_guardian', devices,
      children: [], safety: devices, device: policy, report}};
  });
  page.setData({origin, token: 'F'.repeat(43)});
  await page.signIn();
  await page.updateDevice({detail: {value: '1'}});
  const oldStatus = page.refreshSafety();
  await page.updateDevice({detail: {value: '2'}});
  assert.match(page.data.policyStatus, /设备离线.*等待设备确认/);
  deliverFirst();
  await oldStatus;
  assert.equal(page.data.deviceLabel, '家庭设备二');
  assert.equal(page.data.minutes, '20');
  await page.refreshSafety();
  assert.equal(page.data.policyStatus, '设备已确认当前设置');
  assert.equal(page.policyDevice, second);
});

test('mini program opens the displayed report PDF with its authenticated period and group', async () => {
  const {page, downloads, documents} = app(options => {
    const monthly = new URL(options.url).searchParams.get('period') === 'month';
    return {statusCode: 200, data: {...device, role: 'teacher', report: {...report,
      start: monthly ? '2026-12-01' : '2026-11-30',
      materials: {book: monthly ? 4 : 1, stroke: 2, participated: 1, partial: false,
        learners: [{label: report.learners[0].label, book: monthly ? 4 : 1, stroke: 2}]}}}};
  });
  page.setData({origin, token: 'T'.repeat(43)});
  await page.signIn();
  assert.equal(page.data.report.materials.book, 1);
  page.updatePeriod({detail: {value: '1'}});
  await page.openReport();
  assert.equal(downloads.length, 0);
  page.updateGroup({detail: {value: '1'}});
  await page.refresh();
  assert.equal(page.data.report.materials.learners[0].book, 4);
  await page.openReport();
  assert.equal(downloads[0].url, origin + '/api/portal/report.pdf?period=month&date=2026-12&group=' + report.groups[0]);
  assert.equal(downloads[0].header.Authorization, 'Bearer ' + 'T'.repeat(43));
  assert.equal(documents[0].fileType, 'pdf');
  assert.equal(documents[0].filePath, '/test/learning-report.pdf');
});

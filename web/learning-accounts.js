import {downloadPDF} from './report-download.js';

export function LearningAccountsPanel({api, post, onLearner}) {
  const el = id => document.getElementById(id);
  const endpoint = '/api/embodied/learning/';
  const session = {manage: false, learner: null};
  let roster = {profiles: [], classes: []};
  let busy = false;
  let version = 0;
  let hubPage = 1;
  const text = (tag, value) => {
    const node = document.createElement(tag);
    node.textContent = value;
    return node;
  };
  function choices(id, first, items, value) {
    const select = el(id);
    const options = [['', first], ...items].map(([key, name]) => {
      const option = text('option', name);
      option.value = key;
      return option;
    });
    select.replaceChildren(...options);
    select.value = options.some(option => option.value === value) ? value : '';
  }
  function apply(data) {
    const changed = JSON.stringify(data.learner) !== JSON.stringify(session.learner);
    Object.assign(session, data);
    const label = session.learner ? '正在学习 · ' + session.learner.name : '验证后可创建档案并查看班级汇总。';
    el('rosterSelected').textContent = el('eduLearner').textContent = label;
    el('rosterLogin').hidden = session.manage;
    el('rosterManage').hidden = !session.manage;
    for (const id of ['eduLearner', 'eduExitLearner', 'rosterExitLearner']) el(id).hidden = !session.learner;
    if (!session.manage) {
      roster = {profiles: [], classes: []};
      for (const id of ['rosterLearner', 'rosterClass', 'rosterMembership', 'classReportGroup']) el(id).replaceChildren();
      el('rosterName').value = el('rosterClassName').value = '';
      resetSummary();
      el('smarteduSearch').hidden = true;
      el('smarteduParent').value = '0';
      resetHub();
    }
    if (changed) onLearner(session.learner);
  }
  function setMessage(message) { el('rosterMessage').textContent = message; }
  async function run(work) {
    if (busy) return;
    busy = true;
    ++version;
    for (const id of ['rosterLogin', 'rosterManage', 'rosterExitLearner', 'eduExitLearner']) el(id).inert = true;
    setMessage('');
    try { await work(); }
    catch (error) {
      if (error.status === 401) apply({...session, manage: false});
      setMessage(error.message);
    } finally {
      busy = false;
      for (const id of ['rosterLogin', 'rosterManage', 'rosterExitLearner', 'eduExitLearner']) el(id).inert = false;
    }
  }
  function resetSummary() {
    const link = el('classReportDownload');
    el('classReportPDF').hidden = link.hidden = true;
    link.removeAttribute('href');
    el('classReportResult').replaceChildren();
  }
  function fillLearner() {
    const profile = roster.profiles.find(item => item.user_id === el('rosterLearner').value);
    el('rosterName').value = profile?.name || '';
    el('rosterAge').value = profile?.age_group || '6-8';
    el('rosterMembership').value = profile?.class_id || '';
    el('rosterArchived').checked = !!profile?.archived;
    el('rosterArchived').disabled = !profile;
    el('rosterSelect').disabled = !profile || !!profile.archived;
    const code = roster.remote?.learners?.[profile?.user_id];
    el('rosterLearnerCode').hidden = !code;
    el('rosterLearnerCode').textContent = code ? '远程档案代号 · ' + code : '';
  }
  function fillClass() {
    el('rosterClassName').value = roster.classes.find(item => item.id === el('rosterClass').value)?.name || '';
    const code = roster.remote?.groups?.[el('rosterClass').value];
    el('rosterClassCode').hidden = !code;
    el('rosterClassCode').textContent = code ? '远程班级代号 · ' + code : '';
  }
  function showRoster(data, {classId = el('rosterClass').value, learnerId = el('rosterLearner').value} = {}) {
    roster = data;
    apply({...session, learner: data.learner});
    const status = data.remote;
    el('rosterRemoteStatus').textContent = status ? status.message +
      (status.last_sync ? ' · 上次同步 ' + new Date(status.last_sync * 1000).toLocaleString('zh-CN') : '') : '';
    el('smarteduStatus').textContent = data.smartedu?.message || '';
    el('smarteduSearch').hidden = !data.smartedu?.configured;
    const classes = roster.classes.map(item => [item.id, item.name]);
    const classNames = new Map(classes);
    const learners = roster.profiles.map(item => [item.user_id,
      [item.name, classNames.get(item.class_id), item.archived ? '已停用' : ''].filter(Boolean).join(' · ')]);
    choices('rosterLearner', '新建学习档案', learners, learnerId || session.learner?.user_id);
    choices('rosterClass', '新建班级', classes, classId);
    choices('rosterMembership', '未分班', classes);
    choices('classReportGroup', '请选择班级', classes, el('classReportGroup').value || classId || classes[0]?.[0]);
    fillLearner();
    fillClass();
    resetSummary();
  }
  async function refresh() {
    if (busy) return;
    const ticket = ++version;
    try {
      const data = await api(endpoint + 'session');
      if (ticket !== version) return;
      apply(data);
      const pinSetup = '请家长在设备本机运行 configure_parent_pin.command 设置家长验证码。';
      if (!data.pin_ready) setMessage(pinSetup);
      else if (el('rosterMessage').textContent === pinSetup) setMessage('');
      if (data.manage) {
        const next = await api(endpoint + 'roster');
        if (ticket === version) showRoster(next);
      }
    } catch (error) {
      if (ticket !== version) return;
      if (error.status === 401) apply({...session, manage: false});
      setMessage(error.message);
    }
  }
  el('rosterLogin').onsubmit = event => {
    event.preventDefault();
    run(async () => {
      const pinField = el('rosterPin');
      const pin = pinField.value;
      pinField.value = '';
      apply(await post(endpoint + 'session', {action: 'unlock', pin}));
      showRoster(await api(endpoint + 'roster'));
      setMessage('已验证管理身份。');
    });
  };
  async function selectOrLeave(action, user_id) {
    apply(await post(endpoint + 'session', {action, user_id}));
    setMessage(action === 'select' ? '已切换学习档案。可进入「启蒙任务」。' : '本次学习已结束。');
  }
  el('rosterSelect').onclick = () => run(() => selectOrLeave('select', el('rosterLearner').value));
  el('rosterExitLearner').onclick = el('eduExitLearner').onclick = () => run(() => selectOrLeave('exit'));
  el('rosterLogout').onclick = () => run(async () => {
    apply(await post(endpoint + 'session', {action: 'logout'}));
    setMessage('已退出管理。');
  });
  el('rosterLearner').onchange = fillLearner;
  el('rosterClass').onchange = fillClass;
  el('learnerForm').onsubmit = event => {
    event.preventDefault();
    run(async () => {
      const user_id = el('rosterLearner').value || undefined;
      const name = el('rosterName').value.trim();
      const class_id = el('rosterMembership').value || null;
      const age_group = el('rosterAge').value;
      const archived = el('rosterArchived').checked;
      const data = await post(endpoint + 'roster', {action: 'save_learner', user_id, name, age_group, class_id, archived});
      showRoster(data, {learnerId: user_id || data.profiles.find(item => item.name === name && item.class_id === class_id &&
        !item.archived)?.user_id});
      setMessage(archived ? '已停用档案，历史记录已保留。' : '已保存学习档案。');
    });
  };
  el('classForm').onsubmit = event => {
    event.preventDefault();
    run(async () => {
      const id = el('rosterClass').value || undefined;
      const name = el('rosterClassName').value.trim();
      const data = await post(endpoint + 'roster', {action: 'save_class', id, name});
      showRoster(data, {classId: id || data.classes.find(item => item.name === name)?.id});
      setMessage('已保存班级。');
    });
  };
  function setPeriod() {
    const day = new Date();
    const month = day.getFullYear() + '-' + String(day.getMonth() + 1).padStart(2, '0');
    const monthly = el('classReportPeriod').value === 'month';
    el('classReportDate').type = monthly ? 'month' : 'date';
    el('classReportDate').value = monthly ? month : month + '-' + String(day.getDate()).padStart(2, '0');
    el('classReportDateLabel').textContent = monthly ? '报告月份' : '周内任一天';
    resetSummary();
  }
  el('classReportPeriod').onchange = setPeriod;
  el('classReportDate').oninput = el('classReportGroup').onchange = resetSummary;
  setPeriod();
  const taskMetrics = [['completed', '完成次数'], ['correct', '首次独立答对'], ['hints', '提示次数'], ['unclear', '未听清']];
  function resultsTable(title, rows, columns) {
    const section = document.createElement('section');
    section.append(text('h5', title));
    if (!rows.length) { section.append(text('p', '暂无记录')); return section; }
    const table = document.createElement('table');
    const header = document.createElement('thead');
    const cells = document.createElement('tr');
    for (const [, label] of columns) {
      const column = text('th', label);
      column.scope = 'col';
      cells.append(column);
    }
    header.append(cells);
    const body = document.createElement('tbody');
    for (const item of rows) {
      const row = document.createElement('tr');
      const key = text('th', item[columns[0][0]]);
      key.scope = 'row';
      row.append(key, ...columns.slice(1).map(([field]) => text('td', item[field])));
      body.append(row);
    }
    table.append(header, body);
    section.append(table);
    return section;
  }
  el('classReportForm').onsubmit = event => {
    event.preventDefault();
    run(async () => {
      resetSummary();
      const class_id = el('classReportGroup').value;
      if (!class_id) { setMessage('请先选择汇总班级。'); return; }
      const period = el('classReportPeriod').value;
      const query = new URLSearchParams({class_id, [period]: el('classReportDate').value});
      const data = await api(endpoint + 'class?' + query);
      const count = data.members.length;
      const materials = data.materials;
      const summary = text('p', `${data.name} · ${data.period} · 题卡与辨色 ${data.participating}/${count} 人参与 · 完成 ${data.completed} 次任务`);
      const practice = text('p', `绘本与笔画 ${materials.participating}/${count} 人参与 · 跟读 ${materials.book} 页 · 描写 ${materials.stroke} 字`);
      el('classReportResult').replaceChildren(summary, resultsTable('按学习档案', data.members, [['name', '学习称呼'], ...taskMetrics]),
        resultsTable('按知识点', data.skills, [['skill', '知识点'], ...taskMetrics]), practice,
        resultsTable('绘本与笔画', materials.participating ? materials.members : [],
          [['name', '学习称呼'], ['book', '跟读完成页数'], ['stroke', '笔画完成字数']]));
      const link = el('classReportDownload');
      link.href = endpoint + 'class?' + query + '&download=1';
      link.hidden = false;
      const pdf = el('classReportPDF');
      pdf.onclick = () => run(async () => {
        await downloadPDF(endpoint + 'class?' + query + '&download=pdf');
        setMessage('已生成班级汇总 PDF。');
      });
      pdf.hidden = false;
    });
  };
  function resetHub() {
    el('smarteduResults').replaceChildren();
    el('smarteduPages').hidden = true;
  }
  function lookupAreas(page) {
    run(async () => {
      resetHub();
      const parent = el('smarteduParent').value;
      const result = await post(endpoint + 'smartedu/areas', {parent, page});
      const list = document.createElement('ul');
      for (const {code, name} of result.areas) {
        const item = text('li', `${name} · ${code}`);
        const descend = text('button', '查询下级');
        descend.type = 'button';
        descend.className = 'ghost-btn';
        descend.setAttribute('aria-label', `查询${name}的下级区域`);
        descend.onclick = () => { el('smarteduParent').value = code; lookupAreas(1); };
        item.append(' ', descend);
        list.append(item);
      }
      el('smarteduResults').replaceChildren(list.childElementCount ? list : text('p', '本页没有区域。'));
      hubPage = result.page;
      const last = Math.ceil(result.count / result.page_size);
      el('smarteduPages').hidden = hubPage === 1 && last <= 1;
      el('smarteduPage').textContent = `第 ${hubPage} 页 · 共 ${result.count} 条`;
      el('smarteduPrevious').disabled = hubPage === 1;
      el('smarteduNext').disabled = hubPage >= last;
    });
  }
  el('smarteduParent').oninput = resetHub;
  el('smarteduSearch').onsubmit = event => { event.preventDefault(); lookupAreas(1); };
  el('smarteduPrevious').onclick = () => lookupAreas(hubPage - 1);
  el('smarteduNext').onclick = () => lookupAreas(hubPage + 1);
  return {refresh, learner: () => session.learner};
}

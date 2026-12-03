import {Booth, toBase64} from './media.js';
import {downloadPDF} from './report-download.js';

export function EducationPanel({api, post, activeUser, activeLearner, view, refreshInsights, onLock, onPolicy, onScopeError, speak, stopSpeech}) {
  const el = id => document.getElementById(id);
  const path = '/api/embodied/';
  let task, recommendation, uid, busy = false, denied = false, request = 0, policyRequest = 0;
  const mic = new Booth();
  let asrReady = false, recording = false, openingMic = false;
  function stopMic() {
    recording = openingMic = false;
    mic.abandonMic();
    el('eduVoice').textContent = '用电脑麦克风作答';
  }
  el('eduVoice').onclick = async () => {
    if (recording) return submitVoice(mic.finishMic());
    if (openingMic) return;
    openingMic = true;
    stopSpeech();
    render();
    try {
      await mic.startMic(submitVoice);
      if (!openingMic) return;
      recording = true;
      el('eduVoice').textContent = '结束录音并作答';
    } catch (err) {
      stopMic();
      render();
      el('eduFeedback').textContent = '麦克风无法开启 · ' + err.message;
    } finally {
      openingMic = false;
      el('eduVoice').disabled = denied || busy;
    }
  };
  function submitVoice(pcm) {
    if (!recording) return;
    stopMic();
    if (!pcm?.length) { render(); return; }
    run({action: 'answer', id: task.id, revision: task.revision, pcm16_b64: toBase64(pcm)});
  }
  function render() {
    const answering = task && !task.complete;
    el('eduVoice').hidden = !answering || !asrReady;
    el('eduVoice').disabled = busy || denied || openingMic;
    el('eduStart').disabled = busy || denied || !uid || answering;
    el('eduRecommendation').hidden = !recommendation || answering;
    el('eduRecommended').disabled = busy || denied || !uid || answering;
    el('eduRecommended').textContent = task?.complete ? '按建议继续' : '开始推荐练习';
    el('eduNextLesson').textContent = recommendation ? `${recommendation.skill} · ${recommendation.kind} · ${recommendation.reason}` : '';
    el('eduTopic').disabled = busy || answering;
    el('eduQuestion').textContent = task?.question || '';
    el('eduVisual').textContent = task?.visual || '';
    el('eduFeedback').textContent = task?.feedback || '';
    el('eduReason').textContent = task?.reason || '';
    const source = task?.curriculum;
    el('eduCurriculum').hidden = !source;
    if (source) {
      el('eduObjective').textContent = task.difficulty + '练习 · ' + source.objective;
      el('eduSource').href = source.url;
      el('eduSource').textContent = source.title + ' · ' + source.section + ' · 第 ' + source.page + ' 页';
    }
    el('eduChoices').replaceChildren();
    if (answering) {
      for (const choice of task.choices) {
        const button = document.createElement('button');
        button.className = 'soft-btn';
        button.textContent = choice;
        button.disabled = busy || denied || recording || openingMic;
        button.onclick = () => run({action: 'answer', id: task.id, revision: task.revision, choice});
        el('eduChoices').append(button);
      }
    }
  }
  async function run(body) {
    const ticket = ++request;
    busy = true;
    render();
    let error;
    try {
      const learnerId = activeLearner();
      const query = new URLSearchParams(learnerId ? {user_id: learnerId} : {legacy: '1'});
      const data = body ? await post(path + 'education', {...body, user_id: uid}) : await api(path + 'education?' + query);
      if (ticket !== request) return;
      asrReady = data.asr_ready ?? asrReady;
      uid = data.user_id;
      task = data.task;
      recommendation = data.recommendation;
      if (task) el('eduTopic').value = task.topic;
      if (body && task && view() === 'education' && !denied) {
        const cue = new URLSearchParams({user_id: uid, id: task.id, revision: task.revision});
        speak(task.feedback || task.question, {localAudio: path + 'education/audio?' + cue});
      }
      if (body && task?.complete) refreshInsights();
    } catch (err) {
      error = err.message;
      if (err.status === 423) refreshParent();
      if (err.status === 409) onScopeError();
    } finally {
      if (ticket === request) {
        busy = false;
        render();
        if (error) el('eduFeedback').textContent = error;
      }
    }
  }
  el('eduStart').onclick = () => run({action: 'start', topic: el('eduTopic').value, previous: task?.id});
  el('eduRecommended').onclick = () => run({action: 'recommended', previous: task?.id});
  const reportInputs = [
    [el('eduMonth'), el('eduReport'), el('eduReportPDF'), 'month', /^\d{4}-\d{2}$/],
    [el('eduWeek'), el('eduWeekReport'), el('eduWeekReportPDF'), 'week_of', /^\d{4}-\d{2}-\d{2}$/],
  ];
  let reportBusy = false;
  function updateReports() {
    for (const [input, link, pdf, param, format] of reportInputs) {
      pdf.disabled = reportBusy || !format.test(input.value);
      if (!format.test(input.value)) {
        link.removeAttribute('href');
        continue;
      }
      link.href = path + 'report?' + new URLSearchParams({user_id: activeUser(), [param]: input.value});
    }
  }
  const today = new Date();
  const month = today.getFullYear() + '-' + String(today.getMonth() + 1).padStart(2, '0');
  el('eduMonth').value = month;
  el('eduWeek').value = month + '-' + String(today.getDate()).padStart(2, '0');
  for (const [input, link, pdf] of reportInputs) {
    input.oninput = updateReports;
    pdf.onclick = async () => {
      reportBusy = true;
      updateReports();
      const status = el('eduReportMessage');
      status.textContent = '正在生成报告…';
      try {
        await downloadPDF(link.href + '&format=pdf');
        status.textContent = '已生成 PDF。';
      } catch (error) {
        status.textContent = error.message;
        if (error.status === 409) onScopeError();
      } finally {
        reportBusy = false;
        updateReports();
      }
    };
  }
  updateReports();

  const practiceTime = new Intl.DateTimeFormat('zh-CN', {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'});
  const materialTime = new Intl.DateTimeFormat('zh-CN', {dateStyle: 'medium', timeStyle: 'short'});

  function timeLabel(value, format) {
    const stamp = document.createElement('time');
    const date = new Date(value * 1000);
    stamp.dateTime = date.toISOString();
    stamp.textContent = format.format(date);
    return stamp;
  }

  function renderHistory(events, recaps = [], materials = []) {
    const container = el('eduHistory');
    container.replaceChildren();
    if (!events.length) container.textContent = '完成第一道启蒙任务后，就能看到掌握记录。';
    const groups = new Map();
    for (const item of events) {
      if (!groups.has(item.skill)) groups.set(item.skill, []);
      groups.get(item.skill).push(item);
    }
    for (const [skill, items] of groups) {
      const last = items.at(-1);
      const figure = document.createElement('figure');
      const caption = document.createElement('figcaption');
      caption.textContent = skill + ' · ' + Math.round(last.probability * 100) + '% · ' + items.length + ' 次作答';
      const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      svg.setAttribute('viewBox', '0 0 240 48');
      svg.setAttribute('role', 'img');
      const values = items.slice(-24);
      svg.setAttribute('aria-label', '最近 ' + values.length + ' 次掌握概率，依次为 ' +
        values.map(x => Math.round(x.probability * 100) + '%').join('，'));
      const points = values.map((x, i) => [3 + i * 234 / Math.max(1, values.length - 1), 45 - 42 * x.probability]);
      const line = document.createElementNS(svg.namespaceURI, 'polyline');
      line.setAttribute('points', points.join(' '));
      line.setAttribute('fill', 'none');
      line.setAttribute('stroke', '#287b66');
      line.setAttribute('stroke-width', '2');
      svg.append(line);
      for (const [x, y] of points) {
        const dot = document.createElementNS(svg.namespaceURI, 'circle');
        dot.setAttribute('cx', x);
        dot.setAttribute('cy', y);
        dot.setAttribute('r', 2.5);
        dot.setAttribute('fill', '#287b66');
        svg.append(dot);
      }
      figure.append(caption, svg, document.createTextNode(last.reason));
      container.append(figure);
    }
    el('eduRecaps').hidden = !recaps.length;
    el('eduRecapList').replaceChildren(...recaps.map(item => {
      const row = document.createElement('li');
      const header = document.createElement('header');
      const skill = document.createElement('strong');
      skill.textContent = item.skill;
      header.append(skill, timeLabel(item.time, practiceTime));
      row.append(header);
      if (item.question) {
        const question = document.createElement('p');
        question.textContent = item.question;
        row.append(question);
      }
      const evidence = document.createElement('small');
      const first = item.first_correct ? '首次有效作答正确' : '首次有效作答有误';
      evidence.textContent = `${first}（${item.source}） · 提示 ${item.hints} 次 · 未听清 ${item.unclear} 轮 · ${item.outcome}`;
      row.append(evidence);
      return row;
    }));
    el('eduMaterialCompletions').hidden = !materials.length;
    el('eduMaterialList').replaceChildren(...materials.map(item => {
      const row = document.createElement('li');
      const header = document.createElement('header');
      const title = document.createElement('strong');
      title.textContent = `${item.activity} · ${item.title}`;
      header.append(title, timeLabel(item.time, materialTime));
      row.append(header);
      return row;
    }));
  }
  function showPolicy(data, fill) {
    const stopped = Boolean(data.locked || data.limit_reached);
    if (stopped && !denied) { stopMic(); onLock(); }
    const changed = denied !== stopped;
    denied = stopped;
    el('dialogue').inert = denied;
    const banner = el('parentBanner');
    banner.hidden = !denied;
    el('parentStatus').textContent = data.locked ? '互动已暂停。请家长验证后恢复互动。' :
      data.limit_reached ? '今日互动时间已用完，明天再见。' : '';
    el('parentUsage').textContent = '今日已用 ' + Math.floor(data.seconds / 60) + ' 分钟' +
      (data.daily_minutes ? ' / ' + data.daily_minutes + ' 分钟' : ' · 未设限额');
    el('parentUnlockForm').hidden = !data.locked;
    if (fill) {
      el('parentMinutes').value = data.daily_minutes;
      el('parentWords').value = data.words.join('\n');
    }
    const pinSetup = '请家长在设备本机运行 configure_parent_pin.command 设置家长验证码。';
    const message = el('parentMessage');
    if (!data.pin_ready) message.textContent = pinSetup;
    else if (message.textContent === pinSetup) message.textContent = '';
    const unlockMessage = el('parentUnlockMessage');
    if (data.locked && !data.pin_ready) unlockMessage.textContent = pinSetup;
    else if (!data.locked || unlockMessage.textContent === pinSetup) unlockMessage.textContent = '';
    unlockMessage.hidden = !unlockMessage.textContent;
    if (changed) { onPolicy?.(!!stopped); render(); }
  }
  async function refreshParent(fill = false) {
    const ticket = ++policyRequest;
    try {
      const active = !document.hidden && ['chat', 'education'].includes(view());
      const data = active ? await post(path + 'parent/heartbeat', {}) : await api(path + 'parent');
      if (ticket === policyRequest) showPolicy(data, fill);
    } catch (err) { el('parentMessage').textContent = err.message; }
  }
  async function change(action) {
    const unlock = action === 'unlock';
    const pin = el(unlock ? 'parentUnlockPin' : 'parentPin');
    const message = el(unlock ? 'parentUnlockMessage' : 'parentMessage');
    const body = {action, pin: pin.value};
    if (!unlock) {
      body.daily_minutes = Number(el('parentMinutes').value);
      body.words = el('parentWords').value.split('\n').map(w => w.trim()).filter(Boolean);
    }
    try {
      const data = await post(path + 'parent', body);
      ++policyRequest;
      showPolicy(data, true);
      if (!unlock) message.textContent = '设置已保存。';
    } catch (err) {
      message.textContent = err.message;
      message.hidden = false;
    } finally { pin.value = ''; }
  }
  el('parentSave').onclick = () => change('save');
  el('parentUnlockForm').onsubmit = event => {
    event.preventDefault();
    return change('unlock');
  };
  setInterval(() => { if (!document.hidden) refreshParent(); }, 10000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshParent(); });
  refreshParent(true);
  return {load: () => run(), stopMic, refreshParent, renderHistory, identityChanged() {
    stopMic();
    ++request;
    uid = task = recommendation = null;
    el('eduTopic').value = 'color';
    busy = false;
    render();
    renderHistory([]);
    updateReports();
    if (view() === 'education') run();
  }};
}

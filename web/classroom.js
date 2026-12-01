import {Booth, Player, SpeechTurns, pcmOk, permissionKind, toBase64} from './media.js';

import {createClassroomTwin} from './classroom-twin.js';
import {createVideoChat} from './classroom-cloud.js';

export {pcmOk, toBase64};

const SPEAKS = new Set(['session.start', 'turn.submit', 'session.pause', 'session.resume', 'activity.switch']);
const INTERRUPT = new Set(['session.end', 'session.pause', 'playback.stop', 'device.switch', 'activity.switch']);
const WAITING = {
  'session.start': '正在打开这一节课',
  'activity.switch': '正在更换活动',
  'turn.submit': '正在听你说',
  'device.switch': '正在更换听和看的方式',
  'robot.connect': '正在和机器人握手',
  'session.pause': '正在暂停',
  'session.resume': '正在恢复',
  'session.end': '正在结束这一节',
  'playback.stop': '正在停下回答',
};

export function withIds(type, state, payload = {}) {
  const message = {type, ...payload};
  if (type !== 'session.start') {
    message.session_id = state.session_id;
    message.generation = Number(state.generation);
    message.task_id = state.task_id ?? '';
    message.turn_id = state.turn_id ?? '';
  }
  return message;
}

export function buildTurn(kind, value) {
  if (kind === 'teacher') {
    const text = String(value ?? '').trim();
    if (!text) throw new Error('请先写下孩子说的话');
    if (text.length > 240) throw new Error('请缩短成一句回答');
    return {teacher_text: text};
  }
  if (kind === 'robot') return {robot_record: true};
  if (kind === 'pcm') {
    if (!pcmOk(value?.byteLength)) throw new Error('这段话太短或太长，请再说一次');
    return {pcm16_b64: toBase64(value)};
  }
  throw new Error('未知的作答方式');
}

export function safeAudioUrl(url) {
  if (typeof url !== 'string' || !url.startsWith('/') || url.startsWith('//')) return '';
  if (url.includes('..') || url.includes('\\') || /[\s<>]/.test(url)) return '';
  return url;
}

export function playbackKey(state) {
  return [state.session_id, state.generation, state.task_id, state.turn_id, state.audio_url || '', state.prompt || ''].join('\n');
}

export function childSafe(message) {
  const text = String(message || '');
  if (/代录|语音识别/.test(text)) return '这次请老师帮忙记下孩子说的话';
  if (/机器人|USB|串口|握手/.test(text)) return '机器人先休息一下，可以重连或回到笔记本';
  if (/过期|另一页|尚在处理|慢/.test(text)) return '小猫慢了一下，再试一次就好';
  return '';
}

export function shouldApply(prev, message, gate = {}) {
  if (!message || typeof message !== 'object') return {ok: false, error: '无法识别的回应'};
  if (message.type === 'error') return {ok: false, error: message.message || '出错了'};
  if (message.type !== 'state' || !message.session_id) return {ok: false, error: '无法识别的回应'};
  if (gate.endingSession && message.session_id === gate.endingSession) return {ok: false, stale: true};
  if (prev?.session_id && message.session_id !== prev.session_id && !gate.expectNew) return {ok: false, stale: true};
  if (prev?.session_id === message.session_id && Number(message.generation) < Number(prev.generation)) {
    return {ok: false, stale: true};
  }
  if (gate.switching && message.session_id === prev?.session_id && message.mode !== gate.desiredMode
      && Number(message.generation) <= Number(gate.switchGeneration)) {
    return {ok: false, stale: true};
  }
  if (gate.awaitActivity && prev && prev.session_id === message.session_id
      && message.activity !== gate.awaitActivity && Number(message.generation) <= Number(prev.generation)) {
    return {ok: false, stale: true};
  }
  return {ok: true, state: message};
}

let twin;
let videoChat;
const ui = {
  activity: 'chat',
  awaitActivity: '',
  localLines: [],
  cloudState: {},
  duplex: false,
  speakingInput: false,
  queuedTurn: null,
  skipAudio: false,
  socket: null,
  outgoing: '',
  state: null,
  desiredMode: 'laptop',
  pending: '',
  switching: false,
  switchGeneration: 0,
  expectNew: false,
  endingSession: '',
  follow: null,
  recording: false,
  armed: null,
  playing: false,
  blocked: false,
  robotTalk: false,
  mouthTimer: 0,
  playedKey: '',
  voiceMissing: false,
  holdPrompt: false,
  compose: false,
  focusCompose: false,
  childStatus: '',
  teacherAlert: '',
  alert: false,
  heard: [],
  sawRobot: false,
  teacherOpen: false,
  portHint: '',
  backoff: 800,
  gone: false,
  captureEpoch: 0,
  openingMic: false,
  timer: 0,
};

const player = new Player((change) => {
  ui.playing = !!change.playing;
  ui.blocked = !!change.blocked;
  if (change.missing) ui.voiceMissing = true;
  if (change.playing) ui.voiceMissing = false;
  render();
});

const booth = new Booth();

function needsLink() {
  const phase = ui.state?.phase;
  return ui.state?.mode === 'robot' && !ui.state.robot_connected && phase === 'chat';
}

function childPrompt() {
  if (ui.activity === 'video') return ui.cloudState.text || '想和我聊什么？';
  if (ui.holdPrompt) return '正在换一种方式。';
  return ui.state?.prompt || '你好呀！想听首歌，还是和我玩成语接龙？';
}

function paintCat() {
  const state = ui.state || {};
  const remote = (ui.activity === 'video');
  const phase = remote ? ui.cloudState.phase : state.phase;
  const listen = remote ? phase === 'listening' : ui.speakingInput || ui.recording || (ui.pending === 'turn.submit' && state.mode === 'robot');
  const think = remote ? phase === 'thinking' || phase === 'connecting' : Boolean(ui.pending);
  const speak = remote ? phase === 'speaking' : ui.robotTalk || ui.playing;
  let emotion = 'neutral', label = '小猫在这里';
  if (listen) { emotion = 'listening'; label = '在听你说'; }
  else if (think) { emotion = 'thinking'; label = '想一想'; }
  else if (phase === 'muted') { label = '麦克风已静音'; }
  else if (phase === 'paused') { label = '休息中'; }
  else if (phase && phase !== 'idle') {
    emotion = state.reaction || 'listening';
    if (remote) emotion = speak ? 'happy' : 'neutral';
    label = speak ? '小猫在说话' : ui.duplex ? '麦克风已开启' : '等你开口';
  }
  const round = remote ? ui.cloudState.turnId : [state.session_id, state.generation, state.task_id, state.turn_id].join('/');
  const status = document.querySelector('#catStatus');
  status.textContent = label;
  const gesture = !remote && !listen && !think && phase === 'chat' ? state.gesture : null;
  if (!ui.gone) twin?.react(emotion, [ui.activity, round, emotion, gesture].join('/'), gesture);
}

// Only the active conversation supplies the captions. Keep the last twelve
// exchanges in memory and leave the user's scroll position alone on updates.
function paintDialogue() {
  const node = document.querySelector('#dialogueLog');
  const lines = (ui.activity === 'video') ? ui.cloudState.turns || [] : ui.localLines;
  const key = JSON.stringify(lines);
  node.hidden = !lines.length;
  if (key === node.dataset.lines) return;
  const atBottom = node.scrollHeight - node.scrollTop - node.clientHeight < 8;
  node.dataset.lines = key;
  node.replaceChildren();
  for (const row of lines.slice(-12)) {
    const article = document.createElement('article');
    for (const [name, text] of [['你', row.user], ['小猫', row.cat]]) {
      if (!text) continue;
      const label = document.createElement('b'), message = document.createElement('span');
      label.textContent = name;
      message.textContent = text;
      article.append(label, message);
    }
    node.append(article);
  }
  if (atBottom) node.scrollTop = node.scrollHeight;
}

function rememberLine(next, kind) {
  if (!next.prompt || !SPEAKS.has(kind)) return;
  const id = playbackKey(next);
  if (ui.localLines.at(-1)?.id === id) return;
  ui.localLines.push({id, user: kind === 'turn.submit' ? next.last_heard || '' : '', cat: next.prompt});
  if (ui.localLines.length > 12) ui.localLines.shift();
}

function startMouth() {
  ui.robotTalk = true;
  clearTimeout(ui.mouthTimer);
  ui.mouthTimer = setTimeout(() => {
    ui.robotTalk = false;
    render();
  }, 2600);
}

function stopMouth() {
  ui.robotTalk = false;
  clearTimeout(ui.mouthTimer);
}

function presentAudio(message, kind) {
  const url = safeAudioUrl(message.audio_url);
  const key = playbackKey(message);
  if (message.mode === 'laptop' && url && key !== ui.playedKey) {
    ui.playedKey = key;
    player.replace(url);
    return;
  }
  if (message.mode === 'robot' && message.robot_connected && SPEAKS.has(kind) && message.prompt && key !== ui.playedKey) {
    ui.playedKey = key;
    startMouth();
    return;
  }
  if (!url) stopMouth();
  ui.playedKey = key;
}

function armTimeout() {
  clearTimeout(ui.timer);
  const wait = ui.pending === 'turn.submit' || ui.pending === 'robot.connect' ? 40000 : 20000;
  ui.timer = setTimeout(() => {
    if (!ui.pending) return;
    ui.pending = '';
    ui.awaitActivity = '';
    ui.follow = null;
    ui.switching = false;
    ui.holdPrompt = false;
    ui.childStatus = '回应有点慢，可以再试一次';
    render();
  }, wait);
}

function send(type, payload = {}, {force = false} = {}) {
  if (ui.pending && !force && !INTERRUPT.has(type)) return;
  if (type !== 'session.start' && !ui.state) return;
  if (type === 'session.end' && ui.state?.session_id) {
    ui.endingSession = ui.state.session_id;
    ui.expectNew = true;
  }
  const message = withIds(type, ui.state, payload);
  ui.pending = type;
  ui.holdPrompt = type === 'device.switch';
  const raw = JSON.stringify(message);
  if (ui.socket?.readyState === 1) {
    ui.socket.send(raw);
    armTimeout();
  } else {
    ui.outgoing = raw;
    openSocket();
  }
  render();
}

function openSocket() {
  if (ui.gone) return;
  if (!location.host) {
    ui.childStatus = '请从本机课堂服务打开这个页面。';
    render();
    return;
  }
  if (ui.socket && ui.socket.readyState < 2) return;
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/classroom`);
  ui.socket = ws;
  ws.onopen = () => {
    ui.backoff = 800;
    if (ui.outgoing && ui.socket === ws) {
      ws.send(ui.outgoing);
      ui.outgoing = null;
      armTimeout();
    }
    if (ui.childStatus.startsWith('正在连接')) ui.childStatus = '';
    render();
  };
  ws.onmessage = onMessage;
  ws.onclose = () => {
    if (ui.socket !== ws) return;
    ui.socket = null;
    ui.outgoing = null;
    const started = ui.state && ui.state.phase !== 'idle';
    dropClass(started ? '连接中断了，麦克风已经关掉。可以重新开始体验。' : '正在连接课堂…');
    if (!ui.gone) {
      const wait = ui.backoff;
      ui.backoff = Math.min(wait * 2, 8000);
      setTimeout(openSocket, wait);
    }
  };
}

function onMessage(event) {
  let message;
  try {
    message = JSON.parse(event.data);
  } catch {
    fail('回应读不懂');
    return;
  }
  const verdict = shouldApply(ui.state, message, ui);
  if (!verdict.ok) {
    if (verdict.stale) return;
    fail(verdict.error);
    return;
  }
  const kind = ui.pending;
  const previous = ui.state;
  ui.pending = '';
  ui.awaitActivity = '';
  ui.holdPrompt = false;
  ui.switching = false;
  ui.endingSession = '';
  ui.expectNew = false;
  clearTimeout(ui.timer);
  ui.teacherAlert = '';
  ui.alert = false;
  const next = verdict.state;
  if (previous && next.session_id !== previous.session_id) {
    ui.heard = [];
    ui.localLines = [];
    player.stop();
    stopMouth();
    booth.stopMic();
    ui.recording = false;
    ui.armed = null;
  }
  if (next.phase === 'idle') ui.localLines = [];
  if (next.phase === 'paused' || next.phase === 'idle') releaseCapture();
  if (next.phase === 'idle') {
    ui.compose = ui.teacherOpen = false;
    document.querySelector('#teacherText').value = '';
  }
  ui.state = next;
  if (next.mode === 'laptop' || next.mode === 'robot') ui.desiredMode = next.mode;
  if (next.prompt && ui.heard.at(-1) !== next.prompt) ui.heard.push(next.prompt);
  if (ui.heard.length > 40) ui.heard.shift();
  if ('robot_connected' in next) {
    const dropped = ui.sawRobot && next.mode === 'robot' && !next.robot_connected;
    ui.sawRobot = !!(next.mode === 'robot' && next.robot_connected);
    ui.childStatus = dropped ? '机器人先休息一下，可以重连，也可以回到笔记本。' : '';
  } else ui.childStatus = '';
  if (next.asr_available === false && next.phase === 'chat') ui.compose = true;
  rememberLine(next, kind);
  if (ui.activity !== 'video' && !ui.skipAudio && !ui.speakingInput) presentAudio(next, kind);
  ui.skipAudio = false;
  if (ui.duplex && ui.queuedTurn && next.phase === 'chat') {
    const pcm = ui.queuedTurn;
    ui.queuedTurn = null;
    send('turn.submit', buildTurn('pcm', pcm));
  }
  render();
  const follow = ui.follow;
  ui.follow = null;
  if (follow) follow();
}

function fail(message) {
  ui.awaitActivity = '';
  ui.queuedTurn = null;
  ui.skipAudio = false;
  ui.pending = '';
  ui.switching = false;
  ui.holdPrompt = false;
  ui.endingSession = '';
  ui.follow = null;
  clearTimeout(ui.timer);
  if (ui.state?.mode) ui.desiredMode = ui.state.mode;
  ui.teacherAlert = message;
  ui.alert = true;
  ui.childStatus = childSafe(message);
  if (/代录|语音/.test(message)) {
    ui.compose = true;
    ui.focusCompose = true;
  }
  render();
}

function dropClass(message) {
  if (ui.state?.session_id) ui.endingSession = ui.state.session_id;
  ui.state = null;
  ui.awaitActivity = '';
  ui.localLines = [];
  ui.pending = '';
  ui.switching = false;
  ui.follow = null;
  ui.expectNew = false;
  ui.holdPrompt = false;
  ui.recording = false;
  ui.armed = null;
  ui.heard = [];
  ui.compose = ui.teacherOpen = false;
  ui.sawRobot = false;
  clearTimeout(ui.timer);
  player.stop();
  stopMouth();
  releaseCapture();
  document.querySelector('#teacherText').value = '';
  ui.childStatus = message;
  render();
}

function releaseCapture() {
  ui.captureEpoch++;
  ui.duplex = ui.speakingInput = ui.skipAudio = false;
  ui.queuedTurn = null;
  ui.openingMic = false;
  ui.recording = false;
  ui.armed = null;
  booth.abandonMic();
}

async function loadPorts() {
  try {
    const response = await fetch('/api/ports');
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '没有读到串口');
    fillPorts(data.ports || []);
    ui.portHint = data.ports?.length ? '' : '还没有发现串口';
  } catch {
    fillPorts([]);
    ui.portHint = '还没有发现串口';
  }
  render();
}

function fillPorts(ports) {
  const select = document.querySelector('#port');
  if (!select) return;
  const current = select.value;
  select.replaceChildren();
  const empty = document.createElement('option');
  empty.value = '';
  empty.textContent = ports.length ? '选择串口' : '没有找到串口';
  select.append(empty);
  for (const port of ports) {
    const option = document.createElement('option');
    option.value = port.device || '';
    option.textContent = port.label || port.device || '';
    select.append(option);
  }
  if ([...select.options].some((option) => option.value === current)) select.value = current;
}

function stopLocalMic() {
  ui.captureEpoch++;
  ui.duplex = ui.recording = ui.openingMic = ui.speakingInput = false;
  ui.skipAudio = false;
  ui.armed = ui.queuedTurn = null;
  booth.abandonMic();
}

async function toggleDialogueMic() {
  if (ui.duplex || ui.openingMic) {
    stopLocalMic();
    render();
    return;
  }
  if (modeNow() !== 'laptop' || ui.pending || ui.state?.phase === 'paused') return;
  if (ui.activity !== 'chat' || ui.state?.phase !== 'chat') {
    selectActivity('chat', toggleDialogueMic);
    return;
  }
  if (ui.state.asr_available === false) {
    ui.childStatus = '本机语音识别尚未就绪，可以打字和小猫聊。';
    ui.focusCompose = ui.compose = true;
    render();
    return;
  }
  const epoch = ui.captureEpoch;
  ui.openingMic = true;
  render();
  const turns = new SpeechTurns(() => {
    if (epoch !== ui.captureEpoch) return;
    ui.speakingInput = true;
    if (ui.pending) ui.skipAudio = true;
    player.stop();
    render();
  }, (pcm) => {
    if (epoch !== ui.captureEpoch) return;
    ui.speakingInput = false;
    if (ui.pending) ui.queuedTurn = pcm;
    else send('turn.submit', buildTurn('pcm', pcm));
    render();
  });
  try {
    await booth.startMic(null, turns);
    if (epoch !== ui.captureEpoch) return;
    ui.duplex = booth.recording;
    ui.childStatus = ui.duplex ? '说完稍停，小猫就会接话。它说话时也可以插话。' : '';
  } catch {
    if (epoch !== ui.captureEpoch) return;
    ui.focusCompose = ui.compose = true;
    ui.childStatus = '麦克风没有打开，可以打字继续聊。';
  } finally {
    if (epoch === ui.captureEpoch) {
      ui.openingMic = false;
      render();
    }
  }
}

function selectActivity(activity, afterReady) {
  if (ui.pending === 'session.start' || ui.switching || ui.awaitActivity) return;
  if (ui.state?.phase === 'paused' && activity !== ui.activity) return;
  if (activity === 'video' && modeNow() !== 'laptop') return;
  ui.teacherOpen = false;
  if (activity !== ui.activity) {
    const previous = ui.activity;
    ui.activity = activity;
    if (previous === 'video') videoChat.close();
    const url = new URL(location.href);
    if (activity === 'video') url.searchParams.set('activity', 'video');
    else if (previous === 'video') url.searchParams.delete('activity');
    if (url.href !== location.href) history.replaceState(history.state, '', url);
    player.stop();
    stopMouth();
    releaseCapture();
    ui.cloudState = {};
    ui.compose = false;
    ui.childStatus = '';
    document.querySelector('#teacherText').value = '';
    twin?.reset();
    if (activity === 'video') {
      ui.follow = null;
      document.querySelector('#previewEmpty').hidden = false;
      videoChat.open();
    }
  }
  if (activity === 'video') {
    render();
    return;
  }
  if (!ui.state || ui.state.phase === 'idle') {
    if (afterReady) {
      ui.follow = afterReady;
      send('session.start', {mode: modeNow(), activity});
    } else render();
  } else if (activity !== ui.state.activity) {
    ui.follow = afterReady || null;
    ui.awaitActivity = activity;
    send('activity.switch', {activity}, {force: true});
  } else {
    render();
    afterReady?.();
  }
}

function chooseMode(mode) {
  if (mode !== 'laptop' && mode !== 'robot') return;
  if (ui.activity === 'video' && mode === 'robot') selectActivity('chat');
  if (ui.switching && ui.desiredMode === mode) return;
  if (ui.desiredMode === mode && (!ui.state || ui.state.mode === mode || ui.state.phase === 'idle')) return;
  ui.desiredMode = mode;
  player.stop();
  stopMouth();
  releaseCapture();
  if (mode === 'robot') loadPorts();
  if (!ui.state || ui.state.phase === 'idle') {
    render();
    return;
  }
  ui.switching = true;
  ui.switchGeneration = Number(ui.state.generation);
  send('device.switch', {mode}, {force: true});
}

function handshake() {
  const port = document.querySelector('#port')?.value || '';
  if (!port) {
    ui.childStatus = '先在右边选一个串口。';
    ui.portHint = '先选择串口';
    render();
    return;
  }
  const connect = () => send('robot.connect', {port});
  ui.desiredMode = 'robot';
  if (!ui.state || ui.state.phase === 'idle') {
    ui.follow = connect;
    send('session.start', {mode: 'robot', activity: ui.activity});
    return;
  }
  if (ui.state.mode !== 'robot') {
    ui.follow = connect;
    ui.switching = true;
    ui.switchGeneration = Number(ui.state.generation);
    send('device.switch', {mode: 'robot'}, {force: true});
    return;
  }
  connect();
}

async function beginTalk() {
  if (needsLink()) return handshake();
  if (ui.state.mode === 'robot') {
    send('turn.submit', buildTurn('robot'));
    return;
  }
  if (ui.state.asr_available === false) {
    ui.compose = true;
    ui.focusCompose = true;
    ui.childStatus = '请老师记下孩子说的话。';
    render();
    return;
  }
  if (ui.openingMic) return;
  ui.openingMic = true;
  const epoch = ui.captureEpoch;
  try {
    await booth.startMic((pcm) => {
      ui.recording = false;
      ui.armed = pcm && pcmOk(pcm.byteLength) ? pcm : null;
      ui.childStatus = ui.armed ? '录好了，点说好了发给小猫。' : '刚才那句话有点短，再说一次吧。';
      render();
    });
    if (epoch !== ui.captureEpoch || !booth.recording) return;
    ui.openingMic = false;
    ui.recording = true;
    ui.armed = null;
    ui.childStatus = '';
    render();
  } catch (error) {
    if (epoch !== ui.captureEpoch) return;
    ui.openingMic = false;
    ui.compose = true;
    ui.focusCompose = true;
    ui.childStatus = permissionKind(error) === 'denied' || permissionKind(error) === 'missing'
      ? '麦克风没有打开，请老师代录。'
      : '麦克风没有准备好，请老师代录。';
    render();
  }
}

function finishTalk(sendNow) {
  const pcm = booth.stopMic();
  ui.recording = false;
  if (!pcm || !pcmOk(pcm.byteLength)) {
    ui.armed = null;
    ui.childStatus = '刚才那句话有点短，再说一次吧。';
    render();
    return;
  }
  ui.armed = pcm;
  if (sendNow) submitArmed();
  else {
    ui.childStatus = '录好了，点说好了发给小猫。';
    render();
  }
}

function submitArmed() {
  const pcm = ui.armed;
  ui.armed = null;
  try {
    send('turn.submit', buildTurn('pcm', pcm));
  } catch (error) {
    ui.childStatus = error.message;
    render();
  }
}

function submitTeacher() {
  if (ui.state?.phase !== 'chat') {
    ui.childStatus = '开始对话后就可以输入了。';
    render();
    return;
  }
  try {
    send('turn.submit', buildTurn('teacher', document.querySelector('#teacherText').value));
    document.querySelector('#teacherText').value = '';
  } catch (error) {
    ui.childStatus = error.message;
    render();
  }
}

function stopTalking() {
  player.stop();
  stopMouth();
  ui.playing = false;
  ui.blocked = false;
  if (ui.state?.mode === 'robot' && ui.state.robot_connected) send('playback.stop', {}, {force: true});
  else render();
}

function pauseClass() {
  player.stop();
  stopMouth();
  releaseCapture();
  send('session.pause', {}, {force: true});
}

function endClass() {
  if (!ui.state || ui.state.phase === 'idle') return;
  player.stop();
  stopMouth();
  releaseCapture();
  send('session.end', {}, {force: true});
}

function onPrimary() {
  if (ui.blocked) {
    player.resume();
    return;
  }
  if (ui.playing || ui.robotTalk) {
    stopTalking();
    return;
  }
  if (ui.pending) return;
  if (ui.armed) {
    submitArmed();
    return;
  }
  if (ui.recording) {
    finishTalk(true);
    return;
  }
  if (!ui.state || ui.state.phase === 'idle') {
    send('session.start', {mode: ui.desiredMode, activity: ui.activity});
    return;
  }
  if (needsLink()) return handshake();
  if (ui.state.phase === 'chat') return beginTalk();
  if (ui.state.phase === 'paused') { ui.teacherOpen = true; render(); document.querySelector('#resumeBtn').focus(); }
}

function primaryLabel() {
  if (ui.blocked) return '听小猫说';
  if (ui.playing || ui.robotTalk) return '停止回答';
  if (ui.pending) return WAITING[ui.pending] || '请稍等';
  if (ui.recording || ui.armed) return '说好了';
  if (!ui.state || ui.state.phase === 'idle') return '开始体验';
  if (needsLink()) return '连接机器人';
  return ui.state.phase === 'paused' ? '请老师接管' : '点一下说话';
}

function modeNow() {
  if (ui.switching || ui.state?.phase === 'idle') return ui.desiredMode;
  return ui.state?.mode || ui.desiredMode;
}

function robotBadges(state) {
  if (!state || state.mode !== 'robot') return null;
  const linked = !!state.robot_connected;
  let lesson = '尚未可上课';
  if (state.class_ready === true || state.robot_class_ready === true) lesson = '可上课';
  else if (state.class_ready === false || state.robot_class_ready === false) lesson = '尚未可上课';
  else if (linked) lesson = '可上课';
  return {handshake: linked ? '已握手' : '等待连接机器人', lesson};
}

function render() {
  const root = document.documentElement;
  if (!root) return;
  const mode = modeNow();
  const isChat = ui.activity === 'chat', isVideo = ui.activity === 'video';
  const localRobot = mode === 'robot' && !isVideo;
  for (const button of document.querySelectorAll('[data-activity]')) {
    button.setAttribute('aria-pressed', String(button.dataset.activity === ui.activity));
    button.disabled = ui.switching || !!ui.awaitActivity || ui.pending === 'session.start'
      || ui.pending === 'session.end' || (ui.state?.phase === 'paused' && button.dataset.activity !== ui.activity)
      || (button.dataset.activity === 'video' && localRobot);
  }
  root.classList.toggle('video-activity', isVideo);
  document.querySelector('#videoPane').hidden = !isVideo;
  document.querySelector('#videoCaptionsTitle').hidden = !isVideo;
  document.querySelector('#chatPane').hidden = !isChat;
  const mic = document.querySelector('#dialogueMic');
  mic.hidden = isVideo || localRobot;
  mic.disabled = !!ui.pending && !ui.duplex || ui.state?.phase === 'paused' || ui.switching || !!ui.awaitActivity;
  mic.setAttribute('aria-pressed', String(ui.duplex || ui.openingMic));
  mic.lastElementChild.textContent = ui.openingMic ? '取消开麦' : ui.duplex ? '关闭对话麦克风' : '麦克风对话';
  const localActions = document.querySelector('.actions');
  localActions.hidden = isVideo;
  document.querySelector('#primary').hidden = isChat && !localRobot && !ui.blocked && !ui.playing && ui.state?.phase !== 'paused';
  document.querySelector('#dictate').disabled = ui.state?.phase === 'paused';
  for (const button of document.querySelectorAll('#chatIdeas button')) {
    button.disabled = !!ui.pending || ui.state?.phase === 'paused' || (localRobot && !ui.state?.robot_connected);
  }
  paintCat();
  paintDialogue();
  document.querySelector('#prompt').textContent = childPrompt();
  document.querySelector('#modeLaptop').setAttribute('aria-checked', mode === 'laptop' ? 'true' : 'false');
  document.querySelector('#modeRobot').setAttribute('aria-checked', mode === 'robot' ? 'true' : 'false');
  for (const id of ['modeRobot', 'modeLaptop']) {
    document.getElementById(id).disabled = !!ui.awaitActivity || ui.switching || ['session.start', 'session.end'].includes(ui.pending);
  }
  const primary = document.querySelector('#primary');
  primary.textContent = primaryLabel();
  primary.disabled = !!ui.pending && !ui.playing && !ui.blocked;
  primary.setAttribute('aria-busy', ui.pending ? 'true' : 'false');
  document.querySelector('#end').disabled = !ui.state || ui.state.phase === 'idle';
  const robot = mode === 'robot';
  document.querySelector('#robotPane').hidden = !robot || !!ui.state?.robot_connected;
  document.querySelector('#stagePane').hidden = isVideo || (robot && !ui.state?.robot_connected);
  document.querySelector('#linkedPane').hidden = !(robot && ui.state?.robot_connected);
  const badges = robotBadges(ui.state);
  for (const id of ['waitHandshake', 'linkHandshake']) {
    const node = document.querySelector(`#${id}`);
    if (node) node.textContent = badges?.handshake || '等待连接机器人';
  }
  for (const id of ['waitLesson', 'linkLesson']) {
    const node = document.querySelector(`#${id}`);
    if (node) node.textContent = badges?.lesson || '尚未可上课';
  }
  document.querySelector('#portHint').textContent = ui.portHint || '';
  const status = document.querySelector('#status');
  status.hidden = isVideo;
  const waiting = Boolean(ui.pending);
  status.dataset.tone = waiting ? 'waiting' : ui.childStatus ? 'note' : '';
  status.textContent = waiting ? (WAITING[ui.pending] || '请稍等') : (ui.childStatus || '');
  const compose = document.querySelector('#compose');
  const showCompose = !isVideo && ui.compose && ui.state?.phase === 'chat';
  compose.hidden = !showCompose;
  if (ui.focusCompose && showCompose) {
    ui.focusCompose = false;
    document.querySelector('#teacherText').focus();
  }
  document.querySelector('#teacher').hidden = !ui.teacherOpen;
  document.querySelector('#teacherOpen').setAttribute('aria-expanded', ui.teacherOpen ? 'true' : 'false');
  document.querySelector('#teacherOpen').classList.toggle('alert', ui.alert && !ui.teacherOpen);
  paintTeacher();
}

function paintTeacher() {
  const phase = ui.state?.phase;
  document.querySelector('#nowOutcome').textContent = phase === 'paused' ? '已暂停' : phase === 'chat' ? '正在对话' : '未开始';
  const asr = ui.state?.asr_available;
  document.querySelector('#asr').textContent = asr === true ? '可用' : asr === false ? '请教师代录' : '尚未回报';
  document.querySelector('#notice').textContent = ui.state?.notice || '没有额外说明';
  document.querySelector('#teacherAlert').textContent = ui.teacherAlert || '';
  document.querySelector('#voiceNote').textContent = ui.voiceMissing ? '已审语音这次没有播出来，字幕已经显示。' : '';
  document.querySelector('#robotPort').textContent = ui.state?.robot_port || '未连接';
  const transcript = document.querySelector('#transcript');
  transcript.replaceChildren();
  if (!ui.heard.length) {
    const item = document.createElement('li');
    item.textContent = '还没有已审字幕';
    transcript.append(item);
  }
  for (const line of ui.heard) {
    const item = document.createElement('li');
    item.textContent = line;
    transcript.append(item);
  }
  document.querySelector('#pauseBtn').disabled = !ui.state || ui.state.phase === 'idle' || ui.state.phase === 'paused';
  document.querySelector('#resumeBtn').disabled = ui.state?.phase !== 'paused';
}

function boot() {
  twin = createClassroomTwin();
  const preview = document.querySelector('#callPreview');
  const previewEmpty = document.querySelector('#previewEmpty');
  preview.addEventListener('playing', () => { previewEmpty.hidden = Boolean(preview.srcObject); });
  videoChat = createVideoChat(document.querySelector('#callControls'), {
    video: preview,
    onChange(state) {
      if (ui.activity !== 'video' || ui.gone) return;
      ui.cloudState = state;
      previewEmpty.hidden = Boolean(preview.srcObject);
      paintCat();
      paintDialogue();
      document.querySelector('#prompt').textContent = childPrompt();
    },
  });
  document.querySelector('#dialogueMic').addEventListener('click', toggleDialogueMic);
  document.querySelector('.activities').addEventListener('click', event => {
    const button = event.target.closest('button[data-activity]');
    if (button && button.dataset.activity !== ui.activity) selectActivity(button.dataset.activity);
  });
  document.querySelector('#chatIdeas').addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || ui.pending) return;
    const text = button.textContent.trim();
    selectActivity('chat', () => send('turn.submit', buildTurn('teacher', text)));
  });
  document.querySelector('#modeLaptop').addEventListener('click', () => chooseMode('laptop'));
  document.querySelector('#modeRobot').addEventListener('click', () => chooseMode('robot'));
  document.querySelector('#primary').addEventListener('click', onPrimary);
  document.querySelector('#end').addEventListener('click', endClass);
  document.querySelector('#handshake').addEventListener('click', handshake);
  document.querySelector('#backLaptop').addEventListener('click', () => chooseMode('laptop'));
  document.querySelector('#portRefresh').addEventListener('click', loadPorts);
  document.querySelector('#dictate').addEventListener('click', () => {
    const open = !ui.compose || ui.state?.phase !== 'chat';
    selectActivity('chat', () => {
      ui.compose = ui.focusCompose = open;
      render();
    });
  });
  document.querySelector('#teacherSend').addEventListener('click', submitTeacher);
  document.querySelector('#teacherText').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      submitTeacher();
    }
  });
  document.querySelector('#teacherOpen').addEventListener('click', () => {
    ui.teacherOpen = !ui.teacherOpen;
    if (ui.teacherOpen) ui.alert = false;
    render();
  });
  document.querySelector('#pauseBtn').addEventListener('click', pauseClass);
  document.querySelector('#resumeBtn').addEventListener('click', () => send('session.resume'));
  document.querySelector('#teacherClose').addEventListener('click', () => {
    ui.teacherOpen = false;
    render();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && ui.teacherOpen) {
      ui.teacherOpen = false;
      render();
    }
  });
  window.addEventListener('pagehide', () => {
    ui.gone = true;
    videoChat.close();
    twin?.destroy();
    player.stop();
    releaseCapture();
    ui.socket?.close();
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) location.reload();
  });
  if (new URLSearchParams(location.search).get('activity') === 'video') selectActivity('video');
  else render();
  openSocket();
}

if (typeof document !== 'undefined') {
  await Promise.all([import('./twin/firmware-motion.js'), import('./twin.js')]);
  boot();
}

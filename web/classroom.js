import {Booth, COLORS, Player, SpeechTurns, captureFrame, pcmOk, permissionKind, toBase64} from './media.js';

import {createClassroomTwin} from './classroom-twin.js';
import {createCloudChat} from './classroom-cloud.js';

export {COLORS, pcmOk, toBase64};

const SPEAKS = new Set(['session.start', 'object.observe', 'turn.submit', 'session.pause', 'session.resume', 'activity.switch', 'task.next']);
const INTERRUPT = new Set(['session.end', 'session.pause', 'playback.stop', 'device.switch', 'activity.switch']);
const WAITING = {
  'session.start': '正在打开这一节课',
  'activity.switch': '正在更换活动',
  'object.observe': '正在看这件物品',
  'turn.submit': '正在听你说',
  'task.next': '正在准备下一题',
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

export function buildObserve({card = '', jpeg = '', fromBoard = false} = {}) {
  if (card) {
    if (!COLORS.includes(card)) throw new Error('请选择红、蓝、黄或绿');
    return {card};
  }
  if (fromBoard) return {};
  if (jpeg) return {jpeg_b64: jpeg};
  throw new Error('请打开摄像头，或点一张色卡');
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

export function lineKind({pending = '', prompt = '', phase = ''} = {}) {
  if (pending) return 'waiting';
  if (phase !== 'answer' && phase !== 'observe') return 'line';
  if (phase === 'answer' && /色卡|比一比|再看看|慢慢来|指一指/.test(prompt)) return 'hint';
  if (/没听清|看不清|再说一次|框框/.test(prompt)) return 'retry';
  return 'line';
}

export function childSafe(message) {
  const text = String(message || '');
  if (/代录|语音识别/.test(text)) return '这次请老师帮忙记下孩子说的话';
  if (/摄像头|色卡|看不清|画面/.test(text)) return '可以换个位置，或点一张色卡';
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

export function taskSummary(state) {
  const events = Array.isArray(state?.events) ? state.events : [];
  const current = events.find((item) => item && item.task_id === state?.task_id) || null;
  const why = state?.recommendation || current?.reason || '';
  if (!state || state.phase === 'idle') {
    return {task: '还没有开始', first: '还没有独立作答', hints: '—', why: why || '还需观察', mastery: null, source: '', outcome: ''};
  }
  if (state.activity === 'chat') {
    return {task: '小猫聊天', first: '—', hints: '—', why: '聊天不计入颜色练习成绩。', mastery: null, source: '', outcome: phaseName(state.phase)};
  }
  if (current) {
    return {
      task: current.skill || '颜色任务',
      first: current.first_correct === true ? '首次独立答对' : current.first_correct === false ? '首次没有答对' : '还没有独立作答',
      hints: String(current.hints ?? 0),
      why: why || '还需观察',
      mastery: typeof current.probability === 'number' ? current.probability : null,
      source: current.source || '',
      outcome: current.outcome || '',
    };
  }
  return {
    task: state.reference ? `辨认${state.reference}` : '颜色侦探',
    first: '尚未结算',
    hints: '尚未结算',
    why: why || '还需观察',
    mastery: null,
    source: '',
    outcome: phaseName(state.phase),
  };
}

function phaseName(phase) {
  return {chat: '正在聊天', observe: '正在观察', answer: '等待作答', complete: '本题已完成', paused: '已暂停', idle: '未开始'}[phase] || '进行中';
}

function ribbonText(kind, prompt) {
  if (kind === 'hint') return '提示';
  if (kind === 'retry') return /看不清|框/.test(prompt || '') ? '再看一次' : '再说一次';
  return '';
}

let twin;
let cloud;
const ui = {
  activity: 'game',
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
  capturing: false,
  playing: false,
  blocked: false,
  robotTalk: false,
  mouthTimer: 0,
  playedKey: '',
  voiceMissing: false,
  camera: false,
  card: '',
  localColor: '',
  freezeUrl: '',
  holdPrompt: false,
  compose: false,
  focusCompose: false,
  childStatus: '',
  teacherAlert: '',
  alert: false,
  heard: [],
  sawRobot: false,
  whyOpen: false,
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

const booth = new Booth((level) => {
  document.querySelector('#meter')?.style.setProperty('--level', String(level || 0));
});

function needsLink() {
  const phase = ui.state?.phase;
  return ui.state?.mode === 'robot' && !ui.state.robot_connected && (['observe', 'answer', 'chat'].includes(phase));
}

function childPrompt() {
  if (ui.activity === 'cloud') return ui.cloudState.text || '打开麦克风，就可以和我聊天了。';
  if (ui.holdPrompt) return '正在换一种方式。';
  if (ui.activity === 'chat' && (!ui.state || ui.state.phase === 'idle')) return '你好呀！想听首歌，还是和我玩成语接龙？';
  if (ui.state?.prompt) return ui.state.prompt;
  if (!ui.state || ui.state.phase === 'idle') return '把有颜色的小物品放在右边，我们一起看一看。';
  return '……';
}

function paintCat() {
  const state = ui.state || {};
  const remote = ui.activity === 'cloud';
  const phase = remote ? ui.cloudState.phase : state.phase;
  const listen = remote ? phase === 'listening' : ui.speakingInput || ui.recording || (ui.pending === 'turn.submit' && state.mode === 'robot');
  const think = remote ? phase === 'thinking' || phase === 'connecting' : ui.capturing || Boolean(ui.pending);
  const speak = remote ? phase === 'speaking' : ui.robotTalk || ui.playing;
  let emotion = 'neutral', label = '小猫在这里';
  if (listen) { emotion = 'listening'; label = '在听你说'; }
  else if (think) { emotion = 'thinking'; label = ui.capturing ? '在看道具' : '想一想'; }
  else if (phase === 'paused') { label = '休息中'; }
  else if (phase && phase !== 'idle') {
    emotion = state.reaction || (phase === 'complete' ? 'happy' : 'listening');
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
  const lines = ui.activity === 'cloud' ? ui.cloudState.turns || [] : ui.localLines;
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
    if (ui.state?.activity && ui.activity !== 'cloud') ui.activity = ui.state.activity;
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
    ui.localColor = '';
    ui.card = '';
    clearFreeze();
    player.stop();
    stopMouth();
    booth.stopMic();
    ui.recording = false;
    ui.armed = null;
  }
  if (next.phase === 'idle') ui.localLines = [];
  if (next.phase === 'paused' || next.phase === 'idle') releaseCapture();
  if (next.phase === 'idle') {
    ui.compose = ui.teacherOpen = ui.whyOpen = false;
    document.querySelector('#teacherText').value = '';
  }
  if (next.task_id !== previous?.task_id) {
    ui.card = ui.localColor = '';
    clearFreeze();
  }
  ui.state = next;
  if (ui.activity !== 'cloud' && next.phase !== 'idle' && next.activity) ui.activity = next.activity;
  if (next.mode === 'laptop' || next.mode === 'robot') ui.desiredMode = next.mode;
  if (next.prompt && ui.heard.at(-1) !== next.prompt) ui.heard.push(next.prompt);
  if (ui.heard.length > 40) ui.heard.shift();
  if ('robot_connected' in next) {
    const dropped = ui.sawRobot && next.mode === 'robot' && !next.robot_connected;
    ui.sawRobot = !!(next.mode === 'robot' && next.robot_connected);
    ui.childStatus = dropped ? '机器人先休息一下，可以重连，也可以回到笔记本。' : '';
  } else ui.childStatus = '';
  if (next.asr_available === false && ['chat', 'answer'].includes(next.phase)) ui.compose = true;
  rememberLine(next, kind);
  if (ui.activity !== 'cloud' && !ui.skipAudio && !ui.speakingInput) presentAudio(next, kind);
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
  if (ui.activity !== 'cloud' && ui.state?.activity) ui.activity = ui.state.activity;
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
  ui.card = '';
  ui.localColor = '';
  ui.sawRobot = false;
  clearTimeout(ui.timer);
  player.stop();
  stopMouth();
  releaseCapture();
  document.querySelector('#teacherText').value = '';
  ui.childStatus = message;
  render();
}

function clearFreeze() {
  if (ui.freezeUrl) URL.revokeObjectURL(ui.freezeUrl);
  ui.freezeUrl = '';
  const image = document.querySelector('#freeze');
  if (image) {
    image.removeAttribute('src');
    image.hidden = true;
  }
}

function releaseCapture() {
  ui.captureEpoch++;
  ui.duplex = ui.speakingInput = ui.skipAudio = false;
  ui.queuedTurn = null;
  ui.openingMic = false;
  ui.capturing = ui.recording = ui.camera = false;
  ui.armed = null;
  booth.abandonMic();
  booth.closeCamera();
  detachVideo();
  clearFreeze();
}

function detachVideo() {
  const video = document.querySelector('#video');
  if (video) video.srcObject = null;
}

function showFreeze(url) {
  clearFreeze();
  ui.freezeUrl = url;
  const image = document.querySelector('#freeze');
  image.src = url;
  image.hidden = false;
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
  if (activity === 'cloud' && modeNow() !== 'laptop') return;
  ui.teacherOpen = false;
  if (activity !== ui.activity) {
    const previous = ui.activity;
    ui.activity = activity;
    if (previous === 'cloud') cloud.close();
    player.stop();
    stopMouth();
    releaseCapture();
    ui.cloudState = {};
    ui.compose = false;
    ui.localColor = ui.card = ui.childStatus = '';
    document.querySelector('#teacherText').value = '';
    twin?.reset();
    if (activity === 'cloud') {
      cloud.open();
      render();
      return;
    }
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
  if (ui.activity === 'cloud' && mode === 'robot') selectActivity(ui.state?.activity || 'game');
  if (ui.switching && ui.desiredMode === mode) return;
  if (ui.desiredMode === mode && (!ui.state || ui.state.mode === mode || ui.state.phase === 'idle')) return;
  ui.desiredMode = mode;
  player.stop();
  stopMouth();
  releaseCapture();
  ui.localColor = '';
  ui.card = '';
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

async function look() {
  if (needsLink()) return handshake();
  if (ui.capturing || ui.pending) return;
  const card = ui.card;
  const fromBoard = ui.state.mode === 'robot' && ui.state.robot_connected && !card;
  let jpeg = '';
  if (!card && !fromBoard) {
    if (!ui.camera) {
      ui.childStatus = '请打开摄像头，或点一张色卡。';
      render();
      return;
    }
    const epoch = ui.captureEpoch;
    ui.capturing = true;
    render();
    try {
      const shot = await captureFrame(document.querySelector('#video'));
      if (epoch !== ui.captureEpoch) { URL.revokeObjectURL(shot.url); return; }
      jpeg = shot.b64;
      ui.localColor = shot.color || '';
      showFreeze(shot.url);
    } catch (error) {
      ui.childStatus = error.message || '没有拍到画面，可以改用色卡。';
      ui.capturing = false;
      render();
      return;
    }
    ui.capturing = false;
  }
  try {
    const payload = buildObserve({card, jpeg, fromBoard});
    ui.card = '';
    send('object.observe', payload);
  } catch (error) {
    ui.childStatus = error.message;
    render();
  }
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
      ui.childStatus = ui.armed ? '录好了，点说好了发给小猫。' : '再多说一点点颜色。';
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
    ui.childStatus = '再多说一点点颜色。';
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
  if (!['answer', 'chat'].includes(ui.state?.phase)) {
    ui.childStatus = '小猫问过颜色之后再录入。';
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
  ui.localColor = '';
  send('session.end', {}, {force: true});
}

async function toggleCamera() {
  if ((ui.switching ? ui.desiredMode : ui.state?.mode) === 'robot') return;
  if (ui.camera) {
    booth.closeCamera();
    detachVideo();
    ui.camera = false;
    render();
    return;
  }
  const epoch = ui.captureEpoch;
  try {
    const stream = await booth.openCamera();
    if (!stream || epoch !== ui.captureEpoch) return;
    const video = document.querySelector('#video');
    video.srcObject = stream;
    await video.play().catch(() => {});
    if (epoch !== ui.captureEpoch) return;
    ui.camera = true;
    ui.childStatus = '';
    render();
  } catch {
    ui.camera = false;
    ui.childStatus = '摄像头没有打开，可以用色卡继续。';
    render();
  }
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
  if (ui.pending || ui.capturing) return;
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
  if (ui.state.phase === 'observe') return look();
  if (ui.state.phase === 'answer' || ui.state.phase === 'chat') return beginTalk();
  if (ui.state.phase === 'complete') send('task.next');
  else if (ui.state.phase === 'paused') { ui.teacherOpen = true; render(); document.querySelector('#resumeBtn').focus(); }
}

function primaryLabel() {
  if (ui.blocked) return '听小猫说';
  if (ui.playing || ui.robotTalk) return '停止回答';
  if (ui.pending) return WAITING[ui.pending] || '请稍等';
  if (ui.capturing) return '正在看这件物品';
  if (ui.recording || ui.armed) return '说好了';
  if (!ui.state || ui.state.phase === 'idle') return '开始体验';
  if (needsLink()) return '连接机器人';
  if (ui.state.phase === 'answer' && ui.state.asr_available === false && ui.state.mode !== 'robot') return '老师代录';
  return {chat: '点一下说话', observe: '看一看', answer: '点一下说话', complete: '下一题', paused: '请老师接管'}[ui.state.phase] || '继续';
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
  const isChat = ui.activity === 'chat', isCloud = ui.activity === 'cloud';
  const localRobot = mode === 'robot' && !isCloud;
  for (const button of document.querySelectorAll('[data-activity]')) {
    button.setAttribute('aria-pressed', String(button.dataset.activity === ui.activity));
    button.disabled = ui.switching || !!ui.awaitActivity || ui.pending === 'session.start'
      || ui.pending === 'session.end' || (ui.state?.phase === 'paused' && button.dataset.activity !== ui.activity)
      || (button.dataset.activity === 'cloud' && localRobot);
  }
  document.querySelector('#cloudPane').hidden = !isCloud;
  document.querySelector('#chatPane').hidden = !isChat;
  document.querySelector('#cards').hidden = isChat;
  document.querySelector('#openCloud').disabled = localRobot || ui.state?.phase === 'paused';
  const mic = document.querySelector('#dialogueMic');
  mic.hidden = isCloud || localRobot;
  mic.disabled = !!ui.pending && !ui.duplex || ui.state?.phase === 'paused' || ui.switching || !!ui.awaitActivity;
  mic.setAttribute('aria-pressed', String(ui.duplex || ui.openingMic));
  mic.lastElementChild.textContent = ui.openingMic ? '取消开麦' : ui.duplex ? '关闭对话麦克风' : '麦克风对话';
  const localActions = document.querySelector('.actions');
  localActions.hidden = isCloud;
  document.querySelector('#primary').hidden = isChat && !localRobot && !ui.blocked && !ui.playing && ui.state?.phase !== 'paused';
  document.querySelector('#visualTools').hidden = isChat;
  document.querySelector('#dictate').textContent = isChat ? '打字聊天' : '代录';
  document.querySelector('#composeLabel').textContent = isChat ? '你说' : '老师代录';
  document.querySelector('#teacherText').placeholder = isChat ? '写一句想对小猫说的话' : '写下孩子说的话';
  document.querySelector('#dictate').disabled = !isChat && ui.state?.phase !== 'answer' || ui.state?.phase === 'paused';
  for (const button of document.querySelectorAll('#chatIdeas button')) {
    button.disabled = !!ui.pending || ui.state?.phase === 'paused' || (localRobot && !ui.state?.robot_connected);
  }
  const prompt = ui.state?.prompt || '';
  const kind = lineKind({pending: ui.pending || (ui.capturing ? 'object.observe' : ''), prompt: ui.holdPrompt ? '' : prompt, phase: ui.state?.phase});
  paintCat();
  paintDialogue();
  document.querySelector('#prompt').textContent = childPrompt();
  const ribbon = document.querySelector('#ribbon');
  const ribbonLabel = ribbonText(kind, prompt);
  ribbon.hidden = !ribbonLabel;
  ribbon.dataset.kind = kind;
  ribbon.textContent = ribbonLabel;
  document.querySelector('#modeLaptop').setAttribute('aria-checked', mode === 'laptop' ? 'true' : 'false');
  document.querySelector('#modeRobot').setAttribute('aria-checked', mode === 'robot' ? 'true' : 'false');
  for (const id of ['modeRobot', 'modeLaptop']) {
    document.getElementById(id).disabled = !!ui.awaitActivity || ui.switching || ['session.start', 'session.end'].includes(ui.pending);
  }
  const primary = document.querySelector('#primary');
  primary.textContent = primaryLabel();
  primary.disabled = !!(ui.pending || ui.capturing) && !ui.playing && !ui.blocked;
  primary.setAttribute('aria-busy', ui.pending || ui.capturing ? 'true' : 'false');
  document.querySelector('#end').disabled = !ui.state || ui.state.phase === 'idle';
  const robot = mode === 'robot';
  document.querySelector('#robotPane').hidden = !robot || !!ui.state?.robot_connected;
  document.querySelector('#stagePane').hidden = isCloud || (robot && !ui.state?.robot_connected);
  document.querySelector('#linkedPane').hidden = !(robot && ui.state?.robot_connected);
  document.querySelector('#laptopPane').hidden = robot || isChat;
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
  document.querySelector('#cameraToggle').hidden = robot;
  document.querySelector('#cameraToggle').textContent = ui.camera ? '关闭摄像头' : '打开摄像头';
  document.querySelector('#frameEmpty').hidden = ui.camera || !!ui.freezeUrl;
  document.querySelector('#meter').hidden = !ui.recording;
  document.querySelector('#laptopPane').classList.toggle('live', ui.camera);
  const cards = document.querySelector('#cards');
  cards.classList.toggle('hinting', kind === 'hint' || kind === 'retry');
  for (const button of cards.querySelectorAll('button')) {
    button.setAttribute('aria-pressed', button.dataset.card === ui.card ? 'true' : 'false');
  }
  const status = document.querySelector('#status');
  status.hidden = isCloud;
  const waiting = kind === 'waiting';
  status.dataset.tone = waiting ? 'waiting' : ui.childStatus ? 'note' : '';
  status.textContent = waiting ? (WAITING[ui.pending] || '正在看这件物品') : (ui.childStatus || '');
  const compose = document.querySelector('#compose');
  const showCompose = !isCloud && ui.compose && ['answer', 'chat'].includes(ui.state?.phase);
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
  const summary = taskSummary(ui.state);
  document.querySelector('#nowTask').textContent = summary.task;
  document.querySelector('#nowFirst').textContent = summary.first;
  document.querySelector('#nowHints').textContent = summary.hints;
  document.querySelector('#nowWhy').textContent = summary.why;
  document.querySelector('#nowSource').textContent = summary.source || '—';
  document.querySelector('#nowOutcome').textContent = summary.outcome || '—';
  document.querySelector('#nowMastery').textContent = summary.mastery == null
    ? '还需观察'
    : `约 ${Math.round(summary.mastery * 100)}%（演示估计，只说明这一节）`;
  document.querySelector('#reference').textContent = ui.state?.reference || '还没有';
  document.querySelector('#localColor').textContent = ui.localColor || '还没有';
  const asr = ui.state?.asr_available;
  document.querySelector('#asr').textContent = asr === true ? '可用' : asr === false ? '请教师代录' : '尚未回报';
  document.querySelector('#notice').textContent = ui.state?.notice || '没有额外说明';
  document.querySelector('#teacherAlert').textContent = ui.teacherAlert || '';
  document.querySelector('#voiceNote').textContent = ui.voiceMissing ? '已审语音这次没有播出来，字幕已经显示。' : '';
  document.querySelector('#robotPort').textContent = ui.state?.robot_port || '未连接';
  const why = document.querySelector('#whyMore');
  why.hidden = !ui.whyOpen;
  const events = Array.isArray(ui.state?.events) ? ui.state.events : [];
  const basis = events.find((item) => item?.task_id === ui.state?.task_id) || events.at(-1);
  const basisFirst = basis?.first_correct === true ? '首次答对' : basis?.first_correct === false ? '首次未答对' : '还没有独立作答';
  why.textContent = basis
    ? `${basis.skill || '上一题'}：${basisFirst}，提示 ${basis.hints ?? 0} 次，来源 ${basis.source || '—'}，${basis.outcome || '—'}。${basis.reason || '还需观察'}`
    : '还需观察';
  const list = document.querySelector('#events');
  list.replaceChildren();
  if (!events.length) {
    const item = document.createElement('li');
    item.textContent = '还需观察';
    list.append(item);
  }
  for (const event of events) {
    const item = document.createElement('li');
    const title = document.createElement('strong');
    title.textContent = `${event.skill || '任务'} · ${event.outcome || ''}`;
    const detail = document.createElement('span');
    const mastery = typeof event.probability === 'number' ? `估计 ${Math.round(event.probability * 100)}%` : '还需观察';
    const first = event.first_correct === true ? '首次答对' : event.first_correct === false ? '首次未答对' : '还没有独立作答';
    detail.textContent = `${first} · 提示 ${event.hints ?? 0} 次 · ${event.source || '—'} · ${mastery}`;
    item.append(title, detail);
    list.append(item);
  }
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
  const pageSwitch = document.querySelector('#pageSwitch');
  document.addEventListener('click', event => {
    if (!pageSwitch.contains(event.target)) pageSwitch.open = false;
  });
  pageSwitch.addEventListener('keydown', event => {
    if (event.key === 'Escape' && pageSwitch.open) {
      pageSwitch.open = false;
      pageSwitch.querySelector('summary').focus();
    }
  });
  cloud = createCloudChat(document.querySelector('#cloudPane'), {onChange(state) {
    if (ui.activity !== 'cloud' || ui.gone) return;
    ui.cloudState = state;
    paintCat();
    paintDialogue();
    document.querySelector('#prompt').textContent = childPrompt();
  }});
  const video = document.querySelector('#video');
  video.addEventListener('resize', () => {
    if (video.videoHeight) document.querySelector('#imageBounds').style.setProperty('--frame-ratio', video.videoWidth / video.videoHeight);
  });
  document.querySelector('#dialogueMic').addEventListener('click', toggleDialogueMic);
  document.querySelector('#openCloud').addEventListener('click', () => selectActivity('cloud'));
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
  document.querySelector('#cameraToggle').addEventListener('click', toggleCamera);
  document.querySelector('#handshake').addEventListener('click', handshake);
  document.querySelector('#backLaptop').addEventListener('click', () => chooseMode('laptop'));
  document.querySelector('#portRefresh').addEventListener('click', loadPorts);
  document.querySelector('#dictate').addEventListener('click', () => {
    const toggle = () => {
      ui.compose = !ui.compose;
      if (ui.compose) ui.focusCompose = true;
      render();
    };
    if (ui.activity === 'chat' && ui.state?.phase !== 'chat') selectActivity('chat', toggle);
    else toggle();
  });
  document.querySelector('#teacherSend').addEventListener('click', submitTeacher);
  document.querySelector('#teacherText').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      submitTeacher();
    }
  });
  document.querySelector('#cards').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-card]');
    if (!button) return;
    ui.card = button.dataset.card;
    if (ui.state?.phase === 'observe' && !ui.pending && !ui.capturing) look();
    else {
      if (ui.state?.phase === 'answer') ui.childStatus = '对着色卡看一看，然后说出颜色。';
      render();
    }
  });
  document.querySelector('#teacherOpen').addEventListener('click', () => {
    ui.teacherOpen = !ui.teacherOpen;
    if (ui.teacherOpen) ui.alert = false;
    render();
  });
  document.querySelector('#whyToggle').addEventListener('click', () => {
    ui.whyOpen = !ui.whyOpen;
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
    cloud?.close();
    twin?.destroy();
    player.stop();
    releaseCapture();
    ui.socket?.close();
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) location.reload();
  });
  render();
  openSocket();
}

if (typeof document !== 'undefined') {
  await Promise.all([import('./twin/firmware-motion.js'), import('./twin.js')]);
  boot();
}

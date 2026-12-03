import {Booth, COLORS, Player, cameraJpeg, captureCameraImage, pcmOk, toBase64} from './media.js';

const el = id => document.getElementById(id);
const video = el('classVideo');
const mode = el('classMode');
const port = el('classPort');
const booth = new Booth();
const player = new Player(() => {});
const swatches = ['#c44842', '#2f69ad', '#edbd35', '#438960'];
let socket, state, replyTimeout;
let busy = false, cameraOpening = false, photoPending = false, micOpening = false;

function colorButtons(container, action) {
  return COLORS.map((color, index) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = color;
    button.style.setProperty('--swatch', swatches[index]);
    button.onclick = () => action(color);
    container.append(button);
    return button;
  });
}
const cards = colorButtons(el('classCardButtons'), card => send('object.observe', {card}));
const choices = colorButtons(el('classChoices'), choice => send('turn.submit', {choice}));

function status(message) { el('classError').textContent = message; }

async function api(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || '暂时无法连接课堂服务。');
  return data;
}

function render() {
  const running = !!socket;
  const robot = state?.mode === 'robot';
  const waiting = robot && !state.robot_connected;
  const observing = state?.phase === 'observe' && !waiting;
  const answering = state?.phase === 'answer' && !waiting;
  const complete = state?.phase === 'complete' && !waiting;
  const paused = state?.phase === 'paused';
  const camera = booth.liveCamera;
  const locked = busy || photoPending || micOpening || booth.recording;
  const voiceReady = state?.asr_available && (!robot || state.robot_class_ready);
  mode.disabled = running || busy;
  el('classStart').hidden = running;
  el('classStart').disabled = busy;
  el('classEnd').hidden = !running;
  el('classRobot').hidden = !waiting;
  el('classConnect').disabled = locked || !port.value;
  el('classPractice').hidden = !state || (waiting && !paused);
  el('classObserve').hidden = !observing;
  el('classAnswer').hidden = !answering;
  el('classComplete').hidden = !complete;
  el('classPause').hidden = paused;
  el('classPause').disabled = busy;
  el('classResume').hidden = !paused;
  el('classResume').disabled = busy;
  el('classPrompt').textContent = state?.prompt || '';
  el('classNotice').textContent = state?.notice || '';
  el('classReplay').hidden = !state?.audio_url;
  el('classReplay').disabled = locked;
  el('classPreview').hidden = !camera;
  el('classCameraGuide').textContent = robot ? '把物品的有色部分对准机器人摄像头。' : '把物品的有色部分放进取景框。';
  el('classCamera').hidden = robot;
  el('classCamera').disabled = locked || cameraOpening;
  el('classCamera').textContent = camera ? '关闭摄像头' : '开启摄像头';
  el('classCapture').hidden = !robot && !camera;
  el('classCapture').disabled = locked || (!robot && !video.videoWidth);
  cards.forEach(button => { button.disabled = locked || !observing; });
  choices.forEach(button => { button.disabled = locked || !answering; });
  el('classVoice').hidden = !answering || !voiceReady;
  el('classVoice').disabled = busy || micOpening;
  el('classVoice').textContent = booth.recording ? '结束录音并作答' : '用麦克风作答';
  el('classVoiceHint').hidden = !answering || voiceReady;
  const result = state?.events.find(item => item.task_id === state.task_id);
  el('classResult').textContent = result ? `${result.skill} · ${result.outcome}` : '';
  el('classRecommendation').textContent = state?.recommendation || '';
  el('classNext').disabled = busy;
}

function stopCamera() {
  booth.closeCamera();
  video.srcObject = null;
  cameraOpening = false;
}

function close(message = '') {
  const closing = socket;
  socket = state = null;
  busy = micOpening = photoPending = false;
  clearTimeout(replyTimeout);
  stopCamera();
  booth.abandonMic();
  player.stop();
  if (closing && closing.readyState < WebSocket.CLOSING) closing.close();
  el('classCard').open = false;
  status(message);
  render();
}

function send(type, fields = {}) {
  if (socket?.readyState !== WebSocket.OPEN) return;
  player.stop();
  status('');
  busy = true;
  socket.send(JSON.stringify({type, session_id: state?.session_id, generation: state?.generation,
    task_id: state?.task_id, turn_id: state?.turn_id, ...fields}));
  clearTimeout(replyTimeout);
  replyTimeout = setTimeout(() => close('课堂响应超时，请重新开始。'), 25000);
  render();
}

async function currentLearner() {
  const data = await api('/api/embodied/learning/session');
  el('classLearner').textContent = data.learner ? `当前学习档案 · ${data.learner.name}` : '当前学习档案 · 访客';
  return data.learner?.user_id || 'guest';
}

function policyMessage(policy) {
  if (policy.locked) return '互动已暂停。请家长在「成长与家长」验证并恢复。';
  if (policy.limit_reached) return '今日互动时间已用完，明天再见。';
  return '';
}

async function heartbeat() {
  const connection = socket;
  if (!state || document.hidden) return;
  try {
    const policy = state.phase === 'paused' ? await api('/api/embodied/parent') :
      await api('/api/embodied/parent/heartbeat', {method: 'POST'});
    const message = policyMessage(policy);
    if (socket === connection && message) close(message);
  } catch (error) {
    if (socket === connection) close(error.message);
  }
}

el('classStart').onclick = async () => {
  busy = true;
  status('正在进入课堂…');
  render();
  try {
    const policy = await api('/api/embodied/parent');
    if (policyMessage(policy)) throw new Error(policyMessage(policy));
    const target = new URL('/ws/classroom', location.href);
    target.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    target.searchParams.set('user_id', await currentLearner());
    const connection = socket = new WebSocket(target);
    replyTimeout = setTimeout(() => close('课堂连接超时，请重新开始。'), 12000);
    connection.onopen = () => {
      if (socket === connection) send('session.start', {mode: mode.value, activity: 'game'});
    };
    connection.onmessage = ({data}) => {
      if (socket !== connection) return;
      clearTimeout(replyTimeout);
      busy = false;
      const result = JSON.parse(data);
      if (result.type === 'error') {
        if (!state || result.message.includes('学习档案已切换')) return close(result.message);
        status(result.message);
        heartbeat();
        render();
        return;
      }
      const first = !state;
      state = result;
      if (state.phase !== 'observe') {
        stopCamera();
        el('classCard').open = false;
      }
      if (state.phase !== 'answer') booth.abandonMic();
      if (first && state.mode === 'robot') loadPorts();
      if (state.phase === 'paused') heartbeat();
      render();
    };
    connection.onclose = () => { if (socket === connection) close('课堂已断开，请重新开始。'); };
  } catch (error) { close(error.message); }
  render();
};

async function loadPorts() {
  const connection = socket;
  try {
    const {ports} = await api('/api/ports');
    if (connection !== socket) return;
    port.replaceChildren(new Option(ports.length ? '选择串口' : '暂无串口设备', ''),
      ...ports.map(item => new Option(item.label, item.device)));
    render();
  } catch (error) { if (connection === socket) status(error.message); }
}
el('classPorts').onclick = loadPorts;
port.onchange = render;
el('classConnect').onclick = () => send('robot.connect', {port: port.value});

el('classCamera').onclick = async () => {
  if (booth.liveCamera) { stopCamera(); render(); return; }
  cameraOpening = true;
  status('');
  render();
  try {
    const stream = await booth.openCamera();
    if (stream) video.srcObject = stream;
  } catch (error) {
    if (cameraOpening) status(`摄像头无法开启 · ${error.message}。可由陪练者选色卡。`);
  } finally { cameraOpening = false; render(); }
};
video.onloadeddata = render;
el('classCapture').onclick = async () => {
  if (state.mode === 'robot') { send('object.observe'); return; }
  const connection = socket;
  photoPending = true;
  render();
  try {
    const blob = await cameraJpeg(captureCameraImage(video));
    const bytes = new Uint8Array(await blob.arrayBuffer());
    if (socket === connection && state.phase === 'observe' && !busy) send('object.observe', {jpeg_b64: toBase64(bytes)});
  } catch (error) { if (socket === connection) status(error.message); }
  finally { if (socket === connection) { photoPending = false; render(); } }
};

function submitVoice(pcm) {
  if (!pcm || !pcmOk(pcm.byteLength)) {
    status('没有录到清晰的声音，可以重试或选择颜色。');
    render();
    return;
  }
  send('turn.submit', {pcm16_b64: toBase64(pcm)});
}
el('classVoice').onclick = async () => {
  if (state.mode === 'robot') { send('turn.submit', {robot_record: true}); return; }
  if (booth.recording) { submitVoice(booth.finishMic()); return; }
  const connection = socket;
  micOpening = true;
  player.stop();
  render();
  try { await booth.startMic(submitVoice); }
  catch (error) { if (socket === connection) status(`麦克风无法开启 · ${error.message}。可以选择颜色。`); }
  finally { if (socket === connection) { micOpening = false; render(); } }
};

el('classReplay').onclick = () => player.replace(state.audio_url);
el('classNext').onclick = () => send('task.next');
el('classPause').onclick = () => { booth.abandonMic(); send('session.pause'); };
el('classResume').onclick = () => send('session.resume');
el('classEnd').onclick = () => close('本次课堂已结束。');
window.addEventListener('pagehide', () => close());
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    stopCamera();
    booth.abandonMic();
    player.stop();
    render();
  } else heartbeat();
});
setInterval(heartbeat, 10000);
currentLearner().catch(error => status(error.message));
render();

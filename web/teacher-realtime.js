const configNode = document.querySelector('#config');
const errorNode = document.querySelector('#error');
const heardNode = document.querySelector('#heard');
const replyNode = document.querySelector('#reply');
const captureNode = document.querySelector('#capture');
const preview = document.querySelector('#preview');
const confirmSelf = document.querySelector('#confirm-self');
const confirmProps = document.querySelector('#confirm-props');
const startButton = document.querySelector('#start');
const talkButton = document.querySelector('#talk');
const stopButton = document.querySelector('#stop-reply');
const endButton = document.querySelector('#end');

let cloud = null;
let socket = null;
let stream = null;
let micContext = null;
let playContext = null;
let worklet = null;
let recording = false;
let turnId = '';
let phase = 'boot';
let playEpoch = 0;
let nextPlay = 0;
let playNodes = [];
let replyText = '';
let replyTranscript = '';
let flushWait = null;
let durationTimer = 0;
let sessionEpoch = 0;
const profile = document.querySelector('#profile');
const profileQuery = () => profile.value === 'legacy' ? '?profile=legacy' : '';

function confirmed() {
  return confirmSelf.checked && confirmProps.checked;
}

function say(message) {
  errorNode.textContent = message || '';
}

function render() {
  profile.disabled = phase !== 'boot';
  const ready = cloud && cloud.ready;
  startButton.disabled = phase !== 'boot' || !ready || !confirmed();
  talkButton.disabled = phase !== 'live';
  stopButton.disabled = phase !== 'waiting';
  endButton.disabled = phase === 'boot';
  talkButton.textContent = phase === 'recording' ? '说好了' : '点一下说话';
  if (phase === 'recording') talkButton.disabled = false;
}

function describe(status) {
  cloud = status;
  if (!status.ready) {
    configNode.textContent = status.model + ' · ' + (status.reason || '配置未就绪');
    configNode.classList.add('warn');
    render();
    return;
  }
  configNode.classList.remove('warn');
  const where = status.legacy ? '3.5 旧域名' : '北京业务空间';
  configNode.textContent = `${status.model} · Manual · 输入 ${status.input_sample_rate} Hz · 输出 ${status.output_sample_rate} Hz · ${status.voice} · ${where}`;
  render();
}

async function loadStatus() {
  const selected = profileQuery();
  cloud = null;
  render();
  const response = await fetch('/api/teacher/realtime/status' + selected);
  const result = await response.json();
  if (selected === profileQuery()) describe(result);
}

function bytesToBase64(bytes) {
  let binary = '';
  const size = 0x8000;
  for (let index = 0; index < bytes.length; index += size) {
    binary += String.fromCharCode(...bytes.subarray(index, index + size));
  }
  return btoa(binary);
}

function base64ToBytes(value) {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

function send(payload) {
  if (!socket || socket.readyState !== WebSocket.OPEN) {
    say('联调连接不在');
    return;
  }
  socket.send(JSON.stringify(payload));
}

function stopPlayback() {
  playEpoch += 1;
  playNodes.forEach((node) => {
    try { node.stop(); } catch (error) { /* already stopped */ }
  });
  playNodes = [];
  nextPlay = 0;
}

function playPcm(value) {
  if (!playContext) playContext = new AudioContext();
  const epoch = playEpoch;
  const bytes = base64ToBytes(value);
  const length = Math.floor(bytes.byteLength / 2);
  if (!length) return;
  const view = new DataView(bytes.buffer, bytes.byteOffset, length * 2);
  const floats = new Float32Array(length);
  for (let index = 0; index < length; index += 1) floats[index] = view.getInt16(index * 2, true) / 32768;
  const buffer = playContext.createBuffer(1, length, 24000);
  buffer.copyToChannel(floats, 0);
  const source = playContext.createBufferSource();
  source.buffer = buffer;
  source.connect(playContext.destination);
  const startAt = Math.max(playContext.currentTime + 0.02, nextPlay);
  source.start(startAt);
  nextPlay = startAt + buffer.duration;
  playNodes.push(source);
  source.onended = () => {
    if (epoch === playEpoch) playNodes = playNodes.filter(item => item !== source);
  };
  playContext.resume();
}

function resetReply() {
  replyText = '';
  replyTranscript = '';
  replyNode.textContent = '等待云端回复';
}

function showReply() {
  replyNode.textContent = replyTranscript || replyText || '等待云端回复';
}

async function enableCapture() {
  if (!confirmed()) throw new Error('请先确认说话的是讲解员本人，并且画面里只有道具');
  const epoch = sessionEpoch;
  const incoming = await navigator.mediaDevices.getUserMedia({
    audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true},
    video: {facingMode: 'environment', width: {ideal: 640}, height: {ideal: 480}},
  });
  if (epoch !== sessionEpoch || !confirmed()) {
    incoming.getTracks().forEach(track => track.stop());
    throw new Error('本次采集已经结束');
  }
  stream = incoming;
  preview.srcObject = stream;
  stream.getAudioTracks().forEach((track) => { track.enabled = false; });
  micContext = new AudioContext();
  const source = micContext.createMediaStreamSource(stream);
  try {
    await micContext.audioWorklet.addModule('/static/teacher-pcm-worklet.js');
    if (epoch !== sessionEpoch) throw new Error('本次采集已经结束');
    worklet = new AudioWorkletNode(micContext, 'teacher-pcm-16k');
    worklet.port.onmessage = onPcm;
    source.connect(worklet);
    const silent = micContext.createGain();
    silent.gain.value = 0;
    worklet.connect(silent).connect(micContext.destination);
  } catch (error) {
    if (epoch !== sessionEpoch) throw error;
    const processor = micContext.createScriptProcessor(4096, 1, 1);
    processor.onaudioprocess = (event) => {
      if (!recording) return;
      const floats = event.inputBuffer.getChannelData(0);
      postPcm(floatsToPcm(floats, micContext.sampleRate));
    };
    const mute = micContext.createGain();
    mute.gain.value = 0;
    source.connect(processor);
    processor.connect(mute);
    mute.connect(micContext.destination);
    worklet = processor;
  }
  captureNode.textContent = '摄像头已打开。点一下说话之后才会把声音送出去。';
}

function floatsToPcm(floats, rate) {
  const step = rate / 16000;
  const samples = [];
  for (let offset = 0; offset < floats.length; offset += step) {
    const index = Math.min(floats.length - 1, Math.floor(offset));
    const clipped = Math.max(-1, Math.min(1, floats[index]));
    samples.push(clipped < 0 ? clipped * 0x8000 : clipped * 0x7fff);
  }
  return Int16Array.from(samples);
}

function onPcm(event) {
  if (event.data && event.data.flushed) {
    const done = flushWait;
    flushWait = null;
    if (done) done();
    return;
  }
  if (!(event.data instanceof ArrayBuffer) || (!recording && !flushWait)) return;
  postPcm(new Int16Array(event.data));
}

function postPcm(pcm) {
  if (!pcm.length) return;
  send({type: 'audio.append', turn_id: turnId, pcm16_b64: bytesToBase64(new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength))});
}

function flushAudio() {
  if (!worklet || !worklet.port) return Promise.resolve();
  return new Promise((resolve) => {
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      flushWait = null;
      resolve();
    };
    flushWait = finish;
    worklet.port.postMessage('flush');
    setTimeout(finish, 200);
  });
}

function captureJpeg() {
  const width = preview.videoWidth || 0;
  const height = preview.videoHeight || 0;
  if (!width || !height) throw new Error('摄像头还没有画面');
  const target = Math.min(640, width);
  const canvas = document.createElement('canvas');
  canvas.width = target;
  canvas.height = Math.max(1, Math.round(target * height / width));
  canvas.getContext('2d').drawImage(preview, 0, 0, canvas.width, canvas.height);
  let quality = 0.72;
  let data = canvas.toDataURL('image/jpeg', quality);
  while (data.length > 240000 && quality > 0.4) {
    quality -= 0.08;
    data = canvas.toDataURL('image/jpeg', quality);
  }
  return data.split(',')[1];
}

function stopMedia() {
  clearTimeout(durationTimer);
  recording = false;
  if (stream) stream.getTracks().forEach((track) => track.stop());
  stream = null;
  preview.srcObject = null;
  if (micContext) micContext.close();
  micContext = null;
  worklet = null;
  stopPlayback();
  if (playContext) playContext.close();
  playContext = null;
}

async function onSocketMessage(event) {
  if (socket !== event.currentTarget) return;
  const message = JSON.parse(event.data);
  if (message.type === 'status') {
    describe(message);
    return;
  }
  if (message.type === 'session.ready') {
    const epoch = sessionEpoch;
    try {
      await enableCapture();
    } catch (error) {
      if (epoch === sessionEpoch) { endSession(); say(error.message || '无法打开摄像头或麦克风'); }
      return;
    }
    if (epoch !== sessionEpoch) return;
    phase = 'live';
    captureNode.textContent = `已连上 ${message.model}。说话时采集 16 kHz，回复按 24 kHz 播放。`;
    render();
    return;
  }
  if (message.turn_id && message.turn_id !== turnId) return;
  if (message.type === 'turn.opened') {
    phase = 'recording';
    recording = true;
    stream.getAudioTracks().forEach(track => { track.enabled = true; });
    clearTimeout(durationTimer);
    durationTimer = setTimeout(toggleTalk, 7400);
    heardNode.textContent = '正在收音…';
    resetReply();
    render();
    return;
  }
  if (message.type === 'input.transcript') {
    heardNode.textContent = message.text;
    return;
  }
  if (message.type === 'response.started') {
    phase = 'waiting';
    recording = false;
    render();
    return;
  }
  if (message.type === 'response.text') {
    if (message.channel === 'audio_transcript') replyTranscript += message.delta;
    else if (!replyTranscript) replyText += message.delta;
    showReply();
    return;
  }
  if (message.type === 'response.audio') {
    playPcm(message.pcm24_b64);
    return;
  }
  if (message.type === 'response.done') {
    stopPlaybackIfCancelled(message.status);
    phase = socket ? 'live' : 'boot';
    if (message.status === 'cancelled') replyNode.textContent = replyTranscript || replyText || '已停止回答';
    render();
    return;
  }
  if (message.type === 'session.closed') {
    phase = 'boot';
    render();
    return;
  }
  if (message.type === 'error') {
    if (!message.turn_id || phase === 'connecting') {
      endSession();
      say(message.message);
      return;
    }
    say(message.message);
    clearTimeout(durationTimer);
    stream?.getAudioTracks().forEach(track => { track.enabled = false; });
    phase = 'live';
    recording = false;
    if (stream) stream.getAudioTracks().forEach((track) => { track.enabled = false; });
    render();
  }
}

function stopPlaybackIfCancelled(status) {
  if (status === 'cancelled') stopPlayback();
}

async function startSession() {
  if (phase !== 'boot' || !confirmed() || !cloud || !cloud.ready) return;
  say('');
  phase = 'connecting';
  render();
  try {
    sessionEpoch++;
    const current = new WebSocket(`${location.origin.replace(/^http/, 'ws')}/ws/teacher/realtime${profileQuery()}`);
    socket = current;
    current.addEventListener('message', onSocketMessage);
    current.addEventListener('close', () => {
      if (current !== socket) return;
      sessionEpoch++;
      socket = null;
      if (phase !== 'boot') say('联调连接已断开');
      phase = 'boot';
      stopMedia();
      render();
    });
    await new Promise((resolve, reject) => {
      socket.addEventListener('open', resolve, {once: true});
      socket.addEventListener('error', () => reject(new Error('联调连接失败')), {once: true});
    });
    if (current === socket && confirmed()) send({type: 'session.start', confirm_self: true, confirm_props: true});
  } catch (error) {
    say(error.message || '无法打开麦克风或摄像头');
    stopMedia();
    if (socket) socket.close();
    phase = 'boot';
    render();
  }
}

async function toggleTalk() {
  if (phase === 'live') {
    turnId = `t${Date.now().toString(36)}${Math.floor(Math.random() * 1000).toString(36)}`;
    phase = 'opening';
    render();
    if (micContext) micContext.resume();
    resetReply();
    stopPlayback();
    send({type: 'turn.begin', turn_id: turnId});
    return;
  }
  if (phase !== 'recording') return;
  clearTimeout(durationTimer);
  recording = false;
  stream.getAudioTracks().forEach((track) => { track.enabled = false; });
  phase = 'waiting';
  render();
  try {
    await flushAudio();
    send({type: 'image.append', turn_id: turnId, jpeg_b64: captureJpeg()});
    send({type: 'turn.commit', turn_id: turnId});
  } catch (error) {
    say(error.message || '这一帧没有送出');
    send({type: 'turn.cancel', turn_id: turnId});
    phase = 'live';
    render();
  }
}

function stopReply() {
  stopPlayback();
  send({type: 'turn.cancel', turn_id: turnId});
}

function endSession() {
  sessionEpoch++;
  recording = false;
  if (socket && socket.readyState === WebSocket.OPEN) send({type: 'session.end'});
  if (socket) socket.close();
  socket = null;
  stopMedia();
  phase = 'boot';
  captureNode.textContent = '确认本人和道具之后，才能打开摄像头和麦克风。';
  render();
}

confirmSelf.addEventListener('change', () => {
  if (phase !== 'boot' && !confirmed()) endSession();
  render();
});
confirmProps.addEventListener('change', () => {
  if (phase !== 'boot' && !confirmed()) endSession();
  render();
});
profile.addEventListener('change', () => loadStatus().catch(() => say('读不到联调配置')));
window.addEventListener('focus', () => {
  if (phase === 'boot') loadStatus().catch(() => say('读不到联调配置'));
});
startButton.addEventListener('click', startSession);
talkButton.addEventListener('click', toggleTalk);
stopButton.addEventListener('click', stopReply);
endButton.addEventListener('click', endSession);
window.addEventListener('pagehide', endSession);
render();
loadStatus().catch(() => {
  configNode.textContent = '读不到联调配置';
  configNode.classList.add('warn');
});

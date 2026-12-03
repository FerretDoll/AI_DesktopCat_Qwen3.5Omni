import assert from 'node:assert/strict';
import test from 'node:test';
import {setImmediate as nextTurn} from 'node:timers/promises';
import {createVideoChat} from '../web/classroom-cloud.js';
import {encodePcm16, toBase64} from '../web/media.js';
import {createUsbMedia} from '../web/usb-media.js';
import '../web/embodied-expression.js';
import '../web/focus-companion.js';

function pcm16Db(bytes, offset = 0) {
  let energy = 0;
  const count = (bytes.length - offset) / 2;
  for (let i = 0; i < count; i++) {
    const sample = bytes.readInt16LE(offset + i * 2) / 32768;
    energy += sample * sample;
  }
  return 10 * Math.log10(energy / count);
}

// Exercise the actual workspace listeners, including the shared WebSocket client,
// with local media tracks and a deterministic backend.
class Element extends EventTarget {
  children = [];
  dataset = {};
  style = {setProperty() {}};
  classList = {toggle() {}, add() {}, remove() {}};
  textContent = '';
  value = '';
  get options() { return this.children; }
  setAttribute(key, value) { this[key] = value; }
  removeAttribute(key) { delete this[key]; }
  append(...children) { this.children.push(...children); }
  appendChild(child) { this.append(child); }
  replaceChildren(...children) { this.children = children; }
  querySelectorAll(selector) { return this.children.filter(child => '.' + child.className === selector); }
  querySelector(selector) { return this.querySelectorAll(selector)[0]; }
  getBoundingClientRect() { return {width: 640, height: 480}; }
  getContext() { return {
    resetTransform() {}, setTransform() {}, translate() {}, clearRect() {}, fillRect() {}, drawImage() {},
    beginPath() {}, fill() {}, arc: (x, y) => { this.point = [x, y]; },
    strokeRect: (...box) => { this.box = box; }, moveTo() {}, lineTo() {}, stroke() {},
  }; }
  toDataURL() { return 'data:image/jpeg;base64,AAAA'; }
  async play() {}
}

class AudioNode {
  port = {};
  gain = {};
  connect(node) { return node; }
  disconnect() {}
  start() {}
  stop() {}
}

test('unified dialogue keeps one voice, live study microphone, timeline and embodied state', async t => {
  const elements = new Map();
  function element(selector) {
    if (!elements.has(selector)) elements.set(selector, new Element());
    return elements.get(selector);
  }
  const study = new Element();
  study.dataset.scene = 'study';
  const companion = new Element();
  companion.dataset.scene = 'companion';
  const screenColor = Object.assign(new Element(), {dataset: {screenColor: '2'}, textContent: '蓝色'});
  const document = Object.assign(new EventTarget(), {
    documentElement: new Element(), createElement: () => new Element(), querySelector: element,
    getElementById: id => element('#' + id),
    querySelectorAll: selector => {
      if (selector === '[data-scene]') return [study, companion];
      if (selector === '[data-screen-color]') return [screenColor];
      if (selector === '.nav-tab') {
        return ['chat', 'education', 'vision', 'growth', 'cognition', 'hardware'].map(view => {
          const tab = element('#nav-' + view);
          tab.dataset.view = view;
          tab.hidden = view === 'education';
          return tab;
        });
      }
      return [];
    },
  });
  element('#dialogue').querySelector = selector => element(selector === '[role=status]' ? '#callStatus' : selector);
  element('#callMic').querySelector = element;
  element('#weatherMode').value = 'live';
  const faces = [], poses = [], screenPreviews = [], twinCallLevels = [], twinFocusSeconds = [];
  let frame;
  const cat = {setTransparent() {}, async setCalmIdle() {}, enterPreview() {}, async mount() { return true; },
    setTheme() {}, previewAll(angles) { poses.push(angles); }, angles() { return poses.at(-1); },
    async playExpression(face) { faces.push(face); },
    async showColor(color) { screenPreviews.push(color); },
    async showText(text) { screenPreviews.push(text); },
    async setCallDisplay(level) { twinCallLevels.push(level); },
    async setFocusDisplay(seconds) { twinFocusSeconds.push(seconds); }};
  const window = Object.assign(new EventTarget(), {CatTwin: cat, ExpressionGovernor: globalThis.ExpressionGovernor,
    FocusCompanion: globalThis.FocusCompanion, TwinBackdrop: {createBackdrop: () => ({})}});
  let socket, selectedVoice = 'b', played = 0, usb = false, jpegNumber = 0, allowTts = false;
  let parentLocked = false;
  let pad = {p: .15, a: .05, d: .1, expression: 'listening'};
  const rawPcm = encodePcm16(Int16Array.from({length: 1600}, (_, i) => i % 2 ? 1395 : 1275));
  const media = [], messages = [], requests = [], intervals = new Map();
  const snapshot = {persona: {id: 0, name: '萌猫', greeting: '你好'},
    profile: {owner_only_voice: true, updated_at: 1},
    face_users: [{user_id: 'u1', name: '小林', samples: 5}],
    speakers: [{speaker_id: 's1', name: '小林', is_owner: true, samples: 1}],
    bio: {battery: 95, weather: {city: '武汉', temp_c: 20, source: 'simulated'}}};
  class MockSocket {
    static OPEN = 1;
    readyState = 1;
    bufferedAmount = 0;
    constructor() { socket = this; }
    send(json) { messages.push(JSON.parse(json)); }
    close() { this.readyState = 3; }
    receive(type, data = {}) { this.onmessage({data: JSON.stringify({type, ...data})}); }
  }
  let holdCamera, holdVision, holdServo, holdMic, followAngles;
  let worklet;
  const readBlob = globalThis.fetch;
  let enrollTimers, usbTimers, timerId = 0;
  const location = new URL('http://localhost/embodied?tab=education');
  const globals = {window, document, location, history: {replaceState(_state, _title, url) { location.href = url.href; }},
    requestAnimationFrame(fn) { frame = fn; return 1; },
    cancelAnimationFrame() {},
    getComputedStyle() { return {color: '#314632'}; },
    setInterval(fn, ms) {
      const scheduled = intervals.get(ms);
      intervals.set(ms, scheduled ? async () => { await scheduled(); await fn(); } : fn);
    },
    setTimeout(fn, ms) {
      const id = ++timerId;
      if (ms === 1000 || ms === 180) enrollTimers?.set(id, fn);
      else if (ms < 500) usbTimers?.set(id, fn);
      return id;
    },
    clearTimeout(id) { enrollTimers?.delete(id); usbTimers?.delete(id); },
    Option: class {}, WebSocket: MockSocket, AudioWorkletNode: class extends AudioNode {
      constructor() { super(); worklet = this; }
    },
    navigator: {geolocation: {getCurrentPosition: success => success({coords: {latitude: 30, longitude: 114}})},
      mediaDevices: {async getUserMedia({audio}) {
      const track = {kind: audio ? 'audio' : 'video', stopped: false, stop() { this.stopped = true; }};
      media.push(track);
      if (!audio && holdCamera) await holdCamera;
      return {getTracks: () => [track], getAudioTracks: () => [track], getVideoTracks: () => [track]};
    }}},
    AudioContext: class {
      audioWorklet = {async addModule() {}};
      currentTime = 0;
      async resume() {}
      async close() {}
      createMediaStreamSource() { return new AudioNode(); }
      createGain() { return new AudioNode(); }
      createBuffer() { return {duration: 1, getChannelData: () => new Float32Array(1)}; }
      createBufferSource() { played++; return new AudioNode(); }
    },
    OfflineAudioContext: class {
      async decodeAudioData() {
        return {numberOfChannels: 1, sampleRate: 16000, getChannelData: () => Float32Array.from({length: 80}, () => .5)};
      }
    },
    async fetch(url, options = {}) {
      const body = typeof options.body === 'string' ? JSON.parse(options.body) : options.body;
      requests.push({url, body});
      if (url.startsWith('/api/hardware/status')) {
        return Response.json({connected: usb, owned_by_tab: usb, emotion_display: usb, call_display: usb, focus_display: usb});
      }
      if (url === '/api/command') {
        if (body.action === 'CAMERA') return new Response(Uint8Array.of(255, 216, ++jpegNumber, 255, 217),
          {headers: {'Content-Type': 'image/jpeg'}});
        if (body.action === 'MIC') {
          if (holdMic) await holdMic;
          return new Response(rawPcm);
        }
        if (body.action === 'SERVO' && body.channel === 2 && holdServo) await holdServo;
        return Response.json({confirmed: true});
      }
      if (url === '/api/play') return Response.json({confirmed: true});
      if (url.startsWith('/api/embodied/vision?')) {
        if (holdVision) await holdVision;
        if (url.includes('track=face')) {
          return Response.json({face: {detected: true, box: [.125, .25, .25, .5]}});
        }
        return Response.json({hand_points: [[.25, .4]], hand_angles: followAngles});
      }
      if (url.startsWith('/api/classroom/voice-preview?')) return new Response(Uint8Array.of(1));
      if (url === '/api/embodied/voice') selectedVoice = body.voice;
      if (url === '/api/embodied/parent' && body?.action === 'unlock' && body.pin === '012345') parentLocked = false;
      const policy = {locked: parentLocked, words: [], daily_minutes: 0, seconds: 0, pin_ready: true};
      if (url === '/api/embodied/profile' && body) {
        snapshot.profile = {...snapshot.profile, ...body, updated_at: snapshot.profile.updated_at + 1};
      }
      const responses = {
        '/api/classroom/realtime/status': {ready: true, voice: 'a', video_voices: {a: 'A', b: 'B', c: 'C'}},
        '/api/embodied/state': {...snapshot, active_voice: selectedVoice},
        '/api/embodied/voice': {active_voice: selectedVoice},
        '/api/embodied/bio': snapshot.bio,
        '/api/embodied/emotion': pad,
        '/api/embodied/bio/weather': {bio: snapshot.bio},
        '/api/embodied/parent': policy,
        '/api/embodied/parent/heartbeat': policy,
        '/api/embodied/learning/session': {manage: false, learner: null, pin_ready: true},
        '/api/embodied/profile': {profile: snapshot.profile},
        '/api/embodied/voiceprint/enroll': {updated: true},
        '/api/embodied/voice/chat': {allowed: true, reply: '收到录音', profile: snapshot.profile},
        '/api/embodied/face/enroll': {backend: 'yunet+sface', name: body?.name,
          accepted_samples: body?.images?.length, updated: true, users: snapshot.face_users},
      };
      if (url === '/api/embodied/tts') return allowTts ? new Response(Uint8Array.of(1)) : new Response(null, {status: 503});
      return Response.json(responses[url] || {});
    },
  };
  for (const [key, value] of Object.entries(globals)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, {value, configurable: true});
    t.after(() => previous ? Object.defineProperty(globalThis, key, previous) : delete globalThis[key]);
  }

  await import('../web/embodied.js');
  window.dispatchEvent(new Event('DOMContentLoaded'));
  await nextTurn();
  assert.equal(location.searchParams.get('tab'), 'chat');
  assert.equal(element('#nav-chat')['aria-selected'], 'true');
  assert.equal(element('#nav-education').onclick, undefined);
  assert.equal(element('#parentBanner').hidden, true);
  parentLocked = true;
  await intervals.get(10000)();
  await nextTurn();
  assert.equal(element('#parentBanner').hidden, false);
  assert.equal(element('#parentUnlockForm').hidden, false);
  assert.equal(element('#dialogue').inert, true);
  element('#parentUnlockPin').value = '012345';
  await element('#parentUnlockForm').onsubmit({preventDefault() {}});
  assert.equal(element('#parentBanner').hidden, true);
  assert.equal(element('#dialogue').inert, false);
  const picker = element('#callVoice');
  assert.equal(picker.value, 'b');
  const weatherRequests = () => requests.filter(r => r.url === '/api/embodied/bio/weather');
  assert.deepEqual(weatherRequests()[0].body, {lat: 30, lon: 114, city: '当地', force: false, background: true});
  const refreshWeather = intervals.get(10 * 60 * 1000);
  await refreshWeather();
  assert.equal(weatherRequests().length, 2);
  element('#weatherMode').value = 'rain';
  await refreshWeather();
  assert.equal(weatherRequests().length, 2);
  element('#weatherMode').value = 'live';
  async function connect() {
    element('#callButton').onclick();
    await nextTurn();
    socket.onopen();
    const start = messages.at(-1);
    socket.receive('session.ready', {voice: start.voice});
    await nextTurn();
    return start;
  }
  const start = await connect();
  assert.deepEqual(start, {type: 'session.start', confirm_self: true, share_camera: false, scene: 'companion',
    voice: 'b', owner_only: true, privacy_preflight: true, report_mic_activity: true});
  assert.deepEqual(media.map(t => t.kind), ['audio']);
  assert.deepEqual(messages.at(-1), {type: 'microphone.set', enabled: true});
  assert.equal(twinCallLevels.at(-1), 0);
  worklet.port.onmessage({data: encodePcm16(Int16Array.from({length: 320}, (_, i) => i % 2 ? 6000 : -6000)).buffer});
  assert.equal(twinCallLevels.at(-1), 0, 'unverified audio cannot drive the owner meter');
  socket.receive('microphone.owner', {matched: true});
  assert.ok(twinCallLevels.at(-1) > 0);
  socket.receive('microphone.owner', {matched: false});
  assert.equal(twinCallLevels.at(-1), 0, 'a non-owner sample closes the meter');
  assert.ok(!requests.some(request => request.body?.action === 'CALLHUD'));
  assert.equal(element('#liveVoiceprintCard').dataset.state, 'listening');
  assert.equal(element('#btnVoiceChat').disabled, true);
  const ownerToggle = element('#btnOwnerOnly');
  const previousProfile = snapshot.profile;
  await ownerToggle.onclick({target: {dataset: {ownerOnly: 'false'}}});
  assert.equal(snapshot.profile.owner_only_voice, false);
  assert.equal(ownerToggle['aria-checked'], 'false');
  assert.deepEqual(messages.at(-1), {type: 'session.owner_only', enabled: false});
  socket.receive('embodied.update', {profile: previousProfile});
  socket.receive('embodied.update', {profile: snapshot.profile});
  assert.equal(ownerToggle['aria-checked'], 'false');
  assert.deepEqual(messages.at(-1), {type: 'session.owner_only', enabled: false});
  await ownerToggle.onkeydown({key: 'ArrowLeft', preventDefault() {}});
  assert.equal(ownerToggle['aria-checked'], 'true');
  assert.deepEqual(messages.at(-1), {type: 'session.owner_only', enabled: true});
  study.dispatchEvent(new Event('click'));
  assert.deepEqual(messages.at(-1), {type: 'session.scene', scene: 'study'});
  assert.equal(media[0].stopped, false);

  picker.value = 'c';
  await picker.onchange();
  assert.deepEqual(requests.at(-1), {url: '/api/embodied/voice', body: {voice: 'c'}});
  assert.deepEqual(messages.at(-1), {type: 'session.voice', voice: 'c'});
  socket.receive('voice.changed', {voice: 'c'});
  await element('#callCamera').onclick();
  assert.equal(element('#callStrip')['aria-hidden'], 'false');
  assert.deepEqual(messages.at(-1), {type: 'camera.set', enabled: true});
  await element('#callCamera').onclick();
  assert.equal(media.at(-1).stopped, true);
  assert.deepEqual(messages.at(-1), {type: 'camera.set', enabled: false});

  const user = {item_id: 'speech-1'};
  socket.receive('voiceprint.identified', {speaker: {recognized: true, name: '小林', is_owner: true, similarity: .94}});
  assert.equal(element('#liveVoiceprintCard').dataset.state, 'matched');
  socket.receive('input_audio_buffer.speech_started', user);
  socket.receive('conversation.item.input_audio_transcription.completed', {...user, transcript: '点点头'});
  socket.receive('input_audio_buffer.speech_stopped', user);
  socket.receive('embodied.update', {...user, tool_calls: ['robot.move_joint'], action_notice: '已点头',
    persona: {id: 2, name: '江豚'}, angles: [88, 92, 80, 75], expression: 'happy', face_id: 5,
    active_user: {user_id: '1', name: '小林'}, face_users: [{name: '小林'}], traces: [],
    memory: {counts: {core: 1, episodic: 2, working: 3}}, emotion: {p: .5, a: .3, d: .2, label: '开心'},
    bio: {...snapshot.bio, battery: 89}});
  socket.receive('response.created', {response_id: 'r1'});
  socket.receive('response.text.done', {response_id: 'r1', text: '好的'});
  socket.receive('response.done', {response_id: 'r1'});
  const rows = element('#chatLog').children;
  assert.equal(rows.at(-2).querySelector('.msg-meta').textContent, '主人 · 小林 94%');
  assert.equal(rows.at(-2).querySelector('.msg-body').textContent, '点点头');
  assert.equal(rows.at(-1).querySelector('.msg-body').textContent, '好的');
  assert.equal(rows.at(-1).querySelector('.tool-chip').textContent, 'robot.move_joint');
  assert.equal(rows.at(-1).querySelector('.action-notice').textContent, '已点头');
  assert.equal(element('#personaTitle').textContent, '江豚');
  assert.equal(element('#cntWorking').textContent, 3);
  assert.equal(element('#padLabel').textContent, '开心');
  assert.equal(element('#userTag').textContent, '小林');
  assert.equal(element('#faceUserCount').textContent, '1人');
  assert.equal(element('#batteryMeter').value, 89);
  assert.match(element('#angleHud').textContent, /P 75°/);
  frame(performance.now() + 250);
  assert.deepEqual(poses.at(-1), [88, 92, 80, 75]);
  element('#memInput').value = '喜欢历史';
  element('#btnMemAdd').dispatchEvent(new Event('click'));
  await nextTurn();
  assert.deepEqual(messages.at(-1), {type: 'session.refresh_context'});

  await nextTurn();
  const ttsCount = () => requests.filter(r => r.url === '/api/embodied/tts').length;
  const beforeBlock = ttsCount();
  const previousRows = rows.length;
  const reply = '现在只听主人说话。';
  socket.receive('voiceprint.blocked', {speaker: {name: '访客'}, reply, face_id: 7, traces: []});
  assert.equal(element('#liveVoiceprintCard').dataset.state, 'blocked');
  socket.receive('input_audio_buffer.speech_started', {item_id: 'local_1'});
  socket.receive('input_audio_buffer.speech_stopped', {item_id: 'local_1'});
  socket.receive('response.created', {response_id: 'local_1'});
  socket.receive('response.text.done', {response_id: 'local_1', text: reply});
  socket.receive('response.audio.delta', {response_id: 'local_1', delta: 'AAA='});
  socket.receive('response.done', {response_id: 'local_1'});
  assert.equal(played, 1);
  assert.equal(faces.at(-1), 7);
  assert.equal(rows.length, previousRows);
  assert.match(element('#callStatus').textContent, /声纹拦停 · 访客/);
  assert.equal(ttsCount(), beforeBlock);

  socket.receive('playback.interrupt', {response_id: 'local_1'});
  assert.equal(element('#liveVoiceprintCard').dataset.state, 'interrupted');
  // Repeated silent blocks also stay in the top-right status pill without cluttering chatLog.
  socket.receive('voiceprint.blocked', {speaker: {name: '访客', similarity: 0.62}, reply, silent: true, face_id: 7, traces: []});
  assert.equal(rows.length, previousRows);
  assert.equal(ttsCount(), beforeBlock);

  selectedVoice = 'a';
  element('#settingsDialog').dispatchEvent(new Event('settingssaved'));
  await nextTurn();
  assert.equal(picker.value, 'a');
  assert.deepEqual(messages.at(-1), {type: 'session.voice', voice: 'a'});
  assert.equal(requests.filter(r => r.url === '/api/embodied/state').length, 2);
  assert.equal(requests.filter(r => r.url === '/api/classroom/realtime/status').length, 2);
  socket.receive('voice.changed', {voice: 'a'});
  element('#callButton').onclick();
  assert.equal(media[0].stopped, true);
  assert.equal(twinCallLevels.at(-1), -1);
  assert.equal(element('#liveVoiceprintCard').dataset.state, 'idle');
  assert.equal(element('#btnVoiceChat').disabled, false);

  await element('#callCamera').onclick();
  assert.deepEqual(await connect(), {...start, share_camera: true, scene: 'study', voice: 'a'});
  element('#callButton').onclick();
  let grant;
  holdCamera = new Promise(resolve => { grant = resolve; });
  const late = element('#callCamera').onclick();
  await element('#callCamera').onclick();
  grant();
  await late;
  assert.ok(media.every(track => track.stopped));
  assert.equal(element('#callPreview').srcObject, null);

  companion.dispatchEvent(new Event('click'));
  await nextTurn();
  assert.equal(requests.at(-1).url, '/api/embodied/tts');
  assert.equal(requests.at(-1).body.voice, 'a');
  const beforeIdle = requests.length;
  await intervals.get(10000)();
  assert.deepEqual(requests.slice(beforeIdle).map(r => r.url), ['/api/embodied/bio', '/api/embodied/parent/heartbeat']);

  enrollTimers = new Map();
  Object.assign(element('#enrollCamVideo'), {videoWidth: 640, videoHeight: 480, readyState: 2});
  element('#faceNameInput').value = '小林';
  const guided = element('#btnEnrollFace').onclick();
  await nextTurn();
  const imageRequests = () => requests.filter(r => r.url === '/api/embodied/face/enroll');
  const advance = async () => {
    const [key, fn] = enrollTimers.entries().next().value;
    enrollTimers.delete(key);
    fn();
    await nextTurn();
  };
  for (const [i, pose] of ['请正视镜头', '请微微向左转头', '请微微向右转头'].entries()) {
    assert.equal(element('#faceGuidePose').textContent, pose);
    assert.equal(element('#faceGuideStep').textContent, `${i + 1} / 3`);
    for (let tick = 0; tick < 5; tick++) await advance();
  }
  await guided;
  assert.equal(imageRequests().length, 1);
  assert.equal(imageRequests()[0].body.images.length, 6);
  assert.match(element('#faceBackend').textContent, /yunet\+sface/);
  assert.equal(element('#faceEnrollGuide').hidden, true);
  element('#faceNameInput').value = '小林';
  const quick = element('#btnQuickEnrollFace').onclick();
  await nextTurn();
  await advance();
  await advance();
  await quick;
  assert.equal(imageRequests()[1].body.images.length, 1);
  element('#faceNameInput').value = '小林';
  const cancelled = element('#btnEnrollFace').onclick();
  await nextTurn();
  element('#btnCancelFaceEnroll').onclick();
  await cancelled;
  assert.equal(enrollTimers.size, 0);
  assert.equal(imageRequests().length, 2);
  element('#settingsDialog').dispatchEvent(new Event('close'));
  assert.equal(media.at(-1).stopped, true);

  await t.test('laptop voiceprint progress and completion follow recorded samples', async () => {
    const uploads = () => requests.filter(r => r.url === '/api/embodied/voiceprint/enroll');
    const before = uploads().length;
    element('#speakerName').value = '小林';
    await element('#enrollVoice').onclick();
    assert.equal(element('#voiceprintTime').value, '5.0s');
    assert.match(element('#speakerHint').textContent, /打开麦克风/);
    const audio = media.at(-1);
    const block = new Int16Array(1600).fill(1000).buffer;
    worklet.port.onmessage({data: block});
    assert.equal(element('#voiceprintTime').value, '4.9s');
    for (let i = 1; i < 49; i++) worklet.port.onmessage({data: block});
    assert.equal(uploads().length, before);
    assert.equal(element('#voiceprintTime').value, '0.1s');
    worklet.port.onmessage({data: new Int16Array(2000).fill(1000).buffer});
    assert.equal(audio.stopped, true);
    assert.equal(element('#voiceprintVizStatus').textContent, '正在提取声纹…');
    await nextTurn();
    assert.equal(uploads().length, before + 1);
    const wave = Buffer.from(uploads().at(-1).body.audio_b64, 'base64');
    assert.equal(wave.readUInt32LE(40), 5 * 16000 * 2);
  });

  await t.test('USB mirrors both previews and routes vision, enrollment and call media', async t => {
    usbTimers = new Map();
    const pump = async () => {
      const pending = [...usbTimers.values()];
      usbTimers.clear();
      for (const fn of pending) fn();
      await nextTurn();
    };
    const calls = action => requests.filter(r => r.url === '/api/command' && r.body.action === action);
    const play = () => requests.filter(r => r.url === '/api/play');
    const firstSample = bytes => new DataView(bytes.buffer, bytes.byteOffset).getInt16(0, true);
    await element('#callCamera').onclick();
    const laptopTracks = media.length, laptopOutputs = played, openLaptopCamera = media.at(-1);
    usb = true;
    intervals.get(2500)();
    await nextTurn();
    assert.match(element('#poseSourceBadge').textContent, /USB/, element('#usbState').textContent);
    assert.equal(openLaptopCamera.stopped, true);
    screenColor.dispatchEvent(new Event('click'));
    await nextTurn();
    element('#screenText').value = '知学侠测试';
    await element('#screenTestForm').onsubmit({preventDefault() {}});
    assert.equal(calls('COLOR').at(-1).body.color, 2);
    assert.equal(calls('SCREEN').at(-1).body.text, '知学侠测试');
    assert.equal(calls('SCREEN').at(-1).body.landscape, true);
    assert.deepEqual(screenPreviews, ['#0000ff', '知学侠测试']);
    const facesSent = () => calls('FACE').map(call => call.body.animation);
    assert.deepEqual(facesSent(), [1]);
    pad = {p: .57, a: .11, d: .28, expression: 'happy'};
    await intervals.get(2500)();
    await nextTurn();
    assert.deepEqual(facesSent(), [1, 5]);
    await intervals.get(2500)();
    await nextTurn();
    assert.deepEqual(facesSent(), [1, 5]);
    pad = {p: .15, a: .05, d: .1, expression: 'listening'};
    await intervals.get(2500)();
    await nextTurn();
    assert.deepEqual(facesSent(), [1, 5, 1]);

    Object.assign(element('#camRobotPreview'), {naturalWidth: 640, naturalHeight: 480});
    let finishVision, finishServo;
    holdVision = new Promise(resolve => { finishVision = resolve; });
    holdServo = new Promise(resolve => { finishServo = resolve; });
    followAngles = {yaw: 100, pitch: 78};
    element('#btnCamera').dispatchEvent(new Event('click'));
    await nextTurn();
    const picture = element('#camRobotPreview');
    const visionCalls = () => requests.filter(r => r.url.startsWith('/api/embodied/vision?'));
    const sentFrame = visionCalls()[0].body;
    assert.equal(element('#camVideo').hidden, true);
    assert.deepEqual(await (await readBlob(picture.src)).arrayBuffer(), await sentFrame.arrayBuffer());
    const initialUrl = picture.src;
    await pump();
    await pump();
    assert.notEqual(picture.src, initialUrl);
    assert.equal(visionCalls().length, 1);
    const newest = await (await readBlob(picture.src)).arrayBuffer();
    holdVision = null;
    finishVision();
    await nextTurn();
    frame();
    assert.deepEqual(element('#visionCanvas').point, [480, 192]);
    assert.deepEqual(calls('SERVO').map(r => r.body.channel), [2]);
    const beforeServoAck = picture.src;
    await pump();
    assert.notEqual(picture.src, beforeServoAck);
    assert.deepEqual(await visionCalls()[1].body.arrayBuffer(), newest); // Skip the intermediate frame.
    assert.deepEqual(calls('SERVO').map(r => r.body.channel), [2]);
    holdServo = null;
    finishServo();
    await nextTurn();
    assert.deepEqual(calls('SERVO').map(r => r.body.channel), [2, 3]);

    element('#faceNameInput').value = '小林';
    const quickRobot = element('#btnQuickEnrollFace').onclick();
    await nextTurn();
    assert.equal(picture.hidden, true);
    assert.equal(element('#enrollRobotPreview').hidden, false);
    await advance(); // Pose countdown.
    await pump(); // Fresh robot frame.
    await pump(); // Enrollment sees the fresh frame.
    await advance(); // Between frames.
    await quickRobot;
    assert.match(imageRequests().at(-1).body.images[0], /^data:image\/jpeg;base64,\/9g/);

    const voiceprintRequests = () => requests.filter(r => r.url === '/api/embodied/voiceprint/enroll');
    const before = voiceprintRequests().length;
    element('#speakerName').value = '小林';
    let deliverMic;
    holdMic = new Promise(resolve => { deliverMic = resolve; });
    await element('#enrollVoice').onclick();
    await nextTurn();
    assert.equal(element('#voiceprintTime').value, '5.0s');
    assert.match(element('#speakerHint').textContent, /打开机器人麦克风/);
    const camerasDuringEnrollment = calls('CAMERA').length;
    await pump();
    assert.equal(calls('CAMERA').length, camerasDuringEnrollment);
    holdMic = null;
    deliverMic();
    await nextTurn();
    assert.equal(element('#voiceprintTime').value, '4.9s');
    assert.match(element('#speakerHint').textContent, /朗读/);
    for (let i = 0; i < 55 && voiceprintRequests().length === before; i++) await pump();
    assert.equal(voiceprintRequests().length, before + 1);
    const voiceprint = voiceprintRequests().at(-1);
    const wave = Buffer.from(voiceprint.body.audio_b64, 'base64');
    assert.equal(wave.toString('ascii', 0, 4), 'RIFF');
    assert.equal(wave.readUInt32LE(24), 16000);
    assert.equal(wave.readUInt32LE(40), 5 * 16000 * 2);
    assert.ok(pcm16Db(wave, 44) > -18 && pcm16Db(wave, 44) < -8, pcm16Db(wave, 44));
    await nextTurn();
    assert.ok(calls('CAMERA').length > camerasDuringEnrollment, 'USB preview resumes after saving');

    element('#speakerName').value = '小林';
    holdMic = new Promise(resolve => { deliverMic = resolve; });
    await element('#enrollVoice').onclick();
    await pump();
    const camerasBeforeCancel = calls('CAMERA').length;
    element('#cancelVoiceprint').onclick();
    holdMic = null;
    deliverMic();
    await nextTurn();
    assert.match(element('#speakerHint').textContent, /已取消/);
    assert.ok(calls('CAMERA').length > camerasBeforeCancel, 'USB preview resumes after cancellation');
    assert.equal(voiceprintRequests().length, before + 1);
    element('#settingsDialog').dispatchEvent(new Event('close'));

    const meter = element('#micStart').onclick();
    await nextTurn();
    const micMeta = element('#micMeta').textContent;
    assert.match(micMeta, /机器人麦克风 · -[\d.]+ dBFS（高通去直流、增益后）/);
    const shownDb = Number(micMeta.match(/(-[\d.]+) dBFS/)[1]);
    assert.ok(shownDb > -18 && shownDb < -8, micMeta);
    assert.ok(Number.parseFloat(element('#level').style.width) >= 80, element('#level').style.width);
    await element('#micStart').onclick();
    await meter;

    element('#nav-hardware').onclick();
    await nextTurn();
    const leftRunning = element('#micStart').onclick();
    await nextTurn();
    assert.equal(element('#micStart').textContent, '停止测音量');
    const micsWhileMetering = calls('MIC').length;
    element('#nav-chat').onclick();
    await nextTurn();
    assert.equal(element('#micStart').textContent, '开始测音量');
    assert.doesNotMatch(element('#micMeta').textContent, /dBFS/);
    await pump();
    assert.equal(calls('MIC').length, micsWhileMetering);
    await leftRunning;

    element('#profileVolume').value = '50';
    element('#profileVolume').oninput();
    assert.equal(element('#usbVolume').value, 50);
    assert.equal(element('#profileEditorVolume').value, 50);
    await ownerToggle.onkeydown({key: 'ArrowRight', preventDefault() {}});
    element('#btnVoiceChat').lastElementChild = new Element();
    allowTts = true;
    await element('#btnVoiceChat').onclick();
    await nextTurn();
    await element('#btnVoiceChat').onclick();
    await nextTurn();
    assert.equal(requests.find(r => r.url === '/api/embodied/voice/chat').body.owner_only, false);
    assert.equal(ownerToggle['aria-checked'], 'false');
    assert.match(element('#voiceState').textContent, /机器人扬声器 · 千问正在说话/);
    assert.equal(firstSample(play().at(-1).body), 8192);
    await pump();

    const preview = element('#voicePreview').onclick();
    await nextTurn();
    assert.equal(firstSample(play().at(-1).body), 8192);
    await pump();
    await preview;

    const parkedCall = element('#micStart').onclick();
    await nextTurn();
    assert.equal(element('#micStart').textContent, '停止测音量');
    assert.equal((await connect()).owner_only, false);
    await pump();
    assert.equal(element('#micStart').textContent, '开始测音量');
    assert.doesNotMatch(element('#micMeta').textContent, /dBFS/);
    await parkedCall;
    const clock = performance.now.bind(performance);
    t.mock.method(performance, 'now', () => clock() + 1000);
    const beforeCallVision = visionCalls().length;
    await element('#callCamera').onclick();
    await pump();
    assert.equal(element('#callRobotPreview').hidden, false);
    assert.equal(element('#callPreview').srcObject, null);
    assert.deepEqual(element('#callFaceCanvas').box, [400, 120, 160, 240]);
    const sharedFrame = messages.find(m => m.type === 'image.append');
    const recognitionFrame = visionCalls()[beforeCallVision].body;
    assert.deepEqual(Buffer.from(sharedFrame.jpeg_b64, 'base64'), Buffer.from(await recognitionFrame.arrayBuffer()));
    const uplink = Buffer.from(messages.find(m => m.type === 'audio.append').pcm16_b64, 'base64');
    assert.ok(pcm16Db(uplink) > -18 && pcm16Db(uplink) < -8, pcm16Db(uplink));
    assert.equal(calls('CALLHUD')[0].body.level, 0);
    assert.ok(calls('CALLHUD').some(r => r.body.level > 0 && r.body.level <= 100));
    assert.equal(twinCallLevels.at(-1), calls('CALLHUD').at(-1).body.level);
    const beforeReply = play().length;
    const micBeforeReply = calls('MIC').length;
    const cameraBeforeReply = calls('CAMERA').length;
    socket.receive('input_audio_buffer.speech_started', {item_id: 'usb-turn'});
    socket.receive('input_audio_buffer.speech_stopped', {item_id: 'usb-turn'});
    socket.receive('response.created', {response_id: 'usb-r'});
    const delta = n => toBase64(encodePcm16(new Int16Array(480).fill(n)));
    socket.receive('response.audio.delta', {response_id: 'usb-r', delta: delta(400)});
    await nextTurn();
    assert.equal(play().length, beforeReply + 1);
    assert.equal(firstSample(play().at(-1).body), 200);
    await pump();
    assert.equal(calls('MIC').length, micBeforeReply); // First delta drained, response still open.
    assert.ok(calls('CAMERA').length > cameraBeforeReply);
    socket.receive('response.audio.delta', {response_id: 'usb-r', delta: delta(800)});
    socket.receive('response.done', {response_id: 'usb-r'});
    await nextTurn();
    assert.equal(play().length, beforeReply + 2);
    assert.equal(firstSample(play().at(-1).body), 400);
    assert.equal(calls('MIC').length, micBeforeReply);
    await pump();
    assert.equal(element('#speechText').textContent, '正在聆听');
    assert.ok(calls('MIC').length > micBeforeReply);

    await element('#btnMuteVolume').onclick();
    const beforeTone = calls('TONE').length;
    await element('#tone').onclick();
    assert.equal(calls('TONE').length, beforeTone);
    assert.match(element('#usbSpeakerStatus').textContent, /已静音/);
    element('#usbVolume').value = '72';
    element('#usbVolume').oninput();
    const tone = element('#tone').onclick();
    await nextTurn();
    await pump();
    await tone;
    assert.equal(calls('TONE').at(-1).body.volume, 36);
    assert.equal(element('#profileVolume').value, 72);

    const lastFocus = () => calls('FOCUSHUD').at(-1)?.body.seconds;
    study.dispatchEvent(new Event('click'));
    await nextTurn();
    assert.equal(document.documentElement.dataset.scene, 'study');
    assert.equal(element('#studyFocusDock').hidden, false);
    assert.equal(lastFocus(), 1500);
    element('#timerMinutes').value = '1';
    element('#timerMinutes').onchange();
    await element('#timerStart').onclick();
    await nextTurn();
    await intervals.get(1000)();
    await nextTurn();
    assert.equal(element('#timerDisplay').textContent, '00:59');
    assert.equal(lastFocus(), 59);
    assert.equal(twinFocusSeconds.at(-1), lastFocus());
    await element('#timerStart').onclick();
    companion.dispatchEvent(new Event('click'));
    await nextTurn();
    assert.equal(document.documentElement.dataset.scene, 'companion');
    assert.equal(element('#studyFocusDock').hidden, true);
    assert.equal(lastFocus(), -1);
    assert.equal(twinFocusSeconds.at(-1), lastFocus());

    usb = false;
    intervals.get(2500)();
    await nextTurn();
    assert.equal(element('#callRobotPreview').hidden, true);
    assert.equal(element('#callStrip')['aria-hidden'], 'true');
    assert.match(element('#callStatus').textContent, /USB 已断开/);
    await pump();
    assert.equal(media.length, laptopTracks);
    assert.equal(played, laptopOutputs);
    assert.ok(calls('MIC').every(r => r.body.tab_id));
    await element('#callCamera').onclick();
    assert.equal(media.length, laptopTracks + 1);
    await element('#callCamera').onclick();
  });
});

test('playback volume clamps and applies to live replies and voice previews', async t => {
  const elements = new Map(['#callButton', '#voicePreview', '#callMic', '#callVoice', '[role=status]']
    .map(selector => [selector, new Element()]));
  const container = {querySelector: selector => elements.get(selector)};
  elements.get('#callMic').querySelector = () => new Element();
  const contexts = [];
  let socket;
  class MockSocket {
    static OPEN = 1;
    readyState = 1;
    constructor() { socket = this; }
    send() {}
    close() {}
    receive(type, data = {}) { this.onmessage({data: JSON.stringify({type, ...data})}); }
  }
  class MockContext {
    currentTime = 1;
    destination = {};
    audioWorklet = {async addModule() {}};
    constructor() { contexts.push(this); }
    async resume() {}
    async close() {}
    createGain() {
      this.output = new AudioNode();
      this.output.connect = node => { this.output.target = node; };
      return this.output;
    }
    createBuffer() { return {duration: 1, getChannelData: () => new Float32Array(1)}; }
    async decodeAudioData() { return {}; }
    createBufferSource() {
      this.source = new AudioNode();
      this.source.connect = node => { this.source.target = node; };
      return this.source;
    }
  }
  const globals = {window: new EventTarget(), location: new URL('http://localhost'),
    Option: class {}, WebSocket: MockSocket, AudioContext: MockContext,
    fetch: async url => url === '/api/classroom/realtime/status'
      ? Response.json({ready: true, voice: 'a'}) : new Response(new ArrayBuffer(1))};
  for (const [key, value] of Object.entries(globals)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, {value, configurable: true});
    t.after(() => previous ? Object.defineProperty(globalThis, key, previous) : delete globalThis[key]);
  }

  const options = {video: new Element(), startWithCamera: false, onChange() {}};
  assert.equal(createVideoChat(container, options).getVolume(), .8);
  const chat = createVideoChat(container, {...options, volume: .4});
  assert.equal(chat.getVolume(), .4);
  await chat.open();
  const call = elements.get('#callButton'), preview = elements.get('#voicePreview');
  async function playReply() {
    call.onclick();
    await nextTurn();
    socket.onopen();
    socket.receive('session.ready');
    socket.receive('input_audio_buffer.speech_started', {item_id: 'turn'});
    socket.receive('input_audio_buffer.speech_stopped', {item_id: 'turn'});
    socket.receive('response.created', {response_id: 'reply'});
    socket.receive('response.audio.delta', {response_id: 'reply', delta: 'AAA='});
    return contexts.at(-1);
  }

  const live = await playReply();
  assert.equal(live.source.target, live.output);
  assert.equal(live.output.target, live.destination);
  assert.equal(live.output.gain.value, .4);
  const ramps = [];
  live.output.gain.setTargetAtTime = (...args) => ramps.push(args);
  chat.setVolume(-.1);
  assert.equal(chat.getVolume(), 0);
  chat.setVolume(1.1);
  assert.equal(chat.getVolume(), 1);
  assert.deepEqual(ramps.map(([value, time]) => [value, time]), [[0, 1], [1, 1]]);
  let stops = 0;
  live.source.stop = () => { stops++; };
  socket.receive('playback.interrupt');
  assert.equal(stops, 1);
  socket.receive('response.audio.delta', {response_id: 'reply', delta: 'AAE='});
  assert.equal(stops, 1);

  await preview.onclick();
  const sample = contexts.at(-1);
  assert.equal(preview.textContent, '停止试听');
  assert.equal(sample.source.target, sample.output);
  assert.equal(sample.output.target, sample.destination);
  assert.equal(sample.output.gain.value, 1);
  chat.setVolume(.25);
  assert.equal(sample.output.gain.value, .25);
  assert.equal(ramps.at(-1)[0], .25);

  call.onclick();
  const reconnected = await playReply();
  assert.notEqual(reconnected, live);
  assert.equal(reconnected.output.gain.value, .25);
  call.onclick();

  delete MockContext.prototype.createGain;
  const fallback = await playReply();
  assert.equal(fallback.source.target, fallback.destination);
  chat.close();
});

test('USB reply audio keeps the speaker held until the response is done', async t => {
  const elements = new Map();
  const element = selector => {
    if (!elements.has(selector)) elements.set(selector, new Element());
    return elements.get(selector);
  };
  const micLabel = new Element();
  micLabel.className = 'mic-label';
  element('#callMic').append(micLabel);
  const container = {querySelector: element};
  const requests = [];
  const messages = [];
  const timers = new Map();
  const idleTimers = new Map();
  let timerId = 0, socket, phase = 'idle';
  let holdDrain, bufferedMic = false;
  let wakeAvailable = false, wakeBlocks = [];
  const wakePending = [];
  const rawPcm = encodePcm16(Int16Array.from({length: 1600}, (_, i) => i % 2 ? 1395 : 1275));
  const delta = n => toBase64(encodePcm16(new Int16Array(480).fill(n)));
  class MockSocket {
    static OPEN = 1;
    readyState = 1;
    bufferedAmount = 0;
    constructor() { socket = this; }
    send(raw) { messages.push(JSON.parse(raw)); }
    close() { this.readyState = 3; }
    receive(type, data = {}) { this.onmessage({data: JSON.stringify({type, ...data})}); }
  }
  const globals = {
    window: new EventTarget(), location: new URL('http://localhost'), Option: class {}, WebSocket: MockSocket,
    setTimeout(fn, delay) {
      const id = ++timerId;
      (delay === 20000 ? idleTimers : timers).set(id, fn);
      return id;
    },
    clearTimeout(id) { timers.delete(id); idleTimers.delete(id); },
    OfflineAudioContext: class {
      async decodeAudioData() {
        return {numberOfChannels: 1, sampleRate: 16000, getChannelData: () => new Float32Array(480).fill(.3)};
      }
    },
    async fetch(url, options = {}) {
      const body = typeof options.body === 'string' ? JSON.parse(options.body) : options.body;
      requests.push({url, body});
      if (url === '/api/classroom/realtime/status') {
        return Response.json({ready: true, voice: 'a', video_voices: {a: 'A'}, wake_available: wakeAvailable});
      }
      if (url === '/api/voice/wake') {
        assert.equal(options.headers['X-USB-Tab'], 'usb-call');
        assert.ok(body.pcm16_b64);
        return Response.json(body.confirm ? {matched: true} : {matched: false, needs_owner: true});
      }
      if (url === '/api/embodied/tts') {
        assert.deepEqual(body, {text: '我在。', voice: 'a'});
        return new Response(Uint8Array.of(1));
      }
      if (url === '/api/command' && body.action === 'MIC') {
        if (bufferedMic) await nextTurn(); // Real buffered MIC waits for the next DMA block.
        return new Response(wakeBlocks.shift() ?? rawPcm);
      }
      if (url === '/api/command' && body.action === 'DRAIN' && holdDrain) await holdDrain;
      if (url === '/api/play' || url === '/api/command') return Response.json({confirmed: true});
      return Response.json({});
    },
  };
  for (const [key, value] of Object.entries(globals)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, {value, configurable: true});
    t.after(() => previous ? Object.defineProperty(globalThis, key, previous) : delete globalThis[key]);
  }
  const micCalls = () => requests.filter(r => r.url === '/api/command' && r.body?.action === 'MIC').length;
  const playCalls = () => requests.filter(r => r.url === '/api/play').length;
  async function drainTimers() {
    const pending = [...timers.values()];
    timers.clear();
    for (const fn of pending) fn();
    await nextTurn();
    await nextTurn();
  }
  async function boot(buffered = false, fullDuplex = false, handsFree = false) {
    const usb = createUsbMedia('usb-call');
    bufferedMic = buffered;
    usb.setMode('robot', buffered, fullDuplex);
    const chat = createVideoChat(container, {
      video: new Element(), autoMic: true, startWithCamera: false, usbMedia: usb,
      onChange(call) { phase = call.phase; },
      ...(handsFree ? {canWake: () => true, idleTimeoutMs: 20000, onWakePending: heard => wakePending.push(heard)} : {}),
    });
    await chat.open();
    if (handsFree) return {usb, chat};
    element('#callButton').onclick();
    socket.onopen();
    socket.receive('session.ready', {voice: 'a'});
    await nextTurn();
    return {usb, chat};
  }
  async function shutdown(chat) {
    chat.close();
    await nextTurn();
    timers.clear();
    await nextTurn();
  }
  function openReply(id) {
    socket.receive('input_audio_buffer.speech_started', {item_id: id});
    socket.receive('input_audio_buffer.speech_stopped', {item_id: id});
    socket.receive('response.created', {response_id: id});
  }

  await t.test('holds playback between deltas and releases only after the last chunk and response.done', async () => {
    const {usb, chat} = await boot();
    try {
      const micAtStart = micCalls();
      assert.equal(usb.playing, false);
      openReply('gap');
      socket.receive('response.audio.delta', {response_id: 'gap', delta: delta(400)});
      assert.equal(phase, 'speaking');
      await nextTurn();
      assert.equal(playCalls(), 1);
      assert.equal(usb.playing, true);
      const micWhileFirst = micCalls();
      await drainTimers(); // First chunk has finished; the next delta and response.done have not arrived.
      assert.equal(usb.playing, true);
      assert.equal(phase, 'speaking');
      assert.equal(micCalls(), micWhileFirst);

      socket.receive('response.audio.delta', {response_id: 'gap', delta: delta(800)});
      await nextTurn();
      assert.equal(playCalls(), 2);
      assert.equal(usb.playing, true);
      assert.equal(micCalls(), micWhileFirst);
      socket.receive('response.done', {response_id: 'gap'}); // Done while the second chunk is still queued.
      assert.equal(usb.playing, true);
      assert.equal(phase, 'speaking');
      assert.equal(micCalls(), micWhileFirst);
      await drainTimers();
      assert.equal(usb.playing, false);
      assert.equal(phase, 'listening');
      assert.ok(micCalls() > micWhileFirst);
      assert.ok(micCalls() > micAtStart);
    } finally {
      await shutdown(chat);
    }
  });

  await t.test('releases the speaker as soon as response.done follows drained audio', async () => {
    const {usb, chat} = await boot();
    try {
      openReply('late');
      socket.receive('response.audio.delta', {response_id: 'late', delta: delta(500)});
      await nextTurn();
      const plays = playCalls();
      await drainTimers();
      const micWhileHeld = micCalls();
      assert.equal(playCalls(), plays);
      assert.equal(usb.playing, true);
      assert.equal(phase, 'speaking');
      socket.receive('response.done', {response_id: 'late'});
      assert.equal(usb.playing, false);
      assert.equal(phase, 'listening');
      await nextTurn();
      assert.equal(playCalls(), plays);
      assert.ok(micCalls() > micWhileHeld);

      socket.receive('input_audio_buffer.speech_started', {item_id: 'late-user'});
      socket.receive('input_audio_buffer.speech_stopped', {item_id: 'late-user'});
      socket.receive('response.created', {response_id: 'barge'});
      socket.receive('response.audio.delta', {response_id: 'barge', delta: delta(250)});
      await nextTurn();
      assert.equal(usb.playing, true);
      socket.receive('input_audio_buffer.speech_started', {item_id: 'barge-user'});
      assert.equal(phase, 'listening');
      await nextTurn();
      assert.equal(usb.playing, false);
    } finally {
      await shutdown(chat);
    }
  });

  await t.test('buffered replies hold the microphone after response.done until the DRAIN ACK', async () => {
    let finishDrain;
    holdDrain = new Promise(resolve => { finishDrain = resolve; });
    const {usb, chat} = await boot(true);
    try {
      openReply('buffered');
      socket.receive('response.audio.delta', {response_id: 'buffered', delta: delta(500)});
      await nextTurn();
      assert.equal(phase, 'speaking');
      const micWhileHeld = micCalls();
      socket.receive('response.done', {response_id: 'buffered'});
      await nextTurn();
      assert.equal(requests.filter(r => r.body?.action === 'DRAIN').length, 1);
      assert.equal(usb.playing, true);
      assert.equal(micCalls(), micWhileHeld);
      finishDrain();
      await nextTurn();
      assert.equal(usb.playing, false);
      assert.equal(phase, 'listening');
      assert.ok(micCalls() > micWhileHeld);
    } finally {
      finishDrain();
      await shutdown(chat);
    }
  });

  await t.test('full duplex reports audible reference and interruption immediately sends STOPAUDIO', async () => {
    const {usb, chat} = await boot(true, true);
    try {
      const previous = messages.length;
      openReply('duplex');
      socket.receive('response.audio.delta', {response_id: 'duplex', delta: delta(1500)});
      await nextTurn();
      await nextTurn();
      assert.equal(phase, 'speaking');
      const audio = messages.slice(previous).find(msg => msg.type === 'audio.append' && msg.playback_active && msg.ref_rms > 0);
      assert.equal(audio?.robot_mic, true);
      assert.ok(audio.pcm16_b64);
      const stops = () => requests.filter(req => req.body?.action === 'STOPAUDIO').length;
      const before = stops(), played = playCalls();
      socket.receive('playback.interrupt', {response_id: 'duplex'});
      assert.equal(phase, 'listening');
      assert.equal(stops(), before + 1);
      socket.receive('response.audio.delta', {response_id: 'duplex', delta: delta(1500)});
      socket.receive('input_audio_buffer.speech_started', {item_id: 'next'});
      await nextTurn();
      assert.equal(playCalls(), played);
      assert.equal(stops(), before + 1);
      assert.equal(usb.playing, false);
    } finally {
      await shutdown(chat);
    }
  });

  await t.test('full duplex keeps the mic active through a local announcement and can interrupt it', async () => {
    const {usb, chat} = await boot(true, true);
    let finishDrain;
    holdDrain = new Promise(resolve => { finishDrain = resolve; });
    chat.setAnnouncementPlaying(true);
    const playback = usb.play(encodePcm16(new Int16Array(640).fill(8000)), () => .8);
    const interrupted = assert.rejects(playback, {name: 'AbortError'});
    try {
      const before = messages.length;
      await nextTurn();
      await nextTurn();
      assert.ok(messages.slice(before).some(message => message.type === 'audio.append' && message.playback_active));
      const stops = () => requests.filter(r => r.body?.action === 'STOPAUDIO').length;
      const earlierStops = stops();
      socket.receive('playback.interrupt');
      assert.equal(stops(), earlierStops + 1);
    } finally {
      finishDrain();
      holdDrain = undefined;
      await shutdown(chat);
    }
    await interrupted;
  });

  await t.test('owner wake verifies a follow-up locally and forwards it after the selected-voice cue', async () => {
    socket = null;
    wakeAvailable = true;
    const utterance = [...Array(9).fill(rawPcm), ...Array(14).fill(new Uint8Array(3200))];
    wakeBlocks = [...utterance, ...utterance];
    const sentBeforeStandby = messages.length;
    const {chat} = await boot(true, true, true);
    let finishCue;
    holdDrain = new Promise(resolve => { finishCue = resolve; });
    try {
      assert.match(element('[role=status]').textContent, /你好知学侠/);
      for (let i = 0; i < 80 && !socket; i++) await nextTurn();
      assert.ok(socket, 'local phrase opened a socket');
      assert.deepEqual(wakePending, [true, false]);
      assert.deepEqual(requests.filter(request => request.url === '/api/voice/wake').map(request => request.body.confirm),
        [false, true]);
      assert.equal(messages.length, sentBeforeStandby, 'standby PCM never went to the call socket');
      const call = socket;
      call.onopen();
      assert.equal(messages.at(-1).report_mic_activity, true);
      call.receive('session.ready', {voice: 'a'});
      await nextTurn();
      assert.equal(phase, 'speaking');
      assert.equal(idleTimers.size, 0, 'no idle timeout during the wake reply');
      finishCue();
      await nextTurn();
      assert.equal(phase, 'listening');
      assert.ok(messages.slice(sentBeforeStandby).some(message => message.type === 'audio.append' &&
        Buffer.from(message.pcm16_b64, 'base64').length > 3200), 'verified first question was retained');
      const initial = [...idleTimers.keys()][0];
      assert.ok(initial);
      call.receive('microphone.activity');
      assert.equal(idleTimers.has(initial), false);
      assert.equal(idleTimers.size, 1);
      const micBefore = micCalls();
      idleTimers.values().next().value();
      await nextTurn();
      assert.equal(call.readyState, 3);
      assert.equal(phase, 'idle');
      assert.match(element('[role=status]').textContent, /退出实时对话/);
      assert.ok(micCalls() > micBefore, 'wake listener resumed');
    } finally {
      finishCue();
      holdDrain = undefined;
      wakeAvailable = false;
      wakeBlocks = [];
      await shutdown(chat);
    }
  });

  await t.test('policy notices interrupt only the matching response and clear queued USB playback', async () => {
    const {usb, chat} = await boot(true, true);
    try {
      openReply('current');
      socket.receive('response.audio.delta', {response_id: 'current', delta: delta(1500)});
      await nextTurn();
      await nextTurn();
      const stopped = () => requests.filter(req => req.body?.action === 'STOPAUDIO').length;
      const before = stopped(), played = playCalls();
      const message = '请家长在设备上解除暂停。';
      socket.receive('playback.interrupt', {response_id: 'previous', message});
      assert.equal(stopped(), before);
      assert.equal(phase, 'speaking');
      socket.receive('playback.interrupt', {response_id: 'current', message});
      assert.equal(stopped(), before + 1);
      assert.equal(phase, 'listening');
      assert.equal(element('[role=status]').textContent, message);
      socket.receive('response.audio.delta', {response_id: 'current', delta: delta(1600)});
      await nextTurn();
      assert.equal(playCalls(), played);
      assert.equal(usb.playing, false);
    } finally {
      await shutdown(chat);
    }
  });
});

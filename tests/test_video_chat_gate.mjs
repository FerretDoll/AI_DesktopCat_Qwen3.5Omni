import assert from 'node:assert/strict';
import test from 'node:test';
import {setImmediate as nextTurn} from 'node:timers/promises';
import '../web/embodied-expression.js';
import '../web/focus-companion.js';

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
  append(...children) { this.children.push(...children); }
  appendChild(child) { this.append(child); }
  replaceChildren(...children) { this.children = children; }
  querySelectorAll(selector) { return this.children.filter(child => '.' + child.className === selector); }
  querySelector(selector) { return this.querySelectorAll(selector)[0]; }
  getContext() { return {resetTransform() {}, clearRect() {}}; }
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
  const document = Object.assign(new EventTarget(), {
    documentElement: new Element(), createElement: () => new Element(), querySelector: element,
    querySelectorAll: selector => selector === '[data-scene]' ? [study, companion] : [],
  });
  element('#dialogue').querySelector = selector => element(selector === '[role=status]' ? '#callStatus' : selector);
  element('#callMic').querySelector = element;
  const faces = [], poses = [];
  let frame;
  const cat = {setTransparent() {}, async setCalmIdle() {}, enterPreview() {}, async mount() { return true; },
    setTheme() {}, previewAll(angles) { poses.push(angles); }, angles() { return poses.at(-1); },
    async playExpression(face) { faces.push(face); }};
  const window = Object.assign(new EventTarget(), {CatTwin: cat, ExpressionGovernor: globalThis.ExpressionGovernor,
    FocusCompanion: globalThis.FocusCompanion, TwinBackdrop: {createBackdrop: () => ({})}});
  let socket, selectedVoice = 'b', played = 0;
  const media = [], messages = [], requests = [], intervals = new Map();
  const snapshot = {persona: {id: 0, name: '萌猫', greeting: '你好'}, speakers: [],
    bio: {battery: 95, weather: {city: '武汉', temp_c: 20, source: 'simulated'}}};
  class MockSocket {
    static OPEN = 1;
    readyState = 1;
    constructor() { socket = this; }
    send(json) { messages.push(JSON.parse(json)); }
    close() { this.readyState = 3; }
    receive(type, data = {}) { this.onmessage({data: JSON.stringify({type, ...data})}); }
  }
  let holdCamera;
  const globals = {window, document, location: new URL('http://localhost'), history: {replaceState() {}},
    requestAnimationFrame(fn) { frame = fn; return 1; },
    setInterval(fn, ms) { intervals.set(ms, fn); }, setTimeout() {},
    Option: class {}, WebSocket: MockSocket, AudioWorkletNode: AudioNode,
    navigator: {mediaDevices: {async getUserMedia({audio}) {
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
    async fetch(url, options = {}) {
      const body = options.body && JSON.parse(options.body);
      requests.push({url, body});
      if (url === '/api/embodied/voice') selectedVoice = body.voice;
      const responses = {
        '/api/classroom/realtime/status': {ready: true, voice: 'a', video_voices: {a: 'A', b: 'B', c: 'C'}},
        '/api/embodied/state': {...snapshot, active_voice: selectedVoice},
        '/api/embodied/voice': {active_voice: selectedVoice},
        '/api/embodied/bio': snapshot.bio,
      };
      if (url === '/api/embodied/tts') return new Response(null, {status: 503});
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
  const picker = element('#callVoice');
  assert.equal(picker.value, 'b');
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
  assert.deepEqual(start, {type: 'session.start', confirm_self: true, share_camera: false, scene: 'companion', voice: 'b'});
  assert.deepEqual(media.map(t => t.kind), ['audio']);
  assert.deepEqual(messages.at(-1), {type: 'microphone.set', enabled: true});
  assert.equal(element('#btnVoiceChat').disabled, true);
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
  socket.receive('input_audio_buffer.speech_started', {item_id: 'local_1'});
  socket.receive('input_audio_buffer.speech_stopped', {item_id: 'local_1'});
  socket.receive('response.created', {response_id: 'local_1'});
  socket.receive('response.text.done', {response_id: 'local_1', text: reply});
  socket.receive('response.audio.delta', {response_id: 'local_1', delta: 'AAA='});
  socket.receive('response.done', {response_id: 'local_1'});
  assert.equal(played, 1);
  assert.equal(faces.at(-1), 7);
  assert.equal(rows.length, previousRows + 1);
  assert.equal(rows.at(-1).querySelector('.msg-meta').textContent, '声纹拦停 · 访客');
  assert.equal(rows.at(-1).querySelector('.msg-body').textContent, reply);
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
  assert.deepEqual(requests.slice(beforeIdle).map(r => r.url), ['/api/embodied/bio']);
});

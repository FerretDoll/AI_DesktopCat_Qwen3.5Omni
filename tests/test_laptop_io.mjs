import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {mock, test, beforeEach, afterEach} from 'node:test';

const nativeSetTimeout = setTimeout;
const nativeClearTimeout = clearTimeout;
const allowedIds = new Set([
  'laptopCamera', 'cameraStart', 'cameraMeta', 'cameraEmpty', 'preview', 'overlay',
  'trackingMeta', 'micStart', 'micMeta', 'level', 'record', 'recording', 'volume',
]);

const blobs = new Map();
const logs = [];
const fetches = [];
const downloads = [];
const drawn = [];
const bones = [];
const audios = [];
const contexts = [];
const follows = [];
let blobId = 0;
let gumCount = 0;
let elements = {};
let asked = [];
let io = null;

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return {promise, resolve, reject};
}

function fakeStream() {
  const track = {stopped: false, stop() { this.stopped = true; }};
  return {getTracks() { return [track]; }, track};
}

function fakeGain() {
  return {
    gain: {
      value: 0,
      setValueAtTime(value) { this.set = value; },
      exponentialRampToValueAtTime(value, time) { this.ramp = {value, time}; },
    },
    connect() {},
    disconnect() {},
  };
}

class FakeAudioContext {
  constructor() {
    this.state = 'running';
    this.currentTime = 0;
    this.destination = {};
    this.oscillators = [];
    this.gains = [];
    this.closed = false;
    this.audioWorklet = {addModule: async () => {}};
    contexts.push(this);
  }

  resume() { return Promise.resolve(); }

  close() {
    this.closed = true;
    this.state = 'closed';
    return Promise.resolve();
  }

  createMediaStreamSource() { return {connect() {}}; }

  createGain() {
    const gain = fakeGain();
    this.gains.push(gain);
    return gain;
  }

  createOscillator() {
    const osc = {
      frequency: {value: 0},
      type: '',
      started: null,
      stopTime: null,
      connect() {},
      disconnect() {},
      start(time) { this.started = time; },
      stop(time) { this.stopTime = time; },
    };
    this.oscillators.push(osc);
    return osc;
  }
}

class FakeWorklet {
  constructor() {
    const port = {};
    Object.defineProperty(port, 'onmessage', {
      configurable: true,
      set(fn) {
        this.fn = fn;
        if (typeof fn !== 'function') return;
        const chunk = new Int16Array(1600);
        chunk.fill(2000);
        fn({data: chunk.buffer});
      },
      get() { return this.fn; },
    });
    this.port = port;
  }

  connect() {}

  disconnect() {}
}

class FakeAudio {
  constructor(url) {
    this.src = url || '';
    this.preload = '';
    this.played = false;
    this.paused = true;
    audios.push(this);
  }

  play() {
    this.played = true;
    this.paused = false;
    return Promise.resolve();
  }

  pause() { this.paused = true; }
}

function makeCanvas() {
  const canvas = {
    width: 0,
    height: 0,
    style: {},
    getContext() {
      return {
        fillStyle: '',
        beginPath() {},
        arc() {},
        fill() {},
        clearRect() {},
        drawImage(source) { canvas.frameNumber = source.frameNumber; },
        getImageData: () => ({data: new Uint8ClampedArray(16)}),
      };
    },
    toBlob(callback) {
      callback(new Blob([Uint8Array.from([0xff, 0xd8, 0xff, 0xd9])], {type: 'image/jpeg'}));
    },
  };
  return canvas;
}

function resetElements() {
  drawn.length = 0;
  bones.length = 0;
  elements = {
    progress: {textContent: '0 / 6 项已通过'},
    cameraResult: {textContent: '未测试'},
    micResult: {textContent: '未测试'},
    speakerResult: {textContent: '未测试'},
    trackingResult: {textContent: '未测试'},
    cameraStart: {textContent: '开始预览'},
    micStart: {textContent: '开始测音量'},
    record: {textContent: '录制 3 秒音频'},
    cameraMeta: {textContent: '启动预览，检查清晰度、方向和画面刷新。'},
    cameraEmpty: {textContent: '摄像头未启动', hidden: false},
    trackingMeta: {textContent: '先在摄像头画面中确认关键点，再开启跟随。使用电脑上的 MediaPipe，需安装可选依赖。'},
    micMeta: {textContent: '对板载麦克风说话，观察音量条，再录音回听。'},
    preview: {hidden: true, src: ''},
    level: {style: {width: '0'}},
    volume: {value: '15'},
    recording: {
      hidden: true,
      src: '',
      volume: 1,
      currentTime: 0,
      pause() { this.paused = true; },
    },
    laptopCamera: {
      hidden: true,
      muted: true,
      autoplay: true,
      playsInline: true,
      srcObject: null,
      videoWidth: 640,
      videoHeight: 480,
      clientWidth: 320,
      clientHeight: 240,
      style: {},
      play: async () => {},
      pause() {},
    },
    overlay: {
      width: 0,
      height: 0,
      hidden: true,
      style: {},
      getContext() {
        return {
          fillStyle: '',
          drawImage(source) { elements.overlay.frameNumber = source.frameNumber; },
          moveTo() {},
          lineTo(x, y) { bones.push([x, y]); },
          stroke() {},
          beginPath() {},
          arc(x, y) { drawn.push([x, y, this.fillStyle]); },
          fill() {},
          clearRect() {},
        };
      },
    },
  };
}

function installDom() {
  resetElements();
  Object.defineProperty(globalThis, 'navigator', {
    value: {mediaDevices: {getUserMedia: async () => {
      gumCount += 1;
      return fakeStream();
    }}},
    configurable: true,
    writable: true,
  });
  globalThis.document = {
    getElementById(id) {
      asked.push(id);
      return elements[id] || null;
    },
    createElement(tag) {
      if (tag === 'canvas') return makeCanvas();
      if (tag === 'a') {
        return {
          href: '',
          download: '',
          click() { downloads.push({href: this.href, download: this.download}); },
        };
      }
      throw new Error(`unexpected element ${tag}`);
    },
    querySelector() { throw new Error('querySelector'); },
    querySelectorAll() { throw new Error('querySelectorAll'); },
  };
  globalThis.AudioContext = FakeAudioContext;
  globalThis.AudioWorkletNode = FakeWorklet;
  globalThis.Audio = FakeAudio;
  globalThis.fetch = async (url) => {
    fetches.push(String(url));
    throw new Error(`unexpected fetch ${url}`);
  };
  globalThis.URL.createObjectURL = (blob) => {
    const url = `blob:laptop/${++blobId}`;
    blobs.set(url, blob);
    return url;
  };
  globalThis.URL.revokeObjectURL = () => {};
}

async function flush() {
  for (let count = 0; count < 12; count += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

function withTimeout(promise, ms, label) {
  return new Promise((resolve, reject) => {
    const timer = nativeSetTimeout(() => reject(new Error(label)), ms);
    promise.then((value) => {
      nativeClearTimeout(timer);
      resolve(value);
    }, (error) => {
      nativeClearTimeout(timer);
      reject(error);
    });
  });
}

function assertHardwareUntouched() {
  assert.equal(elements.progress.textContent, '0 / 6 项已通过');
  for (const key of ['cameraResult', 'micResult', 'speakerResult', 'trackingResult']) {
    assert.equal(elements[key].textContent, '未测试');
  }
  for (const id of asked) assert.ok(allowedIds.has(id), id);
}

installDom();
const {createLaptopIO} = await import('../web/twin/laptop-io.js');

beforeEach(() => {
  logs.length = 0;
  fetches.length = 0;
  downloads.length = 0;
  audios.length = 0;
  contexts.length = 0;
  follows.length = 0;
  asked = [];
  gumCount = 0;
  resetElements();
  globalThis.navigator = {mediaDevices: {getUserMedia: async () => {
    gumCount += 1;
    return fakeStream();
  }}};
  globalThis.fetch = async (url) => {
    fetches.push(String(url));
    throw new Error(`unexpected fetch ${url}`);
  };
  io = createLaptopIO({
    onFollow(x, y) { follows.push([x, y]); },
    log(text) { logs.push(text); },
  });
});

afterEach(async () => {
  await io?.stop();
  io = null;
  assertHardwareUntouched();
});

test('loading the module does not ask for a camera or microphone', () => {
  assert.equal(gumCount, 0);
  assert.equal(elements.cameraStart.textContent, '开始预览');
  assert.equal(elements.laptopCamera.hidden, true);
});

test('the source stays on the laptop and does not write hardware progress', () => {
  const source = readFileSync(new URL('../web/twin/laptop-io.js', import.meta.url), 'utf8');
  assert.match(source, /export function createLaptopIO/);
  assert.match(source, /from '\.\.\/media\.js'/);
  assert.match(source, /\/api\/detect/);
  assert.doesNotMatch(source, /\/api\/(?!detect)/);
  assert.doesNotMatch(source, /progress|data-module|sendBeacon|SERVO/i);
});

test('a denied camera stays on the page and leaves progress alone', async () => {
  globalThis.navigator.mediaDevices.getUserMedia = async () => {
    gumCount += 1;
    const error = new Error('Permission denied');
    error.name = 'NotAllowedError';
    throw error;
  };
  await io.start('cameraStart');
  assert.equal(gumCount, 1);
  assert.equal(elements.cameraMeta.textContent, '没有获得摄像头权限，请在浏览器中允许后重试');
  assert.equal(elements.cameraEmpty.textContent, '没有获得摄像头权限，请在浏览器中允许后重试');
  assert.equal(elements.cameraEmpty.hidden, false);
  assert.equal(elements.cameraStart.textContent, '开始预览');
  assert.equal(elements.laptopCamera.hidden, true);
});

test('a missing camera is named in the preview', async () => {
  globalThis.navigator.mediaDevices.getUserMedia = async () => {
    gumCount += 1;
    const error = new Error('Requested device not found');
    error.name = 'NotFoundError';
    throw error;
  };
  await io.start('#cameraStart');
  assert.equal(gumCount, 2); // Full sensor request, then the browser default.
  assert.equal(elements.cameraMeta.textContent, '没有找到摄像头');
  assert.equal(elements.cameraEmpty.hidden, false);
});

test('opening the page without media devices explains where to open it', async () => {
  globalThis.navigator.mediaDevices = {};
  await io.start({id: 'cameraStart'});
  assert.match(elements.cameraMeta.textContent, /需要用本机地址打开/);
  assert.equal(gumCount, 0);
});

test('camera preview can be switched off while permission is still pending', async () => {
  const gate = deferred();
  globalThis.navigator.mediaDevices.getUserMedia = () => {
    gumCount += 1;
    return gate.promise;
  };
  const first = io.start('cameraStart');
  await flush();
  assert.equal(elements.cameraStart.textContent, '停止预览');
  const second = io.start('cameraStart');
  const stream = fakeStream();
  gate.resolve(stream);
  await first;
  await second;
  assert.equal(stream.track.stopped, true);
  assert.equal(elements.cameraStart.textContent, '开始预览');
  assert.equal(elements.laptopCamera.hidden, true);
  assert.equal(elements.cameraEmpty.hidden, false);
});

test('stop before the prompt resolves never attaches the camera', async () => {
  const started = io.start('cameraStart');
  const stopped = io.stop();
  await stopped;
  await started;
  assert.equal(gumCount, 0);
  assert.equal(elements.cameraStart.textContent, '开始预览');
});

test('stop while the prompt is open releases the stream', async () => {
  const gate = deferred();
  globalThis.navigator.mediaDevices.getUserMedia = () => {
    gumCount += 1;
    return gate.promise;
  };
  const started = io.start('cameraStart');
  await flush();
  const stream = fakeStream();
  const stopped = io.stop();
  gate.resolve(stream);
  await withTimeout(stopped, 1000, 'stop hung');
  await started;
  assert.equal(stream.track.stopped, true);
  assert.equal(elements.laptopCamera.srcObject, null);
  assert.equal(elements.laptopCamera.hidden, true);
  assert.equal(elements.cameraStart.textContent, '开始预览');
});

test('preview, snapshot and closing the camera stay on the laptop', async () => {
  let stream;
  globalThis.navigator.mediaDevices.getUserMedia = async ({video}) => {
    assert.equal(video.resizeMode.ideal, 'none');
    gumCount += 1;
    stream = fakeStream();
    return stream;
  };
  await io.start('cameraStart');
  assert.equal(elements.cameraStart.textContent, '停止预览');
  assert.equal(elements.laptopCamera.hidden, false);
  assert.equal(elements.laptopCamera.srcObject, stream);
  assert.equal(elements.cameraEmpty.hidden, true);
  assert.equal(elements.preview.hidden, true);
  assert.match(elements.cameraMeta.textContent, /笔记本摄像头/);
  assert.ok(logs.some((line) => line.includes('笔记本摄像头已打开')));
  await io.start('snapshot');
  assert.equal(downloads.length, 1);
  assert.match(downloads[0].download, /^知学侠机器人-\d+\.jpg$/);
  await io.start('cameraStart');
  assert.equal(stream.track.stopped, true);
  assert.equal(elements.cameraStart.textContent, '开始预览');
  assert.equal(fetches.length, 0);
});

test('snapshot before a frame explains itself', async () => {
  await io.start('snapshot');
  assert.equal(downloads.length, 0);
  assert.equal(elements.cameraMeta.textContent, '请先获取摄像头画面');
  assert.ok(logs.some((line) => line.includes('请先获取摄像头画面')));
  assert.equal(gumCount, 0);
});

test('detect draws the hand and does not drive the model', async () => {
  globalThis.fetch = async (url, options) => {
    fetches.push(String(url));
    assert.equal(options.method, 'POST');
    assert.equal(options.headers['Content-Type'], 'application/octet-stream');
    assert.ok(options.body instanceof Blob);
    return {ok: true, json: async () => ({points: [[0.2, 0.4], [0.6, 0.8]]})};
  };
  await io.start('detect');
  await flush();
  assert.deepEqual(fetches, ['/api/detect']);
  assert.deepEqual(follows, []);
  assert.match(elements.trackingMeta.textContent, /检测到手 · 仅识别 · 原图中心 0\.40, 0\.60/);
  assert.equal(elements.cameraStart.textContent, '停止预览');
  assert.deepEqual(drawn[0], [128, 192, '#d5ed9a']);
  assert.deepEqual(drawn[1], [384, 384, '#d5ed9a']);
});

test('delayed landmarks and all 21 bones use the captured frame even after resize and hand movement', async () => {
  const result = deferred();
  globalThis.fetch = () => result.promise;
  elements.laptopCamera.frameNumber = 1;
  await io.start('detect');
  await flush();
  elements.laptopCamera.frameNumber = 2;
  elements.laptopCamera.videoWidth = 1280;
  elements.laptopCamera.clientWidth = 200;
  const points = Array.from({length: 21}, (_, i) => [i / 24, 0.5]);
  result.resolve({ok: true, json: async () => ({points})});
  await flush();
  assert.equal(elements.overlay.frameNumber, 1);
  assert.equal(elements.overlay.width, 640);
  assert.equal(elements.overlay.height, 480);
  assert.equal(elements.overlay.hidden, false);
  assert.equal(bones.length, 21);
  assert.deepEqual(drawn[12], [320, 240, '#d5ed9a']);
});

test('a late result after stopping tracking cannot paint or follow', async () => {
  const result = deferred();
  globalThis.fetch = () => result.promise;
  await io.start('follow');
  await flush();
  await io.start('trackingStop');
  result.resolve({ok: true, json: async () => ({points: [[0.5, 0.5]]})});
  await flush();
  assert.equal(elements.overlay.hidden, true);
  assert.deepEqual(drawn, []);
  assert.deepEqual(follows, []);
});

test('an empty hand keeps the current pose', async () => {
  globalThis.fetch = async () => ({ok: true, json: async () => ({points: []})});
  await io.start('detect');
  await flush();
  assert.deepEqual(follows, []);
  assert.equal(elements.trackingMeta.textContent, '未检测到手 · 保持当前位置');
});

test('a detection failure stays visible and does not move the model', async () => {
  globalThis.fetch = async (url) => {
    fetches.push(String(url));
    return {ok: false, status: 500, json: async () => ({error: '没有手部模型'})};
  };
  await io.start('follow');
  await flush();
  assert.deepEqual(follows, []);
  assert.equal(elements.trackingMeta.textContent, '识别不可用：没有手部模型。请安装可选 MediaPipe 依赖。');
  assert.ok(logs.some((line) => line.includes('失败：没有手部模型')));
  assert.equal(fetches.length, 1);
});

test('follow reports a normalized center and can be stopped without closing the camera', async () => {
  globalThis.fetch = async () => ({ok: true, json: async () => ({points: [[0.2, 0.4], [0.6, 0.8]]})});
  await io.start('detect');
  await flush();
  assert.deepEqual(follows, []);
  await io.start('follow');
  await new Promise((resolve) => nativeSetTimeout(resolve, 350));
  await flush();
  assert.ok(Math.abs(follows[0][0] - 0.4) < 1e-9);
  assert.ok(Math.abs(follows[0][1] - 0.6) < 1e-9);
  assert.match(elements.trackingMeta.textContent, /跟随中/);
  const seen = follows.length;
  await io.start('trackingStop');
  assert.equal(elements.trackingMeta.textContent, '跟随已停止，舵机保持当前位置');
  assert.equal(elements.cameraStart.textContent, '停止预览');
  assert.equal(elements.laptopCamera.hidden, false);
  await new Promise((resolve) => nativeSetTimeout(resolve, 350));
  assert.equal(follows.length, seen);
});

test('camera and microphone prompts can fail apart from each other', async () => {
  const camera = deferred();
  const mic = deferred();
  globalThis.navigator.mediaDevices.getUserMedia = (constraints) => {
    gumCount += 1;
    return constraints.audio ? mic.promise : camera.promise;
  };
  const opened = io.start('cameraStart');
  const listened = io.start('micStart');
  await flush();
  assert.equal(gumCount, 2);
  const stream = fakeStream();
  camera.resolve(stream);
  const error = new Error('no');
  error.name = 'NotAllowedError';
  mic.reject(error);
  await opened;
  await listened;
  assert.equal(elements.laptopCamera.hidden, false);
  assert.equal(elements.laptopCamera.srcObject, stream);
  assert.equal(elements.micMeta.textContent, '没有获得麦克风权限，请在浏览器中允许后重试');
  assert.equal(elements.micStart.textContent, '开始测音量');
  assert.doesNotMatch(elements.cameraMeta.textContent, /麦克风|权限/);
  assert.equal(stream.track.stopped, false);
});

test('a missing microphone is shown on the meter', async () => {
  globalThis.navigator.mediaDevices.getUserMedia = async () => {
    gumCount += 1;
    const error = new Error('none');
    error.name = 'NotFoundError';
    throw error;
  };
  await io.start('micStart');
  assert.equal(elements.micMeta.textContent, '没有找到麦克风');
  assert.equal(elements.micStart.textContent, '开始测音量');
  assert.equal(elements.level.style.width, '0%');
});

test('the meter listens and then releases the microphone', async () => {
  let stream;
  globalThis.navigator.mediaDevices.getUserMedia = async () => {
    gumCount += 1;
    stream = fakeStream();
    return stream;
  };
  await io.start('micStart');
  assert.equal(elements.micStart.textContent, '停止测音量');
  assert.match(elements.micMeta.textContent, /笔记本麦克风/);
  assert.notEqual(elements.level.style.width, '0%');
  await io.start('micStart');
  assert.equal(elements.micStart.textContent, '开始测音量');
  assert.equal(stream.track.stopped, true);
  assert.equal(fetches.length, 0);
});

test('tone uses the volume slider and never opens a device', async () => {
  elements.volume.value = '40';
  await io.start('tone');
  const tone = contexts.find((context) => context.oscillators.length);
  assert.equal(tone.oscillators[0].frequency.value, 440);
  assert.equal(tone.oscillators[0].stopTime, 0.3);
  assert.ok(Math.abs(tone.gains[0].gain.set - 0.16) < 1e-9);
  assert.ok(logs.some((line) => line.includes('播放短提示音 · 音量 40%')));
  assert.equal(gumCount, 0);
  assert.equal(fetches.length, 0);
  await io.stop();
  assert.equal(tone.closed, true);
});

test('replay asks for a recording before anything is kept', async () => {
  await io.start('replay');
  assert.equal(elements.micMeta.textContent, '请先录音');
  assert.equal(audios.length, 0);
  assert.equal(gumCount, 0);
});

test('record lasts three seconds and can be played back', async () => {
  mock.timers.enable({apis: ['setTimeout', 'setInterval']});
  try {
    const done = io.start('record');
    await flush();
    assert.equal(elements.record.textContent, '正在录音…');
    await io.start('record');
    assert.ok(logs.some((line) => line.includes('正在录音')));
    assert.equal(gumCount, 1);
    for (let turn = 0; turn < 4 && elements.recording.hidden; turn += 1) {
      mock.timers.tick(3000);
      await flush();
    }
    await withTimeout(done, 1000, 'record hung');
    assert.equal(elements.record.textContent, '录制 3 秒音频');
    assert.equal(elements.recording.hidden, false);
    assert.equal(elements.recording.volume, 0.35);
    const blob = blobs.get(elements.recording.src);
    const bytes = new Uint8Array(await blob.arrayBuffer());
    assert.equal(String.fromCharCode(...bytes.subarray(0, 4)), 'RIFF');
    assert.ok(logs.some((line) => line.includes('录音完成：0.1 秒')));
    await io.start('replay');
    await flush();
    assert.equal(audios.at(-1).src, elements.recording.src);
    assert.equal(audios.at(-1).played, true);
    assert.ok(logs.some((line) => line.includes('正在用笔记本播放录音')));
    assert.deepEqual(fetches, []);
  } finally {
    await io.stop();
    mock.timers.reset();
  }
});

test('an unknown control is reported and a second stop is safe', async () => {
  await io.start('not-a-control');
  assert.ok(logs.some((line) => line.includes('不认识的操作')));
  const stopping = io.stop();
  assert.equal(typeof stopping.then, 'function');
  await stopping;
  await io.stop();
  assert.equal(gumCount, 0);
});

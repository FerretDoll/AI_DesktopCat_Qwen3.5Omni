// Laptop stand-in for the hardware vision and sound controls.
// Uses the browser camera, microphone and speakers. It never marks a test
// passed or failed, and it never sends a USB command.
import {Booth, Player, captureCameraImage, cameraJpeg, pcm16Wav, pcmOk, permissionKind} from '../media.js';
import {drawTrackedFrame} from './vision-preview.js';

const RECORD_MS = 3000;
const DETECT_MS = 100;
const CAMERA_IDLE = '启动预览，检查清晰度、方向和画面刷新。';
const TRACK_IDLE = '先在摄像头画面中确认关键点，再开启跟随。使用电脑上的 MediaPipe，需安装可选依赖。';
const MIC_IDLE = '对笔记本麦克风说话，观察音量条，再录音回听。';
const TRACK_STOP = '跟随已停止，舵机保持当前位置';
const DETECT_ONLY = '仅识别：不会带动舵机';
const FOLLOW_ON = '跟随已开启，未检测到手时保持当前位置';

function $(id) {
  return document.getElementById(id);
}

function normalizeId(id) {
  if (id && typeof id === 'object') id = id.id || '';
  return String(id ?? '').trim().replace(/^#/, '');
}

function permissionText(error, device) {
  const kind = permissionKind(error);
  if (kind === 'denied') return `没有获得${device}权限，请在浏览器中允许后重试`;
  if (kind === 'missing') return `没有找到${device}`;
  const detail = error?.message || '';
  if (!detail || detail === '需要用本机地址打开') return detail || `${device}没有打开`;
  return `${device}没有打开：${detail}`;
}

function readPoints(payload) {
  if (!Array.isArray(payload?.points)) return [];
  const points = [];
  for (const point of payload.points) {
    if (!Array.isArray(point) || point.length < 2) continue;
    const x = Number(point[0]);
    const y = Number(point[1]);
    if (Number.isFinite(x) && Number.isFinite(y)) points.push([x, y]);
  }
  return points;
}

function centroid(points) {
  let x = 0;
  let y = 0;
  for (const point of points) {
    x += point[0];
    y += point[1];
  }
  return [
    Math.min(1, Math.max(0, x / points.length)),
    Math.min(1, Math.max(0, y / points.length)),
  ];
}

function volumePercent() {
  const raw = Number($('volume')?.value);
  if (!Number.isFinite(raw)) return 15;
  return Math.min(50, Math.max(1, raw));
}

export function createLaptopIO(options = {}) {
  const {onFollow, log} = options || {};
  const followHand = typeof onFollow === 'function' ? onFollow : () => {};
  const note = typeof log === 'function' ? log : () => {};
  let generation = 0;
  let meterJob = 0;
  let preview = false;
  let tracking = false;
  let following = false;
  let metering = false;
  let recording = false;
  let frameBlob = null;
  let recordedUrl = '';
  let cameraCount = 0;
  let cameraAt = 0;
  let frameGen = 0;
  let frameTimer = 0;
  let recordTick = 0;
  let trackingRun = 0;
  let detectAbort = null;
  let toneContext = null;
  let silenceTone = () => {};
  const pending = new Set();
  const timers = new Set();

  const booth = new Booth((level) => {
    const bar = $('level');
    if (bar) bar.style.width = `${Math.min(100, Math.round((level || 0) * 100))}%`;
    if (!metering || recording) return;
    const meta = $('micMeta');
    if (meta) meta.textContent = `输入电平 ${Math.round((level || 0) * 100)}% · 笔记本麦克风`;
  });
  const player = new Player((change) => {
    if (change?.blocked) {
      show('micMeta', '浏览器阻止了播放，请再点一次播放录音');
      note('浏览器阻止了播放，请再点一次播放录音');
    } else if (change?.missing) {
      show('micMeta', '没有播出来，请再试一次');
      note('失败：没有播出来');
    }
  });

  function alive(gen) {
    return gen === generation;
  }

  function show(id, text) {
    const node = $(id);
    if (node) node.textContent = text;
  }

  function label(id, text) {
    show(id, text);
  }

  function sleep(ms) {
    return new Promise((resolve) => {
      const entry = {resolve, timer: 0};
      entry.timer = setTimeout(() => {
        timers.delete(entry);
        resolve();
      }, ms);
      timers.add(entry);
    });
  }

  function clearTimers() {
    for (const entry of timers) {
      clearTimeout(entry.timer);
      entry.resolve();
    }
    timers.clear();
    clearInterval(recordTick);
    recordTick = 0;
  }

  function showIdleCamera() {
    const video = $('laptopCamera');
    if (video) video.hidden = true;
    const image = $('preview');
    if (image) image.hidden = true;
    const empty = $('cameraEmpty');
    if (empty) {
      empty.hidden = false;
      empty.textContent = '摄像头未启动';
    }
    show('cameraMeta', CAMERA_IDLE);
  }

  function showIdleMic() {
    const bar = $('level');
    if (bar) bar.style.width = '0%';
    show('micMeta', MIC_IDLE);
  }

  function endTracking() {
    trackingRun++;
    tracking = following = false;
    detectAbort?.abort();
    const overlay = $('overlay');
    if (overlay) overlay.hidden = true;
  }

  function detachVideo() {
    const video = $('laptopCamera');
    if (!video) return;
    video.pause?.();
    video.srcObject = null;
    video.hidden = true;
  }

  function failCamera(error) {
    preview = false;
    tracking = false;
    following = false;
    label('cameraStart', '开始预览');
    const text = permissionText(error, '摄像头');
    show('cameraMeta', text);
    const empty = $('cameraEmpty');
    if (empty) {
      empty.hidden = false;
      empty.textContent = text;
    }
    const video = $('laptopCamera');
    if (video) video.hidden = true;
    note(text);
    return text;
  }

  function stopFrameWatch() {
    frameGen += 1;
    clearTimeout(frameTimer);
    frameTimer = 0;
  }

  function queueFrame(step) {
    const video = $('laptopCamera');
    if (typeof video?.requestVideoFrameCallback === 'function') {
      video.requestVideoFrameCallback(() => step());
      return;
    }
    frameTimer = setTimeout(step, 250);
  }

  function startFrameWatch() {
    stopFrameWatch();
    const gen = frameGen;
    cameraCount = 0;
    cameraAt = performance.now();
    const step = () => {
      if (gen !== frameGen || !preview) return;
      const video = $('laptopCamera');
      if (video?.videoWidth && !tracking) {
        cameraCount += 1;
        const fps = (cameraCount * 1000 / Math.max(1, performance.now() - cameraAt)).toFixed(1);
        const meta = $('cameraMeta');
        if (meta) meta.textContent = `已收到 ${cameraCount} 帧 · ${fps} fps · 笔记本摄像头`;
      }
      if (gen === frameGen && preview) queueFrame(step);
    };
    step();
  }

  function attach(stream) {
    const video = $('laptopCamera');
    if (!video) {
      booth.closeCamera();
      preview = false;
      label('cameraStart', '开始预览');
      show('cameraMeta', '笔记本摄像头画面还没放进页面');
      const empty = $('cameraEmpty');
      if (empty) {
        empty.hidden = false;
        empty.textContent = '笔记本摄像头画面还没放进页面';
      }
      note('失败：找不到笔记本摄像头画面');
      return false;
    }
    video.srcObject = stream;
    video.muted = true;
    video.autoplay = true;
    video.playsInline = true;
    video.hidden = false;
    video.play?.().catch(() => {});
    const empty = $('cameraEmpty');
    if (empty) {
      empty.hidden = true;
      empty.textContent = '摄像头未启动';
    }
    const image = $('preview');
    if (image) image.hidden = true;
    return true;
  }

  async function ensureCamera() {
    if (preview && booth.liveCamera) return true;
    const gen = generation;
    preview = true;
    label('cameraStart', '停止预览');
    try {
      const stream = await booth.openCamera({facingMode: {ideal: 'user'}, resizeMode: {ideal: 'none'}, width: {ideal: 1280}});
      if (!alive(gen) || !preview) return false;
      if (!stream) return false;
      if (!attach(stream)) return false;
      startFrameWatch();
      note('笔记本摄像头已打开');
      return true;
    } catch (error) {
      if (!alive(gen) || !preview) return false;
      failCamera(error);
      return false;
    }
  }

  function stopPreview() {
    if (!preview && !tracking) return;
    preview = false;
    endTracking();
    stopFrameWatch();
    booth.closeCamera();
    detachVideo();
    label('cameraStart', '开始预览');
    showIdleCamera();
    show('trackingMeta', '识别与跟随已停止');
    note('笔记本摄像头已关闭');
  }

  async function postDetect(blob) {
    detectAbort?.abort();
    const controller = new AbortController();
    detectAbort = controller;
    let response;
    try {
      response = await fetch('/api/detect', {
        method: 'POST',
        headers: {'Content-Type': 'application/octet-stream'},
        body: blob,
        signal: controller.signal,
      });
    } finally {
      if (detectAbort === controller) detectAbort = null;
    }
    if (!response.ok) {
      let message = `请求失败 (${response.status})`;
      try {
        message = (await response.json()).error || message;
      } catch (error) {
        void error;
      }
      throw new Error(message);
    }
    return response.json();
  }

  async function detectOnce(run) {
    let frame, blob;
    try {
      frame = captureCameraImage($('laptopCamera'));
      blob = await cameraJpeg(frame);
    } catch (error) {
      if (run === trackingRun) show('trackingMeta', error.message);
      return;
    }
    if (run !== trackingRun) return;
    let payload;
    try {
      payload = await postDetect(blob);
    } catch (error) {
      if (run !== trackingRun || error?.name === 'AbortError') return;
      endTracking();
      const text = `识别不可用：${error.message}。请安装可选 MediaPipe 依赖。`;
      show('trackingMeta', text);
      note(`失败：${error.message}`);
      return;
    }
    if (run !== trackingRun) return;
    const points = readPoints(payload);
    drawTrackedFrame($('overlay'), frame, points);
    frameBlob = blob;
    show('cameraMeta', `同步追踪画面 · ${frame.width} × ${frame.height} · 笔记本摄像头`);
    if (!points.length) {
      show('trackingMeta', '未检测到手 · 保持当前位置');
      return;
    }
    const [x, y] = centroid(points);
    show('trackingMeta', `检测到手 · ${following ? '跟随中' : '仅识别'} · 原图中心 ${x.toFixed(2)}, ${y.toFixed(2)}`);
    if (following) followHand(x, y);
  }

  async function detectLoop(run) {
    while (run === trackingRun && tracking && preview) {
      const started = performance.now();
      await detectOnce(run);
      if (run !== trackingRun) return;
      await sleep(Math.max(0, DETECT_MS - (performance.now() - started)));
    }
  }

  async function beginTracking(wantFollow) {
    const run = ++trackingRun;
    detectAbort?.abort();
    const ready = await ensureCamera();
    if (run !== trackingRun) return;
    if (!ready) {
      show('trackingMeta', $('cameraMeta')?.textContent || '请先打开摄像头');
      return;
    }
    tracking = true;
    following = wantFollow;
    label('cameraStart', '停止预览');
    const text = wantFollow ? FOLLOW_ON : DETECT_ONLY;
    show('trackingMeta', text);
    note(text);
    const task = detectLoop(run).catch(error => {
      if (run !== trackingRun) return;
      endTracking();
      show('trackingMeta', error.message);
      note(error.message);
    }).finally(() => pending.delete(task));
    pending.add(task);
  }

  function stopTracking() {
    const was = tracking || following;
    endTracking();
    show('trackingMeta', TRACK_STOP);
    if (was) note(TRACK_STOP);
  }

  async function snapshot(gen) {
    const video = $('laptopCamera');
    if (preview && video && (!tracking || $('overlay').hidden)) {
      try {
        const jpeg = await cameraJpeg(captureCameraImage(video));
        if (!alive(gen)) return;
        frameBlob = jpeg;
      } catch (error) {
        if (!alive(gen)) return;
        if (!frameBlob) {
          const text = error.message || '请先获取摄像头画面';
          show('cameraMeta', text);
          note(`失败：${text}`);
          return;
        }
      }
    }
    if (!alive(gen)) return;
    if (!frameBlob) {
      show('cameraMeta', '请先获取摄像头画面');
      note('失败：请先获取摄像头画面');
      return;
    }
    const url = URL.createObjectURL(frameBlob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `知学侠机器人-${Date.now()}.jpg`;
    link.click();
    const hold = setTimeout(() => URL.revokeObjectURL(url), 1000);
    if (typeof hold === 'object' && hold) hold.unref?.();
    note('已保存当前画面');
  }

  async function openMeter() {
    const gen = generation;
    const job = ++meterJob;
    try {
      await booth.startMic(() => {
        if (job !== meterJob || !alive(gen) || !metering || recording) return;
        void openMeter();
      });
      if (job !== meterJob || !alive(gen) || !metering || recording) {
        if (!recording && job === meterJob) booth.abandonMic();
        return false;
      }
      return true;
    } catch (error) {
      if (job !== meterJob || !alive(gen)) return false;
      const text = permissionText(error, '麦克风');
      show('micMeta', text);
      note(text);
      const bar = $('level');
      if (bar) bar.style.width = '0%';
      return false;
    }
  }

  async function toggleMic() {
    const gen = generation;
    if (!alive(gen)) return;
    if (metering) {
      metering = false;
      meterJob += 1;
      label('micStart', '开始测音量');
      if (!recording) {
        booth.abandonMic();
        showIdleMic();
        note('笔记本麦克风已关闭');
      }
      return;
    }
    metering = true;
    label('micStart', '停止测音量');
    if (recording) return;
    const opened = await openMeter();
    if (!alive(gen) || recording) return;
    if (!opened) {
      metering = false;
      label('micStart', '开始测音量');
      return;
    }
    note('笔记本麦克风已打开');
  }

  function publish(pcm) {
    clearInterval(recordTick);
    recordTick = 0;
    label('record', '录制 3 秒音频');
    if (!pcm || !pcmOk(pcm.byteLength)) {
      show('micMeta', '没有录到足够的声音，请靠近一点再试');
      note('失败：没有录到足够的声音');
      return;
    }
    if (recordedUrl) URL.revokeObjectURL(recordedUrl);
    recordedUrl = URL.createObjectURL(pcm16Wav(pcm));
    const audio = $('recording');
    if (audio) {
      audio.src = recordedUrl;
      audio.hidden = false;
      audio.volume = 0.35;
    }
    const text = `录音完成：${(pcm.byteLength / 32000).toFixed(1)} 秒，可在电脑回听`;
    show('micMeta', text);
    note(text);
  }

  async function beginRecord() {
    const gen = generation;
    if (!alive(gen)) return;
    if (recording) {
      note('失败：正在录音');
      return;
    }
    recording = true;
    label('record', '正在录音…');
    show('micMeta', '正在录制 3 秒 · 笔记本麦克风');
    try {
      booth.abandonMic();
      await booth.startMic();
      if (!alive(gen) || !recording) return;
      const startedAt = performance.now();
      recordTick = setInterval(() => {
        if (!alive(gen) || !recording) return;
        const seconds = Math.min(3, (performance.now() - startedAt) / 1000);
        label('record', `录音 ${seconds.toFixed(1)} / 3 秒`);
      }, 100);
      await sleep(RECORD_MS);
      if (!alive(gen) || !recording) return;
      const pcm = booth.stopMic();
      recording = false;
      publish(pcm);
      if (metering && alive(gen)) {
        const reopened = await openMeter();
        if (!reopened && alive(gen) && metering && !recording) {
          metering = false;
          label('micStart', '开始测音量');
        }
      }
    } catch (error) {
      if (!alive(gen)) return;
      recording = false;
      clearInterval(recordTick);
      recordTick = 0;
      label('record', '录制 3 秒音频');
      if (metering) {
        metering = false;
        label('micStart', '开始测音量');
      }
      const text = permissionText(error, '麦克风');
      show('micMeta', text);
      note(text);
    }
  }

  function liveTone() {
    const Context = globalThis.AudioContext || globalThis.webkitAudioContext;
    if (!Context) return null;
    if (!toneContext || toneContext.state === 'closed') toneContext = new Context();
    return toneContext;
  }

  function stopTone() {
    const silence = silenceTone;
    silenceTone = () => {};
    silence();
  }

  async function playTone() {
    const gen = generation;
    const context = liveTone();
    if (!context) {
      note('失败：这个浏览器不能播放提示音');
      return;
    }
    if (context.state === 'suspended') await context.resume();
    if (!alive(gen)) return;
    stopTone();
    player.stop();
    const percent = volumePercent();
    const osc = context.createOscillator();
    const amp = context.createGain();
    const startAt = context.currentTime || 0;
    osc.frequency.value = 440;
    osc.type = 'sine';
    amp.gain.setValueAtTime((percent / 50) * 0.2, startAt);
    amp.gain.exponentialRampToValueAtTime(0.0001, startAt + 0.3);
    osc.connect(amp);
    amp.connect(context.destination);
    osc.start(startAt);
    osc.stop(startAt + 0.3);
    silenceTone = () => {
      try { osc.stop(); } catch (error) { void error; }
      try { osc.disconnect(); } catch (error) { void error; }
      try { amp.disconnect(); } catch (error) { void error; }
    };
    note(`播放短提示音 · 音量 ${percent}%`);
  }

  function closeTone() {
    stopTone();
    const context = toneContext;
    toneContext = null;
    if (!context || context.state === 'closed' || typeof context.close !== 'function') return Promise.resolve();
    return Promise.resolve(context.close()).catch(() => {});
  }

  function replay() {
    if (player.blocked) {
      player.resume();
      note('继续播放录音');
      return;
    }
    if (!recordedUrl) {
      show('micMeta', '请先录音');
      note('失败：请先录音');
      return;
    }
    stopTone();
    const audio = $('recording');
    if (audio) {
      audio.pause?.();
      audio.hidden = false;
    }
    player.replace(recordedUrl);
    note('正在用笔记本播放录音');
  }

  function pausePlayback() {
    stopTone();
    player.stop();
    const audio = $('recording');
    if (!audio) return;
    audio.pause?.();
    try { audio.currentTime = 0; } catch (error) { void error; }
  }

  function start(id) {
    const gen = generation;
    const action = normalizeId(id);
    let task;
    task = Promise.resolve().then(async () => {
      if (!alive(gen) || !action) return;
      try {
        if (action === 'cameraStart') {
          if (preview) stopPreview();
          else await ensureCamera();
        } else if (action === 'snapshot') await snapshot(gen);
        else if (action === 'detect') await beginTracking(false);
        else if (action === 'follow') await beginTracking(true);
        else if (action === 'trackingStop') stopTracking();
        else if (action === 'micStart') await toggleMic();
        else if (action === 'record') await beginRecord();
        else if (action === 'tone') await playTone();
        else if (action === 'replay') replay();
        else note(`失败：不认识的操作 ${action}`);
      } catch (error) {
        note(`失败：${error.message || '没有完成'}`);
      }
    }).finally(() => pending.delete(task));
    pending.add(task);
    return task;
  }

  function stop() {
    const active = preview || tracking || metering || recording || !!toneContext || player.playing;
    generation += 1;
    meterJob += 1;
    preview = false;
    endTracking();
    metering = false;
    recording = false;
    stopFrameWatch();
    clearTimers();
    pausePlayback();
    if (recordedUrl) {
      URL.revokeObjectURL(recordedUrl);
      recordedUrl = '';
      const audio = $('recording');
      if (audio) {
        audio.removeAttribute?.('src');
        audio.hidden = true;
      }
    }
    frameBlob = null;
    booth.closeCamera();
    booth.abandonMic();
    detachVideo();
    label('cameraStart', '开始预览');
    label('micStart', '开始测音量');
    label('record', '录制 3 秒音频');
    showIdleCamera();
    showIdleMic();
    show('trackingMeta', TRACK_IDLE);
    if (active) note('笔记本采集和播放已停止');
    const jobs = [...pending];
    return Promise.allSettled([...jobs, closeTone()]).then(() => undefined);
  }

  return {start, stop};
}

import assert from 'node:assert/strict';
import test from 'node:test';
import {setImmediate as nextTurn} from 'node:timers/promises';
import {encodePcm16} from '../web/media.js';
import {conditionUsbMic, createUsbMedia, decodeUsbAudio, pcmRms, realtimeUsbPcm, resampleMono16,
  scaleUsbPcm, usbCameraPreview, usbMicStream, usbToneVolume} from '../web/usb-media.js';

const readPcm = bytes => {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  return Array.from({length: bytes.length / 2}, (_, i) => view.getInt16(i * 2, true));
};
const constantPcm = (length, sample) => encodePcm16(new Int16Array(length).fill(sample));
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

test('robot PDM rejects invalid PCM, removes DC, amplifies AC and limits peaks', () => {
  assert.deepEqual(readPcm(conditionUsbMic(encodePcm16([1335, 1335]))), [0, 0]);
  const voice = conditionUsbMic(encodePcm16([1335, 1385, 1335, 1285]));
  assert.deepEqual(readPcm(voice), [0, 600, 0, -600]);
  assert.ok(Math.abs(pcmRms(voice) - 600 / Math.SQRT2 / 32768) < 1e-12);
  assert.deepEqual(readPcm(conditionUsbMic(encodePcm16([-32768, 32767]))), [-32768, 32767]);
  assert.throws(() => conditionUsbMic(new Uint8Array(1)), /有效/);
});

test('USB conversation meter reports input level before recognition gain', () => {
  const levels = [];
  const packet = level => encodePcm16(Int16Array.from({length: 1600}, (_, i) => 1200 + (i % 2 ? level : -level)));
  const farther = packet(60), closer = packet(210);
  const background = usbMicStream(level => levels.push(level))(farther);
  usbMicStream(level => levels.push(level))(closer);
  assert.ok(levels[0] < .1 && levels[1] > .8, levels);
  assert.deepEqual(background, usbMicStream()(farther), 'ASR receives the same processed PCM');
});

test('USB echo reduction removes aligned playback and preserves independent speech', () => {
  let seed = 1234, smooth = 0;
  const speaker = Float64Array.from({length: 5600}, () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    smooth = .7 * smooth + (seed / 2 ** 32 - .5) * 1200;
    return smooth;
  });
  let last = 0, highPass = 0;
  const pole = Math.exp(-2 * Math.PI * 110 / 16000);
  const reference = speaker.map(value => {
    highPass = pole * (highPass + value - last);
    last = value;
    return highPass;
  });
  const echo = Float64Array.from({length: 1600}, (_, i) => .28 * speaker[i + 423] + .10 * speaker[i + 415]);
  const voice = echo.map((_, i) => 46 * Math.sin(i * .09) + 18 * Math.sin(i * .28));
  const withEcho = encodePcm16(echo.map((value, i) => value + voice[i]));
  const clean = encodePcm16(voice);
  const echoOnly = encodePcm16(echo);
  const difference = (a, b) => {
    const target = readPcm(b);
    return pcmRms(encodePcm16(readPcm(a).map((sample, i) => sample - target[i])));
  };
  assert.ok(pcmRms(usbMicStream()(echoOnly, reference)) < pcmRms(usbMicStream()(echoOnly)) * .25);
  assert.deepEqual(usbMicStream()(clean, reference), usbMicStream()(clean));
  const wanted = usbMicStream()(clean);
  assert.ok(difference(usbMicStream()(withEcho, reference), wanted) <
    difference(usbMicStream()(withEcho), wanted) * .5);
});

test('robot playback decodes without an output device, downmixes and resamples to 16 kHz', async t => {
  assert.deepEqual(readPcm(realtimeUsbPcm(encodePcm16([300, 600, 900, -300, -600, -900]))), [400, 800, -400, -800]);
  assert.deepEqual(readPcm(resampleMono16([[0, 1000]], 8000)), [0, 500, 1000, 1000]);
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'OfflineAudioContext');
  const input = new ArrayBuffer(8);
  Object.defineProperty(globalThis, 'OfflineAudioContext', {configurable: true, value: class {
    constructor(channels, frames, rate) { assert.deepEqual([channels, frames, rate], [1, 1, 16000]); }
    async decodeAudioData(bytes) {
      assert.equal(bytes, input);
      return {sampleRate: 16000, numberOfChannels: 2, getChannelData: i => i ? [-.5, .5] : [.5, .5]};
    }
  }});
  t.after(() => previous ? Object.defineProperty(globalThis, 'OfflineAudioContext', previous) : delete globalThis.OfflineAudioContext);
  assert.deepEqual(readPcm(await decodeUsbAudio(input)), [0, 16384]);
});

test('each HTTP PCM block uses live volume; mute sends no data and TONE maps into 1–50', async () => {
  const sent = [], tones = [], speech = [];
  const usb = createUsbMedia('tab1', async (url, {body, headers}) => {
    if (url === '/api/play') {
      sent.push(readPcm(body));
      speech.push(headers['X-USB-Speech']);
    }
    else tones.push(JSON.parse(body));
    return Response.json({confirmed: true});
  });
  assert.equal(usb.mode, 'laptop');
  await assert.rejects(usb.play(constantPcm(10, 1000), () => 1), /不可用/);
  assert.deepEqual(sent, []);
  usb.setMode('robot');
  const slider = [1, .5, 0, .25];
  await usb.play(constantPcm(2560, 32767), () => slider.shift());
  assert.deepEqual(sent.map(chunk => [chunk.length, chunk[0], chunk.at(-1)]),
    [[640, 32767, 32767], [640, 16384, 16384], [640, 8192, 8192]]);
  await usb.play(constantPcm(10, 1000), () => 1, undefined, {ambient: true});
  assert.deepEqual(speech, ['1', '1', '1', undefined]);
  assert.deepEqual(readPcm(scaleUsbPcm(encodePcm16([-32768, 32767]), 0)), [0, 0]);
  assert.deepEqual([0, .01, .25, .5, 1, 2].map(usbToneVolume), [0, 1, 13, 25, 50, 50]);
  assert.equal(await usb.tone(440, () => 0), false);
  assert.equal(await usb.tone(440, () => .5), true);
  assert.deepEqual(tones, [{action: 'TONE', frequency: 440, volume: 25, tab_id: 'tab1'}]);
});

test('speaker waits for in-flight MIC; CAMERA can finish before PLAY ACK and MIC resumes cleanly', async () => {
  const micInput = deferred(), speakerAck = deferred();
  const firstPlay = deferred(), gotCamera = deferred();
  const calls = [], samples = [];
  const pcm = encodePcm16([1335, 1375, 1335, 1295]);
  const jpeg = new Blob([new Uint8Array([255, 216, 255, 217])], {type: 'image/jpeg'});
  const usb = createUsbMedia('tab1', async (url, {body}) => {
    if (url === '/api/play') {
      calls.push('PLAY');
      firstPlay.resolve();
      return speakerAck.promise;
    }
    const {action, tab_id} = JSON.parse(body);
    assert.equal(tab_id, 'tab1');
    calls.push(action);
    if (action === 'CAMERA') return new Response(jpeg, {headers: {'Content-Type': jpeg.type}});
    if (calls.length === 1) await micInput.promise;
    return new Response(pcm);
  });
  usb.setMode('robot');
  const mic = new AbortController(), camera = new AbortController(), audio = new AbortController();
  const listen = usb.microphone(mic.signal, bytes => { samples.push(readPcm(bytes)); mic.abort(); });
  const output = usb.play(constantPcm(1280, 10000), () => .8, audio.signal);
  const stopped = Promise.all([listen, output].map(promise => assert.rejects(promise, {name: 'AbortError'})));
  // Let the MIC command be in flight before playback takes over.
  await nextTurn();
  assert.deepEqual(calls, ['MIC']);
  micInput.resolve();
  await firstPlay.promise;
  const capture = assert.rejects(usb.camera(camera.signal, async blob => {
    camera.abort();
    gotCamera.resolve(new Uint8Array(await blob.arrayBuffer()));
  }), {name: 'AbortError'});
  await capture;
  assert.deepEqual(await gotCamera.promise, new Uint8Array(await jpeg.arrayBuffer()));
  audio.abort();
  await nextTurn();
  assert.deepEqual(calls, ['MIC', 'PLAY', 'CAMERA']);
  speakerAck.resolve(Response.json({confirmed: true}));
  await stopped;
  assert.equal(calls.filter(call => call === 'PLAY').length, 1);
  assert.equal(calls.filter(call => call === 'MIC').length, 3); // In flight, stale DMA, fresh.
  assert.equal(samples.length, 1);
  const fresh = samples[0];
  assert.equal(fresh.length, 4);
  // High-pass removes the PDM DC. A 0.25 ms blip stays behind the noise gate;
  // sustained speech is covered by the stream test below.
  const mean = fresh.reduce((sum, n) => sum + n, 0) / fresh.length;
  assert.ok(Math.abs(mean) < 40, mean);
  assert.ok(fresh.some(n => n !== 0));
  assert.ok(Math.max(...fresh.map(n => Math.abs(n))) < 400, fresh);
});

test('buffered audio keeps its mic gate through DMA drain while camera keeps advancing', {timeout: 900}, async () => {
  const drain = deferred(), draining = deferred();
  const calls = [];
  const usb = createUsbMedia('tab', async (url, {body}) => {
    if (url === '/api/play') { calls.push('PLAY'); return Response.json({confirmed: true}); }
    const {action} = JSON.parse(body);
    calls.push(action);
    if (action === 'CAMERA') return jpegFrame('frame');
    if (action === 'DRAIN') { draining.resolve(); return drain.promise; }
    return new Response(micPcm());
  });
  usb.setMode('robot', true);
  const audio = usb.play(constantPcm(640, 1234), () => 1);
  const isoMic = new AbortController(), isoCam = new AbortController();
  await draining.promise;
  const mic = assert.rejects(usb.microphone(isoMic.signal, () => isoMic.abort()), {name: 'AbortError'});
  let frames = 0;
  await assert.rejects(usb.camera(isoCam.signal, () => {
    if (++frames === 2) isoCam.abort();
  }), {name: 'AbortError'});
  assert.deepEqual(calls, ['PLAY', 'DRAIN', 'CAMERA', 'CAMERA']);
  assert.equal(usb.playing, true);
  drain.resolve(Response.json({confirmed: true}));
  await audio;
  await mic;
  assert.equal(calls.at(-1), 'MIC');
  assert.equal(usb.playing, false);
});

test('full duplex overlaps PLAY, MIC and CAMERA and stops output before PLAY ACK', {timeout: 1000}, async () => {
  const pendingPlay = deferred(), started = deferred();
  const calls = [];
  let playSignal;
  const usb = createUsbMedia('tab', async (url, {body, headers, signal}) => {
    if (url === '/api/play') {
      calls.push('PLAY');
      assert.equal(headers['X-USB-Playback-Epoch'], '0');
      playSignal = signal;
      started.resolve();
      return pendingPlay.promise;
    }
    const data = JSON.parse(body);
    calls.push(data.action);
    if (data.action === 'MIC') return new Response(constantPcm(1600, 1335));
    if (data.action === 'CAMERA') return jpegFrame('frame');
    assert.equal(data.action, 'STOPAUDIO');
    assert.equal(data.playback_epoch, 1);
    return Response.json({confirmed: true});
  });
  usb.setMode('robot', true, true);
  const output = assert.rejects(usb.play(constantPcm(1280, 4000), () => .5), {name: 'AbortError'});
  await started.promise;
  assert.equal(usb.fullDuplex, true);
  assert.ok(usb.playbackReference() > 0);
  const mic = new AbortController(), camera = new AbortController();
  const listen = assert.rejects(usb.microphone(mic.signal, bytes => {
    assert.equal(bytes.length, 3200);
    mic.abort();
  }), {name: 'AbortError'});
  const capture = assert.rejects(usb.camera(camera.signal, () => camera.abort()), {name: 'AbortError'});
  await Promise.all([listen, capture]);
  assert.deepEqual(calls, ['PLAY', 'MIC', 'CAMERA']);
  const stopped = usb.stopOutput();
  assert.equal(playSignal.aborted, true);
  assert.deepEqual(calls, ['PLAY', 'MIC', 'CAMERA', 'STOPAUDIO']);
  assert.equal(usb.playbackReference(), 0);
  await stopped;
  pendingPlay.resolve(Response.json({confirmed: true}));
  await output;
  assert.equal(usb.playing, false);
});

test('USB speaker makes room for overlapping capture without changing the saved volume', {timeout: 1000}, async () => {
  const capture = deferred();
  const levels = [];
  const usb = createUsbMedia('tab', async (url, {body}) => {
    if (url === '/api/play') levels.push(readPcm(body)[0]);
    else if (JSON.parse(body).action === 'MIC') return capture.promise;
    return Response.json({confirmed: true});
  });
  usb.setMode('robot', true, true);
  const signal = new AbortController(), volume = () => .8;
  const tone = constantPcm(640, 10000);
  await usb.play(tone, volume);
  const mic = assert.rejects(usb.microphone(signal.signal, () => {}), {name: 'AbortError'});
  await usb.play(tone, volume);
  signal.abort();
  capture.resolve(new Response(micPcm()));
  await mic;
  await usb.play(tone, volume);
  assert.deepEqual(levels, [8000, 5200, 8000]);
});

test('camera keeps its regular cadence while a microphone read is in flight', {timeout: 850}, async () => {
  const pending = deferred();
  const usb = createUsbMedia('tab', async (_url, {body}) =>
    JSON.parse(body).action === 'MIC' ? pending.promise : jpegFrame('frame'));
  usb.setMode('robot');
  const mic = new AbortController(), camera = new AbortController();
  const listen = assert.rejects(usb.microphone(mic.signal, () => assert.fail('late microphone')), {name: 'AbortError'});
  let frames = 0;
  try {
    await assert.rejects(usb.camera(camera.signal, () => { if (++frames === 2) camera.abort(); }), {name: 'AbortError'});
  } finally {
    mic.abort();
    pending.resolve(new Response(micPcm()));
    await listen;
  }
  assert.equal(frames, 2);
});

test('preview swaps only decoded frames and does not resurrect a frame after clear', async t => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'Image');
  const late = deferred();
  let phase;
  Object.defineProperty(globalThis, 'Image', {configurable: true, value: class {
    async decode() {
      if (phase === 'invalid') throw new DOMException('invalid JPEG', 'EncodingError');
      if (phase === 'late') await late.promise;
    }
  }});
  t.after(() => previous ? Object.defineProperty(globalThis, 'Image', previous) : delete globalThis.Image);
  const video = {}, image = {removeAttribute(key) { delete this[key]; }};
  const preview = usbCameraPreview(video, image);
  const jpeg = new Blob(['jpeg'], {type: 'image/jpeg'});
  await preview.show(jpeg);
  const good = image.src;
  phase = 'invalid';
  await assert.rejects(preview.show(jpeg), {name: 'EncodingError'});
  assert.equal(image.src, good);
  assert.equal(await (await fetch(good)).text(), 'jpeg');
  phase = 'late';
  const lateFrame = preview.show(jpeg);
  preview.clear();
  late.resolve();
  await lateFrame;
  assert.equal(image.src, undefined);
  assert.equal(image.hidden, true);
});

test('disconnect drops a late camera frame and cannot open laptop media on its own', async () => {
  const incoming = deferred();
  let calls = 0, displayed = 0;
  const usb = createUsbMedia('tab1', () => { calls++; return incoming.promise; });
  usb.setMode('robot');
  const capture = usb.camera(undefined, () => displayed++);
  const stopped = assert.rejects(capture, {name: 'AbortError'});
  await nextTurn();
  assert.equal(calls, 1);
  usb.setMode('laptop');
  incoming.resolve(new Response(new Blob(['jpeg'], {type: 'image/jpeg'})));
  await stopped;
  assert.equal(displayed, 0);
  assert.equal(calls, 1);
});

const cameraTimeout = () => Response.json({error: 'USB 回传超时，请检查固件或重新连接'}, {status: 400});
const jpegFrame = value => new Response(value, {headers: {'Content-Type': 'image/jpeg'}});

test('camera retries intermittent timeouts, invalid frames and decode errors and resets its failure count', async () => {
  const responses = [cameraTimeout(), jpegFrame(''), jpegFrame('first'),
    cameraTimeout(), jpegFrame('corrupt'), jpegFrame('second')];
  const usb = createUsbMedia('tab1', async (_url, {body}) => {
    assert.equal(JSON.parse(body).action, 'CAMERA');
    assert.ok(responses.length);
    return responses.shift();
  });
  usb.setMode('robot');
  const controller = new AbortController(), frames = [];
  await assert.rejects(usb.camera(controller.signal, async blob => {
    const value = await blob.text();
    if (value === 'corrupt') throw new DOMException('JPEG decode failed', 'EncodingError');
    frames.push(value);
    if (value === 'second') controller.abort();
  }), {name: 'AbortError'});
  assert.deepEqual(frames, ['first', 'second']);
  assert.equal(responses.length, 0);
});

test('camera stops after three consecutive failures and reports the last error', async () => {
  let calls = 0;
  const usb = createUsbMedia('tab1', async () => ++calls < 3 ? cameraTimeout() :
    Response.json({error: 'USB 数据边界损坏'}, {status: 400}));
  usb.setMode('robot');
  await assert.rejects(usb.camera(undefined, () => assert.fail('invalid frame delivered')), /USB 数据边界损坏/);
  assert.equal(calls, 3);
});

test('consecutive corrupt JPEGs after the first good frame do not stop capture', {timeout: 1500}, async () => {
  const frames = ['good', 'bad', 'bad', 'bad', 'good'];
  const usb = createUsbMedia('tab1', async () => jpegFrame(frames.shift()));
  usb.setMode('robot', true);
  const camera = new AbortController(), displayed = [];
  await assert.rejects(usb.camera(camera.signal, async blob => {
    if (await blob.text() === 'bad') throw new DOMException('invalid JPEG', 'EncodingError');
    displayed.push('good');
    if (displayed.length === 2) camera.abort();
  }), {name: 'AbortError'});
  assert.deepEqual(displayed, ['good', 'good']);
  assert.equal(frames.length, 0);
});

const micPcm = () => encodePcm16([1335, 1385, 1335, 1285]);

test('microphone retries intermittent timeouts and invalid chunks, then clears its failure count', async () => {
  const responses = [cameraTimeout(), new Response(new Uint8Array([1])), new Response(micPcm()),
    cameraTimeout(), cameraTimeout(), new Response(micPcm())];
  const usb = createUsbMedia('tab1', async (_url, {body}) => {
    assert.equal(JSON.parse(body).action, 'MIC');
    assert.ok(responses.length);
    return responses.shift();
  });
  usb.setMode('robot');
  const controller = new AbortController(), chunks = [];
  await assert.rejects(usb.microphone(controller.signal, bytes => {
    chunks.push(bytes);
    if (chunks.length === 2) controller.abort();
  }), {name: 'AbortError'});
  assert.equal(chunks.length, 2);
  assert.equal(responses.length, 0);
});

test('microphone stops after three consecutive failures and reports the last error', async () => {
  let calls = 0;
  const usb = createUsbMedia('tab1', async () => ++calls < 3 ? cameraTimeout() :
    Response.json({error: 'USB 数据边界损坏'}, {status: 400}));
  usb.setMode('robot');
  await assert.rejects(usb.microphone(undefined, () => assert.fail('invalid chunk delivered')), /USB 数据边界损坏/);
  assert.equal(calls, 3);
});

test('microphone does not retry a busy device, an explicit disconnect, or a delivered chunk', async () => {
  for (const [status, message] of [[409, '正在课堂使用'], [400, '请先连接 USB 设备'],
    [400, 'device reports readiness to read but returned no data (device disconnected or multiple access on port?)']]) {
    let calls = 0;
    const usb = createUsbMedia('tab1', async () => {
      calls++;
      return Response.json({error: message}, {status});
    });
    usb.setMode('robot');
    await assert.rejects(usb.microphone(undefined, () => assert.fail('unexpected chunk')), {message, status});
    assert.equal(calls, 1);
  }
  let calls = 0;
  const usb = createUsbMedia('tab1', async () => {
    calls++;
    return new Response(micPcm());
  });
  usb.setMode('robot');
  await assert.rejects(usb.microphone(undefined, () => { throw new Error('consumer failed'); }), /consumer failed/);
  assert.equal(calls, 1);
});

function tone(length, frequency, amplitude, dc = 1335) {
  return Array.from({length}, (_, i) => Math.round(dc + amplitude * Math.sin(2 * Math.PI * frequency * i / 16000)));
}
function dbFs(samples) {
  const rms = Math.sqrt(samples.reduce((sum, n) => sum + n * n, 0) / samples.length) / 32768;
  return 20 * Math.log10(Math.max(rms, 1e-12));
}

test('usb mic stream high-pass removes drift across chunks, raises speech and soft-limits peaks', () => {
  const block = 1600;
  assert.throws(() => usbMicStream()(new Uint8Array(1)), /有效/);
  assert.deepEqual(readPcm(usbMicStream()(encodePcm16([1335, 1335, 1335, 1335]))), [0, 0, 0, 0]);

  const voice = tone(block * 2, 1000, Math.round(63 * Math.SQRT2));
  const whole = readPcm(usbMicStream()(encodePcm16(voice)));
  const stream = usbMicStream();
  const split = readPcm(stream(encodePcm16(voice.slice(0, block)))).concat(
    readPcm(stream(encodePcm16(voice.slice(block)))));
  assert.deepEqual(split, whole);
  const voiceDb = dbFs(whole.slice(block));
  assert.ok(voiceDb > -18 && voiceDb < -8, voiceDb);

  const driftDb = dbFs(readPcm(usbMicStream()(encodePcm16(tone(block * 2, 5, 800)))).slice(block));
  const sameAmpDb = dbFs(readPcm(usbMicStream()(encodePcm16(tone(block * 2, 1000, 800)))).slice(block));
  assert.ok(driftDb < sameAmpDb - 20, [driftDb, sameAmpDb]);

  const quietDb = dbFs(readPcm(usbMicStream()(encodePcm16(tone(block, 300, 12)))).slice(200));
  assert.ok(quietDb < -30, quietDb);

  const ramp = Array.from({length: block * 2}, (_, i) => 1335 + Math.round(i * 0.5));
  const joined = usbMicStream();
  const left = readPcm(joined(encodePcm16(ramp.slice(0, block))));
  const right = readPcm(joined(encodePcm16(ramp.slice(block))));
  assert.deepEqual(left.concat(right), readPcm(usbMicStream()(encodePcm16(ramp))));
  const seam = Math.abs(left.at(-1) - right[0]);
  const meanOf = samples => samples.reduce((sum, n) => sum + n, 0) / samples.length;
  const meanStep = Math.abs(12 * (ramp[block - 1] - meanOf(ramp.slice(0, block)))
    - 12 * (ramp[block] - meanOf(ramp.slice(block))));
  assert.ok(seam * 10 < meanStep, [seam, meanStep]);

  const limited = readPcm(usbMicStream()(encodePcm16(tone(block, 1000, 600))));
  const peak = Math.max(...limited.map(n => Math.abs(n)));
  assert.ok(peak > 22000 && peak < 32767, peak);
  assert.ok(limited.every(n => n >= -32768 && n <= 32767));
});

function acRms(samples) {
  const mean = samples.reduce((sum, n) => sum + n, 0) / samples.length;
  return Math.sqrt(samples.reduce((sum, n) => sum + (n - mean) ** 2, 0) / samples.length);
}
function sampleRms(samples) {
  return Math.sqrt(samples.reduce((sum, n) => sum + n * n, 0) / samples.length);
}
// Same mapping as the hardware page level bar: -42 dBFS is empty, -12 dBFS is full.
function meterWidth(db) {
  return Math.max(0, Math.min(100, (db + 42) * 100 / 30));
}
function pdmNoise(length, rms, seed = 7, dc = 1335) {
  let state = seed >>> 0;
  const raw = new Float64Array(length);
  for (let i = 0; i < length; i++) {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    const u1 = (state + 0.5) / 4294967296;
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    const u2 = (state + 0.5) / 4294967296;
    raw[i] = Math.sqrt(-2 * Math.log(u1)) * Math.cos(2 * Math.PI * u2);
  }
  const mean = raw.reduce((sum, n) => sum + n, 0) / raw.length;
  let energy = 0;
  for (const n of raw) energy += (n - mean) ** 2;
  const scale = rms / Math.sqrt(energy / raw.length);
  return Array.from(raw, n => Math.round(dc + (n - mean) * scale));
}

test('usb mic stream keeps PDM floor under the VAD and opens for speech without clicks', () => {
  for (const level of [8, 12, 15, 20]) {
    const raw = pdmNoise(4800, level, 20 + level);
    assert.ok(Math.abs(acRms(raw) - level) < 0.6, acRms(raw));
    const out = readPcm(usbMicStream()(encodePcm16(raw))).slice(800);
    const rms = sampleRms(out);
    assert.ok(rms < 40, [level, rms]);
    assert.ok(meterWidth(dbFs(out)) < 5, [level, dbFs(out), meterWidth(dbFs(out))]);
  }

  for (const level of [60, 100]) {
    const out = readPcm(usbMicStream()(encodePcm16(tone(3200, 1000, level * Math.SQRT2)))).slice(800);
    const db = dbFs(out);
    assert.ok(db > -20 && db < -8, [level, db]);
    assert.ok(meterWidth(db) > 70, [level, meterWidth(db)]);
    assert.ok(Math.max(...out.map(n => Math.abs(n))) < 30000);
  }
  const loud = readPcm(usbMicStream()(encodePcm16(tone(3200, 1000, 150 * Math.SQRT2)))).slice(800);
  const loudDb = dbFs(loud);
  assert.ok(loudDb > -12 && loudDb < -6, loudDb);
  assert.ok(Math.max(...loud.map(n => Math.abs(n))) < 30000);

  const opened = readPcm(usbMicStream()(encodePcm16(tone(3200, 1000, 80 * Math.SQRT2))));
  assert.ok(dbFs(opened.slice(480, 960)) > -16, dbFs(opened.slice(480, 960)));

  const speech = tone(3200, 1000, 80 * Math.SQRT2);
  const halves = usbMicStream();
  const joined = readPcm(halves(encodePcm16(speech.slice(0, 1600)))).concat(
    readPcm(halves(encodePcm16(speech.slice(1600)))));
  assert.deepEqual(joined, readPcm(usbMicStream()(encodePcm16(speech))));
  const seam = Math.abs(joined[1599] - joined[1600]);
  const neighbor = Math.abs(joined[1590] - joined[1591]);
  assert.ok(seam < neighbor * 3 + 80, [seam, neighbor]);

  const floor = pdmNoise(3200, 12, 9);
  const noiseStream = usbMicStream();
  const noiseJoined = readPcm(noiseStream(encodePcm16(floor.slice(0, 1600)))).concat(
    readPcm(noiseStream(encodePcm16(floor.slice(1600)))));
  assert.deepEqual(noiseJoined, readPcm(usbMicStream()(encodePcm16(floor))));

  const rate = 16000;
  const phrase = tone(Math.round(0.16 * rate), 1000, 80 * Math.SQRT2)
    .concat(tone(Math.round(0.2 * rate), 1000, 30 * Math.SQRT2))
    .concat(pdmNoise(Math.round(0.7 * rate), 10, 11));
  const heard = readPcm(usbMicStream()(encodePcm16(phrase)));
  const tail = heard.slice(Math.round(0.18 * rate), Math.round(0.32 * rate));
  assert.ok(sampleRms(tail) > 1500, sampleRms(tail));
  const after = heard.slice(Math.round(0.7 * rate), Math.round(0.95 * rate));
  assert.ok(sampleRms(after) < 40, sampleRms(after));
});

test('camera does not retry a busy device or an explicit disconnect', async () => {
  for (const [status, message] of [[409, '正在课堂使用'], [400, '请先连接 USB 设备'],
    [400, 'device reports readiness to read but returned no data (device disconnected or multiple access on port?)']]) {
    let calls = 0;
    const usb = createUsbMedia('tab1', async () => {
      calls++;
      return Response.json({error: message}, {status});
    });
    usb.setMode('robot');
    await assert.rejects(usb.camera(undefined, () => assert.fail('unexpected frame')), {message, status});
    assert.equal(calls, 1);
  }
});

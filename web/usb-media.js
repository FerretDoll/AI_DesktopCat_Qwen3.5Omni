import {encodePcm16} from './media.js';

export const USB_AUDIO_RATE = 16000;
const PCM_BYTES_PER_MS = USB_AUDIO_RATE * 2 / 1000;
const PLAY_BYTES = 1280; // 40 ms per HTTP request, split again at the serial transport.
const CAMERA_MAX_FAILURES = 3;
const MIC_MAX_FAILURES = 3;
// One-pole high-pass. 110 Hz is the -3 dB point: block-mean removal leaves the
// 0–100 Hz wander and clicks at each 100 ms boundary.
const USB_MIC_POLE = Math.exp(-2 * Math.PI * 110 / USB_AUDIO_RATE);
// 96x after this high-pass (|H(1 kHz)| ≈ 0.97) puts AC RMS 63 near -15 dBFS.
// The gate keeps a quiet PDM floor (AC RMS 8–20) under sample RMS 40, below the
// local VAD at 105, and opens within a few tens of milliseconds for speech.
const USB_MIC_GAIN = 96;
const USB_MIC_KNEE = 22000;
const USB_MIC_CLOSED = 0.012;
const USB_MIC_HANG = Math.round(USB_AUDIO_RATE * 0.30);
const USB_MIC_ENV = 1 - Math.exp(-1 / (USB_AUDIO_RATE * 0.015));
const USB_MIC_ATTACK = 1 - Math.exp(-1 / (USB_AUDIO_RATE * 0.005));
const USB_MIC_RELEASE = 1 - Math.exp(-1 / (USB_AUDIO_RATE * 0.02));
const DUPLEX_SPEAKER_GAIN = .65;
const USB_LINK_LOST = /请先连接\s*USB|未连接\s*USB|USB 通信中断|(?:USB|设备|串口|机器人).{0,12}(?:未连接|已断开|被占用)|(?:device|port) (?:is )?(?:disconnected|not (?:connected|open))|port that is not open/i;
const pcmView = bytes => new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
const gain = volume => Math.max(0, Math.min(1, Number(volume) || 0));

function assertMicPcm(bytes) {
  if (!bytes.length || bytes.length % 2) throw new Error('未收到有效的机器人麦克风采样');
}

function shapeMicSample(sample) {
  const level = Math.abs(sample);
  if (level <= USB_MIC_KNEE) return sample;
  const span = 32767 - USB_MIC_KNEE;
  return Math.sign(sample) * (USB_MIC_KNEE + span * Math.tanh((level - USB_MIC_KNEE) / span));
}

export function conditionUsbMic(bytes) {
  assertMicPcm(bytes);
  const pcm = pcmView(bytes);
  const samples = Float64Array.from({length: bytes.length / 2}, (_, i) => pcm.getInt16(i * 2, true));
  const dc = samples.reduce((sum, n) => sum + n, 0) / samples.length;
  return encodePcm16(samples.map(n => 12 * (n - dc)));
}

function micGateTarget(rms, noise) {
  // Absolute edges: raw AC RMS 8–20 stays shut, speech from about RMS 35 opens.
  // The tracked floor only moves that edge inside the same safe band.
  const closeAt = Math.min(24, Math.max(18, noise * 1.5));
  const openAt = Math.min(40, Math.max(33, closeAt + 9));
  if (rms <= closeAt) return USB_MIC_CLOSED;
  if (rms >= openAt) return 1;
  const t = (rms - closeAt) / (openAt - closeAt);
  const s = t * t * (3 - 2 * t);
  return USB_MIC_CLOSED + (1 - USB_MIC_CLOSED) * s;
}

// Match the speaker waveform to the unamplified PDM audio. USB delivery
// timing and speaker DMA do not share a timestamp, so search over the recent
// output. If the waveforms do not agree, leave the microphone alone.
function subtractPlayback(samples, reference) {
  const last = reference.length - samples.length;
  if (samples.length < 320 || last < 0) return;
  const speech = samples.map((value, i) => value - (samples[i - 3] ?? value));
  const playback = reference.map((value, i) => value - (reference[i - 3] ?? value));
  let micEnergy = 0;
  for (let i = 12; i < speech.length; i += 12) micEnergy += speech[i] ** 2;
  if (!micEnergy) return;
  let delay = 0, score = 0;
  function match(offset) {
    let power = 0, cross = 0;
    for (let i = 12; i < speech.length; i += 12) {
      const sample = playback[offset + i];
      power += sample * sample;
      cross += sample * speech[i];
    }
    const coherence = cross * cross / Math.max(1, power * micEnergy);
    if (power > 64 * 64 && coherence > score) {
      score = coherence;
      delay = offset;
    }
  }
  for (let offset = 0; offset <= last; offset += 4) match(offset);
  const coarse = delay;
  for (let offset = Math.max(0, coarse - 3); offset <= Math.min(last, coarse + 3); offset++) match(offset);
  if (score < .18) return;

  // A few nearby taps cover the direct sound and its short reflections.
  for (let tap = 0; tap < 5; tap++) {
    let bestGain = 0, bestEnergy = 0, bestOffset = delay;
    for (let offset = Math.max(0, delay - 32); offset <= Math.min(last, delay + 32); offset++) {
      let power = 0, cross = 0;
      for (let i = 0; i < samples.length; i += 2) {
        const sample = reference[offset + i];
        power += sample * sample;
        cross += sample * samples[i];
      }
      const energy = cross * cross / Math.max(1, power);
      if (energy > bestEnergy) {
        bestEnergy = energy;
        bestGain = cross / Math.max(1, power);
        bestOffset = offset;
      }
    }
    if (bestEnergy < samples.length * 9) break;
    const gain = Math.max(-2, Math.min(2, bestGain)) * .92;
    for (let i = 0; i < samples.length; i++) samples[i] -= gain * reference[bestOffset + i];
  }
}

// Stateful conditioner for a live MIC stream. The one-shot function above stays
// a per-block mean so existing single-block checks keep their 12x vectors.
export function usbMicStream(onInputLevel) {
  const state = {
    primed: false, x1: 0, y1: 0, env: 0, noise: 16,
    gate: USB_MIC_CLOSED, hang: 0,
  };
  return (bytes, reference = null) => {
    assertMicPcm(bytes);
    const pcm = pcmView(bytes);
    const out = new Float64Array(bytes.length / 2);
    for (let i = 0; i < out.length; i++) {
      const x = pcm.getInt16(i * 2, true);
      if (!state.primed) {
        state.primed = true;
        state.x1 = x;
        state.y1 = 0;
        continue;
      }
      state.y1 = USB_MIC_POLE * (state.y1 + x - state.x1);
      state.x1 = x;
      out[i] = state.y1;
    }
    if (reference) subtractPlayback(out, reference);
    if (onInputLevel) {
      const rms = Math.sqrt(out.reduce((sum, sample) => sum + sample * sample, 0) / out.length);
      // Report acoustic input before the fixed gain and limiter used by ASR.
      onInputLevel(Math.max(0, Math.min(1, (rms - 42) / 175)) ** 1.3);
    }
    for (let i = 0; i < out.length; i++) {
      const sample = out[i];
      state.env += (sample * sample - state.env) * USB_MIC_ENV;
      const rms = Math.sqrt(state.env);
      if (rms < 30) {
        const follow = rms < state.noise ? 0.0015 : 0.0002;
        state.noise = Math.min(22, Math.max(6, state.noise + (rms - state.noise) * follow));
      }
      const target = micGateTarget(rms, state.noise);
      if (target > 0.9) state.hang = USB_MIC_HANG;
      if (target > state.gate) state.gate += (target - state.gate) * USB_MIC_ATTACK;
      else if (state.hang > 0) state.hang -= 1;
      else state.gate += (target - state.gate) * USB_MIC_RELEASE;
      out[i] = shapeMicSample(USB_MIC_GAIN * state.gate * sample);
    }
    return encodePcm16(out);
  };
}

export function pcmRms(bytes) {
  const pcm = pcmView(bytes);
  let energy = 0;
  for (let i = 0; i < bytes.length; i += 2) energy += (pcm.getInt16(i, true) / 32768) ** 2;
  return bytes.length ? Math.sqrt(energy / (bytes.length / 2)) : 0;
}

export function resampleMono16(channels, rate) {
  const length = channels[0].length;
  const step = rate / USB_AUDIO_RATE;
  const mono = i => channels.reduce((sum, ch) => sum + ch[i], 0) / channels.length;
  const result = new Float64Array(Math.floor(length / step));
  for (let i = 0; i < result.length; i++) {
    const from = i * step;
    if (step < 1) {
      const left = Math.floor(from), blend = from - left;
      result[i] = mono(left) * (1 - blend) + mono(Math.min(length - 1, left + 1)) * blend;
    } else {
      const to = Math.min(length, (i + 1) * step);
      for (let j = Math.floor(from); j < to; j++) {
        result[i] += mono(j) * (Math.min(j + 1, to) - Math.max(j, from)) / step;
      }
    }
  }
  return encodePcm16(result);
}

export function realtimeUsbPcm(bytes) {
  const pcm = pcmView(bytes);
  const samples = Float64Array.from({length: bytes.length / 2}, (_, i) => pcm.getInt16(i * 2, true));
  return resampleMono16([samples], 24000);
}

export async function decodeUsbAudio(buffer) {
  // Decode and resample without opening a system audio output.
  const Offline = globalThis.OfflineAudioContext || globalThis.webkitOfflineAudioContext;
  const clip = await new Offline(1, 1, USB_AUDIO_RATE).decodeAudioData(buffer);
  const channels = Array.from({length: clip.numberOfChannels},
    (_, i) => Float64Array.from(clip.getChannelData(i), n => n * 32768));
  return resampleMono16(channels, clip.sampleRate);
}

export function scaleUsbPcm(bytes, volume) {
  const level = gain(volume);
  if (level === 1) return bytes;
  const pcm = pcmView(bytes);
  return encodePcm16(Float64Array.from({length: bytes.length / 2},
    (_, i) => Math.round(level * pcm.getInt16(i * 2, true))));
}

export function usbToneVolume(volume) {
  const level = gain(volume);
  return level ? Math.max(1, Math.round(level * 50)) : 0;
}

export function usbAmbientPcm(kind) {
  const samples = new Float64Array(2 * USB_AUDIO_RATE);
  let low = 0, slow = 0;
  for (let i = 0; i < samples.length; i++) {
    low += (2 * Math.random() - 1 - low) * (kind === 'rain' ? .3 : .12);
    slow += (low - slow) * .035;
    const envelope = Math.min(1, i / 192, (samples.length - 1 - i) / 192);
    samples[i] = (kind === 'rain' ? (low - slow) * 4400 : slow * 9000) * envelope;
  }
  return encodePcm16(samples);
}

function wait(ms, signal) {
  signal.throwIfAborted();
  if (ms <= 0) return;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', stop);
      resolve();
    }, ms);
    function stop() { clearTimeout(timer); reject(signal.reason); }
    signal.addEventListener('abort', stop, {once: true});
  });
}

// Wait for a local media gate without occupying the serial link.
function waitGate(gate, signal) {
  signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    const stop = () => reject(signal.reason);
    signal.addEventListener('abort', stop, {once: true});
    gate.then(() => {
      signal.removeEventListener('abort', stop);
      resolve();
    });
  });
}

export function createUsbMedia(tabId, fetchMedia = (...args) => fetch(...args)) {
  let mode = 'laptop', route = new AbortController(), buffered = false, fullDuplex = false;
  let microphones = 0, speakers = 0, micWire, speakerGate, openSpeakerGate;
  let cameraGate;
  let outputRoute = new AbortController(), playbackEpoch = 0, stopPending;
  let reference = [], outputUntil = 0;
  let discardBufferedMic = false;
  function mediaSignal(signal) {
    if (mode !== 'robot') throw new Error('机器人 USB 媒体不可用');
    return signal ? AbortSignal.any([signal, route.signal]) : route.signal;
  }
  function outputSignal(signal) {
    return AbortSignal.any([mediaSignal(signal), outputRoute.signal]);
  }
  function outputVolume(volume) {
    return gain(volume()) * (fullDuplex && microphones ? DUPLEX_SPEAKER_GAIN : 1);
  }
  async function request(url, body, type, {signal, epoch, speech} = {}) {
    const headers = {'Content-Type': type, 'X-USB-Tab': tabId};
    if (epoch !== undefined) headers['X-USB-Playback-Epoch'] = String(epoch);
    if (speech) headers['X-USB-Speech'] = '1';
    const response = await fetchMedia(url, {
      method: 'POST', headers, body, signal,
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw Object.assign(new Error(data.error || `机器人媒体请求失败（HTTP ${response.status}）`),
        {status: response.status});
    }
    return response;
  }
  function command(fields, signal, epoch) {
    return request('/api/command', JSON.stringify({...fields, tab_id: tabId}), 'application/json', {signal, epoch});
  }
  function recordOutput(chunk, sentAt) {
    const now = performance.now();
    reference = reference.filter(part => part.end >= now - 500);
    const start = outputUntil > sentAt ? outputUntil : sentAt + (buffered ? 80 : 0);
    outputUntil = start + chunk.length / PCM_BYTES_PER_MS;
    reference.push({start, end: outputUntil, rms: pcmRms(chunk), pcm: chunk});
  }
  function playbackWaveform(sampleCount) {
    const now = performance.now(), from = now - (sampleCount / USB_AUDIO_RATE * 1000 + 260);
    const until = now + 60;
    const parts = reference.filter(part => part.end > from && part.start < until && part.rms > .002);
    if (!parts.length) return null;
    const samples = new Float64Array(Math.round((until - from) * USB_AUDIO_RATE / 1000));
    for (const part of parts) {
      const offset = Math.round((part.start - from) * USB_AUDIO_RATE / 1000);
      const pcm = pcmView(part.pcm);
      for (let i = Math.max(0, -offset); i < Math.min(part.pcm.length / 2, samples.length - offset); i++)
        samples[offset + i] = pcm.getInt16(i * 2, true);
    }
    // Match the high-pass applied to incoming PDM before estimating coupling.
    let previous = 0, anchor = 0;
    for (let i = 0; i < samples.length; i++) {
      const value = samples[i];
      samples[i] = previous = USB_MIC_POLE * (previous + value - anchor);
      anchor = value;
    }
    return samples;
  }
  function playbackReference() {
    const now = performance.now();
    // MIC replies contain the prior 100 ms and USB TX has a jitter reserve.
    // Take the peak over the possible overlap, not over the whole AI response.
    return reference.reduce((peak, part) => part.start <= now + 120 && part.end >= now - 160
      ? Math.max(peak, part.rms) : peak, 0);
  }
  function stopOutput() {
    outputRoute.abort();
    outputRoute = new AbortController();
    reference = [];
    outputUntil = 0;
    if (mode !== 'robot') return Promise.resolve();
    const stop = command({action: 'STOPAUDIO', playback_epoch: ++playbackEpoch});
    const pending = stopPending = stop.catch(() => {});
    pending.then(() => { if (stopPending === pending) stopPending = null; });
    return stop;
  }
  function holdOutput() {
    if (!speakers++) speakerGate = new Promise(resolve => { openSpeakerGate = resolve; });
    let held = true;
    return () => {
      if (!held) return;
      held = false;
      if (!--speakers) {
        openSpeakerGate();
        speakerGate = null;
      }
    };
  }
  async function speaker(signal, perform) {
    const release = holdOutput();
    try {
      if (!fullDuplex && micWire) await waitGate(micWire, signal);
      signal.throwIfAborted();
      return await perform();
    } finally { release(); }
  }
  async function drainOutput(signal) {
    if (!buffered) return;
    signal = outputSignal(signal);
    signal.throwIfAborted();
    await command({action: 'DRAIN', playback_epoch: playbackEpoch}, signal);
    signal.throwIfAborted();
  }
  return {
    get tabId() { return tabId; },
    get mode() { return mode; },
    get playing() { return speakers > 0; },
    holdOutput, drainOutput, stopOutput, playbackReference,
    get buffered() { return buffered; },
    get fullDuplex() { return fullDuplex; },
    setMode(next, supportsBuffering = false, supportsFullDuplex = false) {
      buffered = next === 'robot' && supportsBuffering;
      fullDuplex = next === 'robot' && supportsFullDuplex;
      if (mode === next) return false;
      mode = next;
      route.abort();
      route = new AbortController();
      reference = [];
      outputUntil = 0;
      stopPending = null;
      discardBufferedMic = false;
      return true;
    },
    pauseCamera() {
      let resume;
      const gate = cameraGate = new Promise(resolve => { resume = resolve; });
      return () => {
        if (cameraGate === gate) cameraGate = null;
        resume();
      };
    },
    async camera(signal, onFrame) {
      signal = mediaSignal(signal);
      let failures = 0, hasGoodFrame = false;
      while (!signal.aborted) {
        while (cameraGate) await waitGate(cameraGate, signal);
        signal.throwIfAborted();
        const start = performance.now();
        let showing = false;
        try {
          const blob = await (await command({action: 'CAMERA'})).blob();
          signal.throwIfAborted();
          if (!blob.size || blob.type !== 'image/jpeg') throw new Error('未收到有效的机器人摄像头画面');
          showing = true;
          await onFrame(blob);
          hasGoodFrame = true;
          failures = 0;
        } catch (err) {
          signal.throwIfAborted();
          if (hasGoodFrame && err.name === 'EncodingError') {
            await wait(125, signal); // Keep the displayed frame even through a burst of corrupt JPEGs.
            continue;
          }
          if ((showing && err.name !== 'EncodingError') || err.status === 409 || USB_LINK_LOST.test(err.message) ||
              ++failures >= CAMERA_MAX_FAILURES) throw err;
          await wait(failures * 100, signal);
          continue;
        }
        const frameInterval = buffered && !microphones ? 125 : 220;
        await wait(frameInterval - (performance.now() - start), signal);
      }
    },
    async microphone(signal, onChunk, {standby = false} = {}) {
      signal = mediaSignal(signal);
      if (!standby) microphones++;
      let inputLevel = 0;
      const condition = usbMicStream(level => { inputLevel = level; });
      let failures = 0;
      try {
        while (!signal.aborted) {
          let start, bytes, delivered = false;
          try {
            while ((!fullDuplex && speakers) || micWire)
              await waitGate((!fullDuplex && speakerGate) || micWire, signal);
            signal.throwIfAborted();
            start = performance.now();
            const capture = command({action: 'MIC'}).then(async response => new Uint8Array(await response.arrayBuffer()));
            const pending = micWire = capture.catch(() => {});
            try { bytes = await capture; }
            finally { if (micWire === pending) micWire = null; }
            signal.throwIfAborted();
            if (!bytes.length || bytes.length % 2) throw new Error('未收到有效的机器人麦克风采样');
            if (fullDuplex || !speakers) {
              // Legacy firmware leaves prior audio in PDM DMA. New firmware clears it on the pin switch.
              if (!buffered && discardBufferedMic) discardBufferedMic = false;
              else {
                delivered = true;
                onChunk(condition(bytes, fullDuplex ? playbackWaveform(bytes.length / 2) : null), inputLevel);
              }
            }
            failures = 0;
          } catch (err) {
            signal.throwIfAborted();
            // A delivered chunk belongs to the caller. 409 and a dead link are
            // not transient serial errors, so they must not keep the mic looping.
            if (delivered || err.status === 409 || USB_LINK_LOST.test(err.message || '') ||
                ++failures >= MIC_MAX_FAILURES) throw err;
            await wait(failures * 100, signal);
            continue;
          }
          signal.throwIfAborted();
          if (!buffered) await wait(bytes.length / PCM_BYTES_PER_MS - (performance.now() - start), signal);
        }
      } finally { if (!standby) microphones--; }
    },
    async play(pcm, volume, signal, {ambient = false, streaming = false} = {}) {
      signal = outputSignal(signal);
      const epoch = playbackEpoch;
      const stream = async () => {
        if (stopPending) await waitGate(stopPending, signal);
        let sent = false;
        for (let i = 0; i < pcm.length; i += PLAY_BYTES) {
          if (ambient) {
            while (microphones || speakers) await wait(35, signal);
          }
          signal.throwIfAborted();
          const chunk = pcm.subarray(i, i + PLAY_BYTES);
          const start = performance.now();
          const level = outputVolume(volume);
          if (level) {
            discardBufferedMic = true;
            const scaled = scaleUsbPcm(chunk, level);
            if (!ambient) recordOutput(scaled, start);
            await request('/api/play', scaled, 'application/octet-stream', {signal, epoch, speech: !ambient});
            sent = true;
          }
          if (!buffered || ambient || !level) {
            await wait(chunk.length / PCM_BYTES_PER_MS - (performance.now() - start), signal);
          }
        }
        if (sent && !streaming && !ambient) await drainOutput(signal);
        return sent;
      };
      return ambient ? stream() : speaker(signal, stream);
    },
    async tone(frequency, volume) {
      const signal = outputSignal();
      return speaker(signal, async () => {
        if (stopPending) await waitGate(stopPending, signal);
        const level = usbToneVolume(outputVolume(volume));
        if (!level) return false;
        const start = performance.now();
        discardBufferedMic = true;
        const response = await command({action: 'TONE', frequency: Math.round(frequency), volume: level},
          signal, playbackEpoch);
        if (!(await response.json()).confirmed) throw new Error('未收到扬声器播放确认');
        if (buffered) await drainOutput(signal);
        else await wait(300 - (performance.now() - start), signal);
        return true;
      });
    },
  };
}

export function usbCameraPreview(video, image) {
  let url, revision = 0;
  return {
    async show(blob) {
      const token = ++revision;
      const next = URL.createObjectURL(blob);
      try {
        if (typeof Image === 'function') {
          const candidate = new Image();
          candidate.src = next;
          await candidate.decode();
        }
        if (token !== revision) return;
        image.src = next;
        video.hidden = true;
        image.hidden = false;
        if (url) URL.revokeObjectURL(url);
        url = next;
      } finally {
        if (next !== url) URL.revokeObjectURL(next);
      }
    },
    clear() {
      revision++;
      if (url) URL.revokeObjectURL(url);
      url = null;
      image.removeAttribute('src');
      image.hidden = true;
      video.hidden = false;
    },
  };
}

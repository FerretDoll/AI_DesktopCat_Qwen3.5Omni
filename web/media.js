export const COLORS = ['红色', '蓝色', '黄色', '绿色'];
const PCM_RATE = 16000;
const PCM_MAX_SAMPLES = PCM_RATE * 8;

export function pcmOk(byteLength) {
  return byteLength >= 1600 && byteLength <= 256000 && byteLength % 2 === 0;
}

export function pcmMeterLevel(input) {
  if (!input) return 0;
  let samples = null;
  if (input instanceof Int16Array) {
    samples = input;
  } else if (input instanceof Uint8Array || ArrayBuffer.isView(input)) {
    const view = new DataView(input.buffer, input.byteOffset, input.byteLength);
    const count = Math.floor(input.byteLength / 2);
    if (!count) return 0;
    const stride = Math.max(1, Math.floor(count / 256));
    let mean = 0;
    let n = 0;
    for (let i = 0; i < count; i += stride) {
      mean += view.getInt16(i * 2, true);
      n += 1;
    }
    mean /= Math.max(1, n);
    let sq = 0;
    for (let i = 0; i < count; i += stride) {
      const d = view.getInt16(i * 2, true) - mean;
      sq += d * d;
    }
    const rms = (sq === 0 && Math.abs(mean) > 0)
      ? Math.abs(mean) / 32768
      : Math.sqrt(sq / Math.max(1, n)) / 32768;
    const db = 20 * Math.log10(Math.max(rms, 1e-5));
    return Math.pow(Math.max(0, Math.min(1, (db + 54) / 48)), 1.15);
  }
  if (!samples?.length) return 0;
  const stride = Math.max(1, Math.floor(samples.length / 256));
  let mean = 0;
  let n = 0;
  for (let i = 0; i < samples.length; i += stride) {
    mean += samples[i];
    n += 1;
  }
  mean /= Math.max(1, n);
  let sq = 0;
  for (let i = 0; i < samples.length; i += stride) {
    const d = samples[i] - mean;
    sq += d * d;
  }
  const rms = (sq === 0 && Math.abs(mean) > 0)
    ? Math.abs(mean) / 32768
    : Math.sqrt(sq / Math.max(1, n)) / 32768;
  const db = 20 * Math.log10(Math.max(rms, 1e-5));
  return Math.pow(Math.max(0, Math.min(1, (db + 54) / 48)), 1.15);
}

export function pcm16Wav(bytes) {
  const buffer = new ArrayBuffer(44 + bytes.length);
  const view = new DataView(buffer);
  const write = (at, value) => {
    for (let index = 0; index < value.length; index += 1) view.setUint8(at + index, value.charCodeAt(index));
  };
  write(0, 'RIFF');
  view.setUint32(4, 36 + bytes.length, true);
  write(8, 'WAVEfmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, 16000, true);
  view.setUint32(28, 32000, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  write(36, 'data');
  view.setUint32(40, bytes.length, true);
  new Uint8Array(buffer, 44).set(bytes);
  return new Blob([buffer], {type: 'audio/wav'});
}

export function encodePcm16(samples) {
  const view = new DataView(new ArrayBuffer(samples.length * 2));
  for (let index = 0; index < samples.length; index += 1) {
    let value = samples[index] | 0;
    if (value > 32767) value = 32767;
    if (value < -32768) value = -32768;
    view.setInt16(index * 2, value, true);
  }
  return new Uint8Array(view.buffer);
}

export function toBase64(bytes) {
  if (typeof btoa !== 'function') return Buffer.from(bytes).toString('base64');
  let text = '';
  for (let index = 0; index < bytes.length; index += 1024) {
    text += String.fromCharCode.apply(null, bytes.subarray(index, index + 1024));
  }
  return btoa(text);
}

export function permissionKind(error) {
  const name = error?.name || '';
  if (name === 'NotAllowedError' || name === 'PermissionDeniedError') return 'denied';
  if (name === 'NotFoundError' || name === 'OverconstrainedError') return 'missing';
  return 'failed';
}

export function colorFromRgb(red, green, blue) {
  const max = Math.max(red, green, blue);
  const min = Math.min(red, green, blue);
  const span = max - min;
  if (max === 0 || span / max < 0.34 || max / 255 < 0.19) return '';
  let hue = 0;
  if (max === red) hue = ((green - blue) / span) % 6;
  else if (max === green) hue = (blue - red) / span + 2;
  else hue = (red - green) / span + 4;
  hue *= 60;
  if (hue < 0) hue += 360;
  if (hue < 18 || hue >= 340) return '红色';
  if (hue >= 38 && hue <= 70) return '黄色';
  if (hue >= 75 && hue <= 165) return '绿色';
  if (hue >= 193 && hue <= 255) return '蓝色';
  return '';
}

export function dominantColor(pixels) {
  const votes = {红色: 0, 蓝色: 0, 黄色: 0, 绿色: 0};
  const total = pixels.length / 4;
  for (let index = 0; index < pixels.length; index += 4) {
    const name = colorFromRgb(pixels[index], pixels[index + 1], pixels[index + 2]);
    if (name) votes[name] += 1;
  }
  let best = '';
  let count = 0;
  for (const name of COLORS) {
    if (votes[name] > count) {
      best = name;
      count = votes[name];
    }
  }
  return best && count >= total * 0.52 ? best : '';
}

function centerBox(width, height) {
  const x = Math.round(width * 0.35);
  const y = Math.round(height * 0.35);
  return {x, y, width: Math.max(1, Math.round(width * 0.65) - x), height: Math.max(1, Math.round(height * 0.65) - y)};
}

function canvasBlob(canvas, quality) {
  return new Promise((resolve) => {
    if (canvas.toBlob) canvas.toBlob((blob) => resolve(blob), 'image/jpeg', quality);
    else {
      const binary = atob(canvas.toDataURL('image/jpeg', quality).split(',')[1]);
      const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0));
      resolve(new Blob([bytes], {type: 'image/jpeg'}));
    }
  });
}

export function captureCameraImage(video) {
  if (!video?.videoWidth || !video.videoHeight) throw new Error('画面还没准备好');
  const scale = Math.min(1, 640 / video.videoWidth);
  const width = Math.max(2, Math.round(video.videoWidth * scale));
  const height = Math.max(2, Math.round(video.videoHeight * scale));
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext('2d', {willReadFrequently: true});
  context.drawImage(video, 0, 0, width, height);
  return canvas;
}

export async function cameraJpeg(canvas, maxBytes = 256 * 1024) {
  let quality = 0.82;
  let blob = await canvasBlob(canvas, quality);
  while (blob && blob.size > maxBytes && quality > 0.46) {
    quality -= 0.12;
    blob = await canvasBlob(canvas, quality);
  }
  if (!blob || blob.size > maxBytes) throw new Error('画面太大，请靠近一点再拍');
  return blob;
}

export async function captureFrame(video) {
  const canvas = captureCameraImage(video);
  const box = centerBox(canvas.width, canvas.height);
  const context = canvas.getContext('2d');
  const color = dominantColor(context.getImageData(box.x, box.y, box.width, box.height).data);
  const blob = await cameraJpeg(canvas);
  return {b64: toBase64(new Uint8Array(await blob.arrayBuffer())), color, url: URL.createObjectURL(blob)};
}

async function cameraStream(preferred) {
  const attempts = preferred ? [{video: preferred, audio: false}, {video: true, audio: false}] : [
    {video: {facingMode: 'environment', width: {ideal: 960}, height: {ideal: 720}}, audio: false},
    {video: {facingMode: 'user', width: {ideal: 960}, height: {ideal: 720}}, audio: false},
    {video: true, audio: false},
  ];
  let last;
  for (const constraints of attempts) {
    try {
      return await navigator.mediaDevices.getUserMedia(constraints);
    } catch (error) {
      last = error;
      if (permissionKind(error) === 'denied') throw error;
    }
  }
  throw last || new Error('没有打开摄像头');
}

export class Player {
  constructor(onChange) {
    this.onChange = onChange;
    this.token = 0;
    this.queue = [];
    this.current = null;
    this.playing = false;
    this.blocked = false;
  }

  stop() {
    this.token += 1;
    this.queue = [];
    this.blocked = false;
    this.#halt();
  }

  replace(url) {
    this.blocked = false;
    this.queue = [];
    this.#halt();
    this.enqueue(url);
  }

  enqueue(url) {
    this.queue.push({url, token: this.token});
    if (!this.current && !this.blocked) this.#pump();
  }

  resume() {
    if (!this.blocked) return;
    this.blocked = false;
    this.#pump();
  }

  #halt() {
    const audio = this.current;
    this.current = null;
    if (audio) {
      audio.onended = null;
      audio.onerror = null;
      audio.pause();
      audio.src = '';
    }
    if (this.playing) {
      this.playing = false;
      this.onChange({playing: false});
    }
  }

  #pump() {
    const item = this.queue.shift();
    if (!item) return;
    if (item.token !== this.token) return this.#pump();
    const audio = new Audio(item.url);
    audio.preload = 'auto';
    this.current = audio;
    let failed = false;
    const finish = (kind) => {
      if (this.current !== audio) return;
      this.current = null;
      this.playing = false;
      this.onChange(kind === 'error' ? {playing: false, missing: true} : {playing: false});
      this.#pump();
    };
    audio.onended = () => finish('end');
    audio.onerror = () => {
      failed = true;
      finish('error');
    };
    audio.play().then(() => {
      if (this.current !== audio) return;
      this.playing = true;
      this.onChange({playing: true});
    }).catch((error) => {
      if (failed || this.current !== audio) return;
      if (error?.name === 'NotAllowedError') {
        this.queue.unshift(item);
        this.current = null;
        this.blocked = true;
        this.playing = false;
        this.onChange({playing: false, blocked: true});
        return;
      }
      finish('error');
    });
  }
}

// The worklet delivers 100 ms blocks. Keep the onset while waiting for a
// second voiced block, then separate utterances without closing the mic.
export class SpeechTurns {
  constructor(onSpeech, onTurn) {
    this.onSpeech = onSpeech;
    this.onTurn = onTurn;
    this.reset();
  }

  reset() {
    this.blocks = [];
    this.size = this.voiced = this.quiet = 0;
    this.speaking = false;
  }

  push(block) {
    let squares = 0;
    for (let i = 0; i < block.length; i += 8) squares += block[i] ** 2;
    const voice = Math.sqrt(squares / Math.ceil(block.length / 8)) >= 320;
    this.blocks.push(block);
    this.size += block.length;
    if (!this.speaking) {
      this.voiced = voice ? this.voiced + block.length : 0;
      while (this.blocks.length > 1 && this.size - this.blocks[0].length >= PCM_RATE * .4) {
        this.size -= this.blocks.shift().length;
      }
      if (this.voiced < PCM_RATE * .16) return;
      this.speaking = true;
      this.onSpeech();
    }
    this.quiet = voice ? 0 : this.quiet + block.length;
    if (this.quiet < PCM_RATE * .65 && this.size < PCM_MAX_SAMPLES) return;
    const pcm = new Int16Array(Math.min(this.size, PCM_MAX_SAMPLES));
    let at = 0;
    for (const chunk of this.blocks) {
      const part = chunk.subarray(0, pcm.length - at);
      pcm.set(part, at);
      at += part.length;
    }
    this.reset();
    this.onTurn(encodePcm16(pcm));
  }
}

export class Booth {
  constructor(onLevel) {
    this.onLevel = onLevel;
    this.videoStream = null;
    this.micStream = null;
    this.context = null;
    this.node = null;
    this.mute = null;
    this.recording = false;
    this.chunks = [];
    this.samples = 0;
    this.token = 0;
    this.cameraRequest = 0;
  }

  get liveCamera() {
    return !!this.videoStream;
  }

  async openCamera(preferred) {
    this.closeCamera();
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('需要用本机地址打开');
    const request = this.cameraRequest;
    const stream = await cameraStream(preferred);
    if (request !== this.cameraRequest) {
      stream.getTracks().forEach(track => track.stop());
      return null;
    }
    this.videoStream = stream;
    return stream;
  }

  closeCamera() {
    this.cameraRequest++;
    this.videoStream?.getTracks().forEach((track) => track.stop());
    this.videoStream = null;
  }

  async startMic(onLimit, dialogue = null, sampleLimit = PCM_MAX_SAMPLES) {
    this.stopMic();
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('需要用本机地址打开');
    const request = this.token;
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true},
      video: false,
    });
    if (request !== this.token) {
      stream.getTracks().forEach(track => track.stop());
      return;
    }
    this.micStream = stream;
    this.context = new AudioContext();
    try {
      await this.context.audioWorklet.addModule(new URL('./pcm-worklet.js', import.meta.url));
      if (request !== this.token) return;
      if (this.context.state === 'suspended') await this.context.resume();
      if (request !== this.token) return;
    } catch (error) {
      if (request !== this.token) return;
      this.abandonMic();
      throw error;
    }
    const source = this.context.createMediaStreamSource(this.micStream);
    this.node = new AudioWorkletNode(this.context, 'pcm-16k', {numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1});
    this.mute = this.context.createGain();
    this.mute.gain.value = 0;
    source.connect(this.node);
    this.node.connect(this.mute);
    this.mute.connect(this.context.destination);
    this.sampleLimit = sampleLimit;
    this.recording = true;
    const token = this.token;
    this.node.port.onmessage = (event) => {
      if (!this.recording || token !== this.token) return;
      const piece = event.data instanceof ArrayBuffer ? new Int16Array(event.data) : new Int16Array(event.data);
      if (dialogue) {
        dialogue.push(piece);
        return;
      }
      this.pushMicPcm(piece, onLimit);
    };
  }

  startPcm(sampleLimit = PCM_MAX_SAMPLES) {
    this.abandonMic();
    this.sampleLimit = sampleLimit;
    this.recording = true;
  }

  pushMicPcm(piece, onLimit) {
    if (!this.recording) return;
    const take = piece.subarray(0, this.sampleLimit - this.samples);
    if (!take.length) return;
    this.chunks.push(take);
    this.samples += take.length;
    this.onLevel?.(pcmMeterLevel(take));
    if (this.samples === this.sampleLimit) onLimit?.(this.finishMic());
  }

  stopMic() {
    return this.finishMic();
  }

  abandonMic() {
    this.recording = false;
    this.token += 1;
    this.node?.disconnect();
    this.mute?.disconnect();
    this.node = null;
    this.mute = null;
    this.micStream?.getTracks().forEach((track) => track.stop());
    this.micStream = null;
    const context = this.context;
    this.context = null;
    context?.close().catch(() => {});
    this.chunks = [];
    this.samples = 0;
    this.onLevel?.(0);
  }

  finishMic() {
    if (!this.recording && !this.chunks.length) {
      this.abandonMic();
      return null;
    }
    this.recording = false;
    this.token += 1;
    this.node?.port && (this.node.port.onmessage = null);
    this.node?.disconnect();
    this.mute?.disconnect();
    this.node = null;
    this.mute = null;
    this.micStream?.getTracks().forEach((track) => track.stop());
    this.micStream = null;
    const context = this.context;
    this.context = null;
    context?.close().catch(() => {});
    const total = this.chunks.reduce((sum, chunk) => sum + chunk.length, 0);
    const merged = new Int16Array(total);
    let offset = 0;
    for (const chunk of this.chunks) {
      merged.set(chunk, offset);
      offset += chunk.length;
    }
    this.chunks = [];
    this.samples = 0;
    this.onLevel?.(0);
    return total ? encodePcm16(merged) : null;
  }

  releaseCapture() {
    this.finishMic();
    this.closeCamera();
  }

  releaseAll() {
    this.releaseCapture();
  }
}

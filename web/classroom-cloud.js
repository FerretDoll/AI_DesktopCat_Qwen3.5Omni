import {cameraJpeg, captureCameraImage, toBase64} from './media.js';

export function createVideoChat(container, {onChange, video}) {
  const callButton = container.querySelector('#callButton');
  const sampleButton = container.querySelector('#voicePreview');
  const sampleText = container.querySelector('#sampleText');
  const micButton = container.querySelector('#callMic'), voicePicker = container.querySelector('#callVoice');
  const note = container.querySelector('[role=status]');
  const audioConstraints = {echoCancellation: true, noiseSuppression: true, channelCount: 1};
  let epoch = 0, open = false, ready = false, active = false;
  let socket, context, camera, microphone, inputSource, worklet, monitor, nextTime = 0;
  let micRequest = 0, requestingMic = false, changingVoice = false, selectedVoice = '', defaultVoice = '';
  const playing = new Set();
  let turns = [], turnId = '', responseId = '', phase = 'idle', answering = false;
  let sampleContext, sampleSource, sampleController;
  let sampleUrls = {};
  const samples = new Map();
  function prepareSampleContext() {
    sampleContext ||= new AudioContext();
    return sampleContext.resume();
  }
  function stopSample() {
    sampleController?.abort();
    sampleController = null;
    if (sampleSource) {
      sampleSource.onended = null;
      sampleSource.stop();
      sampleSource = null;
    }
    sampleButton.textContent = '试听';
  }
  async function audition(voice) {
    stopSample();
    const request = new AbortController();
    sampleController = request;
    sampleButton.textContent = '停止试听';
    try {
      await prepareSampleContext();
      let clip = samples.get(voice);
      if (!clip) {
        const url = sampleUrls[voice];
        const result = await fetch(url || '/api/classroom/voice-preview?' + new URLSearchParams({voice}),
          {method: url ? 'GET' : 'POST', signal: request.signal});
        if (!result.ok) throw new Error();
        clip = await sampleContext.decodeAudioData(await result.arrayBuffer());
      }
      if (request.signal.aborted) return;
      samples.set(voice, clip);
      clearPlayback();
      if (responseId || phase === 'speaking') {
        responseId = ''; answering = false; phase = 'listening'; publish();
      }
      sampleSource = sampleContext.createBufferSource();
      sampleSource.buffer = clip;
      sampleSource.connect(sampleContext.destination);
      sampleSource.onended = () => {
        sampleSource = sampleController = null;
        sampleButton.textContent = '试听';
      };
      sampleSource.start();
    } catch {
      if (!request.signal.aborted) {
        stopSample();
        note.textContent = '暂时无法播放这个声音，请点击试听重试。';
      }
    }
  }
  function publish() {
    const turn = turns.find(t => t.id === turnId);
    const visiblePhase = phase === 'listening' && !microphone ? 'muted' : phase;
    onChange({phase: visiblePhase, text: turn?.cat || '', turnId, turns: turns.map(({id,user,cat}) => ({id,user,cat}))});
  }
  function clearPlayback() {
    for (const source of playing) {
      source.onended = null;
      source.stop();
    }
    playing.clear();
    nextTime = 0;
  }
  function controls() {
    callButton.disabled = !active && !ready;
    callButton.textContent = active ? '挂断' : '开始视频通话';
    callButton.setAttribute('aria-pressed', String(active));
    micButton.disabled = !active || phase === 'connecting';
    micButton.setAttribute('aria-pressed', String(Boolean(microphone)));
    micButton.querySelector('.mic-label').textContent = requestingMic ? '取消开麦' : microphone ? '静音麦克风' : '打开麦克风';
    voicePicker.disabled = (!ready && !Object.keys(sampleUrls).length) || phase === 'connecting'
      || changingVoice || voicePicker.options.length < 2;
    sampleButton.disabled = (!ready && !sampleUrls[voicePicker.value]) || phase === 'connecting' || changingVoice;
  }
  function releaseMicrophone() {
    micRequest++;
    requestingMic = false;
    microphone?.getTracks().forEach(track => track.stop());
    microphone = null;
    if (worklet) worklet.port.onmessage = null;
    inputSource?.disconnect();
    worklet?.disconnect();
    monitor?.disconnect();
    inputSource = worklet = monitor = null;
  }
  function stop() {
    epoch++;
    stopSample();
    active = answering = changingVoice = false;
    phase = 'idle';
    responseId = '';
    clearPlayback();
    releaseMicrophone();
    camera?.getTracks().forEach(t => t.stop());
    camera = null;
    video.srcObject = null;
    socket?.close();
    socket = null;
    context?.close().catch(() => {});
    context = null;
    voicePicker.value = selectedVoice || defaultVoice;
    controls();
    if (open) publish();
  }
  function fail(message) {
    stop();
    note.textContent = message;
  }
  function play(base64) {
    const bytes = Uint8Array.from(atob(base64), c => c.charCodeAt(0));
    if (!bytes.length || bytes.length % 2) return;
    const data = new DataView(bytes.buffer);
    const buffer = context.createBuffer(1, bytes.length / 2, 24000);
    const ch = buffer.getChannelData(0);
    for (let i = 0; i < ch.length; i++) ch[i] = data.getInt16(i * 2, true) / 32768;
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);
    playing.add(source);
    const when = Math.max(context.currentTime + .015, nextTime);
    nextTime = when + buffer.duration;
    source.onended = () => {
      playing.delete(source);
      if (!playing.size && !answering && active) { phase = 'listening'; publish(); }
    };
    source.start(when);
  }
  function receive(event) {
    const kind = event.type;
    if (kind === 'error') return fail(event.message);
    if (kind === 'session.ready') {
      phase = 'listening';
      note.textContent = '已接通。打开麦克风就可以和小猫说话。';
      if (event.voice) voicePicker.value = event.voice;
      controls();
    } else if (kind === 'voice.changed' || kind === 'voice.rejected') {
      changingVoice = false;
      voicePicker.value = selectedVoice = event.voice;
      note.textContent = kind === 'voice.changed' ? '小猫会用所选声音回复。' : event.message;
      controls();
      if (kind === 'voice.changed') audition(event.voice);
    } else if (kind === 'voice.notice') {
      note.textContent = event.message;
    } else if (kind === 'input_audio_buffer.speech_started') {
      clearPlayback();
      answering = false;
      turnId = event.item_id;
      responseId = '';
      turns.push({id: turnId, user: '', cat: ''});
      turns = turns.slice(-12);
      phase = 'listening';
    } else if (kind.startsWith('conversation.item.input_audio_transcription.')) {
      const row = turns.find(t => t.id === event.item_id);
      if (row) row.user = event.transcript ?? ((event.text || '') + (event.stash || ''));
    } else if (kind === 'input_audio_buffer.speech_stopped' && event.item_id === turnId) {
      phase = 'thinking';
    } else if (kind === 'response.created') {
      if (!turnId || phase === 'listening') return;
      responseId = event.response_id;
      answering = true;
    } else if (responseId && responseId === event.response_id) {
      const row = turns.find(t => t.id === turnId);
      if (!row) return;
      if (kind === 'response.audio.delta') {
        if (sampleSource) return;
        play(event.delta);
        phase = 'speaking';
      } else if (kind.startsWith('response.audio_transcript.')) {
        row.spoken = event.transcript ?? ((row.spoken || '') + (event.delta || ''));
        row.cat = row.spoken;
      } else if (kind.startsWith('response.text.')) {
        row.written = event.text ?? ((row.written || '') + (event.delta || ''));
        row.cat = row.spoken || row.written;
      } else if (kind === 'response.done') {
        answering = false;
        responseId = '';
        if (!playing.size) phase = 'listening';
      }
    } else return;
    publish();
  }
  async function configure() {
    const token = ++epoch;
    ready = false;
    controls();
    note.textContent = '正在读取模型配置…';
    try {
      const response = await fetch('/api/classroom/realtime/status');
      if (!response.ok) throw new Error();
      const cfg = await response.json();
      if (!open || token !== epoch) return;
      ready = cfg.ready;
      samples.clear();
      sampleUrls = cfg.voice_samples || {};
      defaultVoice = cfg.voice;
      const voices = cfg.video_voices || {[cfg.voice]: cfg.voice};
      voicePicker.replaceChildren(...Object.entries(voices).map(([id, label]) => new Option(label, id)));
      if (!Object.hasOwn(voices, selectedVoice)) selectedVoice = '';
      voicePicker.value = selectedVoice || cfg.voice;
      sampleText.textContent = cfg.preview_text ? `「${cfg.preview_text}」` : '';
      note.textContent = ready ? '接通后麦克风默认静音。' : cfg.reason;
    } catch {
      if (token === epoch) note.textContent = '暂时无法读取千问配置。';
    }
    controls();
  }
  function attachMicrophone(stream) {
    microphone = stream;
    const request = micRequest, ws = socket;
    inputSource = context.createMediaStreamSource(stream);
    worklet = new AudioWorkletNode(context, 'pcm-16k');
    monitor = context.createGain();
    monitor.gain.value = 0;
    inputSource.connect(worklet).connect(monitor).connect(context.destination);

    let lastFrame = -Infinity, encoding = false;
    async function sendFrame() {
      if (encoding || video.readyState < 2 || performance.now() - lastFrame < 1000 || ws.bufferedAmount > 32000) return;
      lastFrame = performance.now();
      encoding = true;
      try {
        const blob = await cameraJpeg(captureCameraImage(video), 192 * 1024);
        const bytes = new Uint8Array(await blob.arrayBuffer());
        if (!sampleSource && request === micRequest && ws.readyState === WebSocket.OPEN && ws.bufferedAmount <= 32000) {
          ws.send(JSON.stringify({type: 'image.append', jpeg_b64: toBase64(bytes)}));
        }
      } catch {
        if (request === micRequest) fail('无法读取摄像头画面，请检查设备后重新开始视频通话。');
      } finally { encoding = false; }
    }
    worklet.port.onmessage = ({data}) => {
      if (sampleSource || request !== micRequest || phase === 'connecting' || ws.readyState !== WebSocket.OPEN) return;
      if (ws.bufferedAmount > 512000) return fail('网络传输太慢，请重新连接。');
      ws.send(JSON.stringify({type: 'audio.append', pcm16_b64: toBase64(new Uint8Array(data))}));
      sendFrame();
    };
    for (const track of stream.getAudioTracks()) track.onended = () => {
      if (request !== micRequest) return;
      muteVideoMic('麦克风已断开，可重新打开。');
    };
  }

  function muteVideoMic(message) {
    const wasEnabled = Boolean(microphone);
    releaseMicrophone();
    if (wasEnabled && socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({type: 'microphone.set', enabled: false}));
    }
    note.textContent = message;
    controls(); publish();
  }

  async function toggleVideoMic() {
    if (!active || phase === 'connecting' || socket?.readyState !== WebSocket.OPEN) return;
    if (microphone || requestingMic) return muteVideoMic('麦克风已静音。');
    const request = ++micRequest;
    requestingMic = true;
    note.textContent = '正在打开麦克风…';
    controls();
    try {
      const captured = await navigator.mediaDevices.getUserMedia({audio: audioConstraints, video: false});
      if (request !== micRequest) { captured.getTracks().forEach(t => t.stop()); return; }
      attachMicrophone(captured);
      socket.send(JSON.stringify({type: 'microphone.set', enabled: true}));
      requestingMic = false;
      note.textContent = '麦克风已打开，可以随时说话。';
      controls(); publish();
    } catch {
      if (request === micRequest) muteVideoMic('未能打开麦克风。请检查麦克风权限或输入设备，再点一次重试。');
    }
  }

  async function start() {
    stopSample();
    const token = ++epoch;
    active = true;
    phase = 'connecting';
    turns = []; turnId = '';
    controls(); publish();
    note.textContent = '正在连接千问…';
    try {
      context = new AudioContext();
      await context.resume();
      if (token !== epoch) return;
      await context.audioWorklet.addModule(new URL('./pcm-worklet.js', import.meta.url));
      if (token !== epoch) return;
      const captured = await navigator.mediaDevices.getUserMedia({
        audio: false, video: {facingMode: 'user', width: {ideal: 960}, height: {ideal: 720}}
      });
      if (token !== epoch) { captured.getTracks().forEach(t => t.stop()); return; }
      camera = captured;
      for (const track of camera.getVideoTracks()) track.onended = () => {
        if (token === epoch) fail('摄像头已断开，请重新连接后再试。');
      };
      video.srcObject = camera;
      await video.play();
      if (token !== epoch) return;
      const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/video-chat');
      socket = ws;
      ws.onopen = () => {
        if (token !== epoch) return;
        const event = {type: 'session.start', confirm_self: true, share_camera: true};
        if (selectedVoice) event.voice = selectedVoice;
        ws.send(JSON.stringify(event));
      };
      ws.onmessage = e => { if (token === epoch) receive(JSON.parse(e.data)); };
      ws.onclose = () => { if (token === epoch) fail('千问连接已结束，可以重新接通。'); };
      ws.onerror = () => { if (token === epoch) fail('连接失败，请检查网络和模型配置。'); };
    } catch {
      if (token === epoch) fail('未能接通，请检查摄像头权限和音频设备。');
    }
  }
  callButton.onclick = () => { if (active) { stop(); note.textContent = '通话已结束。'; } else start(); };
  micButton.onclick = toggleVideoMic;
  sampleButton.onclick = () => sampleController ? stopSample() : audition(voicePicker.value);
  voicePicker.onchange = () => {
    stopSample();
    if (!active) {
      selectedVoice = voicePicker.value;
      controls();
      if (!sampleButton.disabled) audition(selectedVoice);
      return;
    }
    if (socket?.readyState !== WebSocket.OPEN || phase === 'connecting' || changingVoice) return;
    prepareSampleContext().catch(() => {});
    changingVoice = true;
    controls();
    note.textContent = '正在切换小猫的声音…';
    socket.send(JSON.stringify({type: 'session.voice', voice: voicePicker.value}));
  };
  window.addEventListener('focus', () => { if (open && !active) configure(); });
  return {
    open() { open = true; configure(); },
    close() { open = false; stop(); turns = []; turnId = ''; sampleContext?.close().catch(() => {}); sampleContext = null; },
  };
}

import {toBase64} from './media.js';

export function createCloudChat(container, {onChange}) {
  container.innerHTML = `<h2>和千问小猫对话</h2>
    <p>讲解员可以自由提问，也可以在小猫说话时插话。</p>
    <label><input type="checkbox"> 我是成人讲解员，同意将本人的麦克风声音送到千问。</label>
    <button type="button" id="cloudMic" class="primary slim" disabled>开启双工麦克风</button>
    <p role="status"></p>
    <a href="/settings#classroom" target="_blank" rel="noopener">大模型设置</a>`;
  const consent = container.querySelector('input');
  const mic = container.querySelector('button'), note = container.querySelector('[role=status]');
  let epoch = 0, open = false, ready = false, active = false;
  let socket, context, stream, worklet, nextTime = 0;
  const playing = new Set();
  let turns = [], turnId = '', responseId = '', phase = 'idle', answering = false;
  function publish() {
    const turn = turns.find(t => t.id === turnId);
    onChange({phase, text: turn?.cat || '', turnId, turns: turns.map(({id,user,cat}) => ({id,user,cat}))});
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
    mic.disabled = !active && (!consent.checked || !ready);
    mic.textContent = active ? '关闭双工麦克风' : '开启双工麦克风';
    mic.setAttribute('aria-pressed', String(active));
  }
  function stop() {
    epoch++;
    active = answering = false;
    phase = 'idle';
    responseId = '';
    clearPlayback();
    worklet?.disconnect();
    worklet = null;
    stream?.getTracks().forEach(t => t.stop());
    stream = null;
    socket?.close();
    socket = null;
    context?.close().catch(() => {});
    context = null;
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
      note.textContent = '麦克风已打开，可以随时说话。';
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
      const response = await fetch('/api/teacher/realtime/status?profile=classroom');
      if (!response.ok) throw new Error();
      const cfg = await response.json();
      if (!open || token !== epoch) return;
      ready = cfg.ready;
      note.textContent = ready ? `${cfg.model} · ${cfg.voice}` : cfg.reason;
    } catch {
      if (token === epoch) note.textContent = '暂时无法读取千问配置。';
    }
    controls();
  }
  async function start() {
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
      const captured = await navigator.mediaDevices.getUserMedia({video: false,
        audio: {echoCancellation: true, noiseSuppression: true, channelCount: 1}});
      if (token !== epoch) { captured.getTracks().forEach(t => t.stop()); return; }
      stream = captured;
      await context.audioWorklet.addModule(new URL('./pcm-worklet.js', import.meta.url));
      if (token !== epoch) return;
      const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/classroom/duplex');
      socket = ws;
      worklet = new AudioWorkletNode(context, 'pcm-16k');
      const gain = context.createGain();
      gain.gain.value = 0;
      context.createMediaStreamSource(stream).connect(worklet).connect(gain).connect(context.destination);
      worklet.port.onmessage = ({data}) => {
        if (token !== epoch || phase === 'connecting' || ws.readyState !== 1) return;
        if (ws.bufferedAmount > 128000) return fail('网络传输太慢，请重新开麦。');
        ws.send(JSON.stringify({type: 'audio.append', pcm16_b64: toBase64(new Uint8Array(data))}));
      };
      ws.onopen = () => { if (token === epoch) ws.send(JSON.stringify({type: 'session.start', confirm_self: consent.checked})); };
      ws.onmessage = e => { if (token === epoch) receive(JSON.parse(e.data)); };
      ws.onclose = () => { if (token === epoch) fail('千问连接已结束，可以重新开麦。'); };
      ws.onerror = () => { if (token === epoch) fail('连接失败，请检查网络和模型配置。'); };
    } catch {
      if (token === epoch) fail('麦克风或音频设备未就绪，请检查浏览器的麦克风权限。');
    }
  }
  mic.onclick = () => { if (active) { stop(); note.textContent = '麦克风已关闭。'; } else start(); };
  consent.onchange = () => { if (!consent.checked && active) stop(); controls(); };
  window.addEventListener('focus', () => { if (open && !active) configure(); });
  return {
    open() { open = true; configure(); },
    close() { open = false; stop(); turns = []; turnId = ''; consent.checked = false; },
  };
}

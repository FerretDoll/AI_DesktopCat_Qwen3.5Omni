import {cameraJpeg, captureCameraImage, pcmMeterLevel, SpeechTurns, toBase64} from './media.js';
import {decodeUsbAudio, pcmRms, realtimeUsbPcm, usbCameraPreview} from './usb-media.js';

export function createVideoChat(container, {
  video, onChange, onSampleChange, onSelectVoice, onTurn, onVoiceprintIdentified, onVoiceprintBlocked,
  onEmbodiedUpdate, onCameraChanged, onSceneChanged, onOwnerOnlyChanged, onMicLevel, onPlaybackInterrupt,
  onPreviewState, onPreviewFrame, beforeCamera, beforeStart, canStart, canWake, onWakePending, idleTimeoutMs = 0,
  ownerOnly = null, autoMic = false, startWithCamera = true, volume: initialVolume = .8, ownerMeter = false,
  usbMedia, usbVolume, robotPreview,
}) {
  const callButton = container.querySelector('#callButton');
  const sampleButton = container.querySelector('#voicePreview');
  const sampleText = container.querySelector('#sampleText');
  const micButton = container.querySelector('#callMic'), voicePicker = container.querySelector('#callVoice');
  const note = container.querySelector('[role=status]');
  const audioConstraints = {echoCancellation: true, noiseSuppression: true, autoGainControl: false, channelCount: 1};
  let epoch = 0, open = false, ready = false, active = false;
  let socket, context, camera, microphone, inputSource, worklet, monitor, nextTime = 0;
  let micRequest = 0, requestingMic = false, changingVoice = false, selectedVoice = '', defaultVoice = '';
  const wakeButton = canWake && container.querySelector('#wakeToggle');
  let wakeEnabled = true, wakeAvailable = false, wakeRun, wakeCue, woke, wakeFirstTurn, idleTimer;
  if (wakeButton) {
    try { wakeEnabled = localStorage.getItem('desktopcat.voice-wake') !== 'off'; } catch {}
  }
  const cameraButton = container.querySelector('#callCamera');
  let announcementPlaying = false;
  let lastMicMeter, ownerMeterUntil = -Infinity;
  let cameraRequest = 0, cameraWanted = false, configRequest = 0;
  let scene = 'companion', ownerOnlyMode = ownerOnly, startOptions, contextDirty = false, savingVoice = false;
  const usingRobot = () => usbMedia?.mode === 'robot';
  const mediaBlocked = () => usbMedia?.mode === 'unavailable';
  const robotVolume = () => usbVolume?.() ?? volume;
  const cameraPreview = robotPreview && usbCameraPreview(video, robotPreview);

  function stopWake() {
    wakeRun?.abort();
    wakeRun = null;
  }

  function syncWake() {
    if (!wakeButton) return;
    wakeButton.hidden = !usingRobot() || !wakeAvailable;
    wakeButton.disabled = active || !ready;
    wakeButton.setAttribute('aria-pressed', String(wakeEnabled));
    wakeButton.textContent = wakeEnabled ? '语音唤醒已开' : '语音唤醒已关';
    if (!open || !ready || active || wakeButton.hidden || !wakeEnabled || !canWake()) {
      stopWake();
      return;
    }
    if (wakeRun) return;
    const run = wakeRun = new AbortController();
    let pending = false, confirmTimer;
    function clearConfirm() {
      if (confirmTimer === undefined) return;
      clearTimeout(confirmTimer);
      confirmTimer = undefined;
      onWakePending?.(false);
    }
    run.signal.addEventListener('abort', clearConfirm, {once: true});
    const detector = new SpeechTurns(() => {}, async bytes => {
      if (pending || run.signal.aborted) return;
      const confirm = confirmTimer !== undefined;
      pending = true;
      try {
        const response = await fetch('/api/voice/wake', {
          method: 'POST', signal: run.signal,
          headers: {'Content-Type': 'application/json', 'X-USB-Tab': usbMedia.tabId},
          body: JSON.stringify({pcm16_b64: toBase64(bytes), confirm}),
        });
        if (!response.ok) return;
        const result = await response.json();
        if (wakeRun !== run || !canWake() || (confirm && confirmTimer === undefined)) return;
        if (result.matched) start(true, confirm ? bytes : null);
        else if (result.needs_owner) {
          onWakePending?.(true);
          note.textContent = '听到唤醒词 · 请继续说一句话，核验主人声纹';
          confirmTimer = setTimeout(() => {
            clearConfirm();
            detector.reset();
            note.textContent = '待唤醒 · 请说「你好知学侠」';
          }, 10000);
        }
      } catch {
        // A failed local request must not close the manual call controls.
      } finally { pending = false; }
    });
    note.textContent = '待唤醒 · 请说「你好知学侠」';
    usbMedia.microphone(run.signal, bytes => {
      if (samplePlaying() || announcementPlaying || usbMedia.playing) {
        detector.reset();
        return;
      }
      detector.push(new Int16Array(bytes.buffer, bytes.byteOffset, bytes.byteLength / 2));
    }, {standby: true}).catch(() => {
      if (wakeRun !== run) return;
      stopWake();
      note.textContent = '语音唤醒暂不可用，可以手动开启实时对话。';
    });
  }

  function clearIdleTimer() {
    clearTimeout(idleTimer);
    idleTimer = undefined;
  }
  function syncIdleTimer() {
    if (!idleTimeoutMs || !active || phase !== 'listening' || wakeCue) {
      clearIdleTimer();
    } else if (idleTimer === undefined) {
      idleTimer = setTimeout(() => {
        stop();
        note.textContent = wakeRun ? '已退出实时对话 · 可说「你好知学侠」重新唤醒'
          : '一段时间未检测到讲话，已退出实时对话。';
      }, idleTimeoutMs);
    }
  }

  async function acknowledgeWake() {
    const run = wakeCue = new AbortController();
    const token = epoch;
    phase = 'speaking';
    publish();
    try {
      if (robotVolume()) {
        const response = await fetch('/api/embodied/tts', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({text: '我在。', voice: selectedVoice || defaultVoice}),
          signal: AbortSignal.any([run.signal, AbortSignal.timeout(3000)]),
        });
        if (response.ok) {
          const clip = await decodeUsbAudio(await response.arrayBuffer());
          if (!run.signal.aborted) await usbMedia.play(clip, robotVolume, run.signal);
        }
      }
    } catch {
      // A missing acknowledgement clip should still leave the call usable.
    } finally {
      if (wakeCue === run) {
        wakeCue = null;
        const firstTurn = wakeFirstTurn;
        wakeFirstTurn = null;
        phase = 'listening';
        if (!microphone && !requestingMic) await toggleVideoMic();
        if (epoch !== token) return;
        if (firstTurn && microphone) {
          for (let at = 0; at < firstTurn.length; at += 12800)
            send('audio.append', audioPacket(firstTurn.subarray(at, at + 12800), true));
          send('audio.append', audioPacket(new Uint8Array(16000), true));
        }
        publish();
      }
    }
  }
  function send(type, fields = {}) {
    if (!active || phase === 'connecting' || socket?.readyState !== WebSocket.OPEN) return;
    socket.send(JSON.stringify({type, ...fields}));
  }
  let lastPreviewKey = '';
  function cameraControls() {
    if (!cameraButton) return;
    cameraButton.textContent = cameraWanted ? (usingRobot() ? '关闭机器人画面' : '关闭画面')
      : (usingRobot() ? '开启机器人画面' : '开启视频画面');
    cameraButton.setAttribute('aria-expanded', String(Boolean(camera)));
    const strip = container.querySelector('#callStrip') || (typeof document !== 'undefined' ? document.querySelector('#callStrip') : null);
    strip?.setAttribute('aria-hidden', String(!camera));
    const activePreview = Boolean(camera);
    const robot = Boolean(camera && usingRobot());
    const key = `${activePreview}:${robot}`;
    if (key !== lastPreviewKey) {
      lastPreviewKey = key;
      onPreviewState?.({active: activePreview, robot});
    }
  }
  async function setCamera(enabled) {
    if (enabled && cameraWanted) return;
    const request = ++cameraRequest;
    cameraWanted = enabled;
    if (!enabled) {
      camera?.getTracks?.().forEach(track => track.stop());
      camera?.abort?.();
      cameraPreview?.clear();
      camera = null;
      video.srcObject = null;
      cameraControls();
      send('camera.set', {enabled: false});
      return;
    }
    cameraControls();
    try {
      beforeCamera?.();
      if (mediaBlocked()) throw new Error();
      if (usingRobot()) {
        const preview = camera = new AbortController();
        let lastFrame = -Infinity;
        usbMedia.camera(preview.signal, async blob => {
          await cameraPreview.show(blob);
          preview.signal.throwIfAborted();
          onPreviewFrame?.(blob);
          // The cloud only needs a reference image per second. Local preview
          // above runs at the USB camera cadence, independent of all audio.
          if (!microphone || performance.now() - lastFrame < 1000 ||
              socket?.readyState !== WebSocket.OPEN || socket.bufferedAmount > 32000 || blob.size > 192 * 1024) return;
          const bytes = new Uint8Array(await blob.arrayBuffer());
          if (preview === camera && microphone && socket?.bufferedAmount <= 32000) {
            lastFrame = performance.now();
            send('image.append', {jpeg_b64: toBase64(bytes)});
          }
        }).catch(err => {
          if (preview.signal.aborted || request !== cameraRequest) return;
          setCamera(false);
          note.textContent = '机器人摄像头不可用 · ' + err.message;
        });
        send('camera.set', {enabled: true});
        cameraControls();
        return;
      }
      const stream = await navigator.mediaDevices.getUserMedia({
        video: {facingMode: 'user', width: {ideal: 960}, height: {ideal: 720}}, audio: false,
      });
      if (request !== cameraRequest) { stream.getTracks().forEach(track => track.stop()); return; }
      camera = stream;
      video.srcObject = stream;
      for (const track of stream.getVideoTracks()) track.onended = () => {
        if (request === cameraRequest) setCamera(false);
      };
      await video.play();
      if (request !== cameraRequest) return;
      send('camera.set', {enabled: true});
      cameraControls();
    } catch {
      if (request !== cameraRequest) return;
      setCamera(false);
      note.textContent = '无法开启摄像头，请检查设备和权限。';
    }
  }
  const playing = new Map();
  let turns = [], turnId = '', responseId = '', phase = 'idle', answering = false;
  let sampleContext, sampleSource, sampleController, playbackGain, sampleGain;
  let usbSample = false, usbPlayback;
  let volume = .8;
  let sampleUrls = {};
  const samples = new Map();
  const samplePlaying = () => Boolean(sampleSource || usbSample);
  function setVolume(value) {
    if (typeof value !== 'number' || Number.isNaN(value)) return;
    volume = Math.max(0, Math.min(1, value));
    updateGain(playbackGain, context);
    updateGain(sampleGain, sampleContext);
  }
  function updateGain(node, audioContext) {
    const gain = node?.gain;
    if (gain?.setTargetAtTime) gain.setTargetAtTime(volume, audioContext.currentTime, .01);
    else if (gain) gain.value = volume;
  }
  function createOutputGain(audioContext) {
    const node = audioContext.createGain?.();
    if (node) {
      node.gain.value = volume;
      node.connect(audioContext.destination);
    }
    return node;
  }
  setVolume(initialVolume);
  function prepareSampleContext() {
    if (!sampleContext) {
      sampleContext = new AudioContext();
      sampleGain = createOutputGain(sampleContext);
    }
    return sampleContext.resume();
  }
  function stopSample() {
    const hadSample = Boolean(sampleController);
    sampleController?.abort();
    sampleController = null;
    usbSample = false;
    if (sampleSource) {
      sampleSource.onended = null;
      sampleSource.stop();
      sampleSource = null;
    }
    sampleButton.textContent = '试听';
    if (hadSample) onSampleChange?.(false);
  }
  function closeSampleContext() {
    sampleContext?.close().catch(() => {});
    sampleContext = sampleGain = null;
  }
  async function audition(voice) {
    stopSample();
    const request = new AbortController();
    sampleController = request;
    onSampleChange?.(true);
    sampleButton.textContent = '停止试听';
    try {
      if (mediaBlocked()) throw new Error();
      const robot = usingRobot();
      if (!robot) await prepareSampleContext();
      let clip = samples.get(voice);
      if (!clip) {
        const url = sampleUrls[voice];
        const result = await fetch(url || '/api/classroom/voice-preview?' + new URLSearchParams({voice}),
          {method: url ? 'GET' : 'POST', signal: request.signal});
        if (!result.ok) throw new Error();
        const audio = await result.arrayBuffer();
        clip = robot ? await decodeUsbAudio(audio) : await sampleContext.decodeAudioData(audio);
      }
      if (request.signal.aborted) return;
      samples.set(voice, clip);
      clearPlayback();
      if (responseId || phase === 'speaking') {
        responseId = ''; answering = false; phase = 'listening'; publish();
      }
      if (robot) {
        usbSample = true;
        await usbMedia.play(clip, robotVolume, request.signal);
        if (sampleController === request) stopSample();
        return;
      }
      sampleSource = sampleContext.createBufferSource();
      sampleSource.buffer = clip;
      sampleSource.connect(sampleGain ?? sampleContext.destination);
      sampleSource.onended = () => {
        sampleSource = sampleController = null;
        sampleButton.textContent = '试听';
        onSampleChange?.(false);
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
    syncIdleTimer();
    const turn = turns.find(t => t.id === turnId);
    const visiblePhase = phase === 'listening' && !microphone ? 'muted' : phase;
    onChange({phase: visiblePhase, text: turn?.cat || '', turnId, turns: turns.map(({id,user,cat}) => ({id,user,cat}))});
  }
  function clearPlayback() {
    if (usbPlayback) {
      usbPlayback.controller.abort();
      usbPlayback.release();
      usbMedia.stopOutput?.()?.catch(() => {});
    }
    usbPlayback = null;
    for (const source of playing.keys()) {
      source.onended = null;
      source.stop();
    }
    playing.clear();
    nextTime = 0;
  }
  function controls() {
    const allowed = !mediaBlocked() && (!canStart || Boolean(canStart()));
    callButton.disabled = !active && (!ready || savingVoice || !allowed);
    if (cameraButton) cameraButton.disabled = !active && !allowed;
    callButton.textContent = active ? (autoMic ? '结束实时对话' : '挂断') : (autoMic ? '开启实时对话' : '开始视频通话');
    callButton.setAttribute('aria-pressed', String(active));
    if (autoMic) micButton.hidden = !active;
    micButton.disabled = !active || phase === 'connecting' || Boolean(wakeCue);
    micButton.setAttribute('aria-pressed', String(Boolean(microphone)));
    const micLabel = usingRobot() ? '机器人麦克风' : '麦克风';
    micButton.querySelector('.mic-label').textContent = requestingMic ? '取消开麦' : (microphone ? '静音' : '打开') + micLabel;
    voicePicker.disabled = (!onSelectVoice && !ready && !Object.keys(sampleUrls).length) || phase === 'connecting'
      || savingVoice || changingVoice || voicePicker.options.length < 2;
    sampleButton.disabled = mediaBlocked() || savingVoice || (!ready && !sampleUrls[voicePicker.value]) || phase === 'connecting' || changingVoice;
    syncWake();
  }
  function releaseMicrophone() {
    micRequest++;
    requestingMic = false;
    microphone?.getTracks?.().forEach(track => track.stop());
    microphone?.abort?.();
    microphone = null;
    if (worklet) worklet.port.onmessage = null;
    inputSource?.disconnect();
    worklet?.disconnect();
    monitor?.disconnect();
    inputSource = worklet = monitor = null;
    lastMicMeter = null;
    ownerMeterUntil = -Infinity;
    onMicLevel?.(0, {active: false});
  }

  function publishMicLevel(level, source, paused = false) {
    lastMicMeter = {level, meta: {active: true, paused, source}};
    const show = !paused && (!ownerMeter || !ownerOnlyMode || performance.now() < ownerMeterUntil);
    onMicLevel?.(show ? level : 0, lastMicMeter.meta);
  }
  function stop() {
    epoch++;
    wakeFirstTurn = null;
    clearIdleTimer();
    if (wakeCue) {
      wakeCue.abort();
      wakeCue = null;
      usbMedia.stopOutput?.()?.catch(() => {});
    }
    stopSample();
    active = answering = changingVoice = false;
    phase = 'idle';
    responseId = '';
    clearPlayback();
    releaseMicrophone();
    setCamera(false);
    contextDirty = false;
    socket?.close();
    socket = null;
    context?.close().catch(() => {});
    context = playbackGain = null;
    voicePicker.value = selectedVoice || defaultVoice;
    controls();
    publish();
  }
  function fail(message) {
    stop();
    note.textContent = message;
  }
  function finishUsbPlayback() {
    const output = usbPlayback;
    if (answering || !output?.drained || output.finishing) return;
    function finished(err) {
      if (usbPlayback !== output) return;
      output.release();
      usbPlayback = null;
      phase = 'listening';
      if (err) note.textContent = '机器人扬声器不可用 · ' + err.message;
      publish();
    }
    if (usbMedia.buffered && output.sent) {
      output.finishing = true;
      usbMedia.drainOutput(output.controller.signal).then(() => finished(), finished);
    } else finished();
  }
  function play(base64) {
    const bytes = Uint8Array.from(atob(base64), c => c.charCodeAt(0));
    if (!bytes.length || bytes.length % 2) return false;
    if (usingRobot()) {
      const pcm = realtimeUsbPcm(bytes);
      if (!pcm.length) return false;
      const output = usbPlayback ||= {
        controller: new AbortController(), tail: Promise.resolve(), release: usbMedia.holdOutput(),
      };
      output.drained = false;
      const {signal} = output.controller;
      const task = output.tail = output.tail.then(async () => {
        const sent = await usbMedia.play(pcm, robotVolume, signal, {streaming: true});
        output.sent ||= sent;
      });
      task.then(() => {
        if (usbPlayback !== output || output.tail !== task) return;
        output.drained = true;
        finishUsbPlayback();
      }, err => {
        if (usbPlayback !== output) return;
        clearPlayback();
        phase = 'listening'; answering = false; responseId = '';
        note.textContent = '机器人扬声器不可用 · ' + err.message;
        publish();
      });
      return true;
    }
    const data = new DataView(bytes.buffer);
    const buffer = context.createBuffer(1, bytes.length / 2, 24000);
    const ch = buffer.getChannelData(0);
    for (let i = 0; i < ch.length; i++) ch[i] = data.getInt16(i * 2, true) / 32768;
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(playbackGain ?? context.destination);
    const when = Math.max(context.currentTime + .015, nextTime);
    nextTime = when + buffer.duration;
    playing.set(source, {when, end: nextTime, rms: pcmRms(bytes)});
    source.onended = () => {
      playing.delete(source);
      if (!playing.size && !answering && active) { phase = 'listening'; publish(); }
    };
    source.start(when);
    return true;
  }
  function receive(event) {
    const kind = event.type;
    if (kind === 'error') return fail(event.message);
    if (kind === 'session.ready') {
      phase = 'listening';
      note.textContent = '已接通。打开麦克风就可以和小猫说话。';
      if (startOptions.scene !== scene) send('session.scene', {scene});
      if (ownerOnlyMode !== null && startOptions.owner_only !== ownerOnlyMode) send('session.owner_only', {enabled: ownerOnlyMode});
      if (startOptions.share_camera !== Boolean(camera)) send('camera.set', {enabled: Boolean(camera)});
      if (contextDirty) send('session.refresh_context');
      contextDirty = false;
      if (selectedVoice && selectedVoice !== (event.voice || startOptions.voice)) setVoice(selectedVoice);
      if (woke && usingRobot()) acknowledgeWake();
      else if (autoMic) toggleVideoMic();
      controls();
    } else if (kind === 'voice.changed' || kind === 'voice.rejected') {
      changingVoice = false;
      if (onSelectVoice && kind === 'voice.rejected') return fail(event.message || '音色切换失败，请重新接通。');
      if (!onSelectVoice) voicePicker.value = selectedVoice = event.voice;
      note.textContent = kind === 'voice.changed' ? '小猫会用所选声音回复。' : event.message;
      controls();
      if (kind === 'voice.changed' && !onSelectVoice) audition(event.voice);
    } else if (kind === 'voice.notice') {
      note.textContent = event.message;
    } else if (kind === 'microphone.activity') {
      clearIdleTimer();
      syncIdleTimer();
      return;
    } else if (kind === 'microphone.owner') {
      if (ownerMeter && ownerOnlyMode) {
        ownerMeterUntil = event.matched ? performance.now() + 950 : -Infinity;
        if (lastMicMeter) {
          const {level, meta} = lastMicMeter;
          publishMicLevel(level, meta.source, meta.paused);
        }
      }
      return;
    } else if (kind === 'camera.changed') {
      onCameraChanged?.(event);
    } else if (kind === 'session.scene') {
      onSceneChanged?.(event);
    } else if (kind === 'session.owner_only') {
      onOwnerOnlyChanged?.(event);
    } else if (kind === 'voiceprint.identified') {
      onVoiceprintIdentified?.(event);
    } else if (kind === 'voiceprint.blocked') {
      ownerMeterUntil = -Infinity;
      if (ownerMeter && ownerOnlyMode && lastMicMeter) onMicLevel?.(0, lastMicMeter.meta);
      onVoiceprintBlocked?.(event);
    } else if (kind === 'embodied.update') {
      onEmbodiedUpdate?.(event);
    } else if (kind === 'playback.interrupt') {
      if (event.message && event.response_id !== responseId) return;
      const stopAnnouncement = announcementPlaying && usingRobot() && !usbPlayback && usbMedia.playing;
      clearPlayback();
      if (stopAnnouncement) usbMedia.stopOutput?.()?.catch(() => {});
      answering = false;
      responseId = '';
      phase = 'listening';
      note.textContent = event.message || '已停播，继续听你说。';
      onPlaybackInterrupt?.();
    } else if (kind === 'input_audio_buffer.speech_started') {
      clearIdleTimer();
      clearPlayback();
      answering = false;
      turnId = event.item_id;
      responseId = '';
      turns.push({id: turnId, user: '', cat: ''});
      turns = turns.slice(-12);
      onTurn?.(turns.at(-1));
      phase = 'listening';
    } else if (kind.startsWith('conversation.item.input_audio_transcription.')) {
      const row = turns.find(t => t.id === event.item_id);
      if (row) {
        row.user = event.transcript ?? (event.delta != null ? row.user + event.delta : (event.text || '') + (event.stash || ''));
        onTurn?.(row);
      }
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
        if (samplePlaying()) return;
        if (play(event.delta)) phase = 'speaking';
      } else if (kind.startsWith('response.audio_transcript.')) {
        row.spoken = event.transcript ?? ((row.spoken || '') + (event.delta || ''));
        row.cat = row.spoken;
        onTurn?.(row);
      } else if (kind.startsWith('response.text.')) {
        row.written = event.text ?? ((row.written || '') + (event.delta || ''));
        row.cat = row.spoken || row.written;
        onTurn?.(row);
      } else if (kind === 'response.done') {
        answering = false;
        responseId = '';
        finishUsbPlayback();
        if (!playing.size && !usbPlayback) phase = 'listening';
      }
    } else return;
    publish();
  }
  async function configure() {
    const token = ++configRequest;
    controls();
    if (!active) note.textContent = '正在读取模型配置…';
    try {
      const response = await fetch('/api/classroom/realtime/status');
      if (!response.ok) throw new Error();
      const cfg = await response.json();
      if (!open || token !== configRequest) return;
      ready = cfg.ready;
      wakeAvailable = cfg.wake_available === true;
      samples.clear();
      sampleUrls = cfg.voice_samples || {};
      defaultVoice = cfg.voice;
      const voices = cfg.video_voices || {[cfg.voice]: cfg.voice};
      voicePicker.replaceChildren(...Object.entries(voices).map(([id, label]) => new Option(label, id)));
      if (!Object.hasOwn(voices, selectedVoice)) selectedVoice = '';
      voicePicker.value = selectedVoice || cfg.voice;
      if (sampleText) sampleText.textContent = cfg.preview_text ? `「${cfg.preview_text}」` : '';
      if (!active) note.textContent = ready ? (autoMic ? '声纹核验就绪' : '接通后麦克风默认静音。') : cfg.reason;
    } catch {
      if (token === configRequest && !active) { ready = false; note.textContent = '暂时无法读取千问配置。'; }
    }
    controls();
  }
  function audioPacket(bytes, robotMic) {
    let ref = 0;
    if (robotMic) ref = usbMedia.playbackReference?.() ?? 0;
    else for (const {when, end, rms} of playing.values()) {
      if (when <= context.currentTime + .02 && end >= context.currentTime - .04)
        ref = Math.max(ref, rms * volume);
    }
    return {pcm16_b64: toBase64(bytes), playback_active: robotMic
      ? Boolean(usbPlayback || usbMedia.playing) : playing.size > 0, robot_mic: robotMic, ref_rms: ref};
  }
  function attachMicrophone(stream) {
    microphone = stream;
    const request = micRequest, ws = socket;
    inputSource = context.createMediaStreamSource(stream);
    worklet = new AudioWorkletNode(context, 'pcm-16k', {processorOptions: {chunkSamples: 320}});
    monitor = context.createGain();
    monitor.gain.value = 0;
    inputSource.connect(worklet).connect(monitor).connect(context.destination);

    let lastFrame = -Infinity, encoding = false;
    async function sendFrame() {
      if (!camera || encoding || video.readyState < 2 || performance.now() - lastFrame < 1000 || ws.bufferedAmount > 32000) return;
      lastFrame = performance.now();
      encoding = true;
      const frameCamera = camera;
      try {
        const blob = await cameraJpeg(captureCameraImage(video), 192 * 1024);
        const bytes = new Uint8Array(await blob.arrayBuffer());
        if (camera === frameCamera && !sampleSource && request === micRequest && ws.readyState === WebSocket.OPEN && ws.bufferedAmount <= 32000) {
          ws.send(JSON.stringify({type: 'image.append', jpeg_b64: toBase64(bytes)}));
        }
      } catch {
        if (request === micRequest && camera === frameCamera) { setCamera(false); note.textContent = '无法读取画面，可继续语音对话。'; }
      } finally { encoding = false; }
    }
    worklet.port.onmessage = ({data}) => {
      if (sampleSource || announcementPlaying || request !== micRequest || phase === 'connecting' || ws.readyState !== WebSocket.OPEN) {
        publishMicLevel(0, 'browser', true);
        return;
      }
      if (ws.bufferedAmount > 512000) return fail('网络传输太慢，请重新连接。');
      const bytes = new Uint8Array(data);
      const level = Math.max(0, (pcmMeterLevel(bytes) - .22) / .78) ** 1.5;
      publishMicLevel(level, 'browser');
      ws.send(JSON.stringify({type: 'audio.append', ...audioPacket(bytes, false)}));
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
      if (usingRobot()) {
        const controller = microphone = new AbortController();
        const ws = socket;
        send('microphone.set', {enabled: true});
        usbMedia.microphone(controller.signal, (bytes, level) => {
          if (samplePlaying() || (announcementPlaying && !usbMedia.fullDuplex) || ws.readyState !== WebSocket.OPEN) {
            publishMicLevel(0, 'robot', true);
            return;
          }
          if (ws.bufferedAmount > 512000) return fail('网络传输太慢，请重新连接。');
          publishMicLevel(level, 'robot');
          send('audio.append', audioPacket(bytes, true));
        }).catch(err => {
          if (request === micRequest) muteVideoMic('机器人麦克风不可用 · ' + err.message);
        });
        requestingMic = false;
        note.textContent = usbMedia.fullDuplex ? '机器人麦克风已打开，可以在回复时打断。'
          : '机器人麦克风已打开，回复播放时自动暂停拾音。';
        controls(); publish();
        return;
      }
      if (mediaBlocked()) throw new Error();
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

  async function start(fromWake = false, firstTurn = null) {
    if (active || !ready || mediaBlocked() || (canStart && !canStart())) return;
    stopWake();
    beforeStart?.();
    stopSample();
    const token = ++epoch;
    active = true;
    woke = fromWake;
    wakeFirstTurn = firstTurn;
    phase = 'connecting';
    turns = []; turnId = '';
    controls(); publish();
    note.textContent = '正在连接千问…';
    try {
      if (!usingRobot()) {
        context = new AudioContext();
        playbackGain = createOutputGain(context);
        await context.resume();
        if (token !== epoch) return;
        await context.audioWorklet.addModule(new URL('./pcm-worklet.js', import.meta.url));
        if (token !== epoch) return;
      }
      if (startWithCamera && !camera) {
        await setCamera(true);
        if (token !== epoch) return;
        if (!camera) return fail('未能打开摄像头，请检查权限后重试。');
      }
      const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/video-chat');
      socket = ws;
      ws.onopen = () => {
        if (token !== epoch) return;
        startOptions = {type: 'session.start', confirm_self: true, share_camera: Boolean(camera), scene,
          voice: selectedVoice || defaultVoice, privacy_preflight: true};
        if (idleTimeoutMs) startOptions.report_mic_activity = true;
        if (typeof ownerOnlyMode === 'boolean') startOptions.owner_only = ownerOnlyMode;
        ws.send(JSON.stringify(startOptions));
      };
      ws.onmessage = e => { if (token === epoch) receive(JSON.parse(e.data)); };
      ws.onclose = () => { if (token === epoch) fail('千问连接已结束，可以重新接通。'); };
      ws.onerror = () => { if (token === epoch) fail('连接失败，请检查网络和模型配置。'); };
    } catch {
      if (token === epoch) fail('未能接通，请检查音频设备和模型配置。');
    }
  }
  callButton.onclick = () => { if (active) { stop(); note.textContent = '通话已结束。'; } else start(); };
  if (wakeButton) wakeButton.onclick = () => {
    wakeEnabled = !wakeEnabled;
    try { localStorage.setItem('desktopcat.voice-wake', wakeEnabled ? 'on' : 'off'); } catch {}
    if (!wakeEnabled) note.textContent = '语音唤醒已关闭，可以手动开启实时对话。';
    syncWake();
  };
  micButton.onclick = toggleVideoMic;
  sampleButton.onclick = () => sampleController ? stopSample() : audition(voicePicker.value);
  if (cameraButton) cameraButton.onclick = () => setCamera(!cameraWanted);
  function setVoice(voice) {
    selectedVoice = voice;
    voicePicker.value = voice;
    if (active && phase !== 'connecting') {
      changingVoice = true;
      send('session.voice', {voice});
    }
    controls();
  }
  voicePicker.onchange = async () => {
    const voice = voicePicker.value;
    stopSample();
    if (onSelectVoice) {
      savingVoice = true;
      controls();
      try { setVoice(await onSelectVoice(voice)); }
      catch (err) { voicePicker.value = selectedVoice || defaultVoice; note.textContent = err.message; }
      finally { savingVoice = false; controls(); }
    } else {
      setVoice(voice);
      if (!active && !sampleButton.disabled) audition(voice);
    }
  };
  function refresh() { if (open) return configure(); }
  window.addEventListener('focus', () => { if (!active) refresh(); });
  return {
    open() { open = true; return configure(); },
    refresh, stopSample, setCamera, setVoice, syncControls: controls,
    setVolume, getVolume() { return volume; },
    resetMedia(message) {
      const hadMedia = active || cameraWanted || Boolean(sampleController);
      stop();
      closeSampleContext();
      samples.clear();
      cameraControls();
      if (hadMedia || mediaBlocked()) note.textContent = message;
    },
    setAnnouncementPlaying(playing) { announcementPlaying = playing; },
    setScene(value) {
      scene = value;
      send('session.scene', {scene});
    },
    setOwnerOnly(value) {
      ownerOnlyMode = Boolean(value);
      ownerMeterUntil = -Infinity;
      if (lastMicMeter) {
        const {level, meta} = lastMicMeter;
        publishMicLevel(level, meta.source, meta.paused);
      }
      send('session.owner_only', {enabled: ownerOnlyMode});
    },
    refreshContext() {
      if (active && phase === 'connecting') contextDirty = true;
      else send('session.refresh_context');
    },
    pauseMicrophone() {
      if (!microphone && !requestingMic) return;
      const token = epoch;
      muteVideoMic('麦克风已暂停，正在录制声纹。');
      const request = micRequest;
      return () => { if (token === epoch && request === micRequest) toggleVideoMic(); };
    },
    close() { open = false; stop(); turns = []; turnId = ''; closeSampleContext(); },
  };
}

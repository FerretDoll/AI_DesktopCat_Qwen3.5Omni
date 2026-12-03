import './embodied-expression.js';
import {EducationPanel} from './education.js';
import {MaterialsPanel} from './learning-materials.js';
import {DesktopMapPanel} from './desktop-map.js';
import {SpectralWorkbench} from './spectral-workbench.js';
import './focus-companion.js';
import {Booth, pcm16Wav, toBase64} from './media.js';
import {openSettings} from './ai-settings.js?v=2';
import {createVideoChat} from './classroom-cloud.js';
import {createLaptopIO} from './twin/laptop-io.js';
import {createUsbMedia, decodeUsbAudio, pcmRms, usbAmbientPcm, usbCameraPreview, USB_AUDIO_RATE} from './usb-media.js';

(() => {
  'use strict';
  const $ = s => document.querySelector(s);
  const $$ = s => Array.from(document.querySelectorAll(s));

  const PROFILE_DEFAULTS = {
    owner_name: '', age_group: '6-8', persona_id: 0, speaking_style: 'warm',
    reply_length: 'balanced', max_reply_chars: 240, volume: 80, sound_enabled: true,
    owner_only_voice: true, interests: [], custom_persona_note: '', configured: false,
  };
  const PERSONAS = [
    ['cat', '知学侠 · 萌猫', '生活故事与趣味启蒙', '#cc9c66', '#c99966', '#176457', '#fff7e8', 1],
    ['crane', '黄鹤灵伴', '唐诗和荆楚文化', '#d4a017', '#c84b31', '#b86b11', '#fff9eb', 1],
    ['porpoise', '长江江豚', '长江生态与自然科学', '#2b8cbe', '#4eb3d3', '#136f8a', '#f0f9fc', 17],
    ['chime', '楚韵编钟', '成语典故与传统礼乐', '#2f6f62', '#b8963e', '#1e564a', '#f3f8f5', 19],
  ].map(([slug, name, desc, ear, paw, accent, bg, action_id], id) =>
    ({id, slug, name, desc, theme: {ear, paw, accent, bg}, action_id}));
  const PROFILE_OPTIONS = {
    age_groups: [
      ['3-5', '3–5 岁', '启蒙萌芽', '柔和短句、童趣比喻'],
      ['6-8', '6–8 岁', '小学低段', '生活小故事与趣味提问'],
      ['9-12', '9–12 岁', '小学高段', '讲清理由，引导独立思考'],
      ['13-17', '13–17 岁', '青少年', '平等交流，讨论观点与证据'],
      ['18+', '18 岁以上', '成年人', '结论先行，深入讨论'],
    ].map(([id, label, badge, desc]) => ({id, label, badge, desc})),
    speaking_styles: [['warm', '温柔鼓励'], ['playful', '活泼幽默'], ['scholarly', '博学严谨'], ['concise', '简洁高效']]
      .map(([id, label]) => ({id, label})),
    reply_lengths: [['short', '精简短句'], ['balanced', '适中自然'], ['detailed', '详细展开']]
      .map(([id, label]) => ({id, label})),
    max_reply_chars: {presets: {short: 80, balanced: 240, detailed: 500}},
    interest_presets: ['诗词国学', '自然科学', '故事绘本', '逻辑数学', '英语启蒙', '编程科技', '日常闲聊'],
  };
  let personaCatalog = PERSONAS;
  const profileDraft = {};
  let profileWrites = Promise.resolve();
  let volumePreview;
  let lengthPreview;
  let lastAudibleVolume = PROFILE_DEFAULTS.volume;

  const state = {
    view: 'chat',
    activeVoice: '',
    callPhase: 'idle',
    scene: 'companion', // 'companion' | 'study' (护眼守护仅在专注学习开启)
    ownerOnlyVoice: true,
    soundOn: true,
    volume: PROFILE_DEFAULTS.volume,
    profile: {...PROFILE_DEFAULTS},
    track: 'hand',
    aruco: true,
    posture: false,
    cameraOn: false,
    stream: null,
    timer: null,
    busy: false,
    angles: [90, 90, 90, 90],
    persona: PERSONAS[0],
    activeUser: {user_id: 'guest', name: '访客'},
    faceCount: 0,
    speakerCount: 0,
    faceUsers: [],
    speakersList: [],
    enrollCameraOn: false,
    enrollStream: null,
    settingsTab: 'identity',
    lastOverlay: null,
    usbConnected: false,
    usbEmotionDisplay: false,
    usbTabId: crypto.randomUUID(),
  };

  const cat = window.CatTwin;
  const governor = window.ExpressionGovernor.createExpressionGovernor({minDwellMs: 3500});
  const focus = window.FocusCompanion;
  const soundscape = focus.createAmbientSoundscape();
  const usbMedia = createUsbMedia(state.usbTabId);
  const robotVolume = () => state.soundOn ? state.volume / 100 : 0;
  const voiceReady = () => !state.soundOn || (state.usbConnected && !state.volume) ? '语音已静音'
    : state.usbConnected ? '机器人扬声器 · 千问语音就绪' : '千问在线语音就绪';
  let ambientPreset = 'off', ambientRun;
  const cloud = focus.createThoughtCloudEngine({cooldownMs: 32000, displayMs: 4200});
  const VOICEPRINT_SECONDS = 5;
  const VOICEPRINT_SAMPLES = VOICEPRINT_SECONDS * USB_AUDIO_RATE;
  const voiceLevels = Array(36).fill(0);
  const liveVoiceLevels = Array(14).fill(0);
  let liveVoiceHoldUntil = 0;
  let capture = null;
  let releaseHardwareMeter = () => {};
  function paintVoiceBars(canvas, levels, live) {
    if (!canvas?.getContext) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = getComputedStyle(canvas).color || '#2c7a7b';
    ctx.globalAlpha = live ? .9 : .32;
    const step = canvas.width / levels.length;
    const pad = step >= 8 ? 2 : 1;
    const barW = Math.max(2, step - pad * 2);
    const maxBar = Math.max(6, canvas.height - 4);
    levels.forEach((level, i) => {
      const clamped = Math.max(0, Math.min(1, level));
      const height = live ? 2 + clamped * maxBar : 2 + 2 * Math.abs(Math.sin(i * .75));
      ctx.fillRect(i * step + pad, (canvas.height - height) / 2, barW, height);
    });
    ctx.globalAlpha = 1;
  }
  function setLiveVoiceprintState(mode, statusText, _badgeText = '', holdMs = 0) {
    const card = $('#liveVoiceprintCard');
    if (card) card.dataset.state = mode;
    const statusEl = $('#callStatus');
    if (statusEl && statusText) statusEl.textContent = statusText;
    if (holdMs > 0) liveVoiceHoldUntil = Date.now() + holdMs;
  }
  function paintLiveVoiceprint(live) {
    paintVoiceBars($('#liveVoiceprintViz'), liveVoiceLevels, live);
  }
  function pushLiveVoiceLevel(level, {active = true, paused = false} = {}) {
    if (!active || paused) {
      liveVoiceLevels.shift();
      liveVoiceLevels.push(0);
      paintLiveVoiceprint(active && !paused);
      return;
    }
    liveVoiceLevels.shift();
    liveVoiceLevels.push(level);
    paintLiveVoiceprint(true);
    if (Date.now() >= liveVoiceHoldUntil) {
      const card = $('#liveVoiceprintCard');
      if (card) card.dataset.state = state.callPhase === 'speaking' ? 'speaking' : 'listening';
    }
  }
  const booth = new Booth(level => {
    if (capture?.enroll && capture.phase === 'recording') {
      if (booth.samples) updateVoiceprintCapture(capture, level);
    } else if (capture && !capture.enroll && capture.phase === 'recording') {
      pushLiveVoiceLevel(level, {active: true, paused: false, source: usbMedia.mode === 'robot' ? 'robot' : 'browser'});
    }
  });
  const selectedFaces = new Set();
  let faceMultiSelect = false;
  const roleLabel = item => ({owner: '主人', family: '家庭成员', guest: '普通访客'})[
    item?.role || (item?.is_owner ? 'owner' : item?.is_family ? 'family' : 'guest')
  ] || '普通访客';
  const isOwner = item => roleLabel(item) === '主人';
  const identityName = item => (isOwner(item) && (state.profile.owner_name || shownOwnerName)) || item?.name || '访客';
  const activeIdentity = () => state.faceUsers.find(item => item.user_id === state.activeUser.user_id) || state.activeUser;
  const ownerChatLabels = new Map();

  function defaultRole(select, profiles) {
    if (!select.dataset.changed) select.value = profiles.some(item => item.role === 'owner' || item.is_owner) ? 'family' : 'owner';
  }
  let chatBusy = false;
  let speaking = false;
  let auditioning = false;
  let videoChat, learning, materials;
  let wakePolicyBlocked = false;
  let selectedLearner = null;
  const learningIdentity = () => selectedLearner || state.activeUser;
  let deferredCue = null;
  let activityVersion = 0;
  let speechRequest;
  let insightRequest = 0;
  let memoryCount = 0;
  let liveAngleTransition;
  let liveAngleQueue = [];
  let bond = focus.computeBondLevel({});
  const motion = window.FirmwareMotion;
  const offscreen = document.createElement('canvas');
  offscreen.width = 480;
  offscreen.height = 270;
  const offCtx = offscreen.getContext('2d');
  const visCanvas = $('#visionCanvas');
  const visCtx = visCanvas.getContext('2d');

  let animFrame = 0;
  let lastTick = 0;
  let manualServoHoldUntil = 0;
  let currentAudio = null;
  let currentAudioUrl = null;
  let speakSeq = 0;
  let audioCtx = null;
  let toneGain;

  const EXPR_TO_ID = {
    idle1: 1, listening: 1,
    idle2: 2, thinking: 2,
    idle3: 3, calm: 3,
    surprise: 4, surprised: 4, alert: 4, posture_alert: 4,
    happy: 5, excited: 5, praise_correct: 5, face_reunion: 5,
    cry: 6, sad: 6,
    speechless: 7, privacy_guard: 7, protective: 7,
    boring: 8, sleepy: 8, idle_decay: 8,
  };
  const PERSONA_FACE_ID = {0: 5, 1: 4, 2: 5, 3: 2};

  function resolveFaceId(exprOrId) {
    if (typeof exprOrId === 'number' && exprOrId >= 1 && exprOrId <= 8) return exprOrId;
    const key = String(exprOrId || '').trim().toLowerCase();
    if (/^[1-8]$/.test(key)) return Number(key);
    return EXPR_TO_ID[key] || 1;
  }

  let usbFaceSent, usbFaceWrite;
  let callHudLevel = -1, callHudSent = -1, callHudWrite;
  let focusRemaining = 25 * 60, focusHudSeconds = -1, focusHudSent = -1, focusHudWrite;
  const usbFaceForPad = () => state.pad?.expression === 'thinking' ? 7 : resolveFaceId(state.pad?.expression);

  async function syncUsbFace() {
    const face = usbFaceForPad();
    if (!state.usbEmotionDisplay || state.view === 'hardware' || face === usbFaceSent || usbFaceWrite) return;
    const write = usbFaceWrite = {};
    try {
      const response = await post('/api/command', {action: 'FACE', animation: face, tab_id: state.usbTabId});
      if (usbFaceWrite === write && response.confirmed) usbFaceSent = face;
    } catch {
      // The next status poll retries after a transient USB failure.
    } finally {
      if (usbFaceWrite === write) {
        usbFaceWrite = null;
        if (face !== usbFaceForPad()) syncUsbFace();
      }
    }
  }

  async function syncCallHud(heartbeat = false) {
    const level = callHudLevel;
    if (!state.usbCallDisplay || callHudWrite ||
        (level === callHudSent && (!heartbeat || level < 0))) return;
    const write = callHudWrite = {};
    try {
      await post('/api/command', {action: 'CALLHUD', level, tab_id: state.usbTabId});
      if (callHudWrite === write) callHudSent = level;
    } catch {
      // The heartbeat retries. Firmware clears the overlay if the link goes away.
    } finally {
      if (callHudWrite === write) {
        callHudWrite = null;
        if (callHudLevel !== level) syncCallHud();
      }
    }
  }

  function setCallHudLevel(level) {
    if (level === callHudLevel) return;
    callHudLevel = level;
    cat?.setCallDisplay?.(level)?.catch(() => {});
    syncCallHud();
  }

  async function syncFocusHud(heartbeat = false) {
    const seconds = focusHudSeconds;
    if (!state.usbFocusDisplay || focusHudWrite ||
        (seconds === focusHudSent && (!heartbeat || seconds < 0))) return;
    const write = focusHudWrite = {};
    try {
      const response = await post('/api/command', {action: 'FOCUSHUD', seconds, tab_id: state.usbTabId});
      if (focusHudWrite === write && response.confirmed) focusHudSent = seconds;
    } catch {
      // The USB status poll renews the focus overlay lease.
    } finally {
      if (focusHudWrite === write) {
        focusHudWrite = null;
        if (focusHudSeconds !== seconds) syncFocusHud();
      }
    }
  }

  function renderFocusHud() {
    const seconds = state.scene === 'study' && state.view !== 'hardware' ? focusRemaining : -1;
    if (seconds === focusHudSeconds) return;
    focusHudSeconds = seconds;
    cat?.setFocusDisplay?.(seconds)?.catch(() => {});
    syncFocusHud();
  }

  function displayFace(decision) {
    if (decision.changed) cat?.playExpression(decision.faceId).catch(() => {});
  }

  let faceTimer;
  function triggerFace(exprOrId, actionId, priority = 'normal') {
    clearTimeout(faceTimer);
    const id = resolveFaceId(exprOrId);
    const decision = governor.request(id, {priority});
    if (decision.reason === 'dwell') {
      const due = governor.snapshot().since + governor.minDwellMs;
      faceTimer = setTimeout(() => displayFace(governor.request(id)), Math.max(1, due - Date.now() + 1));
    }
    displayFace(decision);
    if (motion && Date.now() > manualServoHoldUntil) {
      const origin = {ear: state.angles[0], yaw: state.angles[2], pitch: state.angles[3], random: Math.random};
      if (actionId) motion.play(actionId, origin);
      else if (typeof exprOrId === 'string') motion.playEmotion(exprOrId, origin);
    }
  }

  function playTone(freq = 660, durationMs = 130, type = 'sine') {
    if (usbMedia.mode === 'robot') {
      if (!robotVolume()) {
        $('#voiceState').textContent = '机器人扬声器已静音，未播放提示音。';
        return;
      }
      usbMedia.tone(freq, robotVolume).catch(() => {});
      return;
    }
    if (usbMedia.mode !== 'laptop' || !state.soundOn || !state.volume) return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!audioCtx) {
        audioCtx = new Ctx();
        toneGain = audioCtx.createGain();
        toneGain.gain.value = state.volume / 100;
        toneGain.connect(audioCtx.destination);
      }
      if (audioCtx.state === 'suspended') audioCtx.resume().catch(() => {});
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.type = type;
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.001, audioCtx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.12, audioCtx.currentTime + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + durationMs / 1000);
      osc.connect(gain);
      gain.connect(toneGain);
      osc.start();
      osc.stop(audioCtx.currentTime + durationMs / 1000 + 0.02);
    } catch (_) {}
  }

  function stopVoice() {
    deferredCue = null;
    videoChat?.stopSample();
    cancelSpeechPlayback();
  }

  function cancelSpeechPlayback() {
    speakSeq++;
    speechRequest?.abort();
    speechRequest = null;
    videoChat?.setAnnouncementPlaying(false);
    setSpeaking(false);
    if (currentAudio) {
      try { currentAudio.pause(); currentAudio.currentTime = 0; } catch (_) {}
      currentAudio = null;
    }
    if (currentAudioUrl) {
      URL.revokeObjectURL(currentAudioUrl);
      currentAudioUrl = null;
    }
    $('#voiceState').textContent = voiceReady();
    $('#voiceState').classList.remove('speaking');
  }

  function setSpeaking(active) {
    speaking = active;
    $('#equalizer').classList.toggle('playing', active);
    $('#voiceState').classList.toggle('speaking', active);
    updateDucking();
  }

  function updateDucking() {
    const busy = speaking || auditioning || state.callPhase !== 'idle' || Boolean(capture);
    soundscape.setDucking(busy);
    if (usbMedia.mode !== 'robot' || busy || ambientPreset === 'off' || !robotVolume()) {
      ambientRun?.abort();
      ambientRun = null;
    } else if (!ambientRun) {
      const run = ambientRun = new AbortController();
      const pcm = usbAmbientPcm(ambientPreset);
      (async () => {
        try {
          while (!run.signal.aborted) await usbMedia.play(pcm, robotVolume, run.signal, {ambient: true});
        } catch (err) {
          if (!run.signal.aborted) {
            selectAmbient('off');
            setSpeech('机器人扬声器', err.message);
          }
        }
      })();
    }
  }

  function selectAmbient(preset) {
    if (usbMedia.mode === 'unavailable') preset = 'off';
    if (ambientPreset !== preset) {
      ambientRun?.abort();
      ambientRun = null;
    }
    ambientPreset = preset;
    if (usbMedia.mode === 'laptop') soundscape.setPreset(preset);
    else updateDucking();
    $$('[data-noise]').forEach(btn => {
      const active = btn.dataset.noise === preset;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', String(active));
    });
  }

  async function speakOnline(text, opts = {}) {
    if (!text || (!state.soundOn && !opts.explicit) || usbMedia.mode === 'unavailable') return;
    if (capture || ['connecting', 'thinking', 'speaking'].includes(state.callPhase)) {
      videoChat?.stopSample();
      deferredCue = {text, opts};
      return;
    }
    stopVoice();
    const seq = speakSeq;
    const request = speechRequest = new AbortController();
    const label = $('#voiceState');
    label.textContent = '正在合成语音…';
    const started = source => {
      if (seq !== speakSeq) return;
      videoChat?.setAnnouncementPlaying(true);
      label.textContent = source;
      setSpeaking(true);
    };
    const finish = (message = voiceReady()) => {
      if (seq !== speakSeq) return;
      stopVoice();
      label.textContent = message;
    };
    let blob = opts.blob;
    const local = Boolean(blob || opts.localAudio);
    try {
      if (opts.localAudio) {
        const response = await fetch(opts.localAudio, {signal: request.signal});
        if (response.status === 204) return finish('本机朗读暂不可用');
        if (!response.ok) throw new Error();
        blob = await response.blob();
      } else if (!blob) {
        const response = await fetch('/api/embodied/tts', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          signal: request.signal,
          body: JSON.stringify({text, voice: state.activeVoice, persona_id: opts.personaId ?? state.persona.id}),
        });
        if (response.status === 423) return finish((await response.json()).error || '家长管控已暂停互动');
        if (!response.ok) throw new Error();
        blob = await response.blob();
      }
    } catch {
      if (seq !== speakSeq) return;
      finish(local ? '本机朗读暂不可用' : '所选音色暂不可用');
      return;
    }
    if (seq !== speakSeq) return;
    if (usbMedia.mode === 'robot') {
      try {
        const pcm = await decodeUsbAudio(await blob.arrayBuffer());
        if (request.signal.aborted) return;
        started(local ? '机器人扬声器 · 本机朗读' : '机器人扬声器 · 千问正在说话');
        await usbMedia.play(pcm, robotVolume, request.signal);
        finish();
      } catch { finish('机器人扬声器播放失败'); }
      return;
    }
    currentAudioUrl = URL.createObjectURL(blob);
    const audio = currentAudio = new Audio(currentAudioUrl);
    audio.volume = state.volume / 100;
    audio.onplaying = () => started(local ? '本机正在朗读' : '千问正在说话');
    audio.onended = () => finish();
    audio.onerror = () => finish('语音播放失败');
    try { await audio.play(); }
    catch { finish('请点击页面以启用语音'); }
  }

  function flushCue() {
    if (!deferredCue || capture || ['connecting', 'thinking', 'speaking'].includes(state.callPhase)) return;
    const {text, opts} = deferredCue;
    deferredCue = null;
    speakOnline(text, opts);
  }

  function setSpeech(tag, text) {
    $('#speechTag').textContent = tag;
    $('#speechText').textContent = text;
  }

  function updateAngleHud() {
    const [l, r, y, p] = state.angles.map(v => Math.round(v));
    $('#angleHud').textContent = `L ${l}° · R ${r}° · Y ${y}° · P ${p}°`;
    for (let i = 0; i < 4; i++) {
      const slider = $(`#servoRange${i}`);
      const val = $(`#servoVal${i}`);
      if (slider && document.activeElement !== slider) slider.value = String(Math.round(state.angles[i]));
      if (val) val.textContent = `${Math.round(state.angles[i])}°`;
    }
  }

  function animateMotion(now) {
    const dt = lastTick ? Math.min(now - lastTick, 120) : 0;
    lastTick = now;
    const isTracking = state.cameraOn && ['hand', 'face'].includes(state.track);
    const isManual = state.view === 'hardware' || Date.now() < manualServoHoldUntil;
    if (liveAngleTransition && liveAngleTransition.target === state.angles && !isTracking) {
      const {from, target, start} = liveAngleTransition;
      const progress = Math.min(1, (now - start) / 220);
      cat?.previewAll(from.map((v, i) => v + (target[i] - v) * progress));
      if (progress >= 1) {
        if (liveAngleQueue.length) {
          const nextAngles = liveAngleQueue.shift();
          const prev = state.angles.slice();
          state.angles = nextAngles;
          liveAngleTransition = {from: prev, target: state.angles, start: now};
          updateAngleHud();
        } else {
          liveAngleTransition = null;
        }
      }
    } else if (motion && cat && !isTracking && !isManual && !state.usbConnected) {
      const pose = motion.tick(dt);
      if (pose.angles.some((angle, i) => angle !== state.angles[i])) {
        state.angles = pose.angles.slice();
        cat.previewAll(state.angles);
        updateAngleHud();
      }
    }
    animFrame = requestAnimationFrame(animateMotion);
  }

  function applyPersona(persona, animate = true) {
    if (!persona) return;
    state.persona = persona;
    $('#personaTitle').textContent = persona.name;
    if (persona.theme?.accent) {
      document.documentElement.style.setProperty('--accent', persona.theme.accent);
    }
    if (cat && cat.setTheme && persona.theme) cat.setTheme(persona.theme);
    const faceId = PERSONA_FACE_ID[Number(persona.id)] || resolveFaceId(persona.expression);
    if (animate) triggerFace(faceId, persona.action_id);
    $$('[data-persona]').forEach(btn => {
      btn.classList.toggle('active', Number(btn.dataset.persona) === Number(persona.id));
      btn.setAttribute('aria-pressed', String(Number(btn.dataset.persona) === Number(persona.id)));
    });
  }

  const profileOption = key => state.profile.options?.[key] || PROFILE_OPTIONS[key];
  const replyPresets = () => ({...PROFILE_OPTIONS.max_reply_chars.presets, ...profileOption('max_reply_chars').presets});
  function replyLengthFor(chars) {
    return Object.keys(replyPresets()).reduce((best, key, _, keys) => {
      const presets = replyPresets();
      return Math.abs(chars - presets[key]) < Math.abs(chars - presets[best || keys[0]]) ? key : best || keys[0];
    }, '');
  }
  const profileValue = key => profileDraft[key] ??
    (key === 'max_reply_chars' ? lengthPreview : undefined) ?? state.profile[key];
  function setProfileDraft(key, value) {
    if (JSON.stringify(value) === JSON.stringify(state.profile[key])) delete profileDraft[key];
    else profileDraft[key] = value;
    $('#profileFeedback').textContent = Object.keys(profileDraft).length ? '有未保存的更改' : '';
  }

  function renderProfileChoices(host, options, create) {
    const key = JSON.stringify(options);
    if (host.dataset.options === key) return;
    host.replaceChildren(...options.map(create));
    host.dataset.options = key;
  }

  function renderProfileEditor() {
    const presets = replyPresets();
    const interests = [...new Set([...profileOption('interest_presets'), ...profileValue('interests')])];
    const groups = {
      age_group: profileOption('age_groups'),
      persona_id: PERSONAS.map(p => ({id: p.id, label: p.name, desc: p.desc})),
      speaking_style: profileOption('speaking_styles'),
      reply_length: profileOption('reply_lengths').map(item => ({...item, label: item.label + ' · ' + presets[item.id] + ' 字'})),
      interests: interests.map(interest => ({id: interest, label: interest})),
    };
    for (const [field, options] of Object.entries(groups)) {
      const host = $(`[data-profile-choices="${field}"]`);
      const multiple = field === 'interests';
      renderProfileChoices(host, options, option => {
        const label = document.createElement('label');
        const input = document.createElement('input');
        const caption = document.createElement('span');
        label.className = 'profile-option';
        input.name = field;
        input.type = multiple ? 'checkbox' : 'radio';
        input.value = option.id;
        caption.textContent = option.badge ? `${option.label} · ${option.badge}` : option.label;
        if (option.desc) {
          const description = document.createElement('small');
          description.textContent = option.desc;
          caption.append(description);
        }
        label.append(input, caption);
        return label;
      });
      const value = profileValue(field);
      for (const input of host.querySelectorAll('input')) {
        input.checked = multiple ? value.includes(input.value) : String(value) === input.value;
      }
    }
    for (const id of ['profileOwnerName', 'profilePersonaNote', 'profileReplyChars']) {
      const input = $('#' + id);
      const value = String(profileValue(input.name));
      if (input.value !== value) input.value = value;
    }
    $('#profileReplyValue').textContent = `${profileValue('max_reply_chars')} 字`;
  }

  function renderProfilePreferences() {
    const p = state.profile;
    const chars = lengthPreview ?? p.max_reply_chars;
    const replyLength = lengthPreview == null ? p.reply_length : replyLengthFor(chars);
    const presets = replyPresets();
    const host = $('#settingsReplyPresets');
    renderProfileChoices(host, profileOption('reply_lengths').map(({id, label}) => ({id, label, chars: presets[id]})),
      ({id, label, chars}) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.replyPreset = id;
        button.textContent = `${label} · ${chars} 字`;
        return button;
      });
    for (const button of host.children) button.setAttribute('aria-pressed', String(button.dataset.replyPreset === replyLength));
    $('#settingsReplyChars').value = chars;
    $('#settingsReplyValue').textContent = `${chars} 字`;
    for (const id of ['profileVolume', 'profileEditorVolume', 'usbVolume']) {
      $('#' + id).value = state.volume;
      $('#' + id + 'Value').textContent = `${state.volume}%`;
    }
    const buttons = [
      ['btnSound', state.soundOn, '语音播报', '播报已静音'],
      ['btnMuteVolume', state.volume === 0, '🔇 恢复音量', '🔊 静音'],
    ];
    for (const [id, active, on, off] of buttons) {
      const button = $('#' + id);
      button.classList.toggle('active', active);
      button.setAttribute('aria-pressed', String(active));
      button.textContent = active ? on : off;
    }
    $('#btnOwnerOnly').setAttribute('aria-checked', String(state.ownerOnlyVoice));
    const optionLabel = (key, id) => profileOption(key).find(item => item.id === id)?.label || id;
    $('#profileSummaryName').textContent = p.owner_name || identityName(state.faceUsers.find(isOwner) || state.speakersList.find(isOwner) || {name: '未设置'});
    $('#profileSummaryAge').textContent = optionLabel('age_groups', p.age_group);
    $('#profileSummaryPersona').textContent = state.persona.name;
    $('#profileSummaryStyle').textContent = optionLabel('speaking_styles', p.speaking_style);
    $('#profileSummaryVolume').textContent = `${state.volume}%${state.soundOn ? '' : ' · 播报静音'}`;
    $('#profileSummaryLength').textContent = `${optionLabel('reply_lengths', replyLength)} · ${chars} 字`;
  }

  function applyVolume() {
    state.volume = volumePreview ?? state.profile.volume;
    if (state.volume > 0) lastAudibleVolume = state.volume;
    const gain = state.volume / 100;
    if (currentAudio) currentAudio.volume = gain;
    if (toneGain) toneGain.gain.setTargetAtTime(gain, audioCtx.currentTime, .01);
    videoChat?.setVolume(gain);
    if (usbMedia.mode === 'robot') {
      if (!speechRequest) $('#voiceState').textContent = voiceReady();
      updateDucking();
    }
  }

  function applyProfile(profile, animate) {
    if (!profile || profile.updated_at < state.profile.updated_at) return;
    const previous = state.profile;
    const wasSoundOn = state.soundOn;
    const wasOwnerOnly = state.ownerOnlyVoice;
    state.profile = {...previous, ...profile};
    for (const key of Object.keys(profileDraft)) {
      if (JSON.stringify(previous[key]) !== JSON.stringify(state.profile[key])) delete profileDraft[key];
    }
    if (usbMedia.mode !== 'robot' && previous.volume !== state.profile.volume) volumePreview = undefined;
    if (previous.max_reply_chars !== state.profile.max_reply_chars || previous.reply_length !== state.profile.reply_length) {
      lengthPreview = undefined;
    }
    if (profile.sound_enabled != null) state.soundOn = profile.sound_enabled;
    if (profile.owner_only_voice != null) state.ownerOnlyVoice = profile.owner_only_voice;
    applyVolume();
    if (wasOwnerOnly !== state.ownerOnlyVoice) videoChat?.setOwnerOnly(state.ownerOnlyVoice);
    if (wasSoundOn !== state.soundOn) {
      if (!state.soundOn) stopVoice();
      else $('#voiceState').textContent = voiceReady();
    }
    const id = state.profile.persona_id;
    if (id !== state.persona.id && (profile.persona_id != null)) applyPersona(personaCatalog[id] || PERSONAS[id], animate);
    renderProfileEditor();
  }

  function applyCompanionUpdate(data, {animate = true, legacyFaceUsers, scoped = false} = {}) {
    if (Array.isArray(data.personas) && data.personas.length) {
      personaCatalog = PERSONAS.map(p => data.personas.find(item => item.id === p.id) || p);
    }
    if (data.persona && (data.persona.id !== state.persona.id ||
        data.persona.name !== state.persona.name || JSON.stringify(data.persona.theme) !== JSON.stringify(state.persona.theme))) {
      applyPersona(data.persona, animate);
    } else if (data.persona) state.persona = {...state.persona, ...data.persona};
    if (data.profile) applyProfile(data.profile, animate);
    else if (data.persona) {
      state.profile.persona_id = data.persona.id;
      renderProfileEditor();
    }
    let faceUsers = data.face_users ?? legacyFaceUsers;
    const active = data.active_user;
    if (scoped && Array.isArray(faceUsers) && (active?.role === 'guest' || active?.user_id === 'guest') &&
        faceUsers.every(user => user.user_id === active.user_id)) {
      // Guest turns can return only the current face, not the device's full enrollment list.
      if (faceUsers.length) {
        const [face] = faceUsers;
        faceUsers = state.faceUsers.some(user => user.user_id === face.user_id)
          ? state.faceUsers.map(user => user.user_id === face.user_id ? face : user)
          : [...state.faceUsers, face];
      } else faceUsers = state.faceUsers;
    }
    syncActiveIdentityUI({...data, face_users: faceUsers});
  }

  function saveProfile(patch, feedback, onSaved) {
    const status = $(feedback);
    status.textContent = '正在保存…';
    const write = profileWrites.then(async () => {
      const data = await post('/api/embodied/profile', patch);
      onSaved?.();
      applyCompanionUpdate({...data, profile: {...patch, ...data.profile}});
      renderMemory(data.memory);
      if (['owner_name', 'age_group', 'persona_id', 'speaking_style', 'reply_length', 'max_reply_chars',
        'interests', 'custom_persona_note'].some(key => key in patch)) videoChat?.refreshContext();
      status.textContent = '已保存';
    });
    profileWrites = write.catch(err => {
      status.textContent = '未保存 · ' + err.message;
      if (!$('#settingsDialog').open) $('#voiceHint').textContent = status.textContent;
    });
    return write;
  }

  function setChatLabel(label, meta) {
    if (typeof meta === 'function') ownerChatLabels.set(label, meta);
    else ownerChatLabels.delete(label);
    label.textContent = typeof meta === 'function' ? meta() : meta;
  }

  function appendChat(role, text, meta = '', blocked = false) {
    const log = $('#chatLog');
    const div = document.createElement('div');
    div.className = `msg ${role}` + (blocked ? ' blocked' : '');
    if (meta) {
      const label = document.createElement('span');
      label.className = 'msg-meta';
      setChatLabel(label, meta);
      div.append(label);
    }
    const body = document.createElement('span');
    body.className = 'msg-body';
    body.textContent = text;
    div.append(body);
    log.appendChild(div);
    log.scrollTop = log.scrollHeight;
    return div;
  }

  function renderRadar(emo) {
    if (!emo) return;
    state.pad = emo;
    syncUsbFace();
    displayFace(governor.fromEmotion(emo));
    const svg = $('#padRadar');
    const cx = 105, cy = 96, R = 60;
    const norm = v => Math.max(0.08, Math.min(1, (v + 1) / 2));
    const axes = [
      {label: 'P 愉悦', angle: -Math.PI / 2, val: norm(emo.p)},
      {label: 'A 激活', angle: Math.PI / 6, val: norm(emo.a)},
      {label: 'D 支配', angle: (5 * Math.PI) / 6, val: norm(emo.d)},
    ];
    const pt = (ang, ratio) => [cx + Math.cos(ang) * R * ratio, cy + Math.sin(ang) * R * ratio];
    const rings = [0.33, 0.66, 1].map(r => {
      const pts = axes.map(a => pt(a.angle, r).map(n => n.toFixed(1)).join(',')).join(' ');
      return `<polygon points="${pts}" fill="none" stroke="rgba(29,50,44,0.16)" stroke-width="1"/>`;
    }).join('');
    const spokes = axes.map(a => {
      const [x, y] = pt(a.angle, 1);
      const [lx, ly] = pt(a.angle, 1.26);
      return `<line x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="rgba(29,50,44,0.16)"/>
              <text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="middle" dominant-baseline="middle" font-size="10.5" font-weight="700" fill="#1d322c">${a.label}</text>`;
    }).join('');
    const polyPts = axes.map(a => pt(a.angle, a.val).map(n => n.toFixed(1)).join(',')).join(' ');
    const dots = axes.map(a => {
      const [x, y] = pt(a.angle, a.val);
      return `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.6" fill="#165e52"/>`;
    }).join('');
    svg.innerHTML = `${rings}${spokes}<polygon points="${polyPts}" fill="rgba(22,94,82,0.22)" stroke="#165e52" stroke-width="2"/>${dots}`;

    $('#padLabel').textContent = emo.label || '平静惬意';
    const pct = v => `${Math.round(((v + 1) / 2) * 100)}%`;
    $('#barP').style.width = pct(emo.p); $('#valP').textContent = Number(emo.p).toFixed(2);
    $('#barA').style.width = pct(emo.a); $('#valA').textContent = Number(emo.a).toFixed(2);
    $('#barD').style.width = pct(emo.d); $('#valD').textContent = Number(emo.d).toFixed(2);
  }

  function renderMemory(snapshot) {
    if (!snapshot) return;
    const c = snapshot.counts || {core: 0, episodic: 0, working: 0};
    memoryCount = c.core + c.episodic + c.working;
    $('#cntCore').textContent = c.core;
    $('#cntEpisodic').textContent = c.episodic;
    $('#cntWorking').textContent = c.working;

    const fill = (sel, rows, fmt) => {
      const el = $(sel);
      el.innerHTML = '';
      if (!rows || !rows.length) {
        const li = document.createElement('li');
        li.className = 'empty';
        li.textContent = '暂无记录';
        el.appendChild(li);
        return;
      }
      rows.slice(0, 8).forEach(r => {
        const li = document.createElement('li');
        li.textContent = fmt(r);
        el.appendChild(li);
      });
    };
    fill('#listCore', snapshot.core, r => `${r.key}：${r.value}`);
    fill('#listEpisodic', snapshot.episodic, r => `[${r.category}] ${r.summary}`);
    fill('#listWorking', snapshot.working, r => `${r.role}：${r.text}`);
  }

  function renderTraces(traces) {
    if (!traces) return;
    const box = $('#mcpStream');
    box.innerHTML = '';
    if (!traces.length) {
      box.innerHTML = '<div class="muted">等待 Embodied-MCP 工具调用…</div>';
      return;
    }
    traces.forEach(t => {
      const div = document.createElement('div');
      div.className = 'trace-item' + (t.guard_check === 'BLOCKED' ? ' blocked' : '');
      const cls = t.guard_check === 'BLOCKED' ? 'blocked' : 'pass';
      div.innerHTML = `
        <div class="trace-top">
          <span class="trace-tag ${cls}"></span>
          <span class="trace-tool"></span>
          <span class="trace-time"></span>
        </div>
        <div class="trace-summary"></div>`;
      div.querySelector('.trace-tag').textContent = t.guard_check;
      div.querySelector('.trace-tool').textContent = t.tool;
      div.querySelector('.trace-time').textContent = t.latency_ms + 'ms';
      div.querySelector('.trace-summary').textContent = t.summary;
      box.appendChild(div);
    });
  }

  function isIdentityReady() {
    return state.faceCount > 0 && state.speakerCount > 0;
  }

  function syncIdentityStatus() {
    const hasFace = state.faceCount > 0;
    const hasVoice = state.speakerCount > 0;
    const ready = hasFace && hasVoice;
    const dot = $('#settingsDot');
    if (dot) dot.hidden = ready && state.profile.configured;
    const faceBadge = $('#badgeFaceState');
    if (faceBadge) {
      faceBadge.textContent = hasFace ? `人脸 · 已录入 ${state.faceCount} 人` : '人脸 · 未录入';
      faceBadge.className = 'status-badge' + (hasFace ? ' active' : '');
    }
    const voiceBadge = $('#badgeVoiceState');
    if (voiceBadge) {
      voiceBadge.textContent = hasVoice ? `声纹 · 已录入 ${state.speakerCount} 人` : '声纹 · 未录入';
      voiceBadge.className = 'status-badge' + (hasVoice ? ' active' : '');
    }
    const title = $('#onboardingTitle');
    const desc = $('#onboardingDesc');
    if (title && desc) {
      if (ready) {
        title.textContent = '人脸与声纹均已录入完成';
        desc.textContent = '知学侠已经认识你的脸和声音了，现在可以点击下方按钮开始互动体验。';
      } else {
        title.textContent = '初次见面，先录入人脸和声纹吧';
        desc.textContent = '完成人脸和声纹录入后，即可解锁对话、语音与专注门禁功能（本机持久化保存，不会丢失）。';
      }
    }
    const doneBtn = $('#btnIdentityDone');
    if (doneBtn) doneBtn.textContent = ready ? '完成并开始体验' : '稍后再说';
    const clearFacesBtn = $('#btnClearFaces');
    if (clearFacesBtn) clearFacesBtn.disabled = !hasFace;

    const faceSummary = $('#settingsFaceSummary');
    if (faceSummary) {
      faceSummary.textContent = hasFace
        ? `人脸（${state.faceCount}人）：` + state.faceUsers.map(u => roleLabel(u) + '·' + identityName(u)).join('、')
        : '人脸：尚未录入';
    }
    const voiceSummary = $('#settingsVoiceSummary');
    if (voiceSummary) {
      voiceSummary.textContent = hasVoice
        ? `声纹（${state.speakerCount}人）：` + state.speakersList.map(s => roleLabel(s) + '·' + identityName(s)).join('、')
        : '声纹：尚未录入';
    }

    const gateBanner = $('#identityGateBanner');
    const gateText = $('#identityGateText');
    if (gateBanner) gateBanner.hidden = ready;
    if (gateText && !ready) {
      gateText.textContent = !hasFace && !hasVoice
        ? '还需录入人脸和声纹，完成后即可使用文字对话、单句语音与实时对话功能。'
        : !hasFace
          ? '声纹已录入，还需录入人脸即可解锁全部对话功能。'
          : '人脸已录入，还需录入声纹即可解锁全部对话功能。';
    }
    const chatInput = $('#chatInput');
    if (chatInput) {
      chatInput.disabled = !ready;
      chatInput.placeholder = ready ? '输入消息，或试试「核验：月亮会发光吗？」' : '请先点击上方「先去录入」完成人脸与声纹录入…';
    }
    const chatBtn = $('#chatForm button');
    if (chatBtn) chatBtn.disabled = !ready || chatBusy || Boolean(capture);
    const voiceBtn = $('#btnVoiceChat');
    if (voiceBtn) voiceBtn.disabled = !ready || state.callPhase !== 'idle';
    videoChat?.syncControls?.();
  }

  let shownOwnerName;
  let activeIdentityKey;
  let reloadMemoryGraph;
  let syncGraphIdentity;
  function syncEnrollmentNames() {
    const ownerName = profileValue('owner_name') || shownOwnerName || '';
    for (const [selector, role, placeholder] of [
      ['#faceNameInput', '#faceRole', '输入称呼（如：小明）'],
      ['#speakerName', '#speakerRole', '声纹称呼'],
    ]) {
      const input = $(selector);
      const name = $(role).value === 'owner' ? ownerName : '';
      input.placeholder = name || placeholder;
      if (!input.value.trim() || input.value === input.dataset.autofill) {
        input.value = name;
        input.dataset.autofill = name;
      }
    }
  }

  function syncActiveIdentityUI({active_user: user, face_users: faceUsers, speakers}) {
    const facesChanged = Array.isArray(faceUsers) && JSON.stringify(faceUsers) !== JSON.stringify(state.faceUsers);
    const speakersChanged = Array.isArray(speakers) && JSON.stringify(speakers) !== JSON.stringify(state.speakersList);
    if (facesChanged) {
      state.faceUsers = faceUsers.slice();
      state.faceCount = faceUsers.length;
      for (const uid of selectedFaces) {
        if (!faceUsers.some(item => item.user_id === uid)) selectedFaces.delete(uid);
      }
      defaultRole($('#faceRole'), faceUsers);
      $('#faceUserCount').textContent = `${faceUsers.length}人`;
    }
    const ownerName = state.profile.owner_name ||
      (state.faceUsers.find(isOwner)?.name || (speakers ?? state.speakersList).find(isOwner)?.name || '');
    const ownerChanged = ownerName !== shownOwnerName;
    shownOwnerName = ownerName;
    if (facesChanged || ownerChanged) renderFaceSelection();
    if (speakersChanged || ownerChanged) renderSpeakers(speakers ?? state.speakersList);
    if (user) state.activeUser = user;
    const active = state.activeUser;
    const activeName = activeIdentityName();
    $('#userTag').textContent = activeName;
    $('#memoryIdentity').textContent = activeName;
    const topOwner = $('#topOwnerName');
    topOwner.hidden = !ownerName;
    topOwner.textContent = ownerName ? '主人 · ' + ownerName : '';
    const ownerBadge = $('#stageOwnerName');
    ownerBadge.hidden = !ownerName || isOwner(activeIdentity());
    ownerBadge.textContent = topOwner.textContent;
    if (ownerChanged) {
      for (const [label, display] of ownerChatLabels) label.textContent = display();
      if (state.cameraOn && state.lastOverlay) renderVisionLegend();
      syncGraphIdentity?.();
    }
    const key = JSON.stringify([active.user_id, activeName]);
    if (activeIdentityKey !== key || ownerChanged) {
      const switched = activeIdentityKey != null;
      activeIdentityKey = key;
      $('#insightStatus').textContent = activeName + ' · 正在更新陪伴记录…';
      learningSessionReady?.then(() => {
        if (selectedLearner) return;
        learning?.identityChanged();
        if (state.view === 'education') materials?.reset();
      });
      refreshInsightsSoon();
      if (switched && state.view === 'cognition') refreshMemory().catch(err => setSpeech('记忆', err.message));
      reloadMemoryGraph?.();
    }
    syncEnrollmentNames();
    syncIdentityStatus();
    renderProfilePreferences();
  }

  function activeIdentityName() {
    return identityName(activeIdentity());
  }

  function labelIdentity(identity, prefix = '') {
    const display = () => prefix + identityName(identity);
    return isOwner(identity) ? display : display();
  }

  function renderFaceSelection() {
    const host = $('#faceUserList');
    host.replaceChildren();
    if (!state.faceUsers.length) host.textContent = '尚未录入人脸';
    for (const item of state.faceUsers) {
      const selected = selectedFaces.has(item.user_id);
      const chip = document.createElement('span');
      chip.className = 'identity-chip' + (selected ? ' selected' : '');
      const pick = document.createElement('button');
      pick.type = 'button';
      pick.className = 'face-pick';
      pick.dataset.pickFace = item.user_id;
      pick.setAttribute('aria-pressed', String(selected));
      pick.textContent = identityName(item);
      const role = document.createElement('span');
      role.className = 'identity-role ' + (item.role || '');
      role.textContent = roleLabel(item);
      pick.append(role);
      const samples = document.createElement('span');
      samples.className = 'chip-meta';
      samples.textContent = `${item.embedding_count || item.samples || 0} 帧样本`;
      samples.title = item.embedding_count ? '已保留的多角度深度特征' : '已保留的灰度特征模板';
      pick.append(samples);
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'chip-del';
      del.dataset.faceUser = item.user_id;
      del.textContent = '×';
      del.setAttribute('aria-label', '删除人脸 ' + identityName(item));
      chip.append(pick, del);
      host.append(chip);
    }
    const count = selectedFaces.size;
    const all = count > 0 && count === state.faceUsers.length;
    $('#faceSingleMode').setAttribute('aria-pressed', String(!faceMultiSelect));
    $('#faceMultiMode').setAttribute('aria-pressed', String(faceMultiSelect));
    $('#faceSelectAll').hidden = !faceMultiSelect;
    $('#faceSelectAll').disabled = !state.faceUsers.length;
    $('#faceSelectAll').textContent = all ? '取消全选' : '全选';
    $('#faceSelectionCount').textContent = count ? `已选 ${count} 人` : '未选择';
    $('#faceActivate').disabled = faceMultiSelect || count !== 1;
    const renameForm = $('#faceRenameForm');
    const renameUser = !faceMultiSelect && count === 1 && state.faceUsers.find(item => selectedFaces.has(item.user_id));
    renameForm.hidden = !renameUser;
    if (renameUser) {
      const field = $('#faceRenameName');
      if (field.dataset.userId !== renameUser.user_id || field.dataset.savedName !== renameUser.name) {
        field.value = renameUser.name;
        field.dataset.userId = renameUser.user_id;
        field.dataset.savedName = renameUser.name;
      }
    }
    for (const id of ['faceSetOwner', 'faceSetFamily', 'faceDeleteSelected']) $('#' + id).disabled = !count;
  }

  async function api(url, opts) {
    const resp = await fetch(url, opts);
    if (!resp.ok) {
      const data = await resp.json().catch(() => ({}));
      throw Object.assign(new Error(data.error || `请求失败（HTTP ${resp.status}）`), {status: resp.status});
    }
    return resp.json();
  }

  function onAction(button, perform) {
    button.addEventListener('click', async () => {
      button.disabled = true;
      try { await perform(); }
      catch (err) { setSpeech(button.textContent, err.message); }
      finally { button.disabled = false; }
    });
  }

  function post(url, data, signal) {
    return api(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data), signal});
  }

  async function refreshMemory() {
    const uid = state.activeUser.user_id;
    const key = activeIdentityKey;
    const data = await api(`/api/embodied/memory?user_id=${encodeURIComponent(uid)}`);
    if (activeIdentityKey === key) renderMemory(data.snapshot);
  }

  // --- Camera & Vision HUD ---
  function drawHud() {
    const robot = Boolean(visionUsbCamera);
    const video = robot ? $('#camRobotPreview') : $('#camVideo');
    const rect = visCanvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const dpr = window.devicePixelRatio || 1;
    const pixelsW = Math.max(1, Math.round(rect.width * dpr));
    const pixelsH = Math.max(1, Math.round(rect.height * dpr));
    if (visCanvas.width !== pixelsW) visCanvas.width = pixelsW;
    if (visCanvas.height !== pixelsH) visCanvas.height = pixelsH;
    visCtx.setTransform(pixelsW / rect.width, 0, 0, pixelsH / rect.height, 0, 0);
    visCtx.clearRect(0, 0, rect.width, rect.height);
    const width = robot ? video.naturalWidth : video.videoWidth;
    const height = robot ? video.naturalHeight : video.videoHeight;
    if (!state.cameraOn || !width || !height || (!robot && video.readyState < 2)) return;
    // Match the mirrored preview with object-fit: contain.
    const fit = Math.min(rect.width / width, rect.height / height);
    const W = width * fit, H = height * fit;
    const xAt = (x, w = 0) => (1 - x - w) * W;
    visCtx.translate((rect.width - W) / 2, (rect.height - H) / 2);

    const ov = state.lastOverlay;
    if (!ov) return;

    if (state.track === 'hand' && ov.hand_points?.length) {
      visCtx.fillStyle = '#38ef7d';
      ov.hand_points.forEach(([x, y]) => {
        visCtx.beginPath();
        visCtx.arc(xAt(x), y * H, 4, 0, Math.PI * 2);
        visCtx.fill();
      });
    }

    if (state.track === 'hand' && ov.hand_angles?.center) {
      const [x, y] = ov.hand_angles.center;
      visCtx.strokeStyle = '#fff';
      visCtx.beginPath();
      visCtx.arc(xAt(x), y * H, 10, 0, 2 * Math.PI);
      visCtx.stroke();
    }
    if (state.track === 'face' && ov.face?.detected) {
      const faceList = ov.face.faces?.length ? ov.face.faces : (ov.face.box ? [ov.face] : []);
      const palette = ['#4ade80', '#38bdf8', '#a78bfa', '#fb923c'];
      faceList.forEach((f, idx) => {
        if (!f.box) return;
        const [bx, by, bw, bh] = f.box;
        const color = f.user_id ? (f.confirmed ? palette[idx % palette.length] : '#facc15') : '#f87171';
        visCtx.strokeStyle = color;
        visCtx.lineWidth = 2.5;
        visCtx.strokeRect(xAt(bx, bw), by * H, bw * W, bh * H);
        const score = f.match_metric === 'cosine' ? `相似度 ${Math.round(f.confidence * 100)}%` : `距离 ${Math.round(f.confidence || 0)}`;
        const identity = state.faceUsers.find(item => item.user_id === f.user_id) || f;
        const label = f.user_id
          ? `${roleLabel(identity)} · ${identityName(identity)} (${score})`
          : '陌生人';
        visCtx.fillStyle = 'rgba(15, 25, 22, 0.84)';
        visCtx.font = 'bold 13px sans-serif';
        const width = visCtx.measureText(label).width + 12;
        const left = Math.max(0, Math.min(W - width, xAt(bx, bw)));
        visCtx.fillRect(left, Math.max(0, by * H - 24), width, 22);
        visCtx.fillStyle = '#fff';
        visCtx.font = 'bold 13px sans-serif';
        visCtx.fillText(label, left + 6, Math.max(15, by * H - 8));
      });
    }

    if (state.aruco && ov.aruco?.markers) {
      ov.aruco.markers.forEach(m => {
        if (!m.corners || m.corners.length !== 4) return;
        visCtx.strokeStyle = m.known ? '#00f5a0' : '#f97316';
        visCtx.lineWidth = 3;
        visCtx.beginPath();
        m.corners.forEach(([x, y], i) => (i === 0 ? visCtx.moveTo(xAt(x), y * H) : visCtx.lineTo(xAt(x), y * H)));
        visCtx.closePath();
        visCtx.stroke();
        const [cx, cy] = m.center;
        visCtx.fillStyle = '#00f5a0';
        visCtx.font = 'bold 14px monospace';
        visCtx.fillText(`ArUco #${m.id} ${m.persona_name || ''}`, Math.max(4, Math.min(W - 118, xAt(cx) - 40)), cy * H - 12);
      });
    }

    if (state.scene === 'study' && ov.posture?.detected) {
      if (ov.posture.face_box) {
        const [x, y, w, h] = ov.posture.face_box;
        visCtx.strokeStyle = ov.posture.status === 'good' ? '#38bdf8' : '#ef4444';
        visCtx.strokeRect(xAt(x, w), y * H, w * W, h * H);
      }
      const bad = ov.posture.status !== 'good' && ov.posture.status !== 'absent';
      if (ov.posture.eye_centers?.length === 2) {
        const [[x1, y1], [x2, y2]] = ov.posture.eye_centers;
        visCtx.strokeStyle = bad ? '#ef4444' : '#38bdf8';
        visCtx.lineWidth = 2.5;
        visCtx.beginPath();
        visCtx.moveTo(xAt(x1), y1 * H);
        visCtx.lineTo(xAt(x2), y2 * H);
        visCtx.stroke();
      }
      if (bad) {
        visCtx.strokeStyle = '#ef4444';
        visCtx.lineWidth = 6;
        visCtx.strokeRect(3, 3, W - 6, H - 6);
        visCtx.fillStyle = '#fff';
        visCtx.font = 'bold 15px sans-serif';
        visCtx.fillText('坐姿提醒', 12, 24);
      }
    }
  }

  function renderLoop(request) {
    if (state.cameraOn && request === cameraRequest) {
      drawHud();
      requestAnimationFrame(() => renderLoop(request));
    }
  }

  async function captureJpegBlob(track) {
    const video = $('#camVideo');
    if (!state.cameraOn || video.readyState < 2) return null;
    const scale = track === 'expression' && video.videoWidth && video.videoHeight
      ? Math.min(1, 640 / Math.max(video.videoWidth, video.videoHeight)) : 0;
    const width = scale ? Math.max(1, Math.round(video.videoWidth * scale)) : 480;
    const height = scale ? Math.max(1, Math.round(video.videoHeight * scale)) : 270;
    if (offscreen.width !== width) offscreen.width = width;
    if (offscreen.height !== height) offscreen.height = height;
    offCtx.drawImage(video, 0, 0, offscreen.width, offscreen.height);
    return new Promise(resolve => offscreen.toBlob(resolve, 'image/jpeg', 0.78));
  }

  async function visionStep(robotBlob) {
    if (!state.cameraOn || state.busy) return;
    const request = cameraRequest;
    const {scene, track} = state;
    state.busy = true;
    try {
      const blob = robotBlob || await captureJpegBlob(track);
      if (!blob || request !== cameraRequest || scene !== state.scene || track !== state.track) return;
      const qs = new URLSearchParams({
        track,
        aruco: state.aruco ? '1' : '0',
        posture: state.scene === 'study' ? '1' : '0',
        yaw: String(Math.round(state.angles[2])),
        pitch: String(Math.round(state.angles[3])),
      });
      const resp = await fetch(`/api/embodied/vision?${qs}`, {
        method: 'POST',
        headers: {'Content-Type': 'image/jpeg'},
        body: blob,
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || '视觉识别暂不可用');
      if (request !== cameraRequest || scene !== state.scene || track !== state.track) return;
      state.lastOverlay = data;
      const marker = data.aruco?.markers?.[0];
      $('#arucoStatus').textContent = !state.aruco ? '角色卡识别已关闭' : marker ? `ArUco #${marker.id} · ${marker.persona_name || '未知卡片'}` : '等待角色卡片';
      if (data.proactive_event) showEvent(data.proactive_event);
      const previousUserId = state.activeUser.user_id;
      if (data.active_user || data.profile) applyCompanionUpdate(data);
      if (previousUserId !== state.activeUser.user_id) refreshMemory().catch(err => setSpeech('记忆', err.message));

      const followAngles = state.track === 'hand' ? data.hand_angles : (state.track === 'face' ? data.face?.angles : null);
      if (followAngles && cat && Date.now() >= manualServoHoldUntil) {
        state.angles[2] = followAngles.yaw;
        state.angles[3] = followAngles.pitch;
        cat.previewAll(state.angles);
        updateAngleHud();
        if (state.usbConnected) queueTracking(followAngles, request);
      }

      if (data.aruco?.switched && data.persona) {
        videoChat.refreshContext();
        setSpeech(`ArUco #${data.persona.id} 角色切换`, data.persona.greeting);
        speakOnline(data.persona.greeting, {personaId: data.persona.id});
        refreshMemory().catch(err => setSpeech('记忆', err.message));
      }
      if (data.active_user?.user_id && data.active_user.user_id !== 'guest') $('#introBanner').hidden = true;
      if (data.reunion_greeting) {
        $('#introBanner').hidden = true;
        triggerFace(5, 1);
        setSpeech('端侧人脸识别 · 记忆召回', data.reunion_greeting);
        speakOnline(data.reunion_greeting);
        refreshMemory().catch(err => setSpeech('记忆', err.message));
      }
      if (state.scene === 'study' && data.posture) {
        const badge = $('#postureBadge');
        const st = data.posture.status;
        const bad = data.posture.detected && st !== 'good';
        badge.className = 'status-badge ' + (bad ? 'alert' : 'active');
        badge.textContent = bad
          ? `护眼预警：${data.posture.message}`
          : `学习端正 (${Math.round(data.posture.metrics?.focus_seconds || 0)}s)`;
        if (!data.posture.detected) badge.textContent = '护眼守护 · 等待入镜';
        if (data.posture.alert_triggered) {
          triggerFace(4, 8, 'urgent');
          setSpeech('专注学习 · 护眼提醒', data.posture.message);
          speakOnline(data.posture.message);
          refreshMemory().catch(err => setSpeech('记忆', err.message));
        }
      }
      renderRadar(data.emotion);
      renderTraces(data.traces);

      renderVisionLegend();
    } catch (err) {
      if (request === cameraRequest) {
        $('#camLegend').textContent = err.message;
        if (state.track === 'expression') {
          state.lastOverlay = null;
          renderExpressionObservation();
        }
      }
    } finally {
      state.busy = false;
      scheduleVision();
    }
  }

  function renderVisionLegend() {
    const face = state.lastOverlay?.face;
    const faces = face?.faces?.length ? face.faces : face?.detected ? [face] : [];
    const names = new Set(faces.filter(item => item.user_id)
      .map(item => identityName(state.faceUsers.find(user => user.user_id === item.user_id) || item)));
    const faceLegend = faces.length
      ? `FACE ${faces.length}人` + (names.size ? `(${[...names].join('、')})` : '')
      : 'FACE LBPH';
    const mode = {hand: 'HAND 21-PT', face: faceLegend, expression: '端侧表情观察', off: 'IDLE'}[state.track];
    const scene = state.scene === 'study' ? '学习护眼ON' : '自由陪伴';
    const source = visionUsbCamera ? '机器人摄像头 | ' : '';
    $('#camLegend').textContent = `${source}${scene} | ${mode} | ArUco:${state.aruco ? 'ON' : 'OFF'}`;
    renderExpressionObservation();
  }

  function renderExpressionObservation() {
    const line = $('#expressionObservation');
    line.hidden = state.track !== 'expression';
    if (line.hidden) return;
    const expression = state.lastOverlay?.face_expression;
    const descriptions = {angry: '皱眉样', disgust: '皱鼻样', fearful: '紧张样', happy: '微笑样',
      neutral: '自然表情', sad: '嘴角下垂样', surprised: '惊讶样'};
    const messages = {no_face: '请让一张脸正对镜头。', multiple_faces: '请保持画面里只有一张脸。',
      poor_quality: '请靠近一点，保持光线均匀并正对镜头。', uncertain: '暂时看不清表情，可以换个角度。',
      model_missing: '表情模型未安装。请运行模型安装脚本后重试。',
      detector_missing: '人脸关键点模型未就绪，请安装模型后重启服务。',
      detector_error: '本帧无法定位人脸，可以调整镜头后重试。',
      model_error: '表情模型无法运行，请校验模型并重启服务。'};
    const label = descriptions[expression?.label];
    const text = expression?.status === 'observed' && label ? '当前外观 · ' + label :
      messages[expression?.status] || (state.cameraOn ? '正在观察…' : '开启摄像头后，可在本机观察单人的表情外观。');
    if (line.textContent !== text) line.textContent = text;
  }

  let faceEnrollment = null;

  function showFaceBackend(backend = 'haar+lbph') {
    const label = backend === 'yunet+sface' ? '端侧深度' : '端侧基础';
    $('#faceBackend').textContent = `${backend} · ${label}`;
  }

  function faceEnrollControls(active) {
    for (const id of ['btnEnrollFace', 'btnQuickEnrollFace', 'faceRole', 'faceNameInput']) {
      $('#' + id).disabled = active;
    }
    $('#btnCancelFaceEnroll').hidden = !active;
    if (!active) $('#faceEnrollGuide').hidden = true;
  }

  function cancelFaceEnrollment() {
    if (!faceEnrollment) return;
    const controller = faceEnrollment.controller;
    faceEnrollment = null;
    controller.abort();
    faceEnrollControls(false);
    $('#faceEnrollHint').textContent = '已取消本轮采集。';
  }

  function faceEnrollWait(ms, signal) {
    return new Promise((resolve, reject) => {
      if (signal.aborted) return reject(signal.reason);
      const timer = setTimeout(() => {
        signal.removeEventListener('abort', abort);
        resolve();
      }, ms);
      function abort() {
        clearTimeout(timer);
        reject(signal.reason);
      }
      signal.addEventListener('abort', abort, {once: true});
    });
  }

  async function enrollFace(guided) {
    if (faceEnrollment) return;
    const nameInput = $('#faceNameInput');
    const roleSelect = $('#faceRole');
    const name = nameInput.value.trim();
    const hint = $('#faceEnrollHint');
    if (capture?.enroll && usbMedia.mode === 'robot') {
      hint.textContent = '请等声纹录入完成后再录入人脸。';
      return;
    }
    if (!name) {
      hint.textContent = '请先填写称呼（例如：小禾）。';
      nameInput.focus();
      return;
    }
    const role = roleSelect.dataset.changed ? roleSelect.value : undefined;
    const run = {controller: new AbortController()};
    const {signal} = run.controller;
    faceEnrollment = run;
    faceEnrollControls(true);
    try {
      const needsCamera = !state.enrollCameraOn;
      hint.textContent = needsCamera ? '正在打开摄像头…' : '准备采集人脸…';
      if (!(await startEnrollCamera()) || signal.aborted) return;
      const video = $('#enrollCamVideo');
      const robot = Boolean(enrollUsbCamera);
      let ctx, canvas, lastFrame;
      if (!robot) {
        for (let tries = 0; tries < 20 && (video.readyState < 2 || !video.videoWidth); tries++) {
          await faceEnrollWait(80, signal);
        }
        signal.throwIfAborted();
        if (!video.videoWidth || !video.videoHeight || video.readyState < 2) {
          throw new Error('还没有收到摄像头画面，请重试。');
        }
        // Preserve the camera's aspect ratio for landmark detection and alignment.
        canvas = document.createElement('canvas');
        canvas.width = Math.min(640, video.videoWidth);
        canvas.height = Math.round(canvas.width * video.videoHeight / video.videoWidth);
        ctx = canvas.getContext('2d');
      }
      const poses = guided ? ['请正视镜头', '请微微向左转头', '请微微向右转头'] : ['请保持当前角度'];
      const images = [];
      const step = $('#faceGuideStep'), count = $('#faceGuideCountdown'), progress = $('#faceGuideProgress');
      progress.max = guided ? 6 : 1;
      progress.value = 0;
      $('#faceEnrollGuide').hidden = false;
      for (const [index, pose] of poses.entries()) {
        step.textContent = `${index + 1} / ${poses.length}`;
        $('#faceGuidePose').textContent = pose;
        for (let remaining = guided ? 3 : 1; remaining > 0; remaining--) {
          count.textContent = `${remaining}s`;
          await faceEnrollWait(1000, signal);
        }
        count.textContent = '抓拍';
        if (robot) lastFrame = enrollUsbFrame; // Wait for a frame taken after the pose countdown.
        for (let frame = 0; frame < (guided ? 2 : 1); frame++) {
          signal.throwIfAborted();
          if (robot) {
            for (let tries = 0; tries < 50 && (!enrollUsbFrame || enrollUsbFrame === lastFrame); tries++) {
              await faceEnrollWait(80, signal);
            }
            if (!enrollUsbFrame || enrollUsbFrame === lastFrame) throw new Error('未收到机器人摄像头的新画面，请重试。');
            lastFrame = enrollUsbFrame;
            images.push('data:image/jpeg;base64,' + toBase64(new Uint8Array(await lastFrame.arrayBuffer())));
          } else {
            ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
            images.push(canvas.toDataURL('image/jpeg', .82));
          }
          progress.value = images.length;
          await faceEnrollWait(180, signal);
        }
      }
      $('#faceGuidePose').textContent = '正在本机提取特征…';
      count.textContent = '';
      // No more frames to cancel once the server starts writing the profile.
      $('#btnCancelFaceEnroll').hidden = true;
      const res = await post('/api/embodied/face/enroll', {name, images, role}, signal);
      if (signal.aborted) return;
      videoChat.refreshContext();
      showFaceBackend(res.backend);
      delete roleSelect.dataset.changed;
      nameInput.value = '';
      if (isOwner(res)) delete profileDraft.owner_name;
      applyCompanionUpdate(res, {legacyFaceUsers: res.users});
      renderMemory(res.memory);
      renderRadar(res.emotion);
      renderTraces(res.traces);
      refreshInsightsSoon();
      const retained = res.accepted_samples < images.length ? `本次保留 ${res.accepted_samples}/${images.length} 帧。` : '';
      const msg = res.updated
        ? `已为 ${res.name} 补充${guided ? '多角度' : '当前角度'}特征，未新增重复档案。`
        : `已经记住你啦，${res.name}！`;
      hint.textContent = msg + retained;
      setSpeech('人脸录入成功', msg);
      speakOnline(msg);
    } catch (err) {
      if (!signal.aborted) {
        hint.textContent = err.message;
        setSpeech('人脸录入提示', err.message);
      }
    } finally {
      if (faceEnrollment === run) {
        faceEnrollment = null;
        faceEnrollControls(false);
      }
    }
  }

  let enrollCameraRequest = 0, enrollUsbCamera, enrollUsbFrame;
  const enrollPreview = usbCameraPreview($('#enrollCamVideo'), $('#enrollRobotPreview'));
  function stopEnrollCamera(message) {
    cancelFaceEnrollment();
    enrollCameraRequest++;
    enrollUsbCamera?.abort();
    enrollUsbCamera = enrollUsbFrame = null;
    enrollPreview.clear();
    state.enrollCameraOn = false;
    state.enrollStream?.getTracks().forEach(t => t.stop());
    state.enrollStream = null;
    const video = $('#enrollCamVideo');
    if (video) video.srcObject = null;
    const empty = $('#enrollCamEmpty');
    if (empty) {
      empty.hidden = false;
      empty.textContent = message || '可先开启摄像头，也可以直接开始录入';
    }
    const btn = $('#btnEnrollCamToggle');
    if (btn) {
      btn.disabled = false;
      btn.textContent = usbMedia.mode === 'robot' ? '开启机器人摄像头' : '开启摄像头';
    }
  }
  async function startEnrollCamera() {
    if (state.enrollCameraOn) return true;
    stopCamera();
    videoChat?.setCamera(false);
    const request = ++enrollCameraRequest;
    const btn = $('#btnEnrollCamToggle');
    const hint = $('#faceEnrollHint');
    if (btn) btn.disabled = true;
    try {
      if (usbMedia.mode === 'unavailable') throw new Error('机器人 USB 已被其他页面占用');
      const robot = usbMedia.mode === 'robot';
      const empty = $('#enrollCamEmpty');
      if (robot) {
        const controller = enrollUsbCamera = new AbortController();
        empty.textContent = '正在读取机器人摄像头…';
        usbMedia.camera(controller.signal, async blob => {
          await enrollPreview.show(blob);
          controller.signal.throwIfAborted();
          enrollUsbFrame = blob;
          empty.hidden = true;
        }).catch(err => {
          if (controller.signal.aborted || request !== enrollCameraRequest) return;
          const message = '机器人摄像头不可用 · ' + err.message;
          stopEnrollCamera(message);
          hint.textContent = message;
        });
      } else {
        const stream = await navigator.mediaDevices.getUserMedia({video: {facingMode: 'user', width: 640, height: 480}, audio: false});
        if (request !== enrollCameraRequest) { stream.getTracks().forEach(t => t.stop()); return false; }
        state.enrollStream = stream;
        const video = $('#enrollCamVideo');
        if (video) {
          video.srcObject = stream;
          await video.play();
        }
      }
      if (request !== enrollCameraRequest) return false;
      state.enrollCameraOn = true;
      if (empty && !robot) empty.hidden = true;
      if (btn) { btn.disabled = false; btn.textContent = robot ? '关闭机器人摄像头' : '关闭摄像头'; }
      if (hint) hint.textContent = robot ? '请正对机器人摄像头，可多角度录入或单帧补采。' : '请正对镜头，可以多角度录入，也可以单帧补采。';
      return true;
    } catch (err) {
      if (request === enrollCameraRequest) {
        stopEnrollCamera();
        if (hint) hint.textContent = usbMedia.mode === 'unavailable' ? err.message : '无法开启摄像头，请检查浏览器权限。';
      }
      return false;
    }
  }

  let cameraRequest = 0, visionUsbCamera, latestVisionFrame, visionTimer, nextVisionAt = 0;
  function scheduleVision() {
    if (state.busy || !latestVisionFrame || visionTimer !== undefined) return;
    const run = () => {
      visionTimer = undefined;
      const frame = latestVisionFrame;
      latestVisionFrame = null;
      if (!frame || !state.cameraOn) return;
      nextVisionAt = performance.now() + 220;
      void visionStep(frame);
    };
    const delay = nextVisionAt - performance.now();
    if (delay > 0) visionTimer = setTimeout(run, delay);
    else run();
  }
  const visionPreview = usbCameraPreview($('#camVideo'), $('#camRobotPreview'));
  function stopCamera(message) {
    cameraRequest++;
    visionUsbCamera?.abort();
    visionUsbCamera = null;
    latestVisionFrame = null;
    clearTimeout(visionTimer);
    visionTimer = undefined;
    nextVisionAt = 0;
    trackingTarget = null;
    clearTimeout(trackingTimer);
    trackingTimer = undefined;
    visionPreview.clear();
    state.cameraOn = false;
    clearInterval(state.timer);
    state.stream?.getTracks().forEach(t => t.stop());
    state.stream = null;
    $('#camVideo').srcObject = null;
    state.lastOverlay = null;
    visCtx.resetTransform();
    visCtx.clearRect(0, 0, visCanvas.width, visCanvas.height);
    const empty = $('#camEmpty');
    empty.hidden = false;
    empty.textContent = message || (usbMedia.mode === 'robot' ? '开启机器人摄像头，查看镜像预览。' : '开启摄像头，查看镜像预览。');
    $('#camLegend').textContent = message || '摄像头未开启';
    renderExpressionObservation();
    const btn = $('#btnCamera');
    btn.disabled = false;
    btn.textContent = usbMedia.mode === 'robot' ? '开启机器人摄像头' : '开启摄像头';
    btn.classList.remove('stop');
  }
  async function toggleCamera() {
    if (state.cameraOn) return stopCamera();
    stopEnrollCamera();
    videoChat.setCamera(false);
    const request = ++cameraRequest;
    const btn = $('#btnCamera');
    btn.disabled = true;
    try {
      if (usbMedia.mode === 'unavailable') throw new Error('机器人 USB 已被其他页面占用');
      const robot = usbMedia.mode === 'robot';
      if (robot) {
        const controller = visionUsbCamera = new AbortController();
        $('#camEmpty').textContent = '正在读取机器人摄像头…';
        renderVisionLegend();
        usbMedia.camera(controller.signal, async blob => {
          await visionPreview.show(blob);
          controller.signal.throwIfAborted();
          $('#camEmpty').hidden = true;
          latestVisionFrame = blob;
          scheduleVision();
        }).catch(err => {
          if (!controller.signal.aborted && request === cameraRequest) stopCamera('机器人摄像头不可用 · ' + err.message);
        });
      } else {
        const stream = await navigator.mediaDevices.getUserMedia({video: {width: 640, height: 360}, audio: false});
        if (request !== cameraRequest) { stream.getTracks().forEach(t => t.stop()); return; }
        state.stream = stream;
        const video = $('#camVideo');
        video.srcObject = stream;
        await video.play();
      }
      if (request !== cameraRequest) return;
      btn.disabled = false;
      state.cameraOn = true;
      if (!robot) $('#camEmpty').hidden = true;
      btn.textContent = robot ? '关闭机器人摄像头' : '关闭摄像头';
      btn.classList.add('stop');
      renderLoop(request);
      if (!robot) state.timer = setInterval(visionStep, 220);
    } catch (err) {
      if (request !== cameraRequest) return;
      stopCamera();
      setSpeech('摄像头提示', usbMedia.mode === 'unavailable' ? err.message : '无法开启摄像头，请检查浏览器权限。');
    }
  }

  // --- Hardware unified controls ---
  const SERVOS = [
    {ch: 0, name: 'CH0 左耳（D9/GPIO8）', min: 50, max: 130},
    {ch: 1, name: 'CH1 右耳（D6/GPIO43）', min: 50, max: 130},
    {ch: 2, name: 'CH2 转头（D7/GPIO44）', min: 50, max: 130},
    {ch: 3, name: 'CH3 点头（D3/GPIO4）', min: 70, max: 96},
  ];

  async function usbCommand(payload) {
    try {
      const data = await post('/api/command', {...payload, tab_id: state.usbTabId});
      if (!data.confirmed) throw new Error('未收到设备确认');
      return data.result;
    } catch (err) {
      $('#usbCommandStatus').textContent = '指令失败 · ' + err.message;
      throw err;
    }
  }

  function sendUsbServo(ch, angle) {
    const target = Math.round(angle);
    return usbCommand({action: 'SERVO', channel: ch, angle: target}).then(data => {
      lastServoTarget[ch] = target;
      return data;
    });
  }

  const lastServoTarget = [];
  let trackingTarget, trackingBusy = false, trackingTimer, nextTrackingAt = 0;
  function queueTracking(angles, request) {
    trackingTarget = {angles, request, track: state.track};
    pumpTracking();
  }
  function pumpTracking() {
    if (trackingBusy || !trackingTarget || trackingTimer !== undefined) return;
    const delay = nextTrackingAt - performance.now();
    if (delay > 0) {
      trackingTimer = setTimeout(() => { trackingTimer = undefined; pumpTracking(); }, delay);
      return;
    }
    const {angles, request, track} = trackingTarget;
    trackingTarget = null;
    const current = () => state.usbConnected && request === cameraRequest && track === state.track &&
      Date.now() >= manualServoHoldUntil;
    if (!current()) return;
    trackingBusy = true;
    nextTrackingAt = performance.now() + 150;
    void (async () => {
      for (const [ch, angle] of [[2, angles.yaw], [3, angles.pitch]]) {
        if (!current()) break;
        if (lastServoTarget[ch] == null || Math.abs(Math.round(angle) - lastServoTarget[ch]) >= 2)
          await sendUsbServo(ch, angle);
      }
    })().catch(() => {}).finally(() => { trackingBusy = false; pumpTracking(); });
  }

  function buildServoControls() {
    const host = $('#servoControls');
    host.innerHTML = '';
    SERVOS.forEach(s => {
      const row = document.createElement('div');
      row.className = 'servo-row';
      row.innerHTML = `
        <div class="servo-top">
          <span>${s.name}</span>
          <span id="servoVal${s.ch}" class="mono accent-text">90°</span>
        </div>
        <div class="servo-ctrl">
          <button type="button" class="step-btn" data-step="-2" data-ch="${s.ch}">-2°</button>
          <input aria-label="${s.name}" id="servoRange${s.ch}" type="range" min="${s.min}" max="${s.max}" value="90" data-ch="${s.ch}">
          <button type="button" class="step-btn" data-step="2" data-ch="${s.ch}">+2°</button>
        </div>`;
      host.appendChild(row);
    });

    let servoSelectTimer = null;
    const applyCh = async (ch, angle, commit) => {
      const spec = SERVOS[ch];
      const clamped = Math.max(spec.min, Math.min(spec.max, Math.round(angle)));
      manualServoHoldUntil = Date.now() + 8000;
      if (state.usbConnected) {
        if (!commit) return;
        try {
          await sendUsbServo(ch, clamped);
          $('#usbCommandStatus').textContent = `设备已确认 CH${ch} · ${clamped}°`;
        } catch (err) {
          $(`#servoRange${ch}`).value = state.angles[ch];
          setSpeech('舵机指令失败', err.message);
          return;
        }
      }
      state.angles[ch] = clamped;
      if (cat) {
        cat.select(ch);
        cat.previewAll(state.angles);
        clearTimeout(servoSelectTimer);
        servoSelectTimer = setTimeout(() => {
          if (cat && cat.selected() === ch) cat.select(null);
        }, commit ? 900 : 1400);
      }
      updateAngleHud();
    };

    host.querySelectorAll('input[type="range"]').forEach(el => {
      el.addEventListener('input', () => applyCh(Number(el.dataset.ch), Number(el.value), false));
      el.addEventListener('change', () => applyCh(Number(el.dataset.ch), Number(el.value), true));
    });
    host.querySelectorAll('.step-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const ch = Number(btn.dataset.ch);
        applyCh(ch, state.angles[ch] + Number(btn.dataset.step), true);
      });
    });
  }

  async function refreshUsbPorts() {
    try {
      const data = await api('/api/ports');
      const sel = $('#usbPortSelect');
      sel.innerHTML = '';
      if (!data.ports?.length) {
        sel.innerHTML = '<option value="">未发现 USB 串口设备</option>';
        return;
      }
      data.ports.forEach(p => {
        const opt = document.createElement('option');
        opt.value = p.device;
        opt.textContent = p.label;
        sel.appendChild(opt);
      });
    } catch (err) { $('#usbState').textContent = '串口列表读取失败 · ' + err.message; }
  }

  function speakerLabel(speaker) {
    if (!speaker?.recognized) return '访客' + (speaker?.name && speaker.name !== '访客' ? ' · ' + speaker.name : '');
    const score = Number.isFinite(speaker.similarity) ? ' ' + Math.round(speaker.similarity * 100) + '%' : '';
    return `${roleLabel(speaker)} · ${identityName(speaker)}${score}`;
  }

  function chatSpeakerLabel(speaker, prefix = '') {
    const display = () => prefix + speakerLabel(speaker);
    return speaker?.recognized && isOwner(speaker) ? display : display();
  }

  function addChatDetails(row, data) {
    const shown = new Set([...row.querySelectorAll('.tool-chip')].map(chip => chip.textContent));
    for (const tool of new Set(data.tool_calls || [])) {
      if (shown.has(tool)) continue;
      const chip = document.createElement('small');
      chip.className = 'tool-chip';
      chip.textContent = tool;
      row.append(chip);
    }
    if (data.action_notice) {
      const notice = row.querySelector('.action-notice') || document.createElement('small');
      notice.className = 'action-notice';
      notice.textContent = data.action_notice;
      row.append(notice);
    }
    const check = data.fact_check;
    if (check && !data.blocked && !row.querySelector('.fact-source')) {
      const source = document.createElement('small');
      source.className = 'fact-source';
      source.textContent = check.label;
      if (check.title && typeof check.url === 'string' && check.url.startsWith('https://')) {
        const link = document.createElement('a');
        link.href = check.url;
        link.rel = 'noreferrer';
        link.textContent = check.title;
        source.append(' · ', link);
      }
      row.append(source);
    }
  }

  function showReply(data, announce = true) {
    applyCompanionUpdate(data, {scoped: true});
    if (data.blocked) learning?.refreshParent();
    const gate = data.allowed === false;
    const engine = {agno: 'Agno / ' + data.model, local_fallback: '本地伴侣', proactive_intro: '初次相识',
      safety_guard: '隐私守护', fact_check: '本机核验'};
    const identity = speakerLabel(data.speaker);
    const meta = gate ? '声纹拦停 · ' + identity : engine[data.engine] || data.persona?.name || state.persona.name;
    if (data.speaker && data.transcript) {
      appendChat('user', data.transcript, chatSpeakerLabel(data.speaker));
    }
    const row = appendChat('bot', data.reply, meta, data.blocked);
    addChatDetails(row, data);
    if (Array.isArray(data.angle_sequence) && data.angle_sequence.length >= 2) {
      const from = cat?.angles() || state.angles;
      const seq = data.angle_sequence.map(frame => frame.slice());
      state.angles = seq.shift();
      liveAngleQueue = seq;
      liveAngleTransition = {from, target: state.angles, start: performance.now()};
      manualServoHoldUntil = Date.now() + 3500;
      updateAngleHud();
    } else if (data.tool_calls?.includes('robot.move_joint') && Array.isArray(data.angles) && data.angles.length === 4) {
      const from = cat?.angles() || state.angles;
      liveAngleQueue = [];
      state.angles = data.angles.slice();
      liveAngleTransition = {from, target: state.angles, start: performance.now()};
      manualServoHoldUntil = Date.now() + 3500;
      if (!animFrame) cat?.previewAll(state.angles);
      updateAngleHud();
    }
    if (data.engine === 'proactive_intro') $('#introBanner').hidden = true;
    renderBio(data.bio);
    if (announce) {
      setSpeech(meta, data.reply);
      triggerFace(data.face_id || 5, data.blocked ? 10 : 1, data.blocked ? 'urgent' : 'normal');
      speakOnline(data.reply);
    }
    renderRadar(data.emotion);
    renderMemory(data.memory);
    renderTraces(data.traces);
    refreshInsightsSoon();
  }

  async function sendChat(text) {
    if (!isIdentityReady()) {
      setSpeech('身份录入提示', '请先录入人脸和声纹后再开始对话。');
      openSettingsModal('identity', {onboarding: true});
      return;
    }
    const clean = text.trim();
    if (!clean || chatBusy || capture) return;
    chatBusy = true;
    $('#chatForm button').disabled = true;
    $('#chatInput').value = '';
    stopVoice();
    displayFace(governor.fromDialogue('thinking'));
    const userRow = appendChat('user', clean, labelIdentity(activeIdentity()));
    try {
      const version = activityVersion;
      const data = await post('/api/embodied/chat', {text: clean, scene: state.scene});
      if (data.active_user && userRow) {
        const meta = userRow.querySelector('.msg-meta');
        if (meta) setChatLabel(meta, labelIdentity(data.active_user));
      }
      showReply(data, version === activityVersion);
      videoChat.refreshContext();
    } catch (err) {
      appendChat('bot', err.message, '对话提示', true);
    } finally {
      chatBusy = false;
      $('#chatForm button').disabled = !isIdentityReady();
    }
  }

  function applyAngles(angles) {
    if (!Array.isArray(angles) || angles.length !== 4) return;
    state.angles = angles.slice();
    manualServoHoldUntil = Date.now() + 3500;
    cat?.previewAll(state.angles);
    updateAngleHud();
  }

  function renderBio(bio) {
    if (!bio) return;
    state.bio = bio;
    const appetite = {full: '饱足', normal: '精神不错', hungry: '有点饿', starving: '饿了'};
    $('#batteryLabel').textContent = `${bio.battery}% · ${bio.charging ? '充电中' : appetite[bio.hunger_level]}`;
    $('#batteryMeter').value = bio.battery;
    const w = bio.weather;
    const source = {offline_default: '离线', simulated: '模拟', open_meteo: '实况'};
    $('#weatherPill').textContent = `${w.city} ${w.temp_c}° · ${w.condition}（${source[w.source] || '天气'}）`;
  }

  function showEvent(event) {
    if (!event?.prompt) return;
    const stranger = event.kind === 'stranger_greeting';
    const title = stranger ? '初次见面' : event.kind === 'idle_care' ? '桌边问候' : '伙伴的感受';
    if (stranger) $('#introBanner').hidden = false;
    if (event.action_id && !state.usbConnected && state.view !== 'hardware') manualServoHoldUntil = 0;
    triggerFace(event.face_id || 2, event.action_id);
    applyAngles(event.angles);
    appendChat('bot', event.prompt, title);
    setSpeech(title, event.prompt);
    speakOnline(event.prompt);
  }

  function maybeThought() {
    if (!state.bio) return;
    const {battery, charging, weather, hunger_level} = state.bio;
    const thought = cloud.maybeEmit({battery, charging, hunger: hunger_level, weather: weather.temp_c,
      scene: state.scene, pad: state.pad, personaSlug: state.persona.slug, bondTitle: bond.title, bondLevel: bond.level});
    if (!thought.show) return;
    const bubble = $('#thoughtCloud');
    bubble.textContent = thought.text;
    bubble.hidden = false;
    setTimeout(() => { bubble.hidden = true; }, thought.durationMs);
  }

  function renderSpeakers(speakers = []) {
    state.speakersList = speakers.slice();
    state.speakerCount = speakers.length;
    defaultRole($('#speakerRole'), speakers);
    const list = $('#speakers');
    list.replaceChildren();
    for (const speaker of speakers) {
      const chip = document.createElement('span');
      chip.className = 'identity-chip' + (speaker.is_owner ? ' owner' : '');
      const label = document.createElement('span');
      label.textContent = `${roleLabel(speaker)} · ${identityName(speaker)}${speaker.neural_ready === false ? '（重录可升级）' : ''}`;
      chip.append(label);
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'chip-del';
      del.dataset.speaker = speaker.speaker_id;
      del.textContent = '×';
      del.setAttribute('aria-label', '删除声纹 ' + identityName(speaker));
      chip.append(del);
      list.append(chip);
    }
    if (!speakers.length) list.textContent = '尚未录入声纹';
    $('#clearSpeakers').disabled = !speakers.length;
  }

  async function reloadSpeakers() {
    try { applyCompanionUpdate(await api('/api/embodied/voiceprint/speakers')); }
    catch (err) { $('#speakerHint').textContent = err.message; }
  }

  const VOICEPRINT_PROMPTS = [
    '你好知学侠，请记住我的声音。',
    '东湖微风暖，一起专注学习吧。',
    '黄鹤伴我读，请认出我的声音。',
    '楚韵编钟响，今天也要加油呀。',
  ];
  let voiceprintPromptIdx = 0;

  function currentVoiceprintPrompt() {
    return $('#voiceprintPhrase')?.textContent?.trim() || VOICEPRINT_PROMPTS[voiceprintPromptIdx];
  }

  function paintVoiceprint(seconds, live, label) {
    $('#voiceprintTime').value = seconds.toFixed(1) + 's';
    $('#voiceprintProgress').value = VOICEPRINT_SECONDS - seconds;
    if (label) $('#voiceprintVizStatus').textContent = label;
    paintVoiceBars($('#voiceprintViz'), voiceLevels, live);
  }

  function updateVoiceprintCapture(session, level) {
    let label;
    if (!session.started) {
      session.started = true;
      session.hint.textContent = session.source + `请大声朗读：「${currentVoiceprintPrompt()}」`;
      $('#enrollVoice').textContent = '正在录制…';
      $('#voiceprintPrompt')?.classList.add('recording');
      label = '请朗读提示词';
    }
    voiceLevels.shift();
    voiceLevels.push(level);
    paintVoiceprint((VOICEPRINT_SAMPLES - booth.samples) / USB_AUDIO_RATE, true, label);
  }

  function resetVoiceprintViz() {
    voiceLevels.fill(0);
    $('#cancelVoiceprint').hidden = true;
    paintVoiceprint(VOICEPRINT_SECONDS, false, '准备录制 5 秒声纹');
  }

  function resetCaptureControls() {
    $('#btnVoiceChat span:last-child').textContent = '单句语音';
    $('#btnVoiceChat').setAttribute('aria-pressed', 'false');
    $('#btnVoiceChat').disabled = !isIdentityReady() || state.callPhase !== 'idle';
    $('#enrollVoice').disabled = false;
    $('#enrollVoice').textContent = '录制 5 秒声纹';
    $('#voiceprintPrompt')?.classList.remove('recording');
    $('#chatForm button').disabled = !isIdentityReady() || chatBusy;
    resetVoiceprintViz();
    if (state.callPhase === 'idle') {
      liveVoiceLevels.fill(0);
      paintLiveVoiceprint(false);
      if (Date.now() >= liveVoiceHoldUntil) {
        const card = $('#liveVoiceprintCard');
        if (card) card.dataset.state = 'idle';
      }
    }
  }

  function cancelCapture() {
    if (!capture) return;
    const {controller, hint, release} = capture;
    controller.abort();
    release();
    hint.textContent = '录音已取消';
  }

  async function startCapture(enroll) {
    if (!enroll && !isIdentityReady()) {
      setSpeech('身份录入提示', '请先录入人脸和声纹后再使用语音对话。');
      openSettingsModal('identity', {onboarding: true});
      return;
    }
    if (chatBusy || state.callPhase === 'connecting' || (!enroll && state.callPhase !== 'idle')) return;
    if (capture) {
      if (!enroll && !capture.enroll && capture.phase === 'recording') capture.finish(booth.finishMic());
      return;
    }
    const name = $('#speakerName').value.trim();
    const hint = $(enroll ? '#speakerHint' : '#voiceHint');
    if (enroll && faceEnrollment && usbMedia.mode === 'robot') {
      hint.textContent = '请等人脸录入完成后再录制声纹。';
      return;
    }
    if (usbMedia.mode === 'unavailable') {
      hint.textContent = '机器人 USB 已被其他页面占用。';
      return;
    }
    if (enroll && !name) { hint.textContent = '请先填写称呼'; $('#speakerName').focus(); return; }
    stopVoice();
    releaseHardwareMeter();
    const robot = usbMedia.mode === 'robot';
    const source = robot ? '机器人麦克风 · ' : '';
    const session = {enroll, hint, source, phase: 'pending', controller: new AbortController(), release};
    if (enroll) session.resumeMic = videoChat.pauseMicrophone();
    if (enroll && robot) session.resumeCamera = usbMedia.pauseCamera();
    capture = session;
    videoChat.syncControls();
    const role = $('#speakerRole').value;
    if (enroll) {
      $('#cancelVoiceprint').hidden = false;
      $('#voiceprintVizStatus').textContent = '正在打开麦克风…';
    }
    const scene = state.scene;
    const button = $(enroll ? '#enrollVoice' : '#btnVoiceChat');
    button.disabled = true;
    $('#chatForm button').disabled = true;
    hint.textContent = robot ? '正在打开机器人麦克风…' : '正在打开麦克风…';
    updateDucking();
    function release() {
      if (capture !== session) return;
      capture = null;
      clearTimeout(session.timer);
      session.usbMic?.abort();
      booth.abandonMic();
      session.resumeCamera?.();
      session.resumeMic?.();
      videoChat.syncControls();
      resetCaptureControls();
      setSpeaking(false);
    }
    session.finish = async pcm => {
      if (capture !== session || session.phase !== 'recording') return;
      clearTimeout(session.timer);
      session.phase = 'sending';
      session.usbMic?.abort();
      if (enroll) paintVoiceprint(0, false, '正在提取声纹…');
      button.disabled = true;
      $('#btnVoiceChat').setAttribute('aria-pressed', 'false');
      $('#voiceprintPrompt')?.classList.remove('recording');
      hint.textContent = enroll ? '正在提取声纹…' : '正在核验声纹并识别语音…';
      try {
        if (!pcm?.length) throw new Error('没有收到声音，请检查麦克风后重试。');
        const wav = await pcm16Wav(pcm).arrayBuffer();
        const payload = {sample_rate: 16000, audio_b64: toBase64(new Uint8Array(wav))};
        const data = enroll
          ? await post('/api/embodied/voiceprint/enroll', {...payload, name, role}, session.controller.signal)
          : await post('/api/embodied/voice/chat', {...payload, scene, owner_only: state.ownerOnlyVoice}, session.controller.signal);
        if (capture !== session) return;
        release();
        if (enroll) {
          videoChat.refreshContext();
          delete $('#speakerRole').dataset.changed;
          if (isOwner(data) || role === 'owner') {
            $('#speakerName').value = '';
            delete profileDraft.owner_name;
          }
          applyCompanionUpdate(data);
          renderMemory(data.memory);
          hint.textContent = data.updated ? `已更新 ${name} 的声纹，没有重复添加。` : `已记住 ${name} 的声音。`;
        } else {
          const spk = data.speaker || {};
          const sim = typeof spk.similarity === 'number' && spk.similarity > 0 ? ` ${Math.round(spk.similarity * 100)}%` : '';
          if (data.allowed) {
            hint.textContent = '录音完成，可以继续说话。';
            setLiveVoiceprintState(spk.recognized ? 'matched' : 'listening',
              '声纹核验 · ' + speakerLabel(spk) + sim, spk.recognized ? `${roleLabel(spk)}${sim}` : '已收音', 2600);
            showReply(data, !deferredCue);
          } else {
            const statusText = `声纹拦停 · ${speakerLabel(spk)}${sim}（只听主人模式）`;
            hint.textContent = statusText;
            setLiveVoiceprintState('blocked', statusText, `已拦截${sim}`, 3600);
            if (data.profile || data.active_user) applyCompanionUpdate(data, {scoped: true});
            triggerFace(7, 10, 'urgent');
            renderTraces(data.traces);
          }
        }
      } catch (err) {
        if (capture === session) hint.textContent = err.message;
      } finally { release(); flushCue(); }
    };
    try {
      const sampleLimit = enroll ? VOICEPRINT_SAMPLES : undefined;
      if (robot) {
        const mic = session.usbMic = new AbortController();
        booth.startPcm(sampleLimit);
        usbMedia.microphone(mic.signal, bytes => {
          const pcm = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
          const samples = new Int16Array(bytes.length / 2);
          for (let i = 0; i < samples.length; i++) samples[i] = pcm.getInt16(i * 2, true);
          booth.pushMicPcm(samples, session.finish);
        }).catch(err => {
          if (capture !== session || mic.signal.aborted) return;
          hint.textContent = '机器人麦克风不可用 · ' + err.message;
          release();
          flushCue();
        });
      } else {
        await booth.startMic(session.finish, null, sampleLimit);
      }
      if (capture !== session) return;
      session.phase = 'recording';
      displayFace(governor.fromDialogue('listening'));
      if (enroll) {
        session.timer = setTimeout(() => {
          hint.textContent = source + '未能录满 5 秒，请检查麦克风后重试。';
          release();
          flushCue();
        }, 2 * VOICEPRINT_SECONDS * 1000);
      } else {
        hint.textContent = source + '正在聆听，再点一次结束。';
        button.disabled = false;
        button.setAttribute('aria-pressed', 'true');
        button.lastElementChild.textContent = '结束录音并发送';
        session.timer = setTimeout(() => session.finish(booth.finishMic()), 8500);
      }
    } catch (err) {
      if (capture === session) hint.textContent = '麦克风无法开启 · ' + err.message;
      release();
      flushCue();
    }
  }

  let insightTimer;
  let learningSessionReady;
  let learningSessionRequest = 0;
  const demoPreferences = new Map();
  async function refreshLearningSession() {
    const ticket = ++learningSessionRequest;
    try {
      const {learner} = await api('/api/embodied/learning/session');
      if (ticket !== learningSessionRequest || JSON.stringify(learner) === JSON.stringify(selectedLearner)) return;
      selectedLearner = learner;
      ++insightRequest;
      for (const id of ['heatmap', 'growthRadar', 'hourlyFocus', 'parentTimeline']) $('#' + id).replaceChildren();
      for (const id of ['ownerQuote', 'parentHeadline']) $('#' + id).textContent = '';
      for (const id of ['daysTogether', 'streakDays', 'bondLevel', 'postureRate']) $('#' + id).textContent = '—';
      $('#bondProgress').value = 0;
      learning.identityChanged();
      if (state.view === 'education') materials.reset();
      refreshInsightsSoon();
    } catch (err) {
      if (ticket === learningSessionRequest && state.view === 'growth') $('#insightStatus').textContent = err.message;
    }
  }
  function refreshInsightsSoon() {
    clearTimeout(insightTimer);
    insightTimer = setTimeout(refreshInsights, 200);
  }
  async function refreshInsights() {
    const ticket = ++insightRequest;
    await learningSessionReady;
    if (ticket !== insightRequest) return;
    const user = learningIdentity();
    const learner = Boolean(selectedLearner);
    const toggle = $('#demoHistory');
    const current = () => ticket === insightRequest && user.user_id === learningIdentity().user_id;
    const preview = !learner && demoPreferences.get(user.user_id) === true;
    try {
      const data = await api('/api/embodied/insights?' + new URLSearchParams({
        user_id: user.user_id, demo: preview ? '1' : '0',
      }));
      if (!current()) return;
      toggle.setAttribute('aria-pressed', String(data.is_demo_baseline));
      toggle.hidden = learner || data.days_together >= 14;
      bond = focus.computeBondLevel({daysTogether: data.days_together, interactions: data.total_interactions,
        memories: memoryCount, postureRate: (data.posture_good_rate || 0) / 100, affection: (data.emotion_stats.affection || 0) / 100});
      $('#bondBadge').textContent = `Lv.${bond.level} ${bond.title}`;
      $('#bondLevel').textContent = `Lv.${bond.level}`;
      $('#bondProgress').value = bond.progressPct;
      $('#bondProgress').title = bond.nextXp ? `${bond.xp} / ${bond.nextXp} XP` : `${bond.xp} XP`;
      $('#daysTogether').textContent = data.days_together;
      $('#streakDays').textContent = data.streak_days;
      $('#postureRate').textContent = data.posture_good_rate == null ? '—' : data.posture_good_rate + '%';
      $('#insightStatus').textContent = (learner ? user.name : activeIdentityName()) +
        (data.is_demo_baseline ? ` · 图表含 ${data.demo_days} 天演示数据` : ' · 本机陪伴记录');
      $('#ownerQuote').textContent = data.how_robot_sees_owner.monologue;
      const charts = window.InsightsCharts;
      charts.renderHeatmap($('#heatmap'), data.heatmap);
      charts.renderRadar6($('#growthRadar'), data.radar6);
      learning?.renderHistory(data.education || [], data.recent_practice || [], data.material_completions || []);
      const report = data.parent_report;
      charts.renderHourlyFocus($('#hourlyFocus'), report.hourly_focus);
      $('#parentHeadline').textContent = report.headline;
      $('#parentTimeline').replaceChildren(...report.today_timeline.map(entry => {
        const item = document.createElement('li');
        item.textContent = `${entry.time.slice(11, 16)}　${entry.summary}`;
        return item;
      }));
    } catch (err) {
      if (ticket === insightRequest) {
        $('#insightStatus').textContent = err.message;
        if (err.status === 409) refreshLearningSession();
      }
    }
  }

  async function refreshCognition() {
    try {
      const [logs, emotion] = await Promise.all([api('/api/mcp/traces'), api('/api/embodied/emotion'), refreshMemory()]);
      if (state.view !== 'cognition') return;
      renderTraces(logs.traces);
      renderRadar(emotion);
    } catch (err) { setSpeech('记忆同步', err.message); }
  }

  function initGraph() {
    const dialog = $('#graphDialog');
    const layers = {owner: '主人', robot: '伙伴', core: '核心画像', episodic: '互动事件', persona: '互动角色', tag: '共享主题'};
    let graph;
    let graphData;
    let graphUserId;
    let nodes = [];
    let graphRequest = 0;
    function select(node) {
      if (!node) return;
      $('#nodeSelect').value = node.id;
      $('#nodeTitle').textContent = node.label;
      $('#nodeText').textContent = node.detail.text;
      $('#nodeLayer').textContent = layers[node.detail.layer] || node.detail.layer;
      $('#nodeTime').textContent = node.detail.time ? new Date(node.detail.time * 1000).toLocaleString('zh-CN') : '常驻节点';
      $('#nodeTags').textContent = node.detail.tags.join(' · ') || '—';
    }
    syncGraphIdentity = () => {
      if (!graphData || graphUserId !== state.activeUser.user_id) return false;
      const center = nodes.find(node => node.id === 'user');
      if (center) {
        center.label = activeIdentityName();
        center.detail.text = center.label;
      }
      const selected = $('#nodeSelect').value;
      graph.setData(graphData);
      $('#nodeSelect').replaceChildren(...nodes.map(n => new Option(n.label, n.id)));
      select(nodes.find(node => node.id === selected) || nodes[0]);
      return true;
    };
    reloadMemoryGraph = async () => {
      if (!graph) return;
      const instance = graph;
      const ticket = ++graphRequest;
      const current = () => graph === instance && ticket === graphRequest;
      const userId = state.activeUser.user_id;
      if (graphUserId !== userId) $('#nodeTitle').textContent = '正在读取记忆…';
      try {
        const data = await api('/api/embodied/graph?user_id=' + encodeURIComponent(userId));
        if (!current()) return;
        graphUserId = userId;
        graphData = data;
        nodes = data.nodes;
        syncGraphIdentity();
      } catch (err) { if (current()) $('#nodeTitle').textContent = err.message; }
    };
    $('#openGraph').onclick = () => {
      dialog.showModal();
      graph = window.MemoryGraphCanvas.createMemoryGraph($('#memoryGraph'), {onSelect: select});
      reloadMemoryGraph();
    };
    $('#nodeSelect').onchange = e => select(nodes.find(n => n.id === e.target.value));
    $('#resetGraph').onclick = () => graph?.resetView();
    $('#closeGraph').onclick = () => dialog.close();
    dialog.onclose = () => {
      graph?.destroy();
      graph = null;
      graphData = null;
      graphUserId = undefined;
      nodes = [];
      $('#nodeSelect').replaceChildren();
      for (const id of ['nodeText', 'nodeTags', 'nodeLayer', 'nodeTime']) $('#' + id).textContent = '';
    };
  }

  function initCompanion() {
    initGraph();
    $('#demoHistory').onclick = event => {
      const toggle = event.currentTarget;
      demoPreferences.set(state.activeUser.user_id, toggle.getAttribute('aria-pressed') !== 'true');
      refreshInsights();
    };
    const backdrop = window.TwinBackdrop.createBackdrop($('#backdropCanvas'));
    // createBackdrop observes its canvas, which fills the same viewport as the twin.
    $$('[data-backdrop]').forEach(btn => btn.onclick = () => {
      if (btn.dataset.backdrop === backdrop.current()) return;
      activityVersion++;
      backdrop.setScene(btn.dataset.backdrop);
      $$('[data-backdrop]').forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
      speakOnline(`我们换到${btn.textContent}了。`);
    });
    $('#btnVoiceChat').onclick = () => startCapture(false);
    $('#enrollVoice').onclick = () => startCapture(true);
    const nextPromptBtn = $('#nextVoicePrompt');
    if (nextPromptBtn) {
      nextPromptBtn.onclick = () => {
        voiceprintPromptIdx = (voiceprintPromptIdx + 1) % VOICEPRINT_PROMPTS.length;
        const phraseEl = $('#voiceprintPhrase');
        if (phraseEl) phraseEl.textContent = VOICEPRINT_PROMPTS[voiceprintPromptIdx];
      };
    }
    async function removeSpeaker(id) {
      if (!confirm(id ? '删除这个声纹？' : '清空本机所有声纹？')) return;
      try {
        const path = '/api/embodied/voiceprint/speakers' + (id ? '?speaker_id=' + encodeURIComponent(id) : '');
        applyCompanionUpdate(await api(path, {method: 'DELETE'}));
        videoChat.refreshContext();
        $('#speakerHint').textContent = '声纹列表已更新';
      } catch (err) { $('#speakerHint').textContent = err.message; }
    }
    $('#speakers').onclick = e => { if (e.target.dataset.speaker) removeSpeaker(e.target.dataset.speaker); };
    $('#clearSpeakers').onclick = () => removeSpeaker('');
    $('#calibrate').onclick = async () => {
      const ratio = state.lastOverlay?.posture?.metrics?.face_width_ratio;
      if (!ratio) { setSpeech('坐姿校准', '请开启摄像头，端正坐好并正对镜头。'); return; }
      try {
        await post('/api/embodied/posture/calibrate', {face_width_ratio: ratio});
        setSpeech('坐姿校准', '已将当前距离记为你的舒适坐姿。');
      } catch (err) { setSpeech('坐姿校准', err.message); }
    };
    let timerStarted = false;
    let timerUserId = null;
    function drawTimer(t) {
      focusRemaining = t.remainingSec;
      $('#timerDisplay').textContent = [Math.floor(t.remainingSec / 60), t.remainingSec % 60].map(n => String(n).padStart(2, '0')).join(':');
      $('#timerStart').textContent = t.running ? '暂停' : timerStarted && t.remainingSec ? '继续' : '开始';
      renderFocusHud();
    }
    const timerStatus = $('#timerStatus');
    const timer = focus.createFocusTimer({onTick: drawTimer, async onComplete({totalSec, demo}) {
      timerStarted = false;
      if (demo) {
        timerStatus.textContent = '演示完成，可切换到 25 分钟专注。';
        return;
      }
      const line = '这一段专注完成啦，伸个懒腰，看看远处吧！';
      setSpeech('番茄钟', line);
      speakOnline(line);
      timerStatus.textContent = '正在保存专注记录…';
      try {
        await post('/api/embodied/focus/complete', {minutes: totalSec / 60, user_id: timerUserId});
        timerStatus.textContent = `已记录 ${totalSec / 60} 分钟专注。`;
        await refreshInsights();
      } catch (err) { timerStatus.textContent = '专注记录未保存 · ' + err.message; }
    }});
    $('#timerStart').onclick = async () => {
      await learningSessionReady;
      if (timer.snapshot().running) return drawTimer(timer.pause());
      timerStatus.textContent = '';
      if (!timerStarted) timerUserId = learningIdentity().user_id;
      const next = timerStarted ? timer.resume() : timer.start(Number($('#timerMinutes').value));
      timerStarted = true;
      drawTimer(next);
    };
    $('#timerReset').onclick = $('#timerMinutes').onchange = () => {
      timerStarted = false;
      timerStatus.textContent = '';
      timer.reset();
      drawTimer({remainingSec: Number($('#timerMinutes').value) * 60, running: false});
    };
    $$('[data-noise]').forEach(btn => btn.onclick = () => selectAmbient(btn.dataset.noise));

    let lifeBusy = false;
    async function care(route, payload, manual = true) {
      if (lifeBusy) return;
      lifeBusy = true;
      const controls = $$('#lifeControls button, #weatherMode, #weatherPill');
      controls.forEach(el => el.disabled = true);
      try {
        const data = await post('/api/embodied/bio/' + route, payload);
        renderBio(data.bio);
        if (data.event && manual) showEvent(data.event);
        else if (manual) {
          const w = data.bio.weather;
          const line = route === 'weather' ? `${w.city}${w.condition}，${w.temp_c}度。${w.advice}` : '收到，我记住现在的电量啦。';
          setSpeech('伙伴的感受', line);
          speakOnline(line);
        }
        renderRadar(data.emotion);
        refreshInsightsSoon();
      } catch (err) { if (manual) setSpeech('伙伴照料', err.message); }
      finally { lifeBusy = false; controls.forEach(el => el.disabled = false); }
    }
    $$('[data-battery]').forEach(btn => btn.onclick = () => care('battery',
      btn.dataset.battery === 'feed' ? {feed: true, amount: 85} : {level: 12, charging: false}));
    async function localWeather(manual = true) {
      const mode = $('#weatherMode');
      if (manual) mode.value = 'live';
      if (lifeBusy || mode.value !== 'live') return;
      const coords = await new Promise(resolve => {
        if (!navigator.geolocation) return resolve({});
        navigator.geolocation.getCurrentPosition(pos => resolve({lat: pos.coords.latitude, lon: pos.coords.longitude, city: '当地'}),
          () => resolve({}), {timeout: 4000, maximumAge: 600000});
      });
      if (mode.value === 'live') {
        await care('weather', {...coords, force: manual, background: !manual}, manual);
        videoChat?.refreshContext();
      }
    }
    $('#weatherPill').onclick = () => localWeather(true);
    $('#weatherMode').onchange = e => {
      const demos = {cold: [-3, '阴'], hot: [37, '晴'], rain: [19, '小雨']};
      const pair = demos[e.target.value];
      if (pair) care('weather', {simulate: {temp_c: pair[0], condition: pair[1]}});
      else localWeather(true);
    };
    localWeather(false);
    setInterval(() => { if (!document.hidden) return localWeather(false); }, 10 * 60 * 1000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) localWeather(false); });
    $('#clearLocal').onclick = async () => {
      if (!confirm('清除所有伙伴的本地记忆、成长记录、人脸、声纹和审计记录？此操作无法撤销。')) return;
      const button = $('#clearLocal');
      button.disabled = true;
      try {
        await api('/api/embodied/memory?user_id=all', {method: 'DELETE'});
        const face = await api('/api/embodied/face/users', {method: 'DELETE'});
        applyCompanionUpdate(face, {legacyFaceUsers: face.users});
        applyCompanionUpdate(await api('/api/embodied/voiceprint/speakers', {method: 'DELETE'}));
        await api('/api/mcp/traces', {method: 'DELETE'});
        renderTraces([]);
        $('#introBanner').hidden = $('#memRecallBar').hidden = true;
        $('#chatLog').replaceChildren();
        ownerChatLabels.clear();
        setSpeech('数据主权', '本机陪伴记录已清空。');
      } catch (err) { setSpeech('清除进度', '清除未全部完成，可重试。' + err.message); }
      finally {
        videoChat.refreshContext();
        await refreshMemory().catch(() => {});
        await refreshInsights();
        button.disabled = false;
      }
    };
    let pollingBio = false;
    setInterval(async () => {
      if (document.hidden || pollingBio || lifeBusy) return;
      pollingBio = true;
      try {
        const bio = await api('/api/embodied/bio');
        if (!lifeBusy) renderBio(bio);
        if (state.callPhase === 'idle' && !speaking && !capture) maybeThought();
      } catch (err) { console.debug('陪伴状态暂未更新', err.message); }
      finally { pollingBio = false; }
    }, 10000);
    setInterval(() => { if (!document.hidden && state.view === 'cognition' && !$('#graphDialog').open) refreshCognition(); }, 5000);
    window.addEventListener('pagehide', e => {
      if (!e.persisted) { backdrop.destroy(); timer.pause(); }
      $$('[data-noise]').forEach(b => b.classList.toggle('active', b.dataset.noise === 'off'));
    });
  }

  let openSettingsModal = () => {};
  function hasDismissedOnboarding() {
    try { return globalThis.sessionStorage?.getItem('embodied_onboarding_seen') === '1'; }
    catch { return false; }
  }
  function markOnboardingDismissed() {
    try { globalThis.sessionStorage?.setItem('embodied_onboarding_seen', '1'); }
    catch {}
  }

  async function initState() {
    try {
      const s = await api('/api/embodied/state');
      state.activeVoice = s.active_voice;
      videoChat.setVoice(state.activeVoice);
      state.angles = s.angles || [90, 90, 90, 90];
      updateAngleHud();
      applyCompanionUpdate(s, {animate: false});
      renderRadar(s.emotion);
      renderMemory(s.memory);
      renderTraces(s.traces);
      renderBio(s.bio);
      $('#introBanner').hidden = !s.awaiting_intro;
      $('#localStorageStatus').textContent = ({encrypted:'当前数据库已加密', plaintext:'当前数据库未加密',
        memory:'当前会话仅在内存中运行'})[s.storage_mode] || '当前数据库状态暂不可用';
      refreshInsightsSoon();
      showFaceBackend(s.face_backend);
      $('#mcpToolCount').textContent = (s.mcp_tools || []).length;
      if (state.persona.greeting) appendChat('bot', state.persona.greeting, state.persona.name);
      if (state.view === 'chat' && !selectedLearner &&
          (!isIdentityReady() || !state.profile.configured) && !$('#settingsDialog')?.open && !hasDismissedOnboarding()) {
        openSettingsModal('identity', {onboarding: true});
      }
    } catch (err) {
      $('#localStorageStatus').textContent = '当前数据库状态暂不可用';
      setSpeech('初始化提示', err.message);
    }
  }

  window.addEventListener('DOMContentLoaded', () => {
    buildServoControls();
    initCompanion();
    if (cat) {
      cat.setTransparent(true);
      cat.setCalmIdle(true).catch(() => {});
      cat.enterPreview();
      cat.mount($('#embodiedTwin')).then(ok => {
        if (ok) {
          cat.previewAll(state.angles);
          cat.setTheme(state.persona.theme);
          motion?.setAutoIdle(false);
          cat.playExpression(governor.face()).catch(() => {});
          animFrame = requestAnimationFrame(animateMotion);
        } else {
          $('#poseSourceBadge').textContent = '三维预览不可用';
        }
      });
    }
    const liveRows = new Map();
    const waitingSpeakers = [];
    let pendingRefusal;
    function liveRow(id) {
      if (!liveRows.has(id)) liveRows.set(id, {});
      return liveRows.get(id);
    }
    function updateLine(turn, role, text, label) {
      if (!turn[role]) turn[role] = appendChat(role, text, label);
      else {
        setChatLabel(turn[role].querySelector('.msg-meta'), label);
        turn[role].querySelector('.msg-body').textContent = text;
      }
      return turn[role];
    }
    const phases = {
      idle: ['通话已结束', 1], connecting: ['正在接通', 2], muted: ['麦克风已静音', 3],
      listening: ['正在聆听', 1], thinking: ['正在思考', 2], speaking: ['伙伴正在说话', 5],
    };
    const callVideoEl = $('#callPreview');
    const callRobotEl = $('#callRobotPreview');
    const callFaceCanvas = $('#callFaceCanvas');
    const callFaceCtx = callFaceCanvas?.getContext('2d');
    const callFaceBadge = $('#callFaceBadge');
    const callFaceOffscreen = document.createElement('canvas');
    const callFaceOffCtx = callFaceOffscreen.getContext('2d');
    let callPreviewActive = false, callPreviewRobot = false;
    let callVisionBusy = false, callVisionTimer = null, callVisionRequest = 0, lastCallRobotVision = 0;
    let lastCallFaceOverlay = null, lastCallFaceConfirmedUid = '';

    function clearCallFaceOverlay() {
      lastCallFaceOverlay = null;
      if (callFaceCtx && callFaceCanvas) {
        callFaceCtx.setTransform(1, 0, 0, 1, 0, 0);
        callFaceCtx.clearRect(0, 0, callFaceCanvas.width, callFaceCanvas.height);
      }
      if (callFaceBadge) callFaceBadge.hidden = true;
    }

    function drawCallFaceOverlay() {
      if (!callFaceCtx || !callFaceCanvas || !callPreviewActive) return;
      const rect = callFaceCanvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const cw = Math.round(rect.width * dpr);
      const ch = Math.round(rect.height * dpr);
      if (callFaceCanvas.width !== cw || callFaceCanvas.height !== ch) {
        callFaceCanvas.width = cw;
        callFaceCanvas.height = ch;
      }
      callFaceCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
      callFaceCtx.clearRect(0, 0, rect.width, rect.height);

      const faceData = lastCallFaceOverlay?.face;
      const faceList = faceData?.detected
        ? (faceData.faces?.length ? faceData.faces : (faceData.box ? [faceData] : []))
        : [];
      if (!faceList.length) {
        if (callFaceBadge) {
          callFaceBadge.hidden = false;
          callFaceBadge.dataset.state = 'detecting';
          callFaceBadge.textContent = '人脸检测中';
        }
        return;
      }
      const srcW = callPreviewRobot ? (callRobotEl.naturalWidth || 640) : (callVideoEl.videoWidth || 640);
      const srcH = callPreviewRobot ? (callRobotEl.naturalHeight || 480) : (callVideoEl.videoHeight || 480);
      const scale = Math.max(rect.width / srcW, rect.height / srcH);
      const drawnW = srcW * scale;
      const drawnH = srcH * scale;
      const ox = (rect.width - drawnW) / 2;
      const oy = (rect.height - drawnH) / 2;
      const xAt = (x, w = 0) => ox + (1 - x - w) * drawnW;
      const yAt = y => oy + y * drawnH;
      const palette = ['#4ade80', '#38bdf8', '#a78bfa', '#fb923c'];

      faceList.forEach((f, idx) => {
        if (!f.box) return;
        const [bx, by, bw, bh] = f.box;
        const x = xAt(bx, bw), y = yAt(by), w = bw * drawnW, h = bh * drawnH;
        const color = f.user_id ? (f.confirmed ? palette[idx % palette.length] : '#facc15') : '#f87171';
        callFaceCtx.strokeStyle = color;
        callFaceCtx.lineWidth = 2;
        callFaceCtx.strokeRect(x, y, w, h);
        // Draw crisp corner accents so the bounding box stays visible at PiP scale.
        const corner = Math.max(6, Math.min(12, Math.min(w, h) * 0.24));
        callFaceCtx.lineWidth = 3;
        callFaceCtx.beginPath();
        callFaceCtx.moveTo(x, y + corner); callFaceCtx.lineTo(x, y); callFaceCtx.lineTo(x + corner, y);
        callFaceCtx.moveTo(x + w - corner, y); callFaceCtx.lineTo(x + w, y); callFaceCtx.lineTo(x + w, y + corner);
        callFaceCtx.moveTo(x, y + h - corner); callFaceCtx.lineTo(x, y + h); callFaceCtx.lineTo(x + corner, y + h);
        callFaceCtx.moveTo(x + w - corner, y + h); callFaceCtx.lineTo(x + w, y + h); callFaceCtx.lineTo(x + w, y + h - corner);
        callFaceCtx.stroke();

        if (faceList.length > 1) {
          const identity = state.faceUsers.find(item => item.user_id === f.user_id) || f;
          const tag = f.user_id ? identityName(identity) : '陌生人';
          callFaceCtx.font = 'bold 10px sans-serif';
          const tw = callFaceCtx.measureText(tag).width + 8;
          const lx = Math.max(2, Math.min(rect.width - tw - 2, x));
          const ly = Math.max(2, y - 16);
          callFaceCtx.fillStyle = 'rgba(15, 25, 22, 0.8)';
          callFaceCtx.fillRect(lx, ly, tw, 15);
          callFaceCtx.fillStyle = '#fff';
          callFaceCtx.fillText(tag, lx + 4, ly + 11);
        }
      });

      if (callFaceBadge) {
        const primary = faceList[0];
        const identity = state.faceUsers.find(item => item.user_id === primary.user_id) || primary;
        const pct = primary.match_metric === 'cosine' && typeof primary.confidence === 'number'
          ? ` ${Math.round(primary.confidence * 100)}%` : '';
        callFaceBadge.hidden = false;
        if (primary.user_id && primary.confirmed) {
          callFaceBadge.dataset.state = 'matched';
          callFaceBadge.textContent = `${identityName(identity)}${pct}`;
        } else if (primary.user_id) {
          callFaceBadge.dataset.state = 'confirming';
          callFaceBadge.textContent = `${identityName(identity)} · 确认中`;
        } else {
          callFaceBadge.dataset.state = 'stranger';
          callFaceBadge.textContent = '陌生人';
        }
      }
    }

    async function captureCallFaceBlob() {
      if (!callPreviewActive || callPreviewRobot || callVideoEl.readyState < 2 || !callVideoEl.videoWidth) return null;
      const w = Math.min(480, callVideoEl.videoWidth);
      const h = Math.max(120, Math.round(w * (callVideoEl.videoHeight / callVideoEl.videoWidth)));
      if (callFaceOffscreen.width !== w || callFaceOffscreen.height !== h) {
        callFaceOffscreen.width = w;
        callFaceOffscreen.height = h;
      }
      callFaceOffCtx.drawImage(callVideoEl, 0, 0, w, h);
      return new Promise(resolve => callFaceOffscreen.toBlob(resolve, 'image/jpeg', 0.72));
    }

    function scheduleCallFaceVision() {
      clearTimeout(callVisionTimer);
      if (!callPreviewActive || callPreviewRobot || state.cameraOn) return;
      callVisionTimer = setTimeout(() => { runCallFaceVision(); }, 650);
    }

    async function runCallFaceVision(robotBlob = null) {
      if (!callPreviewActive || state.cameraOn || callVisionBusy) return;
      const req = callVisionRequest;
      callVisionBusy = true;
      try {
        const blob = robotBlob || await captureCallFaceBlob();
        if (!blob || req !== callVisionRequest || !callPreviewActive || state.cameraOn) return;
        const qs = new URLSearchParams({
          track: 'face',
          aruco: '0',
          posture: state.scene === 'study' ? '1' : '0',
          yaw: String(Math.round(state.angles[2])),
          pitch: String(Math.round(state.angles[3])),
        });
        const resp = await fetch(`/api/embodied/vision?${qs}`, {
          method: 'POST',
          headers: {'Content-Type': 'image/jpeg'},
          body: blob,
        });
        if (!resp.ok) return;
        const data = await resp.json();
        if (req !== callVisionRequest || !callPreviewActive || state.cameraOn) return;
        lastCallFaceOverlay = data;
        state.lastOverlay = data;
        const previousUserId = state.activeUser.user_id;
        if (data.active_user || data.profile) applyCompanionUpdate(data);
        const primaryFace = data.face?.faces?.[0] || data.face;
        const confirmedUid = primaryFace?.confirmed && primaryFace?.user_id ? primaryFace.user_id : '';
        const newlyConfirmed = Boolean(confirmedUid && confirmedUid !== lastCallFaceConfirmedUid);
        if (newlyConfirmed) lastCallFaceConfirmedUid = confirmedUid;
        if (previousUserId !== state.activeUser.user_id || newlyConfirmed) {
          refreshMemory().catch(err => setSpeech('记忆', err.message));
          videoChat?.refreshContext();
        }
        if (data.active_user?.user_id && data.active_user.user_id !== 'guest') $('#introBanner').hidden = true;
        if (data.emotion) renderRadar(data.emotion);
        if (data.traces) renderTraces(data.traces);
        drawCallFaceOverlay();
      } catch {
        // Ignore transient recognition failures during live preview.
      } finally {
        callVisionBusy = false;
        scheduleCallFaceVision();
      }
    }

    function stopCallFaceVision() {
      callPreviewActive = false;
      callPreviewRobot = false;
      callVisionRequest += 1;
      lastCallFaceConfirmedUid = '';
      clearTimeout(callVisionTimer);
      callVisionTimer = null;
      clearCallFaceOverlay();
    }

    window.addEventListener('resize', () => { if (callPreviewActive) drawCallFaceOverlay(); });

    videoChat = createVideoChat($('#dialogue'), {
      video: callVideoEl, autoMic: true, startWithCamera: false,
      robotPreview: callRobotEl, usbMedia, usbVolume: robotVolume,
      ownerOnly: state.ownerOnlyVoice, ownerMeter: true, volume: state.volume / 100,
      canStart: isIdentityReady,
      canWake: () => isIdentityReady() && state.view === 'chat' && !capture &&
        !$('#settingsDialog').open && !wakePolicyBlocked,
      onWakePending(heard) {
        setCallHudLevel(heard ? 0 : -1);
      },
      idleTimeoutMs: 20000,
      beforeCamera: () => { stopCamera(); stopEnrollCamera(); },
      beforeStart: () => { cancelCapture(); resetHardwareAudio(); },
      onPreviewState({active, robot}) {
        if (!active) {
          stopCallFaceVision();
          return;
        }
        callPreviewActive = true;
        callPreviewRobot = Boolean(robot);
        callVisionRequest += 1;
        lastCallRobotVision = 0;
        lastCallFaceOverlay = null;
        drawCallFaceOverlay();
        if (!robot) {
          clearTimeout(callVisionTimer);
          callVisionTimer = setTimeout(() => { runCallFaceVision(); }, 250);
        }
      },
      onPreviewFrame(blob) {
        if (!callPreviewActive || !callPreviewRobot || state.cameraOn || callVisionBusy) return;
        const now = performance.now();
        if (now - lastCallRobotVision < 750) return;
        lastCallRobotVision = now;
        runCallFaceVision(blob);
      },
      async onSelectVoice(voice) {
        stopVoice();
        const previous = state.activeVoice;
        state.activeVoice = voice;
        try {
          const data = await post('/api/embodied/voice', {voice});
          state.activeVoice = data.active_voice;
          return state.activeVoice;
        } catch (err) {
          state.activeVoice = previous;
          throw err;
        }
      },
      onSampleChange(active) {
        auditioning = active;
        if (active) cancelSpeechPlayback();
        else updateDucking();
      },
      onMicLevel(level, meta) {
        pushLiveVoiceLevel(level, meta);
        if (callHudLevel >= 0) {
          const showInput = meta.active && !meta.paused && state.callPhase !== 'speaking';
          setCallHudLevel(showInput ? Math.round(level * 100) : 0);
        }
      },
      onVoiceprintIdentified({speaker, preview}) {
        const sim = typeof speaker?.similarity === 'number' && speaker.similarity > 0
          ? ` ${Math.round(speaker.similarity * 100)}%` : '';
        const text = '声纹核验 · ' + speakerLabel(speaker) + sim;
        $('#callStatus').textContent = text;
        setLiveVoiceprintState(speaker?.recognized ? 'matched' : 'listening', text,
          speaker?.recognized ? `${roleLabel(speaker)}${sim}` : '已收音', 2600);
        if (preview) return;
        const row = [...liveRows.values()].find(turn => turn.started && !turn.speaker && !turn.refusal);
        if (!row) { waitingSpeakers.push(speaker); return; }
        row.speaker = speaker;
        if (row.user) setChatLabel(row.user.querySelector('.msg-meta'), chatSpeakerLabel(speaker));
      },
      onVoiceprintBlocked(data) {
        if (data.profile || data.active_user) applyCompanionUpdate(data, {scoped: true});
        const sim = typeof data.speaker?.similarity === 'number' && data.speaker.similarity > 0
          ? ` ${Math.round(data.speaker.similarity * 100)}%` : '';
        const statusText = `声纹拦停 · ${speakerLabel(data.speaker)}${sim}（只听主人模式）`;
        $('#callStatus').textContent = statusText;
        setLiveVoiceprintState('blocked', statusText, `已拦截${sim}`, 3600);
        triggerFace(7, 10, 'urgent');
        renderTraces(data.traces);
        if (!data.silent) {
          stopVoice();
          // Swallow the accompanying local refusal turn so it never clutters chatLog;
          // status is already displayed in the top-right voiceprint pill.
          pendingRefusal = true;
        }
      },
      onTurn(turn) {
        if (turn.profile || turn.persona || turn.active_user || turn.face_users || turn.speakers) {
          applyCompanionUpdate(turn, {scoped: true});
        }
        const row = liveRow(turn.id);
        if (!row.started) {
          if (speechRequest) cancelSpeechPlayback();
          row.started = true;
          if (pendingRefusal) {
            row.refusal = true;
            if (pendingRefusal !== true) row.bot = pendingRefusal;
            pendingRefusal = null;
          } else row.speaker = waitingSpeakers.shift();
        }
        if (row.refusal) return;
        const log = $('#chatLog');
        const atEnd = log.scrollHeight - log.clientHeight - log.scrollTop < 40;
        if (turn.user) {
          const lateTranscript = row.bot && !row.user;
          updateLine(row, 'user', turn.user, row.speaker ? chatSpeakerLabel(row.speaker) : labelIdentity(activeIdentity(), '实时语音 · '));
          if (lateTranscript) row.bot.before(row.user);
        }
        if (turn.cat) updateLine(row, 'bot', turn.cat, state.persona.name);
        if (atEnd) log.scrollTop = log.scrollHeight;
      },
      onEmbodiedUpdate(data) {
        applyCompanionUpdate(data, {animate: false, scoped: true});
        const currentTurn = liveRows.get(data.item_id);
        if (currentTurn?.speaker && currentTurn.user) {
          setChatLabel(currentTurn.user.querySelector('.msg-meta'), chatSpeakerLabel(currentTurn.speaker));
        }
        if (Array.isArray(data.angle_sequence) && data.angle_sequence.length >= 2) {
          const from = cat?.angles() || state.angles;
          const seq = data.angle_sequence.map(frame => frame.slice());
          state.angles = seq.shift();
          liveAngleQueue = seq;
          liveAngleTransition = {from, target: state.angles, start: performance.now()};
          manualServoHoldUntil = Date.now() + 3500;
          updateAngleHud();
        } else if (Array.isArray(data.angles) && data.angles.length === 4 && data.angles.some((v, i) => v !== state.angles[i])) {
          const from = cat?.angles() || state.angles;
          liveAngleQueue = [];
          state.angles = data.angles.slice();
          liveAngleTransition = {from, target: state.angles, start: performance.now()};
          manualServoHoldUntil = Date.now() + 3500;
          updateAngleHud();
        }
        renderRadar(data.emotion);
        const face = data.face_id > 1 ? data.face_id : data.expression || data.face_id;
        if (face) triggerFace(face, undefined, data.blocked ? 'urgent' : 'normal');
        renderMemory(data.memory);
        renderTraces(data.traces);
        renderBio(data.bio);
        if (data.tool_calls?.length || data.action_notice || data.fact_check) {
          const row = liveRow(data.item_id);
          row.bot ||= appendChat('bot', '', state.persona.name, data.blocked);
          if (data.blocked) {
            row.bot.querySelector('.msg-body').textContent = data.reply || data.action_notice;
            pendingRefusal = row.bot;
          } else addChatDetails(row.bot, data);
        }
        refreshInsightsSoon();
      },
      onCameraChanged({enabled}) {
        $('#callStatus').textContent = enabled
          ? (state.usbConnected ? '实时对话 · 已共享机器人画面' : '实时对话 · 视频已共享')
          : '实时对话 · 仅语音';
      },
      onSceneChanged({scene}) {
        $('#callStatus').textContent = (scene === 'study' ? '专注学习' : '自由陪伴') + ' · ' + (state.ownerOnlyVoice ? '只听主人' : '听所有人');
      },
      onOwnerOnlyChanged({enabled}) {
        $('#callStatus').textContent = enabled ? '声纹锁定 · 只听主人' : '开放收音 · 可听其他声音';
      },
      onPlaybackInterrupt() {
        if (speaking) cancelSpeechPlayback();
        setLiveVoiceprintState('interrupted', '', '', 550);
        paintLiveVoiceprint(true);
      },
      onChange(call) {
        if (call.profile || call.persona || call.active_user || call.face_users || call.speakers) {
          applyCompanionUpdate(call, {scoped: true});
        }
        if (state.callPhase !== call.phase) {
          if (call.phase === 'connecting') {
            stopVoice();
            liveRows.clear();
            waitingSpeakers.length = 0;
            pendingRefusal = null;
          }
          const [label, face] = phases[call.phase];
          if (!pendingRefusal && !liveRows.get(call.turnId)?.refusal) {
            triggerFace(face, call.phase === 'speaking' ? 1 : undefined);
            setSpeech('实时对话', label);
          }
          state.callPhase = call.phase;
          setCallHudLevel(call.phase === 'idle' ? -1 : 0);
          $('#btnVoiceChat').disabled = !isIdentityReady() || call.phase !== 'idle';
          $('.nav-tab[data-view="chat"]').classList.toggle('live', call.phase !== 'idle');
          if (call.phase === 'idle') {
            liveVoiceLevels.fill(0);
            liveVoiceHoldUntil = 0;
            const card = $('#liveVoiceprintCard');
            if (card) card.dataset.state = 'idle';
            paintLiveVoiceprint(false);
          } else if (call.phase === 'muted') {
            liveVoiceLevels.fill(0);
            const card = $('#liveVoiceprintCard');
            if (card) card.dataset.state = 'paused';
            paintLiveVoiceprint(false);
          } else if (call.phase === 'speaking' && state.usbConnected && !usbMedia.fullDuplex) {
            liveVoiceLevels.fill(0);
            const card = $('#liveVoiceprintCard');
            if (card) card.dataset.state = 'paused';
            paintLiveVoiceprint(false);
          } else if (['speaking', 'listening'].includes(call.phase) && Date.now() >= liveVoiceHoldUntil) {
            const card = $('#liveVoiceprintCard');
            if (card) card.dataset.state = call.phase;
          }
          if (call.phase === 'speaking' && speechRequest) cancelSpeechPlayback();
          setSpeaking(call.phase === 'speaking');
          flushCue();
        }
        if (call.text && call.phase === 'speaking') setSpeech('实时对话', call.text);
      },
    });
    setInterval(() => syncCallHud(true), 650);
    initState().then(() => videoChat.open());

    const laptopAudio = createLaptopIO({log(message) { $('#micMeta').textContent = message; }});
    let micSample = null;
    function resetHardwareAudio() {
      micSample?.abort();
      micSample = null;
      laptopAudio.stop();
      $('#micStart').disabled = false;
      $('#micStart').textContent = '开始测音量';
      $('#usbSpeakerStatus').textContent = '';
      $('#level').style.width = '0%';
      $('#usbVolumeControl').hidden = !state.usbConnected;
      $('#audioDevice').textContent = state.usbConnected ? '机器人麦克风 / 扬声器'
        : usbMedia.mode === 'unavailable' ? 'USB 已被其他页面占用' : '笔记本';
      $('#micMeta').textContent = state.usbConnected ? '对机器人麦克风说话，查看高通去直流并增益后的输入电平。'
        : '对麦克风说话，可以查看输入电平。';
    }
    releaseHardwareMeter = resetHardwareAudio;
    $('#micStart').onclick = async () => {
      if (usbMedia.mode === 'laptop') return laptopAudio.start('micStart');
      if (!state.usbConnected) {
        $('#micMeta').textContent = '机器人 USB 已被其他页面占用。';
        return;
      }
      if (micSample) return resetHardwareAudio();
      const request = new AbortController();
      micSample = request;
      $('#micStart').textContent = '停止测音量';
      try {
        await usbMedia.microphone(request.signal, bytes => {
          const db = 20 * Math.log10(Math.max(pcmRms(bytes), 1e-6));
          // Gated silence sits below -58 dBFS, so the bar rests near 0.
          // Speech near -15 dBFS fills most of it. -42 dBFS is empty; -12 dBFS is full.
          $('#level').style.width = Math.max(0, Math.min(100, (db + 42) * 100 / 30)) + '%';
          $('#micMeta').textContent = '机器人麦克风 · ' + db.toFixed(1) + ' dBFS（高通去直流、增益后）';
        });
      } catch (err) {
        if (micSample !== request) return;
        resetHardwareAudio();
        $('#micMeta').textContent = '机器人麦克风不可用 · ' + err.message;
      }
    };
    $('#tone').onclick = async () => {
      if (usbMedia.mode === 'laptop') return laptopAudio.start('tone');
      const speakerStatus = $('#usbSpeakerStatus');
      if (!state.usbConnected) {
        speakerStatus.textContent = '机器人 USB 已被其他页面占用。';
        return;
      }
      try {
        const played = await usbMedia.tone(440, robotVolume);
        speakerStatus.textContent = played ? '已播放机器人扬声器测试音。' : '机器人扬声器已静音，未播放测试音。';
      } catch (err) {
        if (state.usbConnected) speakerStatus.textContent = err.message;
      }
    };

    const settings = $('#settingsDialog');
    const settingsTabs = $$('[data-settings-tab]');
    const profileEditor = $('#profileEditor');
    const profileFeedback = '#profileFeedback';
    const preferencesFeedback = '#profilePreferencesFeedback';

    profileEditor.addEventListener('input', ({target}) => {
      const field = target.name;
      if (field === 'owner_name' || field === 'custom_persona_note') {
        setProfileDraft(field, target.value);
        if (field === 'owner_name') syncEnrollmentNames();
        return;
      }
      if (field === 'interests') {
        const selected = Array.from(profileEditor.querySelectorAll('[name="interests"]:checked'), input => input.value);
        setProfileDraft(field, selected);
      } else if (field === 'reply_length') {
        setProfileDraft(field, target.value);
        setProfileDraft('max_reply_chars', replyPresets()[target.value]);
      } else if (field === 'max_reply_chars') {
        const chars = Number(target.value);
        setProfileDraft(field, chars);
        setProfileDraft('reply_length', replyLengthFor(chars));
      } else if (field === 'age_group' || field === 'speaking_style' || field === 'persona_id') {
        setProfileDraft(field, field === 'persona_id' ? Number(target.value) : target.value);
      } else return;
      renderProfileEditor();
    });
    profileEditor.addEventListener('submit', async event => {
      event.preventDefault();
      const button = $('#btnSaveProfile');
      const draft = {...profileDraft};
      const patch = {...draft, configured: true};
      for (const field of ['owner_name', 'custom_persona_note']) {
        if (field in patch) patch[field] = patch[field].trim();
      }
      button.disabled = true;
      try {
        await saveProfile(patch, profileFeedback, () => {
          for (const field of Object.keys(draft)) {
            if (profileDraft[field] === draft[field]) delete profileDraft[field];
          }
        });
      } catch {} finally { button.disabled = false; }
    });

    function previewVolume(volume) {
      volumePreview = volume;
      applyVolume();
      renderProfilePreferences();
    }
    function persistVolume(volume, feedback) {
      previewVolume(volume);
      const clearPreview = () => { if (volumePreview === volume) volumePreview = undefined; };
      return saveProfile({volume}, feedback, clearPreview).catch(() => {
        clearPreview();
        applyVolume();
        renderProfilePreferences();
      });
    }
    for (const [id, feedback] of [['profileVolume', preferencesFeedback], ['profileEditorVolume', profileFeedback], ['usbVolume', preferencesFeedback]]) {
      const input = $('#' + id);
      input.oninput = () => previewVolume(Number(input.value));
      input.onchange = () => persistVolume(Number(input.value), feedback);
    }
    $('#btnMuteVolume').onclick = () => persistVolume(state.volume ? 0 : lastAudibleVolume, preferencesFeedback);

    function persistReplyLength(chars, length = replyLengthFor(chars)) {
      const clearPreview = () => { if (lengthPreview === chars) lengthPreview = undefined; };
      delete profileDraft.max_reply_chars;
      delete profileDraft.reply_length;
      return saveProfile({max_reply_chars: chars, reply_length: length}, preferencesFeedback, clearPreview).catch(() => {
        clearPreview();
        renderProfileEditor();
        renderProfilePreferences();
      });
    }
    const replySlider = $('#settingsReplyChars');
    replySlider.oninput = () => {
      lengthPreview = Number(replySlider.value);
      renderProfileEditor();
      renderProfilePreferences();
    };
    replySlider.onchange = () => persistReplyLength(Number(replySlider.value));
    $('#settingsReplyPresets').onclick = event => {
      const preset = event.target.dataset.replyPreset;
      if (preset) return persistReplyLength(replyPresets()[preset], preset);
    };

    function switchSettingsTab(tab) {
      const target = ['identity', 'general', 'ai'].includes(tab) ? tab : 'identity';
      if (state.settingsTab === 'identity' && target !== 'identity') stopEnrollCamera();
      state.settingsTab = target;
      settingsTabs.forEach(btn => {
        const on = btn.dataset.settingsTab === target;
        btn.classList.toggle('active', on);
        btn.setAttribute('aria-selected', String(on));
      });
      const panels = {
        identity: $('#settingsPanelIdentity'),
        general: $('#settingsPanelGeneral'),
        ai: $('#settingsPanelAi'),
      };
      for (const [key, panel] of Object.entries(panels)) {
        if (panel) panel.hidden = key !== target;
      }
      if (target === 'ai') openSettings();
    }
    openSettingsModal = (tab = 'identity', {onboarding = false} = {}) => {
      if (typeof settings?.showModal !== 'function') return;
      const titleEl = $('#settingsTitle');
      if (titleEl) titleEl.textContent = onboarding ? '初次见面 · 个性化与身份录入' : '设置中心';
      $('#profileTitle').textContent = onboarding ? '伙伴个性化初始化' : '伙伴个性化设置';
      const banner = $('#onboardingBanner');
      if (banner) banner.hidden = !onboarding && state.faceCount > 0 && state.speakerCount > 0;
      syncIdentityStatus();
      switchSettingsTab(tab);
      if (!settings.open) settings.showModal();
      videoChat.syncControls();
      writeRoute();
    };
    settingsTabs.forEach(btn => {
      btn.onclick = () => switchSettingsTab(btn.dataset.settingsTab);
    });
    learning = EducationPanel({api, post, speak: speakOnline, stopSpeech: stopVoice, activeUser: () => learningIdentity().user_id,
      activeLearner: () => selectedLearner?.user_id,
      view: () => state.view, refreshInsights: refreshInsightsSoon,
      onPolicy: blocked => {
        wakePolicyBlocked = blocked;
        materials?.setBlocked(blocked);
        videoChat.syncControls();
      },
      onScopeError: refreshLearningSession,
      onLock: () => { cancelCapture(); stopVoice(); if (state.callPhase !== 'idle') videoChat.resetMedia('家长管控已暂停互动'); }});
    materials = MaterialsPanel({
      api, post, speak: speakOnline, stopSpeech: stopVoice, onScopeError: refreshLearningSession,
      activeLearner: () => selectedLearner?.user_id, onLocked: () => learning.refreshParent(),
      onComplete: refreshInsightsSoon, mediaMode: () => usbMedia.mode,
      robotCamera: (signal, onFrame) => usbMedia.camera(signal, onFrame),
    });
    for (const [button, mode] of [['eduActivityTasks', 'tasks'], ['eduActivityBook', 'book'], ['eduActivityStroke', 'stroke']]) {
      $('#' + button).onclick = () => {
        learning.stopMic();
        materials.select(mode);
        if (mode === 'tasks') learning.load();
      };
    }
    learningSessionReady = refreshLearningSession();
    document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshLearningSession(); });
    window.addEventListener('focus', refreshLearningSession);
    const desktopMap = DesktopMapPanel({api, usbMedia, beforeCamera() {
      stopCamera();
      stopEnrollCamera();
      videoChat.setCamera(false);
    }});
    const spectralWorkbench = SpectralWorkbench({api});
    const tabs = $$('.nav-tab').filter(tab => !tab.hidden);
    function switchView(name, announce = true) {
      const changed = name !== state.view;
      if (changed) { activityVersion++; learning.stopMic(); materials.leave(); cancelCapture(); stopVoice(); }
      if (name !== 'chat' && state.callPhase === 'idle') videoChat.setCamera(false);
      if (state.view === 'vision' && name !== 'vision') stopCamera();
      if (state.view === 'hardware' && name !== 'hardware') {
        resetHardwareAudio();
        desktopMap.stop();
        spectralWorkbench.stop();
        usbFaceSent = undefined;
      }
      state.view = name;
      videoChat.syncControls();
      if (changed) {
        syncUsbFace();
        renderFocusHud();
      }
      tabs.forEach(b => {
        const on = b.dataset.view === name;
        b.classList.toggle('active', on);
        b.setAttribute('aria-selected', String(on));
        b.tabIndex = on ? 0 : -1;
        b.setAttribute('aria-controls', 'view-' + b.dataset.view);
      });
      $$('.deck-view').forEach(v => { v.hidden = v.id !== 'view-' + name; });
      if (name === 'hardware') refreshHardware();
      if (name === 'education') {
        learningSessionReady.then(() => {
          if (state.view !== 'education') return;
          if (materials.mode() === 'tasks') learning.load(); else materials.load();
        });
      }
      if (name === 'growth') {
        (announce ? refreshLearningSession() : learningSessionReady).then(() => {
          if (state.view === 'growth') refreshInsights();
        });
        learning.refreshParent(true);
      }
      if (name === 'vision') reloadSpeakers();
      if (name === 'cognition') refreshCognition();
      if (announce && changed) {
        const cues = {chat: '我们接着聊吧。', vision: '我准备好看手势和认人了。',
          cognition: '这里收着我们的情绪和记忆。', hardware: '可以在这里调试我的四个关节。'};
        if (cues[name]) speakOnline(cues[name]);
      }
    }
    function writeRoute() {
      const url = new URL(location.href);
      url.searchParams.delete('activity');
      url.searchParams.set('tab', state.view);
      url.searchParams.delete('mode');
      if (settings.open) url.searchParams.set('modal', 'settings');
      else url.searchParams.delete('modal');
      history.replaceState(null, '', url);
    }
    function readRoute(announce = true) {
      const params = new URLSearchParams(location.search);
      const requested = params.get('tab');
      const name = tabs.find(tab => tab.dataset.view === requested)?.dataset.view || 'chat';
      switchView(name, announce);
      if (params.get('modal') === 'settings') openSettingsModal('ai');
      else if (settings.open) settings.close();
      if (requested && name !== requested) writeRoute();
    }
    tabs.forEach(b => b.onclick = () => { switchView(b.dataset.view); writeRoute(); });
    tabs.forEach((tab, i) => tab.onkeydown = e => {
      const keys = {ArrowRight: (i + 1) % tabs.length, ArrowLeft: (i + tabs.length - 1) % tabs.length,
        Home: 0, End: tabs.length - 1};
      if (!(e.key in keys)) return;
      e.preventDefault();
      tabs[keys[e.key]].focus();
      tabs[keys[e.key]].click();
    });
    $('#btnSettings').onclick = () => {
      openSettingsModal(!state.faceCount || !state.speakerCount ? 'identity' : 'general');
    };
    const openIdentityBtn = $('#btnOpenIdentity');
    if (openIdentityBtn) openIdentityBtn.onclick = () => openSettingsModal('identity');
    const goEnrollBtn = $('#btnGoEnroll');
    if (goEnrollBtn) goEnrollBtn.onclick = () => openSettingsModal('identity', {onboarding: !isIdentityReady()});
    const manageIdentityBtn = $('#btnManageIdentity');
    if (manageIdentityBtn) manageIdentityBtn.onclick = () => switchSettingsTab('identity');
    $('#btnEditProfile').onclick = () => {
      switchSettingsTab('identity');
      $('#profileOwnerName').focus();
    };
    for (const id of ['faceRole', 'speakerRole']) {
      $('#' + id).onchange = e => { e.target.dataset.changed = 'true'; syncEnrollmentNames(); };
    }
    $('#cancelVoiceprint').onclick = cancelCapture;
    resetVoiceprintViz();
    function setFaceMode(multi) {
      faceMultiSelect = multi;
      if (!multi && selectedFaces.size > 1) selectedFaces.clear();
      renderFaceSelection();
    }
    $('#faceSingleMode').onclick = () => setFaceMode(false);
    $('#faceMultiMode').onclick = () => setFaceMode(true);
    $('#faceSelectAll').onclick = () => {
      const wasAll = selectedFaces.size === state.faceUsers.length;
      selectedFaces.clear();
      if (!wasAll) state.faceUsers.forEach(u => selectedFaces.add(u.user_id));
      renderFaceSelection();
    };
    async function faceAction(method, ids, options, message) {
      const hint = $('#faceEnrollHint');
      try {
        const result = await api('/api/embodied/face/users', {
          method, headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({user_ids: ids, ...options}),
        });
        if (!result.result?.ok) throw new Error('档案已变化，请刷新后再试。');
        applyCompanionUpdate(result, {legacyFaceUsers: result.users});
        videoChat.refreshContext();
        await refreshMemory();
        refreshInsightsSoon();
        hint.textContent = message;
      } catch (err) { hint.textContent = err.message; }
    }
    $('#faceUserList').onclick = e => {
      const pick = e.target.closest('button[data-pick-face]')?.dataset.pickFace;
      if (pick) {
        const wasSelected = selectedFaces.has(pick);
        if (!faceMultiSelect) selectedFaces.clear();
        if (wasSelected) selectedFaces.delete(pick);
        else selectedFaces.add(pick);
        renderFaceSelection();
        [...$('#faceUserList').querySelectorAll('.face-pick')].find(btn => btn.dataset.pickFace === pick)?.focus();
      }
      const uid = e.target.closest('button[data-face-user]')?.dataset.faceUser;
      if (uid && confirm('删除这个已录入的人脸？')) faceAction('DELETE', [uid], null, '已删除该人脸特征。');
    };
    $('#faceActivate').onclick = () => faceAction('PATCH', [...selectedFaces], {select: true},
      '已切换对话档案。涉及个人信息时，请正对摄像头核验身份。');
    $('#faceRenameForm').onsubmit = event => {
      event.preventDefault();
      const field = $('#faceRenameName');
      const name = field.value.trim();
      if (name && !faceMultiSelect && selectedFaces.size === 1 && selectedFaces.has(field.dataset.userId))
        return faceAction('PATCH', [field.dataset.userId], {name}, '已更新人脸档案称呼。');
    };
    $('#faceSetOwner').onclick = () => faceAction('PATCH', [...selectedFaces], {role: 'owner'}, '已将所选档案设为主人。');
    $('#faceSetFamily').onclick = () => faceAction('PATCH', [...selectedFaces], {role: 'family'}, '已将所选档案设为家庭成员。');
    $('#faceDeleteSelected').onclick = () => {
      if (confirm(`删除已选的 ${selectedFaces.size} 张人脸档案？`)) {
        faceAction('DELETE', [...selectedFaces], null, '已删除所选人脸特征。');
      }
    };
    const identityDoneBtn = $('#btnIdentityDone');
    if (identityDoneBtn) identityDoneBtn.onclick = () => {
      markOnboardingDismissed();
      settings.close?.();
    };
    const enrollCamBtn = $('#btnEnrollCamToggle');
    if (enrollCamBtn) enrollCamBtn.onclick = () => {
      if (state.enrollCameraOn) stopEnrollCamera();
      else startEnrollCamera();
    };
    settings.addEventListener('close', () => {
      stopEnrollCamera();
      if (capture?.enroll) cancelCapture();
      markOnboardingDismissed();
      videoChat.syncControls();
      writeRoute();
    });
    settings.addEventListener('settingssaved', async () => {
      try {
        const [snapshot] = await Promise.all([api('/api/embodied/state'), videoChat.refresh()]);
        if (state.activeVoice !== snapshot.active_voice) {
          stopVoice();
          state.activeVoice = snapshot.active_voice;
          videoChat.setVoice(state.activeVoice);
        }
        applyCompanionUpdate(snapshot, {animate: false});
      } catch (err) { setSpeech('音色设置', err.message); }
    });
    window.addEventListener('popstate', readRoute);

    const ownerOnlyBtn = $('#btnOwnerOnly');
    let savingOwnerOnly = false;
    async function setOwnerOnlyVoice(enabled) {
      if (savingOwnerOnly || enabled === state.ownerOnlyVoice) return;
      savingOwnerOnly = true;
      ownerOnlyBtn.setAttribute('aria-busy', 'true');
      try {
        await saveProfile({owner_only_voice: enabled}, '#voiceHint');
        const hint = state.ownerOnlyVoice ? '已保存「只听主人」模式。' : '已保存「听所有人」模式。';
        $('#voiceHint').textContent = hint;
        if (state.callPhase === 'idle') setSpeech('声音识别范围', hint);
      } catch {
        // saveProfile displays the error and leaves the confirmed mode in place.
      } finally {
        savingOwnerOnly = false;
        ownerOnlyBtn.removeAttribute('aria-busy');
      }
    }
    ownerOnlyBtn.onclick = event => {
      const mode = event.target.dataset.ownerOnly;
      return setOwnerOnlyVoice(mode === undefined ? !state.ownerOnlyVoice : mode === 'true');
    };
    ownerOnlyBtn.onkeydown = event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      return setOwnerOnlyVoice(event.key === 'ArrowLeft');
    };

    // Scene switcher: companion (no posture alert) <-> study (posture guard ON)
    function setSceneMode(mode, announce = true) {
      if (announce && mode === state.scene) return;
      if (announce) activityVersion++;
      cancelCapture();
      state.scene = mode === 'study' ? 'study' : 'companion';
      state.posture = state.scene === 'study';
      videoChat.setScene(state.scene);
      document.documentElement.dataset.scene = state.scene;
      $('#chkPosture').checked = state.posture;
      $('#calibrate').disabled = !state.posture;
      $('#studyFocusDock').hidden = !state.posture;
      renderFocusHud();
      $$('[data-scene]').forEach(b => {
        const on = b.dataset.scene === state.scene;
        b.classList.toggle('active', on);
        b.setAttribute('aria-checked', String(on));
      });
      const badge = $('#postureBadge');
      if (state.scene === 'study') {
        badge.className = 'status-badge active';
        badge.textContent = '学习模式 · 护眼守护已开启';
        api('/api/embodied/posture/calibrate', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({reset: true}),
        }).catch(() => {});
        if (announce) {
          triggerFace(2, 6);
          const line = '已进入专注学习模式，我会陪你一起看护坐姿和用眼距离哦！';
          setSpeech('专注学习模式', line);
          speakOnline(line);
        }
      } else {
        badge.className = 'status-badge';
        badge.textContent = '护眼与门禁 · 专注模式生效';
        if (state.lastOverlay) state.lastOverlay.posture = null;
        if (announce) {
          triggerFace(5, 1);
          const line = '已切回自由陪伴模式，暂停护眼提醒，一起轻松互动吧！';
          setSpeech('自由陪伴模式', line);
          speakOnline(line);
        }
      }
    }
    $$('[data-scene]').forEach(b => b.addEventListener('click', () => setSceneMode(b.dataset.scene, true)));
    setSceneMode('companion', false);

    // Online sound toggle
    $('#btnSound').addEventListener('click', async () => {
      const button = $('#btnSound');
      button.disabled = true;
      try {
        await saveProfile({sound_enabled: !state.soundOn}, preferencesFeedback);
        if (state.soundOn) playTone(740, 100, 'sine');
      } catch {} finally { button.disabled = false; }
    });

    // Stage buttons
    const doCenter = async () => {
      if (state.usbConnected) {
        await usbCommand({action: 'CENTER'});
        lastServoTarget.length = 0;
        $('#usbCommandStatus').textContent = '设备已确认四路回中';
      }
      manualServoHoldUntil = Date.now() + 2000;
      state.angles = [90, 90, 90, 90];
      motion?.reset();
      if (cat) { cat.select(null); cat.previewAll(state.angles); }
      updateAngleHud();
      setSpeech('四路回中', '左耳、右耳、转头、点头已全部复位至 90° 中位。');
    };
    onAction($('#btnCenter'), doCenter);
    onAction($('#btnHwCenter'), doCenter);
    $$('[data-pose]').forEach(btn => onAction(btn, async () => {
      const angles = btn.dataset.pose === 'listen' ? [78, 102, 100, 90] : [90, 90, 90, 78];
      if (state.usbConnected) {
        for (const [ch, angle] of angles.entries()) {
          await sendUsbServo(ch, angle);
          state.angles[ch] = angle;
          applyAngles(state.angles);
        }
        $('#usbCommandStatus').textContent = '设备已确认 · ' + btn.textContent;
      } else {
        applyAngles(angles);
      }
    }));
    $('#btnResetView').addEventListener('click', () => cat && cat.resetView());

    let personaChanges = Promise.resolve();
    let personaVersion = 0;
    $$('[data-persona]').forEach(btn => btn.onclick = () => {
      const id = Number(btn.dataset.persona);
      const version = ++personaVersion;
      const activity = ++activityVersion;
      stopVoice();
      personaChanges = personaChanges.then(async () => {
        if (version !== personaVersion) return;
        const data = await post('/api/embodied/persona', {persona: id});
        if (version !== personaVersion) return;
        applyCompanionUpdate(data);
        videoChat.refreshContext();
        refreshInsightsSoon();
        renderRadar(data.emotion);
        renderMemory(data.memory);
        renderTraces(data.traces);
        appendChat('bot', data.persona.greeting, data.persona.name);
        if (activity === activityVersion) {
          setSpeech(data.persona.name, data.persona.greeting);
          speakOnline(data.persona.greeting, {personaId: id});
        }
      }).catch(err => setSpeech('角色切换', err.message));
    });

    // Chat workspace
    $('#chatForm').addEventListener('submit', e => {
      e.preventDefault();
      const input = $('#chatInput');
      const val = input.value;
      sendChat(val);
    });
    // Vision workspace
    $('#btnCamera').addEventListener('click', toggleCamera);
    $$('[data-track]').forEach(btn => btn.addEventListener('click', () => {
      if (state.track === btn.dataset.track) return;
      activityVersion++;
      state.track = btn.dataset.track;
      state.lastOverlay = null;
      renderExpressionObservation();
      $$('[data-track]').forEach(b => {
        const on = b === btn;
        b.classList.toggle('active', on);
        b.setAttribute('aria-checked', String(on));
      });
      speakOnline(state.track === 'off' ? '已关闭跟随。' : `已切换到${btn.textContent}。`);
    }));
    $('#chkAruco').addEventListener('change', e => { state.aruco = e.target.checked; });
    $('#chkPosture').addEventListener('change', e => setSceneMode(e.target.checked ? 'study' : 'companion', true));

    $('#btnEnrollFace').onclick = () => enrollFace(true);
    $('#btnQuickEnrollFace').onclick = () => enrollFace(false);
    $('#btnCancelFaceEnroll').onclick = () => {
      if (state.enrollCameraOn) cancelFaceEnrollment();
      else stopEnrollCamera();
    };

    onAction($('#btnClearFaces'), async () => {
      if (!confirm('忘记本机所有已录入的人脸？')) return;
      const res = await api('/api/embodied/face/users', {method: 'DELETE'});
      applyCompanionUpdate(res, {legacyFaceUsers: res.users});
      videoChat.refreshContext();
      await refreshMemory();
      refreshInsightsSoon();
      const hint = $('#faceEnrollHint');
      if (hint) hint.textContent = '已清除所有端侧人脸特征模型。';
      setSpeech('隐私数据主权', '已彻底清除所有端侧人脸特征模型。');
    });

    // Cognition workspace (PAD, Memory, MCP)
    const EMO_LINES = {
      praise_correct: '跟你一起玩，我真开心！',
      posture_alert: '小主人离得太近啦，快坐端正保护小眼睛哦！',
      privacy_guard: '自己的小秘密要保护好，可以请身边的老师帮忙哦！',
      idle_decay: '好呀，我稍微打个盹休息一下。',
      reset: '我已经恢复平静稳态啦！',
    };
    $$('[data-emo]').forEach(btn => onAction(btn, async () => {
      const ev = btn.dataset.emo;
      const data = await api('/api/embodied/emotion/event', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({event: ev, note: btn.textContent}),
      });
      renderTraces(data.traces);
      triggerFace(ev === 'reset' ? 1 : (EXPR_TO_ID[ev] || data.emotion.expression), null, ['privacy_guard', 'posture_alert'].includes(ev) ? 'urgent' : 'normal');
      renderRadar(data.emotion);
      if (EMO_LINES[ev]) {
        setSpeech(`PAD 情绪 · ${data.emotion.label}`, EMO_LINES[ev]);
        speakOnline(EMO_LINES[ev]);
      }
    }));

    onAction($('#btnLimitDemo'), async () => {
      const rpc = await api('/api/mcp', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-MCP-Source': 'demo_guard'},
        body: JSON.stringify({
          jsonrpc: '2.0',
          id: Date.now(),
          method: 'tools/call',
          params: {name: 'robot.move_joint', arguments: {channel: 3, angle: 120}},
        }),
      });
      const msg = rpc.error?.message || '安全限位拦截：点头通道超出范围';
      setSpeech('Embodied-MCP 安全限位拦截', msg);
      triggerFace(4, 8, 'urgent');
      speakOnline('安全限位拦截，点头通道超出允许范围，已拒绝执行。');
      const t = await api('/api/mcp/traces');
      renderTraces(t.traces);
    });

    onAction($('#btnMemAdd'), async () => {
      const text = $('#memInput').value.trim();
      if (!text) return;
      const data = await api('/api/embodied/memory', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({user_id: state.activeUser.user_id, summary: text, category: 'interaction'}),
      });
      renderMemory(data.snapshot);
      renderTraces(data.traces);
      if (data.guard_check === 'BLOCKED') {
        triggerFace(7, 10, 'urgent');
        const line = '检测到隐私敏感信息，本地记忆库已拒绝保存原话！';
        setSpeech('隐私护栏拒绝落盘', line);
        speakOnline(line);
      } else {
        videoChat.refreshContext();
        $('#memInput').value = '';
        refreshInsightsSoon();
        setSpeech('三层记忆写入', `已存入「${activeIdentityName()}」的本地记忆库。`);
      }
    });

    onAction($('#btnMemRecall'), async () => {
      const q = $('#memInput').value.trim();
      const data = await api('/api/embodied/memory/recall', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({user_id: state.activeUser.user_id, query: q, top_k: 4}),
      });
      renderTraces(data.traces);
      const bar = $('#memRecallBar');
      bar.hidden = false;
      bar.textContent = data.items.length
        ? `召回 Top-${data.items.length}：` + data.items.map(i => `[${i.tier} · ${Number(i.score).toFixed(2)}] ${i.summary || i.text || `${i.key} · ${i.value}`}`).join(' ｜ ')
        : `未检索到与「${q || '全部'}」相关的记忆条目。`;
    });

    onAction($('#btnMemClear'), async () => {
      if (!confirm('清除所有伙伴的记忆和成长记录？')) return;
      const data = await api('/api/embodied/memory?user_id=all', {method: 'DELETE'});
      videoChat.refreshContext();
      renderMemory(data.snapshot);
      refreshInsightsSoon();
      $('#memRecallBar').hidden = true;
      setSpeech('数据主权一键遗忘', '本地 SQLite 三层记忆库已彻底清空。');
    });

    onAction($('#btnClearTraces'), async () => {
      await api('/api/mcp/traces', {method: 'DELETE'});
      renderTraces([]);
    });

    // Hardware workspace: 8 expressions & USB serial
    $$('[data-face]').forEach(btn => onAction(btn, async () => {
      const id = Number(btn.dataset.face);
      if (state.usbConnected) {
        await usbCommand({action: 'ANIM', animation: id});
        $('#usbCommandStatus').textContent = `设备已确认表情 #${id}`;
      }
      triggerFace(id, null, 'urgent');
      setSpeech('固件表情动画', `已切换为 ST7789 表情 #${id}（${btn.textContent}）。`);
    }));

    async function testScreen(command, preview, notice) {
      const status = $('#screenTestStatus');
      try {
        if (usbMedia.mode === 'unavailable') throw new Error('机器人 USB 已被其他页面占用');
        if (state.usbConnected) await usbCommand(command);
        await preview();
        status.textContent = (state.usbConnected ? '机器人屏幕 · ' : '本地预览 · ') + notice;
      } catch (error) {
        status.textContent = '屏幕测试失败 · ' + error.message;
      }
    }
    const screenColors = ['#ff0000', '#00ff00', '#0000ff', '#ffffff', '#000000'];
    $$('[data-screen-color]').forEach(btn => onAction(btn, () => {
      const color = Number(btn.dataset.screenColor);
      return testScreen({action: 'COLOR', color}, () => cat?.showColor(screenColors[color]), btn.textContent);
    }));
    $('#screenTestForm').onsubmit = event => {
      event.preventDefault();
      const text = $('#screenText').value.trim();
      if (text) return testScreen({action: 'SCREEN', text, landscape: true}, () => cat?.showText(text), '已显示测试文字');
    };

    let usbBusy = false;
    let usbChecking = false;
    let usbRevision = 0;
    let usbAvailable = false;
    let usbMayOwn = false;
    let releaseSent = false;
    let legacyStatus = false;

    function usbButtons() {
      $('#btnUsbConnect').disabled = usbBusy || !usbAvailable || !$('#usbPortSelect').value;
      $('#btnUsbDisconnect').disabled = usbBusy || !state.usbConnected;
      $('#usbPortSelect').disabled = usbBusy || !usbAvailable;
    }

    function renderUsbStatus({connected, owned_by_tab, port, buffered_media, full_duplex, emotion_display, call_display, focus_display}) {
      const owned = Boolean(connected && owned_by_tab);
      usbAvailable = !connected;
      usbMayOwn = owned;
      state.usbConnected = owned;
      state.usbEmotionDisplay = owned && emotion_display === true;
      state.usbCallDisplay = owned && call_display === true;
      state.usbFocusDisplay = owned && focus_display === true;
      if (usbMedia.setMode(owned ? 'robot' : connected ? 'unavailable' : 'laptop', buffered_media, full_duplex)) {
        usbFaceSent = usbFaceWrite = undefined;
        callHudWrite = null;
        callHudSent = -1;
        focusHudWrite = null;
        focusHudSent = -1;
        lastServoTarget.length = 0;
        manualServoHoldUntil = 0;
        const message = owned ? '已切换到机器人媒体，请重新开启所需功能。'
          : connected ? '机器人 USB 被其他页面占用，媒体已关闭。' : 'USB 已断开，请按需重新开启笔记本媒体。';
        selectAmbient('off');
        soundscape.stop();
        audioCtx?.close().catch(() => {});
        audioCtx = toneGain = null;
        videoChat.resetMedia(message);
        cancelCapture();
        stopVoice();
        stopCamera(message);
        stopEnrollCamera(message);
        desktopMap.stop(message);
        resetHardwareAudio();
        $('#usbCommandStatus').textContent = '';
      }
      $('#usbState').textContent = owned ? '已连接 ' + (port || 'USB 实机')
        : connected ? 'USB 已由其他页面连接' : '未连接（当前为本地预演）';
      $('#poseSourceBadge').textContent = owned ? 'USB 实机同步' : '笔记本孪生';
      usbButtons();
      syncUsbFace();
      syncCallHud();
      syncFocusHud(true);
    }

    async function readUsbStatus() {
      if (!legacyStatus) {
        try { return await api('/api/hardware/status?tab_id=' + encodeURIComponent(state.usbTabId)); }
        catch (err) { if (err.status !== 404) throw err; }
        legacyStatus = true;
      }
      // Older servers expose only a firmware STATUS probe. Never adopt a different tab's connection.
      try {
        await post('/api/command', {action: 'STATUS'});
        return {connected: true, owned_by_tab: state.usbConnected};
      } catch (err) {
        if (err.status === 409) return {connected: true, owned_by_tab: false};
        if (!err.message.includes('请先连接 USB 设备')) throw err;
        return {connected: false, owned_by_tab: false};
      }
    }

    async function syncUsb() {
      if (usbBusy || usbChecking) return;
      usbChecking = true;
      const revision = usbRevision;
      try {
        const status = await readUsbStatus();
        if (revision !== usbRevision) return;
        renderUsbStatus(status);
        if (state.usbConnected && state.view === 'hardware' && !document.activeElement?.matches('input:active')) {
          const data = await post('/api/command', {action: 'STATUS', tab_id: state.usbTabId});
          if (revision === usbRevision && state.view === 'hardware' && !document.activeElement?.matches('input:active')) {
            applyAngles(data.result?.angles);
          }
        } else if (state.usbEmotionDisplay && state.view !== 'hardware') {
          const previous = state.pad;
          const emotion = await api('/api/embodied/emotion').catch(() => null);
          if (revision === usbRevision && state.view !== 'hardware' && state.pad === previous) renderRadar(emotion);
        }
      } catch (err) {
        if (revision === usbRevision) {
          usbAvailable = false;
          usbButtons();
          $('#usbState').textContent = 'USB 状态读取失败 · ' + err.message;
        }
      } finally { usbChecking = false; }
    }

    async function refreshHardware() {
      await Promise.all([refreshUsbPorts(), syncUsb()]);
      usbButtons();
    }

    async function changeUsb(connect) {
      if (usbBusy) return;
      const port = $('#usbPortSelect').value;
      if (connect && !port) return;
      usbRevision++;
      usbBusy = true;
      usbButtons();
      if (connect) { usbMayOwn = true; releaseSent = false; }
      try {
        const payload = {tab_id: state.usbTabId};
        if (connect) payload.port = port;
        const result = await post(connect ? '/api/connect' : '/api/disconnect', payload);
        renderUsbStatus({...result, connected: connect, owned_by_tab: connect, port});
        if (connect) applyAngles(result.angles);
      } catch (err) {
        $('#usbCommandStatus').textContent = (connect ? '连接失败 · ' : '断开失败 · ') + err.message;
      } finally {
        usbBusy = false;
        usbButtons();
        await syncUsb();
      }
    }

    function releaseUsb() {
      if (!usbMayOwn || releaseSent) return;
      const body = new Blob([JSON.stringify({tab_id: state.usbTabId})], {type: 'application/json'});
      releaseSent = true;
      try { if (navigator.sendBeacon?.('/api/disconnect', body)) return; } catch {}
      fetch('/api/disconnect', {method: 'POST', body, keepalive: true}).catch(() => {});
    }
    $('#btnUsbRefresh').onclick = refreshHardware;
    $('#btnUsbConnect').onclick = () => changeUsb(true);
    $('#btnUsbDisconnect').onclick = () => changeUsb(false);
    setInterval(() => { if (!document.hidden || state.usbConnected) syncUsb(); }, 2500);
    window.addEventListener('beforeunload', releaseUsb);
    window.addEventListener('pagehide', () => {
      releaseUsb();
      learning.stopMic();
      materials.leave();
      selectAmbient('off');
      cancelCapture();
      soundscape.stop();
      videoChat.close();
      resetHardwareAudio();
      desktopMap.stop();
      spectralWorkbench.stop();
      cancelAnimationFrame(animFrame);
      stopVoice();
      stopCamera();
      stopEnrollCamera();
    });
    window.addEventListener('pageshow', event => {
      if (!event.persisted) return;
      releaseSent = false;
      refreshHardware();
      if (animFrame) animFrame = requestAnimationFrame(animateMotion);
      state.callPhase = 'idle';
      videoChat.open();
      readRoute(false);
    });
    readRoute(false);
    syncUsb();
  });
})();

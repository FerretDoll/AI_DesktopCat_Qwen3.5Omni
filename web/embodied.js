import './embodied-expression.js';
import './focus-companion.js';
import {Booth, pcm16Wav, toBase64} from './media.js';
import {openSettings} from './ai-settings.js';
import {createVideoChat} from './classroom-cloud.js';
import {createLaptopIO} from './twin/laptop-io.js';

(() => {
  'use strict';
  const $ = s => document.querySelector(s);
  const $$ = s => Array.from(document.querySelectorAll(s));

  const state = {
    view: 'chat',
    activeVoice: '',
    callPhase: 'idle',
    scene: 'companion', // 'companion' | 'study' (护眼守护仅在专注学习开启)
    soundOn: true,
    track: 'hand',
    aruco: true,
    posture: false,
    cameraOn: false,
    stream: null,
    timer: null,
    busy: false,
    angles: [90, 90, 90, 90],
    persona: {id: 0, name: '知学侠 · 萌猫'},
    activeUser: {user_id: 'guest', name: '访客'},
    lastOverlay: null,
    usbConnected: false,
    usbTabId: crypto.randomUUID(),
  };

  const cat = window.CatTwin;
  const governor = window.ExpressionGovernor.createExpressionGovernor({minDwellMs: 3500});
  const focus = window.FocusCompanion;
  const soundscape = focus.createAmbientSoundscape();
  const cloud = focus.createThoughtCloudEngine({cooldownMs: 32000, displayMs: 4200});
  const booth = new Booth();
  let capture = null;
  let chatBusy = false;
  let speaking = false;
  let auditioning = false;
  let videoChat;
  let deferredCue = null;
  let activityVersion = 0;
  let speechRequest;
  let insightRequest = 0;
  let memoryCount = 0;
  let liveAngleTransition;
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
    if (!state.soundOn) return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === 'suspended') audioCtx.resume().catch(() => {});
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.type = type;
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.001, audioCtx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.12, audioCtx.currentTime + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + durationMs / 1000);
      osc.connect(gain);
      gain.connect(audioCtx.destination);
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
    $('#voiceState').textContent = state.soundOn ? '千问在线语音就绪' : '语音已静音';
    $('#voiceState').classList.remove('speaking');
  }

  function setSpeaking(active) {
    speaking = active;
    $('#equalizer').classList.toggle('playing', active);
    $('#voiceState').classList.toggle('speaking', active);
    updateDucking();
  }

  function updateDucking() {
    soundscape.setDucking(speaking || auditioning || state.callPhase !== 'idle' || Boolean(capture));
  }

  async function speakOnline(text, opts = {}) {
    if (!text || !state.soundOn) return;
    if (capture || ['connecting', 'thinking', 'speaking'].includes(state.callPhase)) {
      videoChat?.stopSample();
      deferredCue = {text, opts};
      return;
    }
    stopVoice();
    const seq = speakSeq;
    speechRequest = new AbortController();
    const label = $('#voiceState');
    label.textContent = '正在合成语音…';
    const started = source => {
      if (seq !== speakSeq) return;
      videoChat?.setAnnouncementPlaying(true);
      label.textContent = source;
      setSpeaking(true);
    };
    const finish = (message = '千问在线语音就绪') => {
      if (seq !== speakSeq) return;
      stopVoice();
      label.textContent = message;
    };
    let blob;
    try {
      const response = await fetch('/api/embodied/tts', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        signal: speechRequest.signal,
        body: JSON.stringify({text, voice: state.activeVoice, persona_id: opts.personaId ?? state.persona.id}),
      });
      if (!response.ok) throw new Error();
      blob = await response.blob();
    } catch {
      if (seq !== speakSeq) return;
      finish('所选音色暂不可用');
      return;
    }
    if (seq !== speakSeq) return;
    currentAudioUrl = URL.createObjectURL(blob);
    const audio = currentAudio = new Audio(currentAudioUrl);
    audio.onplaying = () => started('千问正在说话');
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
    const isTracking = state.cameraOn && state.track !== 'off';
    const isManual = state.view === 'hardware' || Date.now() < manualServoHoldUntil;
    if (liveAngleTransition && liveAngleTransition.target === state.angles && !isTracking) {
      const {from, target, start} = liveAngleTransition;
      const progress = Math.min(1, (now - start) / 220);
      cat?.previewAll(from.map((v, i) => v + (target[i] - v) * progress));
      if (progress >= 1) liveAngleTransition = null;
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
    $('#personaSub').textContent = `${['荆楚萌猫', '黄鹤楼', '长江江豚', '楚地礼乐'][persona.id]} · 一芯百壳伴学机器人`;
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

  function appendChat(role, text, meta = '', blocked = false) {
    const log = $('#chatLog');
    const div = document.createElement('div');
    div.className = `msg ${role}` + (blocked ? ' blocked' : '');
    if (meta) {
      const label = document.createElement('span');
      label.className = 'msg-meta';
      label.textContent = meta;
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

  function updateUser(user, faceUsers) {
    if (user) {
      state.activeUser = user;
      $('#userTag').textContent = user.name;
    }
    if (faceUsers) {
      $('#faceUserList').textContent = faceUsers.length ? '已记住 · ' + faceUsers.map(u => u.name).join('、') : '尚未录入人脸';
      $('#faceUserCount').textContent = `${faceUsers.length}人`;
    }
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
    const data = await api(`/api/embodied/memory?user_id=${encodeURIComponent(uid)}`);
    if (state.activeUser.user_id === uid) renderMemory(data.snapshot);
  }

  // --- Camera & Vision HUD ---
  function drawHud() {
    const video = $('#camVideo');
    const rect = visCanvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const dpr = window.devicePixelRatio || 1;
    const pixelsW = Math.max(1, Math.round(rect.width * dpr));
    const pixelsH = Math.max(1, Math.round(rect.height * dpr));
    if (visCanvas.width !== pixelsW) visCanvas.width = pixelsW;
    if (visCanvas.height !== pixelsH) visCanvas.height = pixelsH;
    visCtx.setTransform(pixelsW / rect.width, 0, 0, pixelsH / rect.height, 0, 0);
    visCtx.clearRect(0, 0, rect.width, rect.height);
    if (!state.cameraOn || !video.videoWidth || !video.videoHeight || video.readyState < 2) return;
    // Match object-fit: contain, then mirror normalized points while leaving labels upright.
    const fit = Math.min(rect.width / video.videoWidth, rect.height / video.videoHeight);
    const W = video.videoWidth * fit, H = video.videoHeight * fit;
    visCtx.translate((rect.width - W) / 2, (rect.height - H) / 2);

    const ov = state.lastOverlay;
    if (!ov) return;

    if (state.track === 'hand' && ov.hand_points?.length) {
      visCtx.fillStyle = '#38ef7d';
      ov.hand_points.forEach(([x, y]) => {
        visCtx.beginPath();
        visCtx.arc((1 - x) * W, y * H, 4, 0, Math.PI * 2);
        visCtx.fill();
      });
    }

    if (state.track === 'hand' && ov.hand_angles?.center) {
      const [x, y] = ov.hand_angles.center;
      visCtx.strokeStyle = '#fff';
      visCtx.beginPath();
      visCtx.arc((1 - x) * W, y * H, 10, 0, 2 * Math.PI);
      visCtx.stroke();
    }
    if (state.track === 'face' && ov.face?.detected && ov.face.box) {
      const [bx, by, bw, bh] = ov.face.box;
      visCtx.strokeStyle = ov.face.confirmed ? '#4ade80' : '#facc15';
      visCtx.lineWidth = 2.5;
      visCtx.strokeRect((1 - bx - bw) * W, by * H, bw * W, bh * H);
      const label = ov.face.user_id
        ? `已识别 · ${ov.face.name} (${Math.round(ov.face.confidence || 0)})`
        : '陌生人';
      visCtx.fillStyle = 'rgba(15, 25, 22, 0.82)';
      visCtx.font = 'bold 13px sans-serif';
      const width = visCtx.measureText(label).width + 12;
      const left = Math.max(0, Math.min(W - width, (1 - bx - bw) * W));
      visCtx.fillRect(left, Math.max(0, by * H - 24), width, 22);
      visCtx.fillStyle = '#fff';
      visCtx.font = 'bold 13px sans-serif';
      visCtx.fillText(label, left + 6, Math.max(15, by * H - 8));
    }

    if (state.aruco && ov.aruco?.markers) {
      ov.aruco.markers.forEach(m => {
        if (!m.corners || m.corners.length !== 4) return;
        visCtx.strokeStyle = m.known ? '#00f5a0' : '#f97316';
        visCtx.lineWidth = 3;
        visCtx.beginPath();
        m.corners.forEach(([x, y], i) => (i === 0 ? visCtx.moveTo((1 - x) * W, y * H) : visCtx.lineTo((1 - x) * W, y * H)));
        visCtx.closePath();
        visCtx.stroke();
        const [cx, cy] = m.center;
        visCtx.fillStyle = '#00f5a0';
        visCtx.font = 'bold 14px monospace';
        visCtx.fillText(`ArUco #${m.id} ${m.persona_name || ''}`, Math.max(4, Math.min(W - 118, (1 - cx) * W - 40)), cy * H - 12);
      });
    }

    if (state.scene === 'study' && ov.posture?.detected) {
      if (ov.posture.face_box) {
        const [x, y, w, h] = ov.posture.face_box;
        visCtx.strokeStyle = ov.posture.status === 'good' ? '#38bdf8' : '#ef4444';
        visCtx.strokeRect((1 - x - w) * W, y * H, w * W, h * H);
      }
      const bad = ov.posture.status !== 'good' && ov.posture.status !== 'absent';
      if (ov.posture.eye_centers?.length === 2) {
        const [[x1, y1], [x2, y2]] = ov.posture.eye_centers;
        visCtx.strokeStyle = bad ? '#ef4444' : '#38bdf8';
        visCtx.lineWidth = 2.5;
        visCtx.beginPath();
        visCtx.moveTo((1 - x1) * W, y1 * H);
        visCtx.lineTo((1 - x2) * W, y2 * H);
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

  function renderLoop() {
    if (state.cameraOn) {
      drawHud();
      requestAnimationFrame(renderLoop);
    }
  }

  async function captureJpegBlob() {
    const video = $('#camVideo');
    if (!state.cameraOn || video.readyState < 2) return null;
    offCtx.drawImage(video, 0, 0, offscreen.width, offscreen.height);
    return new Promise(resolve => offscreen.toBlob(resolve, 'image/jpeg', 0.78));
  }

  async function visionStep() {
    if (!state.cameraOn || state.busy) return;
    const request = cameraRequest;
    const blob = await captureJpegBlob();
    if (!blob || request !== cameraRequest) return;
    state.busy = true;
    try {
      const scene = state.scene;
      const track = state.track;
      const qs = new URLSearchParams({
        track: state.track,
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
      $('#arucoStatus').textContent = !state.aruco ? '文创卡识别已关闭' : marker ? `ArUco #${marker.id} · ${marker.persona_name || '未知卡片'}` : '等待文创卡片';
      if (data.proactive_event) showEvent(data.proactive_event);
      if (data.active_user?.user_id !== state.activeUser.user_id) {
        updateUser(data.active_user);
        refreshMemory().then(refreshInsightsSoon).catch(err => setSpeech('记忆', err.message));
      }

      const followAngles = state.track === 'hand' ? data.hand_angles : (state.track === 'face' ? data.face?.angles : null);
      if (followAngles && cat) {
        state.angles[2] = followAngles.yaw;
        state.angles[3] = followAngles.pitch;
        cat.previewAll(state.angles);
        updateAngleHud();
        if (state.usbConnected) {
          await sendUsbServo(2, followAngles.yaw);
          await sendUsbServo(3, followAngles.pitch);
        }
      }

      if (data.aruco?.switched && data.persona) {
        applyPersona(data.persona);
        videoChat.refreshContext();
        setSpeech(`ArUco #${data.persona.id} 视觉换魂`, data.persona.greeting);
        speakOnline(data.persona.greeting, {personaId: data.persona.id});
        refreshMemory().catch(err => setSpeech('记忆', err.message));
      }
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
      updateUser(data.active_user);
      renderRadar(data.emotion);
      renderTraces(data.traces);

      const modeText = state.track === 'hand' ? 'HAND 21-PT' : (state.track === 'face' ? 'FACE LBPH' : 'IDLE');
      const sceneText = state.scene === 'study' ? '学习护眼ON' : '自由陪伴';
      $('#camLegend').textContent = `${sceneText} | ${modeText} | ArUco:${state.aruco ? 'ON' : 'OFF'}`;
    } catch (err) {
      if (request === cameraRequest) $('#camLegend').textContent = err.message;
    } finally {
      state.busy = false;
    }
  }

  let cameraRequest = 0;
  function stopCamera() {
    cameraRequest++;
    state.cameraOn = false;
    clearInterval(state.timer);
    state.stream?.getTracks().forEach(t => t.stop());
    state.stream = null;
    $('#camVideo').srcObject = null;
    state.lastOverlay = null;
    visCtx.resetTransform();
    visCtx.clearRect(0, 0, visCanvas.width, visCanvas.height);
    $('#camEmpty').hidden = false;
    $('#camLegend').textContent = '摄像头未开启';
    const btn = $('#btnCamera');
    btn.disabled = false;
    btn.textContent = '开启摄像头';
    btn.classList.remove('stop');
  }
  async function toggleCamera() {
    if (state.cameraOn) return stopCamera();
    videoChat.setCamera(false);
    const request = ++cameraRequest;
    const btn = $('#btnCamera');
    btn.disabled = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({video: {width: 640, height: 360}, audio: false});
      if (request !== cameraRequest) { stream.getTracks().forEach(t => t.stop()); return; }
      state.stream = stream;
      const video = $('#camVideo');
      video.srcObject = stream;
      await video.play();
      if (request !== cameraRequest) return;
      btn.disabled = false;
      state.cameraOn = true;
      $('#camEmpty').hidden = true;
      btn.textContent = '关闭摄像头';
      btn.classList.add('stop');
      renderLoop();
      state.timer = setInterval(visionStep, 220);
    } catch (_) {
      if (request !== cameraRequest) return;
      stopCamera();
      setSpeech('摄像头权限提示', '无法开启摄像头，请检查浏览器权限。');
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
    return usbCommand({action: 'SERVO', channel: ch, angle: Math.round(angle)});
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
      if (cat) { cat.select(ch); cat.previewAll(state.angles); }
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
    return `${speaker.is_owner ? '主人' : '伙伴'} · ${speaker.name}${score}`;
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
  }

  function showReply(data, announce = true) {
    const gate = data.allowed === false;
    const engine = {agno: 'Agno / ' + data.model, local_fallback: '本地伴侣', proactive_intro: '初次相识', safety_guard: '隐私守护'};
    const identity = speakerLabel(data.speaker);
    const meta = gate ? '声纹拦停 · ' + identity : engine[data.engine] || data.persona?.name || state.persona.name;
    if (data.speaker && data.transcript) {
      appendChat('user', data.transcript, identity);
    }
    const row = appendChat('bot', data.reply, meta, data.blocked);
    addChatDetails(row, data);
    if (data.persona && data.persona.id !== state.persona.id) applyPersona(data.persona);
    if (data.tool_calls?.includes('robot.move_joint')) applyAngles(data.angles);
    if (data.engine === 'proactive_intro') $('#introBanner').hidden = true;
    updateUser(data.active_user, data.face_users);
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
    const clean = text.trim();
    if (!clean || chatBusy || capture) return;
    chatBusy = true;
    $('#chatForm button').disabled = true;
    $('#chatInput').value = '';
    stopVoice();
    displayFace(governor.fromDialogue('thinking'));
    appendChat('user', clean, state.activeUser.name);
    try {
      const version = activityVersion;
      const data = await post('/api/embodied/chat', {text: clean, scene: state.scene});
      showReply(data, version === activityVersion);
      videoChat.refreshContext();
    } catch (err) {
      appendChat('bot', err.message, '对话提示', true);
    } finally {
      chatBusy = false;
      $('#chatForm button').disabled = false;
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
    const list = $('#speakers');
    list.replaceChildren();
    for (const speaker of speakers) {
      const btn = document.createElement('button');
      btn.className = 'ghost-btn';
      btn.dataset.speaker = speaker.speaker_id;
      btn.textContent = `${speaker.is_owner ? '主人 · ' : ''}${speaker.name} ×`;
      btn.setAttribute('aria-label', '删除声纹 ' + speaker.name);
      list.append(btn);
    }
    if (!speakers.length) list.textContent = '尚未录入声纹';
    $('#clearSpeakers').disabled = !speakers.length;
  }

  async function reloadSpeakers() {
    try { renderSpeakers((await api('/api/embodied/voiceprint/speakers')).speakers); }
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

  function resetCaptureControls() {
    $('#btnVoiceChat span:last-child').textContent = '单句语音';
    $('#btnVoiceChat').setAttribute('aria-pressed', 'false');
    $('#btnVoiceChat').disabled = state.callPhase !== 'idle';
    $('#enrollVoice').disabled = false;
    $('#enrollVoice').classList.remove('recording');
    $('#enrollVoice').textContent = '录制 2.5 秒声纹';
    $('#voiceprintPrompt')?.classList.remove('recording');
    $('#chatForm button').disabled = chatBusy;
  }

  function cancelCapture() {
    if (!capture) return;
    const {timer, controller, hint, resumeMic} = capture;
    capture = null;
    clearTimeout(timer);
    controller.abort();
    booth.abandonMic();
    resumeMic?.();
    hint.textContent = '录音已取消';
    resetCaptureControls();
    setSpeaking(false);
  }

  async function startCapture(enroll) {
    if (chatBusy || state.callPhase === 'connecting' || (!enroll && state.callPhase !== 'idle')) return;
    if (capture) {
      if (!enroll && !capture.enroll && capture.phase === 'recording') capture.finish(booth.finishMic());
      return;
    }
    const name = $('#speakerName').value.trim();
    const hint = $(enroll ? '#speakerHint' : '#voiceHint');
    if (enroll && !name) { hint.textContent = '请先填写称呼'; $('#speakerName').focus(); return; }
    stopVoice();
    const session = {enroll, hint, phase: 'pending', controller: new AbortController()};
    if (enroll) session.resumeMic = videoChat.pauseMicrophone();
    capture = session;
    const owner = $('#speakerOwner').checked;
    const scene = state.scene;
    const button = $(enroll ? '#enrollVoice' : '#btnVoiceChat');
    button.disabled = true;
    $('#chatForm button').disabled = true;
    hint.textContent = '正在打开麦克风…';
    updateDucking();
    function release() {
      if (capture !== session) return;
      booth.abandonMic();
      capture = null;
      session.resumeMic?.();
      resetCaptureControls();
      setSpeaking(false);
    }
    session.finish = async pcm => {
      if (capture !== session || session.phase !== 'recording') return;
      clearTimeout(session.timer);
      session.phase = 'sending';
      button.disabled = true;
      $('#btnVoiceChat').setAttribute('aria-pressed', 'false');
      $('#enrollVoice').classList.remove('recording');
      $('#voiceprintPrompt')?.classList.remove('recording');
      hint.textContent = enroll ? '正在提取声纹…' : '正在核验声纹并识别语音…';
      try {
        if (!pcm?.length) throw new Error('没有收到声音，请检查麦克风后重试。');
        const wav = await pcm16Wav(pcm).arrayBuffer();
        const payload = {sample_rate: 16000, audio_b64: toBase64(new Uint8Array(wav))};
        const data = enroll
          ? await post('/api/embodied/voiceprint/enroll', {...payload, name, is_owner: owner}, session.controller.signal)
          : await post('/api/embodied/voice/chat', {...payload, scene}, session.controller.signal);
        if (capture !== session) return;
        release();
        if (enroll) {
          videoChat.refreshContext();
          renderSpeakers(data.speakers);
          hint.textContent = `已记住${name}的声音。`;
        } else {
          hint.textContent = data.allowed ? '录音完成，可以继续说话。' : '声纹拦停 · 请主人再试一次';
          showReply(data, !deferredCue);
        }
      } catch (err) {
        if (capture === session) hint.textContent = err.message;
      } finally { release(); flushCue(); }
    };
    try {
      await booth.startMic(session.finish);
      if (capture !== session) return;
      session.phase = 'recording';
      hint.textContent = enroll ? `请大声朗读：「${currentVoiceprintPrompt()}」` : '正在聆听，再点一次结束。';
      displayFace(governor.fromDialogue('listening'));
      if (enroll) {
        button.classList.add('recording');
        $('#voiceprintPrompt')?.classList.add('recording');
        button.textContent = '正在录制…';
        session.timer = setTimeout(() => session.finish(booth.finishMic()), 2500);
      } else {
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
  const demoPreferences = new Map();
  function refreshInsightsSoon() {
    clearTimeout(insightTimer);
    insightTimer = setTimeout(refreshInsights, 200);
  }
  async function refreshInsights() {
    const ticket = ++insightRequest;
    const user = state.activeUser;
    const toggle = $('#demoHistory');
    const current = () => ticket === insightRequest && user.user_id === state.activeUser.user_id;
    const load = demo => api('/api/embodied/insights?' + new URLSearchParams({
      user_id: user.user_id, demo: demo ? '1' : '0',
    }));
    try {
      const data = await load(false);
      if (!current()) return;
      const hasHistory = data.days_together > 1;
      const includeDemo = demoPreferences.get(user.user_id) ?? !hasHistory;
      const overview = includeDemo ? await load(true) : data;
      if (!current()) return;
      const demo = overview.is_demo_baseline;
      const demoDays = Math.max(0, overview.days_together - Math.max(1, data.days_together));
      toggle.textContent = demo ? `含${demoDays}天演示基线` : hasHistory ? '仅看真实记录' : '仅看今日实时';
      toggle.setAttribute('aria-pressed', String(demo));
      toggle.disabled = data.days_together >= 14;
      bond = focus.computeBondLevel({daysTogether: data.days_together, interactions: data.total_interactions,
        memories: memoryCount, postureRate: (data.posture_good_rate || 0) / 100, affection: (data.emotion_stats.affection || 0) / 100});
      $('#bondBadge').textContent = `Lv.${bond.level} ${bond.title}`;
      $('#bondLevel').textContent = `Lv.${bond.level}`;
      $('#bondProgress').value = bond.progressPct;
      $('#bondProgress').title = bond.nextXp ? `${bond.xp} / ${bond.nextXp} XP` : `${bond.xp} XP`;
      $('#daysTogether').textContent = data.days_together;
      $('#streakDays').textContent = data.streak_days;
      $('#postureRate').textContent = data.posture_good_rate == null ? '—' : data.posture_good_rate + '%';
      $('#insightStatus').textContent = user.name + (demo ? ' · 演示基线 · 今日为实时记录' : ' · 本机陪伴记录');
      $('#ownerQuote').textContent = data.how_robot_sees_owner.monologue;
      const charts = window.InsightsCharts;
      charts.renderHeatmap($('#heatmap'), overview.heatmap);
      charts.renderRadar6($('#growthRadar'), overview.radar6);
      const report = data.parent_report;
      charts.renderHourlyFocus($('#hourlyFocus'), report.hourly_focus);
      $('#parentHeadline').textContent = report.headline;
      $('#parentTimeline').replaceChildren(...report.today_timeline.map(entry => {
        const item = document.createElement('li');
        item.textContent = `${entry.time.slice(11, 16)}　${entry.summary}`;
        return item;
      }));
    } catch (err) {
      if (ticket === insightRequest) $('#insightStatus').textContent = err.message;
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
    const layers = {owner: '主人', robot: '伙伴', core: '核心画像', episodic: '互动事件', persona: '文创角色', tag: '共享主题'};
    let graph;
    let nodes = [];
    function select(node) {
      if (!node) return;
      $('#nodeSelect').value = node.id;
      $('#nodeTitle').textContent = node.label;
      $('#nodeText').textContent = node.detail.text;
      $('#nodeLayer').textContent = layers[node.detail.layer] || node.detail.layer;
      $('#nodeTime').textContent = node.detail.time ? new Date(node.detail.time * 1000).toLocaleString('zh-CN') : '常驻节点';
      $('#nodeTags').textContent = node.detail.tags.join(' · ') || '—';
    }
    $('#openGraph').onclick = async () => {
      dialog.showModal();
      const instance = graph = window.MemoryGraphCanvas.createMemoryGraph($('#memoryGraph'), {onSelect: select});
      $('#nodeTitle').textContent = '正在读取记忆…';
      try {
        const data = await api('/api/embodied/graph?user_id=' + encodeURIComponent(state.activeUser.user_id));
        if (graph !== instance) return;
        nodes = data.nodes;
        instance.setData(data);
        $('#nodeSelect').replaceChildren(...nodes.map(n => new Option(n.label, n.id)));
        select(nodes[0]);
      } catch (err) { if (graph === instance) $('#nodeTitle').textContent = err.message; }
    };
    $('#nodeSelect').onchange = e => select(nodes.find(n => n.id === e.target.value));
    $('#resetGraph').onclick = () => graph?.resetView();
    $('#closeGraph').onclick = () => dialog.close();
    dialog.onclose = () => {
      graph?.destroy();
      graph = null;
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
        renderSpeakers((await api(path, {method: 'DELETE'})).speakers);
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
      $('#timerDisplay').textContent = [Math.floor(t.remainingSec / 60), t.remainingSec % 60].map(n => String(n).padStart(2, '0')).join(':');
      $('#timerStart').textContent = t.running ? '暂停' : timerStarted && t.remainingSec ? '继续' : '开始';
    }
    const timer = focus.createFocusTimer({onTick: drawTimer, async onComplete({totalSec}) {
      timerStarted = false;
      const line = '这一段专注完成啦，伸个懒腰，看看远处吧！';
      setSpeech('番茄钟', line);
      speakOnline(line);
      try {
        await post('/api/embodied/focus/complete', {minutes: totalSec / 60, user_id: timerUserId});
        await refreshInsights();
      } catch (err) { setSpeech('专注记录未保存', err.message); }
    }});
    $('#timerStart').onclick = () => {
      if (timer.snapshot().running) return drawTimer(timer.pause());
      if (!timerStarted) timerUserId = state.activeUser.user_id;
      const next = timerStarted ? timer.resume() : timer.start(Number($('#timerMinutes').value));
      timerStarted = true;
      drawTimer(next);
    };
    $('#timerReset').onclick = $('#timerMinutes').onchange = () => {
      timerStarted = false;
      timer.reset();
      drawTimer({remainingSec: Number($('#timerMinutes').value) * 60, running: false});
    };
    $$('[data-noise]').forEach(btn => btn.onclick = () => {
      const value = soundscape.setPreset(btn.dataset.noise);
      $$('[data-noise]').forEach(b => {
        b.classList.toggle('active', b.dataset.noise === value);
        b.setAttribute('aria-pressed', String(b.dataset.noise === value));
      });
    });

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
      } catch (err) { setSpeech('伙伴照料', err.message); }
      finally { lifeBusy = false; controls.forEach(el => el.disabled = false); }
    }
    $$('[data-battery]').forEach(btn => btn.onclick = () => care('battery',
      btn.dataset.battery === 'feed' ? {feed: true, amount: 85} : {level: 12, charging: false}));
    async function localWeather() {
      const mode = $('#weatherMode');
      mode.value = 'live';
      const coords = await new Promise(resolve => {
        if (!navigator.geolocation) return resolve({});
        navigator.geolocation.getCurrentPosition(pos => resolve({lat: pos.coords.latitude, lon: pos.coords.longitude, city: '当地'}),
          () => resolve({}), {timeout: 4000, maximumAge: 600000});
      });
      if (mode.value === 'live') await care('weather', coords);
    }
    $('#weatherPill').onclick = localWeather;
    $('#weatherMode').onchange = e => {
      const demos = {cold: [-3, '阴'], hot: [37, '晴'], rain: [19, '小雨']};
      const pair = demos[e.target.value];
      if (pair) care('weather', {simulate: {temp_c: pair[0], condition: pair[1]}});
      else localWeather();
    };
    $('#clearLocal').onclick = async () => {
      if (!confirm('清除所有伙伴的本地记忆、成长记录、人脸、声纹和审计记录？此操作无法撤销。')) return;
      const button = $('#clearLocal');
      button.disabled = true;
      try {
        await api('/api/embodied/memory?user_id=all', {method: 'DELETE'});
        const face = await api('/api/embodied/face/users', {method: 'DELETE'});
        updateUser(face.active_user, face.users);
        renderSpeakers((await api('/api/embodied/voiceprint/speakers', {method: 'DELETE'})).speakers);
        await api('/api/mcp/traces', {method: 'DELETE'});
        renderTraces([]);
        $('#introBanner').hidden = $('#memRecallBar').hidden = true;
        $('#chatLog').replaceChildren();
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

  async function loadInitial() {
    try {
      const s = await api('/api/embodied/state');
      state.activeVoice = s.active_voice;
      videoChat.setVoice(state.activeVoice);
      state.angles = s.angles || [90, 90, 90, 90];
      updateAngleHud();
      applyPersona(s.persona, false);
      renderRadar(s.emotion);
      renderMemory(s.memory);
      renderTraces(s.traces);
      updateUser(s.active_user, s.face_users);
      renderSpeakers(s.speakers);
      renderBio(s.bio);
      $('#introBanner').hidden = !s.awaiting_intro;
      refreshInsightsSoon();
      $('#faceBackend').textContent = s.face_backend || 'haar+lbph';
      $('#mcpToolCount').textContent = (s.mcp_tools || []).length;
      appendChat('bot', s.persona.greeting, s.persona.name);
    } catch (err) {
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
        turn[role].querySelector('.msg-meta').textContent = label;
        turn[role].querySelector('.msg-body').textContent = text;
      }
      return turn[role];
    }
    const phases = {
      idle: ['通话已结束', 1], connecting: ['正在接通', 2], muted: ['麦克风已静音', 3],
      listening: ['正在聆听', 1], thinking: ['正在思考', 2], speaking: ['伙伴正在说话', 5],
    };
    videoChat = createVideoChat($('#dialogue'), {
      video: $('#callPreview'), autoMic: true, startWithCamera: false,
      beforeCamera: stopCamera, beforeStart: cancelCapture,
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
      onVoiceprintIdentified({speaker}) {
        $('#callStatus').textContent = '声纹核验 · ' + speakerLabel(speaker);
        const row = [...liveRows.values()].find(turn => turn.started && !turn.speaker && !turn.refusal);
        if (!row) { waitingSpeakers.push(speaker); return; }
        row.speaker = speaker;
        if (row.user) row.user.querySelector('.msg-meta').textContent = speakerLabel(speaker);
      },
      onVoiceprintBlocked(data) {
        stopVoice();
        pendingRefusal = appendChat('bot', data.reply, '声纹拦停 · ' + speakerLabel(data.speaker), true);
        triggerFace(7, 10, 'urgent');
        renderTraces(data.traces);
        setSpeech('声纹拦停', data.reply);
      },
      onTurn(turn) {
        const row = liveRow(turn.id);
        if (!row.started) {
          if (speechRequest) cancelSpeechPlayback();
          row.started = true;
          if (pendingRefusal) {
            row.refusal = row.bot = pendingRefusal;
            pendingRefusal = null;
          } else row.speaker = waitingSpeakers.shift();
        }
        if (row.refusal) return;
        const log = $('#chatLog');
        const atEnd = log.scrollHeight - log.clientHeight - log.scrollTop < 40;
        if (turn.user) {
          const lateTranscript = row.bot && !row.user;
          updateLine(row, 'user', turn.user, row.speaker ? speakerLabel(row.speaker) : '实时语音');
          if (lateTranscript) row.bot.before(row.user);
        }
        if (turn.cat) updateLine(row, 'bot', turn.cat, state.persona.name);
        if (atEnd) log.scrollTop = log.scrollHeight;
      },
      onEmbodiedUpdate(data) {
        applyPersona(data.persona, false);
        if (Array.isArray(data.angles) && data.angles.length === 4 && data.angles.some((v, i) => v !== state.angles[i])) {
          const from = cat?.angles() || state.angles;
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
        updateUser(data.active_user, data.face_users);
        renderBio(data.bio);
        if (data.tool_calls?.length || data.action_notice) {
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
        $('#callStatus').textContent = enabled ? '实时对话 · 视频已共享' : '实时对话 · 仅语音';
      },
      onSceneChanged({scene}) {
        $('#callStatus').textContent = scene === 'study' ? '专注学习 · 声纹核验' : '自由陪伴 · 实时对话';
      },
      onChange(call) {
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
          $('#btnVoiceChat').disabled = call.phase !== 'idle';
          $('.nav-tab[data-view="chat"]').classList.toggle('live', call.phase !== 'idle');
          if (call.phase === 'speaking' && speechRequest) cancelSpeechPlayback();
          setSpeaking(call.phase === 'speaking');
          flushCue();
        }
        if (call.text && call.phase === 'speaking') setSpeech('实时对话', call.text);
      },
    });
    loadInitial().then(() => videoChat.open());

    const laptopAudio = createLaptopIO({log(message) { $('#micMeta').textContent = message; }});
    let micSample = null;
    function resetHardwareAudio() {
      micSample?.abort();
      micSample = null;
      laptopAudio.stop();
      $('#micStart').disabled = false;
      $('#micStart').textContent = state.usbConnected ? '采样测音量' : '开始测音量';
      $('#audioDevice').textContent = state.usbConnected ? 'USB 实机' : '笔记本';
      $('#micMeta').textContent = '对麦克风说话，可以查看输入电平。';
    }
    $('#micStart').onclick = async () => {
      if (!state.usbConnected) return laptopAudio.start('micStart');
      const request = new AbortController();
      micSample = request;
      $('#micStart').disabled = true;
      try {
        const response = await fetch('/api/command', {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({action: 'MIC'}), signal: request.signal});
        if (!response.ok) throw new Error((await response.json()).error);
        const bytes = new DataView(await response.arrayBuffer());
        if (!bytes.byteLength || bytes.byteLength % 2) throw new Error('未收到有效的音频采样');
        let energy = 0;
        for (let i = 0; i < bytes.byteLength; i += 2) energy += (bytes.getInt16(i, true) / 32768) ** 2;
        const rms = Math.sqrt(energy / (bytes.byteLength / 2));
        $('#level').style.width = Math.min(100, rms * 500) + '%';
        $('#micMeta').textContent = '板载麦克风 · ' + (20 * Math.log10(Math.max(rms, 1e-6))).toFixed(1) + ' dBFS';
      } catch (err) {
        if (!request.signal.aborted) $('#micMeta').textContent = err.message;
      } finally {
        if (micSample === request) { micSample = null; $('#micStart').disabled = false; }
      }
    };
    $('#tone').onclick = async () => {
      if (!state.usbConnected) return laptopAudio.start('tone');
      try {
        await api('/api/command', {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({action: 'TONE', frequency: 440, volume: 15})});
        $('#micMeta').textContent = '已发送板载扬声器测试音。';
      } catch (err) { $('#micMeta').textContent = err.message; }
    };

    const settings = $('#settingsDialog');
    const tabs = $$('.nav-tab');
    function switchView(name, announce = true) {
      const changed = name !== state.view;
      if (changed) { activityVersion++; cancelCapture(); stopVoice(); }
      if (name !== 'chat' && state.callPhase === 'idle') videoChat.setCamera(false);
      if (state.view === 'vision' && name !== 'vision') stopCamera();
      if (state.view === 'hardware' && name !== 'hardware') resetHardwareAudio();
      state.view = name;
      tabs.forEach(b => {
        const on = b.dataset.view === name;
        b.classList.toggle('active', on);
        b.setAttribute('aria-selected', String(on));
        b.tabIndex = on ? 0 : -1;
        b.setAttribute('aria-controls', 'view-' + b.dataset.view);
      });
      $$('.deck-view').forEach(v => { v.hidden = v.id !== 'view-' + name; });
      if (name === 'hardware') refreshHardware();
      if (name === 'growth') refreshInsights();
      if (name === 'vision') reloadSpeakers();
      if (name === 'cognition') refreshCognition();
      if (announce && changed) {
        const cues = {chat: '我们接着聊吧。', vision: '我准备好看手势和认人了。',
          growth: '一起看看最近的成长足迹吧。', cognition: '这里收着我们的情绪和记忆。', hardware: '可以在这里调试我的四个关节。'};
        speakOnline(cues[name]);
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
      const name = tabs.find(tab => tab.dataset.view === params.get('tab'))?.dataset.view || 'chat';
      switchView(name, announce);
      if (params.get('modal') === 'settings') openSettings();
      else if (settings.open) settings.close();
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
    $('#btnSettings').onclick = () => { openSettings(); writeRoute(); };
    settings.addEventListener('close', writeRoute);
    settings.addEventListener('settingssaved', async () => {
      try {
        const [snapshot] = await Promise.all([api('/api/embodied/state'), videoChat.refresh()]);
        if (state.activeVoice !== snapshot.active_voice) {
          stopVoice();
          state.activeVoice = snapshot.active_voice;
          videoChat.setVoice(state.activeVoice);
        }
      } catch (err) { setSpeech('音色设置', err.message); }
    });
    window.addEventListener('popstate', readRoute);

    // Scene switcher: companion (no posture alert) <-> study (posture guard ON)
    function setSceneMode(mode, announce = true) {
      if (announce && mode === state.scene) return;
      if (announce) activityVersion++;
      cancelCapture();
      state.scene = mode === 'study' ? 'study' : 'companion';
      state.posture = state.scene === 'study';
      videoChat.setScene(state.scene);
      $('#chkPosture').checked = state.posture;
      $('#calibrate').disabled = !state.posture;
      $('#focusSuite').classList.toggle('study', state.posture);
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
    $('#btnSound').addEventListener('click', () => {
      state.soundOn = !state.soundOn;
      const btn = $('#btnSound');
      btn.classList.toggle('active', state.soundOn);
      btn.setAttribute('aria-pressed', String(state.soundOn));
      btn.textContent = state.soundOn ? '语音播报' : '播报已静音';
      if (!state.soundOn) stopVoice();
      else playTone(740, 100, 'sine');
    });

    // Stage buttons
    const doCenter = async () => {
      if (state.usbConnected) {
        await usbCommand({action: 'CENTER'});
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
        applyPersona(data.persona);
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
      $$('[data-track]').forEach(b => {
        const on = b === btn;
        b.classList.toggle('active', on);
        b.setAttribute('aria-checked', String(on));
      });
      speakOnline(state.track === 'off' ? '已关闭跟随。' : `已切换到${btn.textContent}。`);
    }));
    $('#chkAruco').addEventListener('change', e => { state.aruco = e.target.checked; });
    $('#chkPosture').addEventListener('change', e => setSceneMode(e.target.checked ? 'study' : 'companion', true));

    $('#btnEnrollFace').addEventListener('click', async () => {
      const name = $('#faceNameInput').value.trim();
      if (!name) return setSpeech('人脸录入提示', '请先填写称呼（例如：评委老师）。');
      if (!state.cameraOn) return setSpeech('人脸录入提示', '请先开启摄像头，正对镜头后再录入。');
      const request = cameraRequest;
      const frames = [];
      for (let i = 0; i < 5; i++) {
        if (request !== cameraRequest || !state.cameraOn) return;
        offCtx.drawImage($('#camVideo'), 0, 0, offscreen.width, offscreen.height);
        frames.push(offscreen.toDataURL('image/jpeg', 0.85));
        await new Promise(r => setTimeout(r, 110));
      }
      if (request !== cameraRequest) return;
      try {
        const res = await api('/api/embodied/face/enroll', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({name, frames}),
        });
        videoChat.refreshContext();
        updateUser(res.active_user, res.users);
        renderMemory(res.memory);
        renderRadar(res.emotion);
        renderTraces(res.traces);
        $('#faceNameInput').value = '';
        refreshInsightsSoon();
        const msg = `已经记住你啦，${name}！切换到人脸识别就能立刻认出你并召回记忆哦！`;
        setSpeech('人脸录入成功', msg);
        speakOnline(msg);
      } catch (err) {
        setSpeech('人脸录入提示', err.message);
      }
    });

    onAction($('#btnClearFaces'), async () => {
      if (!confirm('忘记本机所有已录入的人脸？')) return;
      const res = await api('/api/embodied/face/users', {method: 'DELETE'});
      updateUser(res.active_user, res.users);
      await refreshMemory();
      refreshInsightsSoon();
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
        setSpeech('三层记忆写入', `已存入「${state.activeUser.name}」的本地记忆库。`);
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

    function renderUsbStatus({connected, owned_by_tab, port}) {
      const owned = Boolean(connected && owned_by_tab);
      usbAvailable = !connected;
      usbMayOwn = owned;
      if (state.usbConnected !== owned) {
        state.usbConnected = owned;
        resetHardwareAudio();
        $('#usbCommandStatus').textContent = '';
      }
      $('#usbState').textContent = owned ? '已连接 ' + (port || 'USB 实机')
        : connected ? 'USB 已由其他页面连接' : '未连接（当前为本地预演）';
      $('#poseSourceBadge').textContent = owned ? 'USB 实机同步' : '笔记本孪生';
      usbButtons();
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
        renderUsbStatus({connected: connect, owned_by_tab: connect, port});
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
    setInterval(() => { if (!document.hidden && state.view === 'hardware') syncUsb(); }, 2500);
    window.addEventListener('beforeunload', releaseUsb);
    window.addEventListener('pagehide', () => {
      releaseUsb();
      cancelCapture();
      soundscape.stop();
      videoChat.close();
      resetHardwareAudio();
      cancelAnimationFrame(animFrame);
      stopVoice();
      stopCamera();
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
  });
})();

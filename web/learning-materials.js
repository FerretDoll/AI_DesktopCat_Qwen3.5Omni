import {Booth, toBase64} from './media.js';

const PATH = '/api/embodied/learning/';
const clamp = value => Math.max(0, Math.min(1, value));

export function MaterialsPanel({api, post, activeLearner, speak, stopSpeech, onScopeError, onLocked,
  onComplete, mediaMode, robotCamera}) {
  const el = id => document.getElementById(id);
  const frame = document.createElement('canvas');
  const mic = new Booth();
  const camera = el('materialVideo');
  const cameraMessage = el('materialCameraStatus');
  let mode = 'tasks', catalog, uid, page = 0, glyph, revision = 0;
  let blocked = false, busy = false, micOpening = false, recording = false;
  let traces = [], activeTrace = null, animationStart = null, animationFrame;
  let controller, cameraTimer, stream, pendingFrame = false, lastMarker, pendingMarker, pose;
  const book = () => catalog?.pages[page];
  const character = () => catalog?.glyphs.find(item => item.id === glyph);
  const unfinishedGlyph = () => catalog?.glyphs.find(item => !catalog.progress.stroke.includes(item.id));
  const message = value => { el('materialFeedback').textContent = value; };
  const cameraStatus = value => {
    if (cameraMessage.textContent !== value) cameraMessage.textContent = value;
  };

  function render() {
    const current = book();
    el('educationTasks').hidden = mode !== 'tasks';
    el('educationMaterials').hidden = mode === 'tasks';
    el('materialBook').hidden = mode !== 'book';
    el('materialStroke').hidden = mode !== 'stroke';
    for (const [name, id] of [['tasks', 'eduActivityTasks'], ['book', 'eduActivityBook'], ['stroke', 'eduActivityStroke']]) {
      el(id).setAttribute('aria-pressed', String(name === mode));
    }
    const locked = blocked || !catalog;
    el('materialCamera').disabled = locked || busy;
    el('materialCamera').textContent = controller ? '关闭摄像头' : '开启摄像头';
    el('materialPreview').hidden = !controller;
    el('materialNarrate').disabled = locked || busy || recording;
    el('materialListen').disabled = locked || busy || recording;
    el('materialRead').disabled = locked || busy || micOpening || !catalog?.asr_ready;
    el('materialRead').textContent = recording ? '结束录音并核对' : catalog && !catalog.asr_ready ? '离线语音未就绪' : '开始跟读';
    el('materialBack').disabled = locked || !page || busy;
    el('materialNext').disabled = locked || page >= catalog.pages.length - 1 || busy;
    el('materialGlyph').disabled = locked || busy;
    el('materialDemo').disabled = locked || busy;
    el('materialClear').disabled = locked || busy;
    const currentGlyph = character();
    const next = currentGlyph?.strokes[traces.length];
    el('materialNextStroke').hidden = locked || busy || !currentGlyph || !!next || !unfinishedGlyph();
    el('materialBookSpread').hidden = !current;
    if (!catalog) return;
    el('materialBookTitle').textContent = catalog.title;
    el('materialBookProgress').textContent = `已跟读 ${catalog.progress.book.length} / ${catalog.pages.length} 页`;
    el('materialStrokeProgress').textContent = `已练习 ${catalog.progress.stroke.length} / ${catalog.glyphs.length} 个汉字`;
    el('materialPageCount').textContent = `第 ${page + 1} / ${catalog.pages.length} 页`;
    el('materialPageTitle').textContent = current.title;
    el('materialStory').textContent = current.story;
    el('materialLine').textContent = current.line;
    const art = el('materialArt');
    if (art.getAttribute('src') !== catalog.art) art.src = catalog.art;
    art.className = 'panel' + current.panel;
    art.alt = current.alt;
    el('materialGlyph').value = String(glyph);
    el('materialStrokeSource').href = catalog.stroke_source;
    el('materialStrokeHint').textContent = next
      ? `第 ${traces.length + 1} 笔 · ${next.name}。从圆点出发，沿箭头拖动。` : '已完成这一组笔画。';
    if (mode === 'stroke') drawTrace();
  }

  function stopNarration() {
    globalThis.speechSynthesis?.cancel();
    stopSpeech();
  }

  function stopMic() {
    mic.abandonMic();
    recording = micOpening = false;
  }

  function stopCamera() {
    controller?.abort();
    controller = null;
    clearInterval(cameraTimer);
    stream?.getTracks().forEach(track => track.stop());
    stream = null;
    camera.srcObject = null;
    frame.width = 0;
    el('materialPreview').width = 0;
    stopAnimation();
    pose = lastMarker = pendingMarker = null;
    cameraStatus('');
  }

  function leave() {
    ++revision;
    busy = false;
    stopMic();
    stopCamera();
    stopNarration();
    activeTrace = null;
    render();
  }

  async function load() {
    const ticket = ++revision;
    try {
      const id = activeLearner();
      const query = new URLSearchParams(id ? {user_id: id} : {legacy: '1'});
      const data = await api(PATH + 'materials?' + query);
      if (ticket !== revision || mode === 'tasks') return;
      const sameUser = uid === data.user_id;
      catalog = data;
      uid = data.user_id;
      if (!sameUser || !glyph) {
        page = Math.max(0, data.pages.findIndex(item => !data.progress.book.includes(item.id)));
        glyph = (unfinishedGlyph() || data.glyphs[0]).id;
        traces = [];
      }
      const options = data.glyphs.map(item => {
        const node = document.createElement('option');
        node.textContent = item.glyph;
        node.value = String(item.id);
        return node;
      });
      el('materialGlyph').replaceChildren(...options);
      render();
    } catch (error) {
      if (ticket !== revision) return;
      if (error.status === 409) onScopeError();
      message(error.message);
    }
  }

  function select(name) {
    if (name !== mode) {
      leave();
      mode = name;
      message('');
    }
    render();
    if (mode !== 'tasks') load();
  }

  async function submit(fields, handle) {
    if (blocked || busy || !catalog) return;
    const ticket = revision;
    busy = true;
    render();
    try {
      const result = await post(PATH + 'materials', {...fields, user_id: uid});
      if (ticket !== revision) return;
      if (result.progress) catalog.progress = result.progress;
      handle(result);
    } catch (error) {
      if (ticket !== revision) return;
      if (error.status === 409) onScopeError();
      if (error.status === 423) onLocked();
      message(error.message);
    } finally {
      if (ticket === revision) {
        busy = false;
        render();
      }
    }
  }

  function showPage(index) {
    if (index < 0 || index >= catalog.pages.length || index === page) return;
    stopMic();
    stopNarration();
    page = index;
    message('');
    render();
  }
  el('materialBack').onclick = () => showPage(page - 1);
  el('materialNext').onclick = () => showPage(page + 1);
  function narrate(part) {
    stopNarration();
    const engine = globalThis.speechSynthesis;
    const voice = mediaMode() === 'laptop' && engine?.getVoices().find(item => item.localService && /^zh(?:-|_)/i.test(item.lang));
    submit({action: 'listen', id: book().id, part, audio: !voice}, result => {
      if (voice) {
        const line = new SpeechSynthesisUtterance(result.spoken);
        line.voice = voice;
        line.rate = .86;
        engine.speak(line);
      } else if (result.audio_b64) {
        const bytes = Uint8Array.from(atob(result.audio_b64), char => char.charCodeAt(0));
        speak(result.spoken, {blob: new Blob([bytes], {type: 'audio/wav'}), explicit: true});
      } else {
        speak(result.spoken, {explicit: true});
        message('系统没有可用的本机中文朗读音色时，将使用伙伴语音。');
      }
    });
  }
  el('materialNarrate').onclick = () => narrate('story');
  el('materialListen').onclick = () => narrate('line');

  function sendRead(pcm, id) {
    if (!recording || id !== book()?.id) return;
    stopMic();
    if (!pcm?.length) { message('没有录到声音，可以再试一次。'); render(); return; }
    submit({action: 'read', id, pcm16_b64: toBase64(pcm)}, result => {
      message(result.message);
      if (result.status === 'matched') onComplete();
    });
  }
  el('materialRead').onclick = async () => {
    const id = book().id;
    if (recording) return sendRead(mic.finishMic(), id);
    if (micOpening || blocked) return;
    micOpening = true;
    stopNarration();
    render();
    const ticket = revision;
    try {
      await mic.startMic(pcm => sendRead(pcm, id));
      if (ticket !== revision || !micOpening || id !== book()?.id) return;
      recording = true;
      message('正在录音，请读这一句。');
    } catch (error) {
      if (ticket === revision) message('无法开启麦克风 · ' + error.message);
    } finally {
      if (ticket === revision) { micOpening = false; render(); }
    }
  };

  function line(context, points, color, width, arrow = false) {
    if (!points.length) return;
    const px = point => [point[0] * context.canvas.width, point[1] * context.canvas.height];
    context.strokeStyle = color;
    context.fillStyle = color;
    context.lineWidth = width;
    context.lineCap = 'round';
    context.lineJoin = 'round';
    context.beginPath();
    context.moveTo(...px(points[0]));
    for (const point of points.slice(1)) context.lineTo(...px(point));
    context.stroke();
    if (!arrow || points.length < 2) return;
    const [sx, sy] = px(points[0]);
    const [x, y] = px(points.at(-1));
    const [fromX, fromY] = px(points.at(-2));
    const angle = Math.atan2(y - fromY, x - fromX);
    context.beginPath();
    context.arc(sx, sy, Math.max(3, width), 0, Math.PI * 2);
    context.fill();
    context.beginPath();
    context.moveTo(x, y);
    for (const shift of [-.5, .5]) context.lineTo(x - 13 * Math.cos(angle + shift), y - 13 * Math.sin(angle + shift));
    context.closePath();
    context.fill();
  }

  function drawTrace() {
    if (!character()) return;
    const context = el('materialTrace').getContext('2d');
    context.clearRect(0, 0, context.canvas.width, context.canvas.height);
    line(context, [[0, .5], [1, .5]], '#d2d7c9', 1);
    line(context, [[.5, 0], [.5, 1]], '#d2d7c9', 1);
    character().strokes.forEach((item, index) => {
      if (index === traces.length) line(context, item.points, '#9e542a', 6, true);
      else line(context, traces[index] || item.points, index < traces.length ? '#255f52' : '#d4d8ca', 5);
    });
    if (activeTrace) line(context, activeTrace.points, '#285487', 5);
    if (animationStart !== null) animateGuide(context, character().strokes.map(item => item.points));
  }
  function animateGuide(context, paths) {
    const elapsed = (performance.now() - animationStart) / 700;
    if (elapsed >= paths.length) return;
    paths.forEach((path, index) => {
      const progress = clamp(elapsed - index);
      if (!progress) return;
      if (progress === 1) { line(context, path, '#245d57', 8, true); return; }
      const offset = progress * (path.length - 1);
      const segment = Math.floor(offset);
      const [x, y] = path[segment];
      const [nextX, nextY] = path[segment + 1];
      const fraction = offset - segment;
      line(context, [...path.slice(0, segment + 1), [x + (nextX - x) * fraction, y + (nextY - y) * fraction]],
        '#245d57', 8, true);
    });
  }
  function stopAnimation() {
    animationStart = null;
    if (animationFrame !== undefined) cancelAnimationFrame(animationFrame);
    animationFrame = undefined;
  }
  el('materialDemo').onclick = () => {
    stopAnimation();
    animationStart = performance.now();
    const step = () => {
      drawTrace();
      paintCamera();
      if (performance.now() - animationStart < character().strokes.length * 700) animationFrame = requestAnimationFrame(step);
      else { stopAnimation(); drawTrace(); paintCamera(); }
    };
    animationFrame = requestAnimationFrame(step);
  };
  function setGlyph(id) {
    glyph = id;
    stopAnimation();
    traces = [];
    activeTrace = null;
    message('');
    render();
  }
  el('materialGlyph').onchange = event => setGlyph(Number(event.target.value));
  el('materialClear').onclick = () => setGlyph(glyph);
  el('materialNextStroke').onclick = () => {
    const next = unfinishedGlyph();
    if (!blocked && !busy && next) setGlyph(next.id);
  };
  const traceCanvas = el('materialTrace');
  const pointer = event => {
    const rect = traceCanvas.getBoundingClientRect();
    return [clamp((event.clientX - rect.left) / rect.width), clamp((event.clientY - rect.top) / rect.height)];
  };
  traceCanvas.onpointerdown = event => {
    if (blocked || busy || animationStart !== null || activeTrace || !character()?.strokes[traces.length]
        || event.button !== 0) return;
    traceCanvas.setPointerCapture(event.pointerId);
    activeTrace = {id: event.pointerId, points: [pointer(event)]};
    drawTrace();
  };
  traceCanvas.onpointermove = event => {
    if (activeTrace?.id !== event.pointerId) return;
    const point = pointer(event);
    const last = activeTrace.points.at(-1);
    if (activeTrace.points.length < 159 && Math.hypot(point[0] - last[0], point[1] - last[1]) >= .008) activeTrace.points.push(point);
    drawTrace();
  };
  traceCanvas.onpointercancel = event => {
    if (activeTrace?.id === event.pointerId) { activeTrace = null; drawTrace(); }
  };
  traceCanvas.onpointerup = event => {
    if (activeTrace?.id !== event.pointerId) return;
    const points = [...activeTrace.points, pointer(event)];
    activeTrace = null;
    const attempt = [...traces, points];
    submit({action: 'write', id: glyph, strokes: attempt}, result => {
      traces = attempt.slice(0, result.accepted);
      message(result.message);
      if (result.completed) onComplete();
    });
  };

  function paintCamera() {
    if (!controller || !frame.width || !frame.height) return;
    const preview = el('materialPreview');
    if (preview.width !== frame.width) preview.width = frame.width;
    if (preview.height !== frame.height) preview.height = frame.height;
    const context = preview.getContext('2d');
    context.drawImage(frame, 0, 0);
    if (mode !== 'stroke' || !pose?.grid) return;
    line(context, [...pose.grid, pose.grid[0]], '#3fe4af', 3);
    pose.paths.forEach(path => line(context, path, '#ffd686', 5, true));
    if (animationStart !== null) animateGuide(context, pose.paths);
  }

  async function scan(source, signal) {
    if (pendingFrame || signal.aborted || busy || recording || activeTrace) return;
    pendingFrame = true;
    try {
      const width = source.videoWidth || source.width;
      const height = source.videoHeight || source.height;
      if (!width || !height) return;
      const scale = Math.min(1, 640 / Math.max(width, height));
      frame.width = Math.max(1, Math.round(width * scale));
      frame.height = Math.max(1, Math.round(height * scale));
      frame.getContext('2d').drawImage(source, 0, 0, frame.width, frame.height);
      const jpeg = await new Promise(resolve => frame.toBlob(resolve, 'image/jpeg', .76));
      if (!jpeg || signal.aborted) return;
      const query = new URLSearchParams({kind: mode, user_id: uid});
      const response = await fetch(PATH + 'material-marker?' + query, {method: 'POST', body: jpeg, signal});
      if (response.status === 429 || signal.aborted) return;
      const result = await response.json();
      if (signal.aborted || busy || activeTrace || recording) return;
      if (!response.ok) {
        if (response.status === 409) onScopeError();
        if (response.status === 423) onLocked();
        throw Error(result.error || '识别失败');
      }
      pose = result.status === 'found' ? result : null;
      if (pose && pose.id === pendingMarker && pose.id !== lastMarker) {
        lastMarker = pose.id;
        if (mode === 'book') showPage(catalog.pages.findIndex(item => item.id === pose.id));
        else if (glyph !== pose.id) setGlyph(pose.id);
      }
      pendingMarker = pose?.id;
      if (!pose) lastMarker = null;
      const states = {waiting: '请把一张带标记的页面或卡片放进画面。', multiple: '请只保留一张页面或练习卡。',
        frame_board: '标记已找到，请让整个田字格进入画面。'};
      cameraStatus(states[result.status] || (mode === 'book' ? '已找到绘本页码。' : 'AR 笔画已对齐练习卡。'));
      paintCamera();
    } catch (error) {
      if (!signal.aborted) {
        pose = null;
        cameraStatus(error.message);
        paintCamera();
      }
    } finally { pendingFrame = false; }
  }

  el('materialCamera').onclick = async () => {
    if (controller) { stopCamera(); render(); return; }
    const request = controller = new AbortController();
    const signal = request.signal;
    render();
    cameraStatus('正在打开摄像头…');
    try {
      if (mediaMode() === 'unavailable') throw Error('机器人摄像头已被其他页面占用。');
      if (mediaMode() === 'robot') {
        await robotCamera(signal, async blob => {
          const image = await createImageBitmap(blob);
          try { await scan(image, signal); } finally { image.close(); }
        });
      } else {
        const media = await navigator.mediaDevices.getUserMedia({audio: false, video: {width: {ideal: 640}}});
        if (signal.aborted) { media.getTracks().forEach(track => track.stop()); return; }
        stream = media;
        const track = stream.getVideoTracks()[0];
        if (track?.readyState !== 'live') throw Error('摄像头已断开，请重新开启。');
        track.addEventListener('ended', () => {
          stopCamera();
          cameraStatus('摄像头已断开，请重新开启。');
          render();
        }, {once: true, signal});
        camera.srcObject = media;
        await camera.play();
        if (!signal.aborted) cameraTimer = setInterval(() => { if (camera.readyState >= 2) scan(camera, signal); }, 250);
      }
    } catch (error) {
      if (!signal.aborted) {
        stopCamera();
        cameraStatus('无法读取摄像头 · ' + error.message);
        render();
      }
    }
  };
  return {select, leave, mode: () => mode, load, reset() {
    leave();
    uid = catalog = null;
    traces = [];
    message('');
    render();
    if (mode !== 'tasks') load();
  }, setBlocked(value) {
    blocked = !!value;
    if (blocked) {
      leave();
      message('互动已暂停，请在「成长与家长」查看状态。');
    } else {
      message('');
    }
    render();
  }};
}

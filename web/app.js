import {cameraJpeg, captureCameraImage, pcm16Wav} from './media.js';
import {drawTrackedFrame} from './twin/vision-preview.js';
const $ = id => document.getElementById(id);
const debugTab = crypto.randomUUID();
let connected = false,
    busy = false,
    preview = false,
    mic = false,
    tracking = false,
    follow = false,
    playing = false;
let frameBlob = null,
    frameUrl = null,
    recordingUrl = null,
    chunks = [],
    recorded = null,
    recording = false;
let cameraCount = 0,
    cameraAt = 0,
    lastStatus = null,
    actionPending = false;
let controlGeneration = 0;
let visionRun = 0;
let mode = 'laptop';
let changingConnection = false;
let laptopIO = null;
let laptopFollowing = false;
let trackTarget = 'hand';
let laptopTrackIntent = 'idle';
let faceToken = 0;
let faceActive = false;
let faceFollow = false;
let servoWritePending = false;
// Names follow pickRandomAnim / expressionToAnim in the executable sketch.
const expressions = ['待机一', '待机二', '待机三', '惊讶', '开心', '哭泣', '无语', '无聊'];
const results = {},
    logs = [];
const names = {
    camera: '摄像头',
    mic: '麦克风',
    speaker: '扬声器',
    screen: '屏幕与表情',
    servo: '耳朵与头部',
    tracking: '手部跟随'
};

const settingsTabs = [...document.querySelectorAll('.tabs [role="tab"]')];

function showSettings(tab) {
    for (const item of settingsTabs) {
        const active = item === tab;
        item.setAttribute('aria-selected', String(active));
        item.tabIndex = active ? 0 : -1;
        $(item.getAttribute('aria-controls')).hidden = !active;
    }
    if (tab.id === 'tab-log') $('log').scrollTop = $('log').scrollHeight;
}

settingsTabs.forEach((tab, index) => {
    tab.addEventListener('click', () => showSettings(tab));
    tab.addEventListener('keydown', event => {
        const count = settingsTabs.length;
        const next = {
            ArrowLeft: (index + count - 1) % count,
            ArrowRight: (index + 1) % count,
            Home: 0,
            End: count - 1
        }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        showSettings(settingsTabs[next]);
        settingsTabs[next].focus();
    });
});

function log(text) {
    logs.push(`${new Date().toLocaleTimeString()}  ${text}`);
    if (logs.length > 250) logs.shift();
    $('log').textContent = logs.join('\n');
    $('log').scrollTop = $('log').scrollHeight;
}
async function api(path, body, binary = false) {
    const options = body === undefined ? {} : {
        method: 'POST',
        headers: {
            'Content-Type': binary ? 'application/octet-stream' : 'application/json'
        },
        body: binary ? body : JSON.stringify(body)
    };
    const r = await fetch(path, {
        ...options,
        signal: AbortSignal.timeout(15000)
    });
    if (!r.ok) {
        let message = `请求失败 (${r.status})`;
        try {
            message = (await r.json()).error || message;
        } catch {}
        throw Error(message);
    }
    return (r.headers.get('Content-Type') || '').includes('application/json') ? r.json() : r.blob();
}
async function cmd(action, extra = {}) {
    return api('/api/command', {
        action,
        ...extra
    });
}

function result(key, state) {
    results[key] = state;
    const el = document.querySelector(`[data-module=${key}] .result`);
    el.textContent = state;
    el.className = 'result' + (state === '通过' ? ' pass' : state === '失败' ? ' fail' : '');
    $('progress').textContent = `${Object.values(results).filter(x=>x==='通过').length} / 6 项已通过`;
}

function renderControls() {
    const local = mode === 'laptop';
    document.body.dataset.mode = mode;
    const hardware = !local && connected && !changingConnection;
    document.querySelectorAll('[data-device]').forEach(el => el.disabled = !hardware);
    document.querySelectorAll('[data-sim]').forEach(el => el.disabled = !(local || hardware));
    document.querySelectorAll('#servos input, #servos button, #center').forEach(el => {
        el.disabled = !(local || hardware && devicePose());
    });
    $('modeLaptop').disabled = $('modeRobot').disabled = changingConnection;
    $('modeLaptop').setAttribute('aria-pressed', String(local));
    $('modeRobot').setAttribute('aria-pressed', String(!local));
    $('robotSetup').hidden = local;
    $('laptopSetup').hidden = $('simMotion').hidden = !local;
    $('connect').disabled = $('port').disabled = local || connected || changingConnection;
    $('refresh').disabled = local || changingConnection;
    $('disconnect').disabled = !hardware;
    $('stop').disabled = !(local || hardware);
    $('stop').textContent = local ? '停止模拟' : '停止所有测试';
    $('deviceInfo').textContent = local ? '笔记本模拟' : connected ? `${lastStatus.firmware} · USB` : '机器人未连接';
    $('screenHint').textContent = local ? '选择后立即播放。选择开心、惊讶等情绪时，小猫会同时执行互动固件中的对应动作。' : '握手后显示已写入机器人的表情，点击播放发送到实物。';
    document.querySelectorAll('.review').forEach(row => row.hidden = local);
    updateExpressions(local ? expressions.map((_, i) => i + 1) : hardware ? lastStatus.animations : []);
    syncSliders();
}

function updateExpressions(ids) {
    const select = $('animation');
    const local = mode === 'laptop';
    const key = [mode, connected, ...ids].join('/');
    if (select.dataset.options !== key) {
        const previous = Number(select.value);
        select.replaceChildren();
        if (!ids.length) select.add(new Option(connected ? '未发现表情素材' : '连接后读取素材', ''));
        for (const id of ids) select.add(new Option(`${id} · ${expressions[id - 1] || '表情'}`, id));
        if (ids.includes(previous)) select.value = String(previous);
        select.dataset.options = key;
    }
    select.disabled = $('animate').disabled = !ids.length || (!local && changingConnection);
}

function invalidateVision() {
    visionRun++;
    $('overlay').hidden = true;
}

function resetStreams() {
    preview = mic = tracking = follow = playing = false;
    $('cameraStart').textContent = '开始预览';
    $('micStart').textContent = '开始测音量';
    $('level').style.width = '0';
    $('trackingMeta').textContent = '识别与跟随已停止';
    invalidateVision();
}

function status(data) {
    lastStatus = data;
    const health = $('health');
    health.replaceChildren();
    for (const [key, label] of Object.entries({
            psram: 'PSRAM',
            camera: '摄像头',
            microphone: '麦克风',
            speaker: '音频输出',
            filesystem: '文件系统'
        })) {
        const span = document.createElement('span');
        span.textContent = `${label} · ${data[key]?'初始化正常':'未就绪'}`;
        if (!data[key]) span.className = 'bad';
        health.append(span);
    }
    if (typeof CatTwin !== 'undefined') CatTwin.confirm(data.angles, controlGeneration, Date.now());
    renderControls();
}
async function refresh() {
    const data = await api('/api/ports');
    $('port').replaceChildren();
    for (const p of data.ports) $('port').add(new Option(p.label, p.device));
    if (!data.ports.length) $('port').add(new Option('未发现串口：检查 USB 数据线', ''));
}
async function act(key, fn) {
    if (!connected || changingConnection || mode !== 'robot') throw Error('请先连接设备');
    if (actionPending) throw Error('上一项测试尚未结束，请稍候');
    const generation = controlGeneration;
    actionPending = true;
    let acquired = false;
    try {
        while (busy) await new Promise(resolve => setTimeout(resolve, 30));
        if (!connected || generation !== controlGeneration) return null;
        acquired = busy = true;
        if (key) result(key, '测试中');
        const data = await fn();
        if (!connected || generation !== controlGeneration) return null;
        if (data?.result?.firmware) status(data.result);
        if (key) result(key, '待确认');
        log(`${names[key]||'设备'}：设备已确认`);
        return data;
    } catch (e) {
        if (key && connected && generation === controlGeneration) result(key, '失败');
        throw e;
    } finally {
        if (acquired) busy = false;
        actionPending = false;
    }
}

function on(id, fn) {
    $(id).addEventListener('click', () => Promise.resolve().then(fn).catch(e => log(`失败：${e.message}`)));
}

function download(blob, name) {
    const url = URL.createObjectURL(blob),
        a = document.createElement('a');
    a.href = url;
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function finishRecording() {
    recording = false;
    const size = chunks.reduce((n, c) => n + c.length, 0);
    if (!size) return;
    recorded = new Uint8Array(size);
    let at = 0;
    for (const chunk of chunks) {
        recorded.set(chunk, at);
        at += chunk.length;
    }
    if (recordingUrl) URL.revokeObjectURL(recordingUrl);
    recordingUrl = URL.createObjectURL(pcm16Wav(recorded));
    $('recording').src = recordingUrl;
    $('recording').hidden = false;
    $('record').textContent = '录制 3 秒音频';
    log(`录音完成：${(size/32000).toFixed(1)} 秒，可在电脑回听或播放到设备`);
    result('mic', '待确认');
}
for (const [key] of Object.entries(names)) {
    const row = document.querySelector(`[data-module=${key}] .review`);
    for (const state of ['通过', '失败']) {
        const b = document.createElement('button');
        b.textContent = state === '通过' ? '我已确认正常' : '标记异常';
        b.dataset.device = '';
        b.addEventListener('click', () => {
            result(key, state);
            log(`${names[key]}：人工确认${state}`);
        });
        row.append(b);
    }
    results[key] = '未测试';
}
function devicePose() {
    return mode === 'robot' && connected && CatTwin.mode() === 'confirmed';
}

function selectJoint(index) {
    CatTwin.select(index);
    document.querySelectorAll('.servo-channel').forEach(el => el.classList.toggle('is-selected', Number(el.dataset.channel) === index));
}

function syncSliders() {
    const angles = CatTwin.angles();
    const live = devicePose();
    for (let i = 0; i < 4; i++) {
        const slider = $(`servo${i}`);
        const channel = document.querySelector(`.servo-channel[data-channel="${i}"]`);
        if (channel) channel.classList.toggle('is-selected', CatTwin.selected() === i);
        if (slider.matches(':active') && live) continue;
        slider.value = String(Math.round(angles[i]));
        $(`angle${i}`).textContent = `${Math.round(angles[i])}°`;
    }
    const source = $('poseSource');
    const local = mode === 'laptop';
    source.textContent = local ? '笔记本模拟' : !connected && !CatTwin.confirmed() ? '等待连接机器人' : CatTwin.sourceLabel();
    source.dataset.mode = local ? 'preview' : CatTwin.mode();
    $('poseAlert').hidden = local || !CatTwin.alert();
    const ack = CatTwin.lastAck();
    $('poseAck').textContent = ack && !local ? `最后回执 ${new Date(ack).toLocaleTimeString()}` : '';
    const list = $('twinFallbackAngles');
    list.replaceChildren();
    ['左耳', '右耳', '转头', '点头'].forEach((name, i) => {
        const item = document.createElement('li');
        item.textContent = `${name} CH${i} · ${Math.round(angles[i])}°`;
        list.append(item);
    });
}

function showTwinFallback() {
    $('twinCanvas').hidden = true;
    $('twinFallback').hidden = false;
    $('twinBadge').textContent = '二维屏幕预览 · 四路目标角度';
}

async function moveJoint(i, value) {
    follow = false;
    if (mode === 'laptop') interruptLocalMotion();
    selectJoint(i);
    const min = i === 3 ? 70 : 50,
        max = i === 3 ? 96 : 130;
    value = Math.max(min, Math.min(max, Math.round(Number(value))));
    const slider = $(`servo${i}`);
    slider.value = String(value);
    if (mode === 'laptop') {
        CatTwin.preview(i, value);
        syncSliders();
        return;
    }
    if (!devicePose()) return;
    $(`angle${i}`).textContent = `${value}°（待发送）`;
    try {
        const data = await act('servo', () => cmd('SERVO', {
            channel: i,
            angle: value
        }));
        if (!data) syncSliders();
    } catch (error) {
        CatTwin.rejectCommand();
        syncSliders();
        throw error;
    }
}
['左耳', '右耳', '转头', '点头'].forEach((name, i) => {
    const min = i === 3 ? 70 : 50,
        max = i === 3 ? 96 : 130;
    const el = document.createElement('div');
    el.className = 'servo-channel';
    el.dataset.channel = String(i);
    el.innerHTML = `<label for="servo${i}">${name}<small>CH${i} · ${['D9 / GPIO8','D6 / GPIO43','D7 / GPIO44','D3 / GPIO4'][i]}</small></label><input id="servo${i}" type="range" min="${min}" max="${max}" value="90"><div class="servo-control"><button id="minus${i}" aria-label="${name}减小2度" type="button">−</button><output id="angle${i}">90°</output><button id="plus${i}" aria-label="${name}增加2度" type="button">+</button></div>`;
    $('servos').append(el);
    const slider = $(`servo${i}`);
    slider.addEventListener('pointerdown', () => selectJoint(i));
    slider.oninput = () => {
        selectJoint(i);
        if (mode === 'laptop') {
            interruptLocalMotion();
            CatTwin.preview(i, Number(slider.value));
            syncSliders();
        } else $(`angle${i}`).textContent = `${slider.value}°（待发送）`;
    };
    slider.onchange = () => {
        if (!devicePose()) return;
        moveJoint(i, Number(slider.value)).catch(e => log(`失败：${e.message}`));
    };
    on(`minus${i}`, () => moveJoint(i, Math.max(min, Number(slider.value) - 2)));
    on(`plus${i}`, () => moveJoint(i, Math.min(max, Number(slider.value) + 2)));
});
function clearMedia() {
    resetStreams();
    recording = false;
    chunks = [];
    recorded = frameBlob = null;
    $('recording').pause();
    $('recording').removeAttribute('src');
    $('recording').hidden = true;
    $('record').textContent = '录制 3 秒音频';
    $('preview').removeAttribute('src');
    $('preview').hidden = true;
    $('cameraEmpty').hidden = false;
    if (recordingUrl) URL.revokeObjectURL(recordingUrl);
    if (frameUrl) URL.revokeObjectURL(frameUrl);
    recordingUrl = frameUrl = null;
    $('cameraMeta').textContent = '启动预览，检查清晰度、方向和画面刷新。';
    $('micMeta').textContent = '对麦克风说话，观察音量条，再录音回听。';
}

async function releaseRobot() {
    controlGeneration++;
    resetStreams();
    if (recording) finishRecording();
    try {
        await cmd('STOP');
    } catch (error) {
        log(`停止命令未确认：${error.message}`);
    }
    try {
        await api('/api/disconnect', {tab_id: debugTab});
    } catch (error) {
        CatTwin.bind(controlGeneration);
        $('connection').textContent = `释放串口失败：${error.message}`;
        throw error;
    }
    connected = false;
    CatTwin.close();
    CatTwin.stopDisplay();
    $('connection').textContent = '已断开';
}

async function changeMode(next) {
    if (mode === next || changingConnection) return;
    changingConnection = true;
    renderControls();
    try {
        if (connected) await releaseRobot();
        controlGeneration++;
        stopLocalSimulation();
        clearMedia();
        mode = next;
        $('screenMessage').textContent = '';
        if (next === 'laptop') {
            CatTwin.enterPreview();
            startLocalSimulation();
        } else {
            CatTwin.exitPreview();
            CatTwin.showText('等待屏幕指令').catch(error => log(error.message));
            $('screenMessage').textContent = '连接后，模型会预览本页发送并获确认的屏幕指令。';
            await refresh();
        }
    } catch (error) {
        $('connection').textContent = error.message;
        throw error;
    } finally {
        changingConnection = false;
        renderControls();
    }
}
on('modeLaptop', () => changeMode('laptop'));
on('modeRobot', () => changeMode('robot'));
on('chooseExpression', () => { showSettings($('tab-screen')); $('animation').focus(); });
on('chooseMotion', () => { showSettings($('tab-servo')); $('firmwareAction').focus(); });
on('refresh', refresh);
on('connect', async () => {
    if (mode !== 'robot' || changingConnection || connected) return;
    if (!$('port').value) {
        $('connection').textContent = '未发现可连接的串口，请插入机器人后刷新。';
        return;
    }
    changingConnection = true;
    const generation = ++controlGeneration;
    CatTwin.bind(generation, {handshake: true});
    renderControls();
    $('connection').textContent = '正在连接并等待固件回执…';
    try {
        const data = await api('/api/connect', {port: $('port').value, tab_id: debugTab});
        if (generation !== controlGeneration) return;
        connected = true;
        status(data);
        CatTwin.showText('等待屏幕指令').catch(error => log(error.message));
        for (const key in names) result(key, '未测试');
        clearMedia();
        $('connection').textContent = '已连接 · 固件握手成功';
        log(`连接成功：${$('port').value}`);
    } catch (e) {
        CatTwin.noteConnectFailed();
        connected = false;
        $('connection').textContent = `连接失败：${e.message}`;
        throw e;
    } finally {
        changingConnection = false;
        renderControls();
    }
});
on('disconnect', async () => {
    if (!connected || changingConnection) return;
    changingConnection = true;
    renderControls();
    try {
        await releaseRobot();
    } finally {
        changingConnection = false;
        renderControls();
    }
});
on('stop', async () => {
    if (mode === 'laptop') {
        controlGeneration++;
        stopLocalSimulation();
        $('autoIdle').checked = false;
        $('motionState').textContent = '模拟已停止，可选择动作或表情重新播放。';
        $('screenMessage').textContent = '已停止播放，保留当前画面。';
        return;
    }
    controlGeneration++;
    CatTwin.bind(controlGeneration);
    resetStreams();
    if (recording) finishRecording();
    await cmd('STOP');
    CatTwin.stopDisplay();
    log('设备确认停止，舵机保持当前位置。');
});

function faceVisionPath(yaw, pitch) {
    const query = new URLSearchParams({
        track: 'face',
        aruco: '0',
        posture: '0',
        yaw: String(Math.round(Number(yaw) || 90)),
        pitch: String(Math.round(Number(pitch) || 90))
    });
    return `/api/embodied/vision?${query}`;
}

function stopFaceLoop(hide = true) {
    faceToken += 1;
    faceActive = false;
    faceFollow = false;
    if (!hide) return;
    const overlay = $('overlay');
    if (overlay) overlay.hidden = true;
}

function drawFaceOverlay(canvas, frame, face) {
    const width = frame.naturalWidth || frame.width;
    const height = frame.naturalHeight || frame.height;
    if (!canvas || !width || !height) return;
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    const ctx = canvas.getContext('2d');
    ctx.drawImage(frame, 0, 0, width, height);
    const box = face?.detected ? face.box : null;
    if (Array.isArray(box) && box.length >= 4 && box.every(value => Number.isFinite(Number(value)))) {
        const [bx, by, bw, bh] = box.map(Number);
        const x = bx * width;
        const y = by * height;
        const w = bw * width;
        const h = bh * height;
        ctx.lineWidth = Math.max(2, Math.min(width, height) / 180);
        ctx.strokeStyle = '#1f9d55';
        ctx.strokeRect(x, y, w, h);
        const name = String(face.name || '新朋友');
        const fontSize = Math.max(13, Math.round(Math.min(width, height) / 28));
        ctx.font = `700 ${fontSize}px "PingFang SC", "Microsoft YaHei", sans-serif`;
        const labelH = fontSize + 10;
        const labelW = Math.min(Math.max(0, width - x), ctx.measureText(name).width + 16);
        const labelY = y >= labelH ? y - labelH : y;
        ctx.fillStyle = 'rgba(23, 100, 87, 0.92)';
        ctx.fillRect(x, labelY, labelW, labelH);
        ctx.fillStyle = '#f4fff6';
        ctx.fillText(name, x + 8, labelY + fontSize);
    }
    canvas.hidden = false;
}

function noteFace(face, following) {
    if (face?.detected) {
        const name = face.name || '新朋友';
        $('trackingMeta').textContent = `识别到 ${name} · ${following ? '跟随中' : '仅识别'}`;
        return;
    }
    $('trackingMeta').textContent = '未检测到人脸 · 保持当前位置';
}

function currentHeadAngles() {
    const live = CatTwin.angles();
    return {
        yaw: lastStatus?.angles?.[2] ?? live[2] ?? 90,
        pitch: lastStatus?.angles?.[3] ?? live[3] ?? 90
    };
}

async function waitForVideoFrame(video, token) {
    for (let i = 0; i < 40; i++) {
        if (token !== faceToken) return false;
        if (video?.videoWidth && video.videoHeight) return true;
        await new Promise(resolve => setTimeout(resolve, 50));
    }
    return !!(video?.videoWidth && video.videoHeight) && token === faceToken;
}

async function runLaptopFace(id) {
    const generation = controlGeneration;
    const token = ++faceToken;
    faceActive = false;
    faceFollow = false;
    laptopFollowing = false;
    $('overlay').hidden = true;
    if (id === 'trackingStop') {
        laptopTrackIntent = 'idle';
        await laptopIO.start('trackingStop');
        return;
    }
    laptopTrackIntent = id === 'follow' ? 'follow' : 'detect';
    await laptopIO.start('trackingStop');
    if (token !== faceToken || mode !== 'laptop' || generation !== controlGeneration || trackTarget !== 'face') return;
    if ($('cameraStart').textContent !== '停止预览') await laptopIO.start('cameraStart');
    const video = $('laptopCamera');
    const ready = await waitForVideoFrame(video, token);
    if (token !== faceToken || mode !== 'laptop' || generation !== controlGeneration || trackTarget !== 'face') return;
    if (!ready) {
        laptopTrackIntent = 'idle';
        $('trackingMeta').textContent = $('cameraMeta')?.textContent || '请先打开摄像头';
        return;
    }
    if (id === 'follow') {
        clearTimeout(motionTimer);
        motion = null;
        $('autoIdle').checked = false;
        setMotionLabel('', '手动控制 · 保持当前角度');
    }
    faceActive = true;
    faceFollow = id === 'follow';
    $('trackingMeta').textContent = faceFollow
        ? '人脸跟随已开启，未检测到人脸时保持当前位置'
        : '人脸识别：不会带动舵机';
    log($('trackingMeta').textContent);
    while (token === faceToken && faceActive && mode === 'laptop' && trackTarget === 'face') {
        const started = performance.now();
        try {
            const frame = captureCameraImage(video);
            const blob = await cameraJpeg(frame);
            if (token !== faceToken || trackTarget !== 'face') return;
            const angles = CatTwin.angles();
            const data = await api(faceVisionPath(angles[2], angles[3]), blob, true);
            if (token !== faceToken || mode !== 'laptop' || trackTarget !== 'face') return;
            frameBlob = blob;
            drawFaceOverlay($('overlay'), frame, data.face);
            $('cameraEmpty').hidden = true;
            $('cameraMeta').textContent = `同步追踪画面 · ${frame.width} × ${frame.height} · 人脸（端侧 LBPH）`;
            noteFace(data.face, faceFollow);
            if (faceFollow && data.face?.angles) {
                const next = CatTwin.angles();
                next[2] = Math.round(data.face.angles.yaw);
                next[3] = Math.round(data.face.angles.pitch);
                CatTwin.previewAll(next);
                syncSliders();
            }
        } catch (error) {
            if (token !== faceToken) return;
            faceActive = false;
            faceFollow = false;
            laptopTrackIntent = 'idle';
            $('overlay').hidden = true;
            $('trackingMeta').textContent = `人脸识别不可用：${error.message}`;
            log(error.message);
            return;
        }
        await new Promise(resolve => setTimeout(resolve, Math.max(0, 140 - (performance.now() - started))));
    }
}

async function trackUsbFace(blob, run, generation) {
    const img = $('preview');
    const head = currentHeadAngles();
    const [data] = await Promise.all([
        api(faceVisionPath(head.yaw, head.pitch), blob, true),
        img.decode()
    ]);
    if (generation !== controlGeneration || run !== visionRun || trackTarget !== 'face') return;
    drawFaceOverlay($('overlay'), img, data.face);
    noteFace(data.face, follow);
    const angles = data.face?.angles;
    if (!angles || !follow || !connected || run !== visionRun || generation !== controlGeneration || CatTwin.mode() !== 'confirmed') return;
    servoWritePending = true;
    const yawData = await cmd('SERVO', {channel: 2, angle: Math.round(angles.yaw)});
    if (connected && generation === controlGeneration && yawData?.result?.firmware) status(yawData.result);
    if (follow && connected && run === visionRun && generation === controlGeneration && trackTarget === 'face' && CatTwin.mode() === 'confirmed') {
        const pitchData = await cmd('SERVO', {channel: 3, angle: Math.round(angles.pitch)});
        if (connected && generation === controlGeneration && pitchData?.result?.firmware) status(pitchData.result);
    }
    servoWritePending = false;
}

function selectTrackTarget(next) {
    if (next !== 'hand' && next !== 'face' || trackTarget === next) return;
    trackTarget = next;
    $('trackHand').setAttribute('aria-pressed', String(next === 'hand'));
    $('trackFace').setAttribute('aria-pressed', String(next === 'face'));
    if (mode === 'laptop') {
        if (laptopTrackIntent === 'idle') {
            $('trackingMeta').textContent = next === 'face'
                ? '人脸识别：先打开摄像头，再点识别或跟随。跟随会按人脸角度带动模型。'
                : '先在摄像头画面中确认关键点，再开启跟随。使用电脑上的 MediaPipe，需安装可选依赖。';
            return;
        }
        return useLaptopMedia(laptopTrackIntent);
    }
    if (!tracking) {
        $('trackingMeta').textContent = next === 'face'
            ? '人脸识别：先打开摄像头，再点识别或跟随。跟随会按人脸角度带动舵机。'
            : '先在摄像头画面中确认关键点，再开启跟随。使用电脑上的 MediaPipe，需安装可选依赖。';
        return;
    }
    invalidateVision();
    $('trackingMeta').textContent = next === 'face'
        ? (follow ? '人脸跟随已开启，未检测到人脸时保持当前位置' : '人脸识别：不会带动舵机')
        : (follow ? '跟随已开启，未检测到手时保持当前位置' : '仅识别：不会带动舵机');
}

async function useLaptopMedia(id) {
    const generation = controlGeneration;
    const {createLaptopIO} = await import('./twin/laptop-io.js');
    if (mode !== 'laptop' || generation !== controlGeneration) return;
    if (!laptopIO) laptopIO = createLaptopIO({onFollow: followInSimulator, log});
    if (id === 'cameraStart' && $('cameraStart').textContent === '停止预览') {
        stopFaceLoop();
        laptopTrackIntent = 'idle';
    }
    if (trackTarget === 'face' && (id === 'detect' || id === 'follow' || id === 'trackingStop')) {
        await runLaptopFace(id);
        return;
    }
    if (id === 'detect' || id === 'follow' || id === 'trackingStop') stopFaceLoop(faceActive || faceFollow);
    if (id === 'follow') {
        interruptLocalMotion();
        laptopFollowing = true;
        laptopTrackIntent = 'follow';
    } else if (id === 'detect') {
        laptopFollowing = false;
        laptopTrackIntent = 'detect';
    } else if (id === 'trackingStop') {
        laptopFollowing = false;
        laptopTrackIntent = 'idle';
    }
    await laptopIO.start(id);
}
function onMedia(id, usbHandler) {
    on(id, () => mode === 'laptop' ? useLaptopMedia(id) : usbHandler());
}

function followInSimulator(x, y) {
    if (!laptopFollowing || mode !== 'laptop') return;
    const angles = CatTwin.angles();
    const yaw = Math.min(130, Math.max(50, Math.round(90 - (x - .5) * 80)));
    const pitch = Math.min(96, Math.max(70, Math.round(90 + (y - .5) * 26)));
    angles[2] = Math.round(angles[2] * .65 + yaw * .35);
    angles[3] = Math.round(angles[3] * .65 + pitch * .35);
    CatTwin.previewAll(angles);
    syncSliders();
}

let motion = null;
let motionTimer = 0;
const actionNames = ['开心弹动', '难过低垂', '生气凝视', '害羞躲避', '受惊后缩',
    '思考环顾', '专注倾听', '惊讶抬头', '无聊低垂', '无语停顿', '呼吸',
    '向左探头', '向右探头', '抖耳朵', '抬头张望', '左右摇摆', '两次侧倾', '环视', '点头', '好奇探看'];
for (const {id} of FirmwareMotion.actions()) {
    $('firmwareAction').add(new Option(`${id} · ${actionNames[id - 1]}`, id));
}
const motionRandom = FirmwareMotion.createRandom(crypto.getRandomValues(new Uint32Array(1))[0]);

function motionOrigin() {
    const [ear, , yaw, pitch] = CatTwin.angles();
    return {yaw, pitch, ear, random: motionRandom};
}

function tickMotion() {
    clearTimeout(motionTimer);
    if (mode !== 'laptop' || motion === null) return;
    const now = performance.now();
    const state = FirmwareMotion.tick(now - motion);
    motion = now;
    const previous = CatTwin.angles();
    if (state.actionId && state.angles.some((angle, i) => angle !== previous[i])) {
        CatTwin.previewAll(state.angles);
        syncSliders();
    }
    const action = state.playing ? actionNames[state.actionId - 1] : '';
    const idle = $('autoIdle').checked;
    setMotionLabel(action || (idle ? '待机' : ''), action ? `正在预演 · ${action}` : idle ? '等待固件调度下一个待机动作' : '动作已结束 · 保持最后姿态');
    if (state.playing || idle) motionTimer = setTimeout(tickMotion, state.playing ? 20 : 100);
    else motion = null;
}

function startMotionEngine() {
    stopFollowing();
    FirmwareMotion.reset(motionOrigin());
    FirmwareMotion.setAutoIdle($('autoIdle').checked, {random: motionRandom});
    motion = performance.now();
    tickMotion();
}

function playLocalAction(id) {
    if (mode !== 'laptop') return;
    stopFollowing();
    selectJoint(null);
    FirmwareMotion.play(id, motionOrigin());
    FirmwareMotion.setAutoIdle($('autoIdle').checked, {random: motionRandom});
    motion = performance.now();
    tickMotion();
}

function playLocalEmotion(emotion) {
    if (mode !== 'laptop') return;
    stopFollowing();
    selectJoint(null);
    const state = FirmwareMotion.playEmotion(emotion, motionOrigin());
    FirmwareMotion.setAutoIdle($('autoIdle').checked, {random: motionRandom});
    motion = performance.now();
    tickMotion();
    $('animation').value = String(state.expression);
    $('firmwareAction').value = String(state.actionId);
    $('screenMessage').textContent = `播放表情 · ${expressions[state.expression - 1]}`;
    return CatTwin.playExpression(state.expression);
}

function setMotionLabel(action, detail) {
    if ($('activeAction').textContent !== action) $('activeAction').textContent = action;
    if ($('motionState').textContent !== detail) $('motionState').textContent = detail;
}

function stopFollowing() {
    if (faceFollow) {
        stopFaceLoop();
        laptopTrackIntent = 'idle';
        $('trackingMeta').textContent = '跟随已停止，舵机保持当前位置';
    }
    if (!laptopFollowing) return;
    laptopFollowing = false;
    laptopTrackIntent = 'idle';
    laptopIO?.start('trackingStop');
}

function interruptLocalMotion() {
    clearTimeout(motionTimer);
    motion = null;
    stopFollowing();
    $('autoIdle').checked = false;
    setMotionLabel('', '手动控制 · 保持当前角度');
}

function stopLocalSimulation() {
    clearTimeout(motionTimer);
    motion = null;
    laptopFollowing = false;
    stopFaceLoop();
    laptopTrackIntent = 'idle';
    if (laptopIO) {
        // stop releases tracks synchronously. A permission prompt may still
        // be pending; its eventual answer belongs to this discarded instance.
        laptopIO.stop();
        laptopIO = null;
    }
    CatTwin.stopDisplay();
    setMotionLabel('', '');
}

function startLocalSimulation() {
    $('autoIdle').checked = true;
    startMotionEngine();
    CatTwin.playExpression().catch(error => log(`表情加载失败：${error.message}`));
}

on('demoHappy', () => playLocalEmotion('happy'));
on('playAction', () => playLocalAction(Number($('firmwareAction').value)));
on('stopMotion', interruptLocalMotion);
$('autoIdle').addEventListener('change', () => {
    if ($('autoIdle').checked) startMotionEngine();
    else interruptLocalMotion();
});
onMedia('cameraStart', () => {
    invalidateVision();
    preview = !preview;
    $('cameraStart').textContent = preview ? '停止预览' : '开始预览';
    if (preview) {
        cameraAt = performance.now();
        cameraCount = 0;
        result('camera', '测试中');
    } else {
        tracking = follow = false;
        result('camera', '待确认');
    }
});
onMedia('snapshot', () => {
    if (!frameBlob) throw Error('请先获取摄像头画面');
    download(frameBlob, `知学侠机器人-${Date.now()}.jpg`);
});
onMedia('micStart', () => {
    mic = !mic;
    $('micStart').textContent = mic ? '停止测音量' : '开始测音量';
    result('mic', mic ? '测试中' : '待确认');
});
onMedia('record', () => {
    if (recording) throw Error('正在录音');
    chunks = [];
    recording = true;
    result('mic', '测试中');
    $('record').textContent = '正在录音…';
});
onMedia('tone', () => act('speaker', () => cmd('TONE', {
    frequency: 440,
    volume: Number($('volume').value)
})));
$('volume').oninput = () => {
    $('volumeValue').textContent = `${$('volume').value}%`;
};
onMedia('replay', () => act('speaker', async () => {
    if (!recorded) throw Error('请先录音');
    playing = true;
    try {
        for (let i = 0; i < recorded.length && playing; i += 3200) await api('/api/play', recorded.slice(i, i + 3200), true);
    } finally {
        playing = false;
    }
}));
async function updateScreen(action, payload, draw) {
    const generation = controlGeneration;
    try {
        if (mode === 'robot') {
            const response = await act('screen', () => cmd(action, payload));
            if (!response?.confirmed || generation !== controlGeneration) return;
        }
        await draw();
    } catch (error) {
        if (generation === controlGeneration) $('screenMessage').textContent = `屏幕操作失败：${error.message}`;
        log(error.message);
    }
}
const screenColors = ['#ff0000', '#00ff00', '#0000ff', '#ffffff', '#000000'];
for (const button of document.querySelectorAll('[data-color]')) {
    button.onclick = () => {
        const color = Number(button.dataset.color);
        return updateScreen('COLOR', {color}, () => {
            CatTwin.showColor(screenColors[color]);
            $('screenMessage').textContent = button.getAttribute('aria-label');
        });
    };
}
on('sendText', () => {
    const text = $('screenText').value;
    return updateScreen('SCREEN', {text}, () => {
        CatTwin.showText(text);
        $('screenMessage').textContent = '已显示测试文字';
    });
});
function playSelectedExpression() {
    const animation = Number($('animation').value);
    if (!animation) return;
    return updateScreen('ANIM', {animation}, () => {
        $('screenMessage').textContent = `播放表情 · ${expressions[animation - 1] || animation}`;
        if (mode === 'laptop' && animation >= 4) {
            // EXPR in the interactive sketch starts both an action and a screen
            // animation. ANIM in usb_test.h affects only the screen.
            return playLocalEmotion(['surprised', 'happy', 'cry', 'speechless', 'boring'][animation - 4]);
        }
        return CatTwin.playExpression(animation, mode === 'robot' ? lastStatus.animations : undefined);
    });
}
on('animate', playSelectedExpression);
$('animation').addEventListener('change', () => {
    if (mode === 'laptop') playSelectedExpression();
});
on('center', async () => {
    follow = false;
    if (mode === 'laptop') {
        interruptLocalMotion();
        CatTwin.previewAll([90, 90, 90, 90]);
        syncSliders();
        return;
    }
    for (let i = 0; i < 4; i++) $(`angle${i}`).textContent = '90°（待发送）';
    try {
        const data = await act('servo', () => cmd('CENTER'));
        if (!data) syncSliders();
    } catch (error) {
        CatTwin.rejectCommand();
        syncSliders();
        throw error;
    }
});
on('resetView', () => CatTwin.resetView());
on('status', () => act(null, () => cmd('STATUS')));
onMedia('detect', () => {
    invalidateVision();
    preview = tracking = true;
    follow = false;
    cameraAt = performance.now();
    cameraCount = 0;
    $('cameraStart').textContent = '停止预览';
    result('tracking', '测试中');
    $('trackingMeta').textContent = trackTarget === 'face' ? '人脸识别：不会带动舵机' : '仅识别：不会带动舵机';
});
onMedia('follow', () => {
    if (!devicePose()) {
        $('trackingMeta').textContent = '尚未得到四路设备角度，跟随不会发送命令';
        return;
    }
    invalidateVision();
    preview = tracking = follow = true;
    $('cameraStart').textContent = '停止预览';
    result('tracking', '测试中');
    $('trackingMeta').textContent = trackTarget === 'face'
        ? '人脸跟随已开启，未检测到人脸时保持当前位置'
        : '跟随已开启，未检测到手时保持当前位置';
    syncSliders();
});
onMedia('trackingStop', () => {
    invalidateVision();
    tracking = follow = false;
    $('trackingMeta').textContent = '跟随已停止，舵机保持当前位置';
    result('tracking', '待确认');
});
on('trackHand', () => selectTrackTarget('hand'));
on('trackFace', () => selectTrackTarget('face'));
on('clear', () => {
    logs.length = 0;
    $('log').textContent = '';
});
on('export', () => download(new Blob([JSON.stringify({
    time: new Date().toISOString(),
    device: lastStatus,
    results,
    logs
}, null, 2)], {
    type: 'application/json'
}), `知学侠机器人测试报告-${Date.now()}.json`));
async function poll() {
    let writingPose = false;
    const generation = controlGeneration;
    try {
        if (connected && !changingConnection && !busy && !actionPending && (preview || mic || recording)) {
            busy = true;
            try {
                if (preview) {
                    const run = visionRun;
                    const blob = await cmd('CAMERA');
                    if (generation !== controlGeneration || run !== visionRun) return;
                    frameBlob = blob;
                    if (frameUrl) URL.revokeObjectURL(frameUrl);
                    frameUrl = URL.createObjectURL(blob);
                    $('preview').src = frameUrl;
                    $('preview').hidden = false;
                    $('cameraEmpty').hidden = true;
                    cameraCount++;
                    $('cameraMeta').textContent = `已收到 ${cameraCount} 帧 · ${(cameraCount*1000/Math.max(1,performance.now()-cameraAt)).toFixed(1)} fps · ${(blob.size/1024).toFixed(1)} KB`;
                    if (tracking && trackTarget === 'face') {
                        try {
                            await trackUsbFace(blob, run, generation);
                        } catch (e) {
                            if (generation !== controlGeneration || run !== visionRun) return;
                            invalidateVision();
                            tracking = follow = false;
                            if (servoWritePending) {
                                CatTwin.rejectCommand();
                                syncSliders();
                                servoWritePending = false;
                                result('tracking', '失败');
                                $('trackingMeta').textContent = `跟随命令未确认：${e.message}`;
                            } else {
                                result('tracking', '失败');
                                $('trackingMeta').textContent = `人脸识别不可用：${e.message}`;
                            }
                            log(e.message);
                        }
                    } else if (tracking) {
                        try {
                            const img = $('preview');
                            const [{points}] = await Promise.all([api('/api/detect', blob, true), img.decode()]);
                            if (generation !== controlGeneration || run !== visionRun) return;
                            drawTrackedFrame($('overlay'), img, points);
                            if (points.length) {
                                const x = points.reduce((s, p) => s + p[0], 0) / points.length,
                                    y = points.reduce((s, p) => s + p[1], 0) / points.length;
                                $('trackingMeta').textContent = `检测到手 · ${follow?'跟随中':'仅识别'} · 原图中心 ${x.toFixed(2)}, ${y.toFixed(2)}`;
                                if (follow && connected && run === visionRun && generation === controlGeneration && CatTwin.mode() === 'confirmed') {
                                    let yaw = Math.max(50, Math.min(130, Math.round(90 - (x - .5) * 80))),
                                        pitch = Math.max(70, Math.min(96, Math.round(90 + (y - .5) * 26)));
                                    yaw = Math.round((lastStatus?.angles[2] ?? 90) * .65 + yaw * .35);
                                    pitch = Math.round((lastStatus?.angles[3] ?? 90) * .65 + pitch * .35);
                                    writingPose = true;
                                    const yawData = await cmd('SERVO', {
                                        channel: 2,
                                        angle: yaw
                                    });
                                    if (connected && generation === controlGeneration && yawData?.result?.firmware) status(yawData.result);
                                    if (follow && connected && run === visionRun && generation === controlGeneration && CatTwin.mode() === 'confirmed') {
                                        const pitchData = await cmd('SERVO', {
                                            channel: 3,
                                            angle: pitch
                                        });
                                        if (connected && generation === controlGeneration && pitchData?.result?.firmware) status(pitchData.result);
                                    }
                                    writingPose = false;
                                }
                            } else $('trackingMeta').textContent = '未检测到手 · 保持当前位置';
                        } catch (e) {
                            if (generation !== controlGeneration || run !== visionRun) return;
                            invalidateVision();
                            tracking = follow = false;
                            if (writingPose) {
                                CatTwin.rejectCommand();
                                syncSliders();
                                writingPose = false;
                                result('tracking', '失败');
                                $('trackingMeta').textContent = `跟随命令未确认：${e.message}`;
                            } else {
                                result('tracking', '失败');
                                $('trackingMeta').textContent = `识别不可用：${e.message}。请安装可选 MediaPipe 依赖。`;
                            }
                            log(e.message);
                        }
                    }
                }
                if (generation === controlGeneration && (mic || recording)) {
                    const blob = await cmd('MIC'),
                        buffer = await blob.arrayBuffer(),
                        view = new DataView(buffer);
                    if (generation !== controlGeneration) return;
                    let sum = 0;
                    for (let i = 0; i < buffer.byteLength; i += 2) sum += (view.getInt16(i, true) / 32768) ** 2;
                    const rms = Math.sqrt(sum / (buffer.byteLength / 2));
                    $('level').style.width = `${Math.min(100,rms*500)}%`;
                    $('micMeta').textContent = `输入电平 ${(20*Math.log10(Math.max(rms,1e-6))).toFixed(1)} dBFS · 板载麦克风`;
                    if (recording) {
                        chunks.push(new Uint8Array(buffer));
                        const n = chunks.reduce((s, c) => s + c.length, 0);
                        $('record').textContent = `录音 ${(n/32000).toFixed(1)} / 3 秒`;
                        if (n >= 96000) finishRecording();
                    }
                }
            } finally {
                busy = false;
            }
        }
    } catch (e) {
        if (generation !== controlGeneration) return;
        log(`通信失败：${e.message}`);
        controlGeneration++;
        if (writingPose || servoWritePending) {
            servoWritePending = false;
            CatTwin.rejectCommand();
        }
        CatTwin.close();
        syncSliders();
        resetStreams();
        if (recording) finishRecording();
        connected = false;
        CatTwin.stopDisplay();
        renderControls();
        $('connection').textContent = '通信中断，请重新连接';
    } finally {
        setTimeout(poll, 100);
    }
}
window.addEventListener('pagehide', () => {
    controlGeneration++;
    stopLocalSimulation();
    if (mode === 'robot' && (connected || changingConnection)) {
        const body = new Blob([JSON.stringify({tab_id: debugTab})], {type: 'application/json'});
        navigator.sendBeacon('/api/disconnect', body);
    }
});
window.addEventListener('pageshow', event => {
    if (event.persisted) location.reload();
});
function openJointSettings(index) {
    showSettings($('tab-servo'));
    selectJoint(index);
    $(`servo${index}`).closest('.servo-channel').scrollIntoView({block: 'nearest'});
}

CatTwin.mount($('twinCanvas'), {onSelect: openJointSettings, onFallback: showTwinFallback}).then(ready => {
    if (!ready) showTwinFallback();
    else $('twinBadge').textContent = '原始打印件 · ' + $('twinCanvas').dataset.printedParts + ' 个部件';
});
renderControls();
startLocalSimulation();
poll();

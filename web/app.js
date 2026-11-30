'use strict';
const $ = id => document.getElementById(id);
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

function setConnected(value) {
    connected = value;
    document.querySelectorAll('[data-device]').forEach(el => el.disabled = !value);
    $('connect').disabled = value;
    $('disconnect').disabled = !value;
    $('stop').disabled = !value;
    $('port').disabled = value;
}

function resetStreams() {
    preview = mic = tracking = follow = playing = false;
    $('cameraStart').textContent = '开始预览';
    $('micStart').textContent = '开始测音量';
    $('level').style.width = '0';
    $('trackingMeta').textContent = '识别与跟随已停止';
    $('overlay').getContext('2d').clearRect(0, 0, $('overlay').width, $('overlay').height);
}

function status(data) {
    lastStatus = data;
    $('deviceInfo').textContent = `${data.firmware} · USB`;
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
    data.angles.forEach((value, i) => {
        $(`servo${i}`).value = value;
        $(`angle${i}`).textContent = `${value}°`;
    });
    const select = $('animation'),
        previous = select.value;
    select.replaceChildren();
    if (!data.animations.length) select.add(new Option('未发现表情素材', ''));
    for (const id of data.animations) select.add(new Option(`表情 ${id}`, id));
    if (data.animations.includes(Number(previous))) select.value = previous;
}
async function refresh() {
    const data = await api('/api/ports');
    $('port').replaceChildren();
    for (const p of data.ports) $('port').add(new Option(p.label, p.device));
    if (!data.ports.length) $('port').add(new Option('未发现串口：检查 USB 数据线', ''));
}
async function act(key, fn) {
    if (!connected) throw Error('请先连接设备');
    if (actionPending) throw Error('上一项测试尚未结束，请稍候');
    const generation = controlGeneration;
    actionPending = true;
    while (busy) await new Promise(resolve => setTimeout(resolve, 30));
    if (!connected || generation !== controlGeneration) {
        actionPending = false;
        throw Error('设备已断开');
    }
    busy = true;
    if (key) result(key, '测试中');
    try {
        const data = await fn();
        if (data?.result?.firmware) status(data.result);
        if (key) result(key, '待确认');
        log(`${names[key]||'设备'}：设备已确认`);
        return data;
    } catch (e) {
        if (key) result(key, '失败');
        throw e;
    } finally {
        busy = false;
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

function wav(bytes) {
    const buffer = new ArrayBuffer(44 + bytes.length),
        v = new DataView(buffer);
    const text = (at, s) => [...s].forEach((c, i) => v.setUint8(at + i, c.charCodeAt(0)));
    text(0, 'RIFF');
    v.setUint32(4, 36 + bytes.length, true);
    text(8, 'WAVEfmt ');
    v.setUint32(16, 16, true);
    v.setUint16(20, 1, true);
    v.setUint16(22, 1, true);
    v.setUint32(24, 16000, true);
    v.setUint32(28, 32000, true);
    v.setUint16(32, 2, true);
    v.setUint16(34, 16, true);
    text(36, 'data');
    v.setUint32(40, bytes.length, true);
    new Uint8Array(buffer, 44).set(bytes);
    return new Blob([buffer], {
        type: 'audio/wav'
    });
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
    recordingUrl = URL.createObjectURL(wav(recorded));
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
['左耳', '右耳', '转头', '点头'].forEach((name, i) => {
    const min = i === 3 ? 70 : 50,
        max = i === 3 ? 96 : 130;
    const el = document.createElement('div');
    el.innerHTML = `<label for="servo${i}">${name}<small>CH${i} · ${['D9 / GPIO8','D6 / GPIO43','D7 / GPIO44','D3 / GPIO4'][i]}</small></label><input id="servo${i}" type="range" min="${min}" max="${max}" value="90" data-device><div class="servo-control"><button id="minus${i}" aria-label="${name}减小2度" data-device>−</button><output id="angle${i}">90°</output><button id="plus${i}" aria-label="${name}增加2度" data-device>+</button></div>`;
    $('servos').append(el);
    const slider = $(`servo${i}`);
    slider.oninput = () => {
        $(`angle${i}`).textContent = `${slider.value}°（待发送）`;
    };
    const move = async (value) => {
        follow = false;
        await act('servo', () => cmd('SERVO', {
            channel: i,
            angle: value
        }));
    };
    slider.onchange = () => move(Number(slider.value)).catch(e => log(e.message));
    on(`minus${i}`, () => move(Math.max(min, Number(slider.value) - 2)));
    on(`plus${i}`, () => move(Math.min(max, Number(slider.value) + 2)));
});
on('refresh', refresh);
on('connect', async () => {
    if (!$('port').value) throw Error('未选择串口');
    $('connect').disabled = true;
    $('connection').textContent = '正在连接并等待固件回执…';
    try {
        const data = await api('/api/connect', {
            port: $('port').value
        });
        status(data);
        setConnected(true);
        for (const key in names) result(key, '未测试');
        frameBlob = null;
        $('preview').hidden = true;
        $('cameraEmpty').hidden = false;
        recorded = null;
        $('recording').hidden = true;
        $('connection').textContent = '已连接 · 固件握手成功';
        log(`连接成功：${$('port').value}`);
    } catch (e) {
        setConnected(false);
        $('connection').textContent = `连接失败：${e.message}`;
        throw e;
    }
});
on('disconnect', async () => {
    controlGeneration++;
    resetStreams();
    if (recording) finishRecording();
    await api('/api/disconnect', {});
    setConnected(false);
    $('connection').textContent = '已断开';
});
on('stop', async () => {
    controlGeneration++;
    resetStreams();
    if (recording) finishRecording();
    await cmd('STOP');
    log('设备确认停止。舵机保持当前位置；这不是断电开关。');
});
on('cameraStart', () => {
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
on('snapshot', () => {
    if (!frameBlob) throw Error('请先获取摄像头画面');
    download(frameBlob, `知学侠机器人-${Date.now()}.jpg`);
});
on('micStart', () => {
    mic = !mic;
    $('micStart').textContent = mic ? '停止测音量' : '开始测音量';
    result('mic', mic ? '测试中' : '待确认');
});
on('record', () => {
    if (recording) throw Error('正在录音');
    chunks = [];
    recording = true;
    result('mic', '测试中');
    $('record').textContent = '正在录音…';
});
on('tone', () => act('speaker', () => cmd('TONE', {
    frequency: 440,
    volume: Number($('volume').value)
})));
$('volume').oninput = () => {
    $('volumeValue').textContent = `${$('volume').value}%`;
};
on('replay', () => act('speaker', async () => {
    if (!recorded) throw Error('请先录音');
    playing = true;
    try {
        for (let i = 0; i < recorded.length && playing; i += 3200) await api('/api/play', recorded.slice(i, i + 3200), true);
    } finally {
        playing = false;
    }
}));
for (const b of document.querySelectorAll('[data-color]')) b.onclick = () => act('screen', () => cmd('COLOR', {
    color: Number(b.dataset.color)
})).catch(e => log(e.message));
on('sendText', () => act('screen', () => cmd('SCREEN', {
    text: $('screenText').value
})));
on('animate', () => act('screen', () => {
    if (!$('animation').value) throw Error('没有表情素材，请先写入素材');
    return cmd('ANIM', {
        animation: Number($('animation').value)
    });
}));
on('center', () => {
    follow = false;
    return act('servo', () => cmd('CENTER'));
});
on('status', () => act(null, () => cmd('STATUS')));
on('detect', () => {
    preview = tracking = true;
    follow = false;
    cameraAt = performance.now();
    cameraCount = 0;
    $('cameraStart').textContent = '停止预览';
    result('tracking', '测试中');
    $('trackingMeta').textContent = '仅识别：不会带动舵机';
});
on('follow', () => {
    preview = tracking = follow = true;
    $('cameraStart').textContent = '停止预览';
    result('tracking', '测试中');
    $('trackingMeta').textContent = '跟随已开启，未检测到手时保持当前位置';
});
on('trackingStop', () => {
    tracking = follow = false;
    $('trackingMeta').textContent = '跟随已停止，舵机保持当前位置';
    result('tracking', '待确认');
});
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
    try {
        if (connected && !busy && !actionPending && (preview || mic || recording)) {
            busy = true;
            try {
                if (preview) {
                    const blob = await cmd('CAMERA');
                    frameBlob = blob;
                    if (frameUrl) URL.revokeObjectURL(frameUrl);
                    frameUrl = URL.createObjectURL(blob);
                    $('preview').src = frameUrl;
                    $('preview').hidden = false;
                    $('cameraEmpty').hidden = true;
                    cameraCount++;
                    $('cameraMeta').textContent = `已收到 ${cameraCount} 帧 · ${(cameraCount*1000/Math.max(1,performance.now()-cameraAt)).toFixed(1)} fps · ${(blob.size/1024).toFixed(1)} KB`;
                    if (tracking) {
                        try {
                            const {
                                points
                            } = await api('/api/detect', blob, true);
                            const canvas = $('overlay'),
                                img = $('preview');
                            const ratio = (img.naturalWidth || 4) / (img.naturalHeight || 3);
                            const w = Math.min(img.clientWidth, img.clientHeight * ratio),
                                h = w / ratio;
                            canvas.width = w;
                            canvas.height = h;
                            canvas.style.width = `${w}px`;
                            canvas.style.height = `${h}px`;
                            const ctx = canvas.getContext('2d');
                            ctx.fillStyle = '#d5ed9a';
                            for (const [x, y] of points) {
                                ctx.beginPath();
                                ctx.arc(x * w, y * h, 3, 0, Math.PI * 2);
                                ctx.fill();
                            }
                            if (points.length) {
                                const x = points.reduce((s, p) => s + p[0], 0) / points.length,
                                    y = points.reduce((s, p) => s + p[1], 0) / points.length;
                                $('trackingMeta').textContent = `检测到手 · ${follow?'跟随中':'仅识别'} · 中心 ${x.toFixed(2)}, ${y.toFixed(2)}`;
                                if (follow) {
                                    let yaw = Math.max(50, Math.min(130, Math.round(90 - (x - .5) * 80))),
                                        pitch = Math.max(70, Math.min(96, Math.round(90 + (y - .5) * 26)));
                                    yaw = Math.round((lastStatus?.angles[2] ?? 90) * .65 + yaw * .35);
                                    pitch = Math.round((lastStatus?.angles[3] ?? 90) * .65 + pitch * .35);
                                    status((await cmd('SERVO', {
                                        channel: 2,
                                        angle: yaw
                                    })).result);
                                    if (follow) status((await cmd('SERVO', {
                                        channel: 3,
                                        angle: pitch
                                    })).result);
                                }
                            } else $('trackingMeta').textContent = '未检测到手 · 保持当前位置';
                        } catch (e) {
                            tracking = follow = false;
                            result('tracking', '失败');
                            $('trackingMeta').textContent = `识别不可用：${e.message}。请安装可选 MediaPipe 依赖。`;
                            log(e.message);
                        }
                    }
                }
                if (mic || recording) {
                    const blob = await cmd('MIC'),
                        buffer = await blob.arrayBuffer(),
                        view = new DataView(buffer);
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
        log(`通信失败：${e.message}`);
        resetStreams();
        if (recording) finishRecording();
        setConnected(false);
        $('connection').textContent = '通信中断，请重新连接';
    }
    setTimeout(poll, 100);
}
setConnected(false);
refresh().catch(e => log(e.message));
poll();

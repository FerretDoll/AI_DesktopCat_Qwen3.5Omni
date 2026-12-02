// 专注伴学：程序化白噪音、低压力番茄钟、羁绊进化、低频思考云朵。
// 声景借鉴 MeowLOCK 的 Web Audio 实时合成（不加载任何音频文件）；
// 番茄钟借鉴 Pomodachi 的可暂停、不惩罚；
// 等级借鉴 vibe-pet 的共同成长，但经验只来自真实相处数据。
// 浏览器挂到 globalThis.FocusCompanion；Node 同时支持 ESM 具名导入和 CJS require。
'use strict';

const DUCK_GAIN = 0.25;
const DEFAULT_COOLDOWN_MS = 30000;
const DEFAULT_DISPLAY_MS = 4200;
const HIGH_JOY = 0.4;

const BOND_LEVELS = Object.freeze([
    Object.freeze({level: 1, title: '萌芽小猫', min: 0, nextXp: 100, nextTitle: '楚韵学徒'}),
    Object.freeze({level: 2, title: '楚韵学徒', min: 100, nextXp: 250, nextTitle: '灵动挚友'}),
    Object.freeze({level: 3, title: '灵动挚友', min: 250, nextXp: 500, nextTitle: '荆楚智者'}),
    Object.freeze({level: 4, title: '荆楚智者', min: 500, nextXp: null, nextTitle: null})
]);

const THOUGHTS = Object.freeze({
    battery: Object.freeze([
        '好想吃一小口电电呀…',
        '电量小小，想被主人充饱~',
        '肚子咕咕，想吃一口电~'
    ]),
    cold: Object.freeze([
        '外面好冷，希望主人记得穿厚外套~',
        '风凉凉的，主人记得多穿衣~'
    ]),
    hot: Object.freeze([
        '想请主人喝一杯清凉的小水~',
        '太阳好晒，想和主人躲阴凉~'
    ]),
    focus: Object.freeze([
        '陪主人一起悄悄变厉害~',
        '我在这儿，陪你把这页读完~'
    ]),
    crane: Object.freeze([
        '想陪主人去黄鹤楼看看~',
        '愿主人像黄鹤一样轻快~'
    ]),
    porpoise: Object.freeze([
        '想和主人去江边看江豚~',
        '愿江风轻轻护着主人~'
    ]),
    chime: Object.freeze([
        '想听一声编钟那样稳~',
        '愿主人心安如楚地礼乐~'
    ]),
    cat: Object.freeze([
        '想窝在主人掌心打盹~',
        '把小开心分给主人~'
    ]),
    calm: Object.freeze([
        '今天也想轻轻陪着主人~',
        '有你在身边我就安心~'
    ])
});

function finiteOrZero(value) {
    const n = Number(value);
    return Number.isFinite(n) && n > 0 ? n : 0;
}

function asRatio(value) {
    const n = Number(value);
    if (!Number.isFinite(n) || n <= 0) return 0;
    return Math.min(1, n > 1 ? n / 100 : n);
}

function bandFor(xp) {
    if (xp >= 500) return BOND_LEVELS[3];
    if (xp >= 250) return BOND_LEVELS[2];
    if (xp >= 100) return BOND_LEVELS[1];
    return BOND_LEVELS[0];
}

function progressPct(xp, band) {
    if (band.nextXp == null) return 100;
    const span = band.nextXp - band.min;
    if (span <= 0) return 100;
    return Math.round((((xp - band.min) / span) * 100) * 10) / 10;
}

function audioCtor() {
    const root = typeof globalThis !== 'undefined' ? globalThis : {};
    return root.AudioContext || root.webkitAudioContext || null;
}

function ramp(ctx, param, value, seconds) {
    if (!param) return;
    const t = ctx && Number.isFinite(ctx.currentTime) ? ctx.currentTime : 0;
    try {
        if (param.cancelScheduledValues) param.cancelScheduledValues(t);
        const current = Number.isFinite(param.value) ? param.value : 0;
        if (param.setValueAtTime) param.setValueAtTime(current, t);
        if (param.linearRampToValueAtTime) param.linearRampToValueAtTime(value, t + seconds);
        else param.value = value;
    } catch (err) {
        param.value = value;
    }
}

function fillNoise(data, kind) {
    if (kind === 'brown') {
        let last = 0;
        for (let i = 0; i < data.length; i++) {
            last = (last + 0.02 * (Math.random() * 2 - 1)) * 0.996;
            data[i] = last;
        }
        let peak = 1e-6;
        for (let i = 0; i < data.length; i++) peak = Math.max(peak, Math.abs(data[i]));
        const scale = 0.8 / peak;
        for (let i = 0; i < data.length; i++) data[i] *= scale;
        return;
    }
    for (let i = 0; i < data.length; i++) data[i] = Math.random() * 2 - 1;
}

function createAmbientSoundscape() {
    let ctx = null;
    let preset = 'off';
    let ducking = false;
    let nodes = null;

    function masterTarget() {
        return ducking ? DUCK_GAIN : 1;
    }

    function dispose() {
        if (!nodes) return;
        const bag = nodes;
        nodes = null;
        ['source', 'lfo'].forEach(key => {
            if (bag[key] && bag[key].stop) {
                try { bag[key].stop(); } catch (err) { /* 已经停过 */ }
            }
        });
        ['source', 'filter', 'band', 'shade', 'motion', 'master', 'lfo'].forEach(key => {
            if (bag[key] && bag[key].disconnect) {
                try { bag[key].disconnect(); } catch (err) { /* 节点可能已断开 */ }
            }
        });
    }

    function ensureContext() {
        const Ctor = audioCtor();
        if (!Ctor) return null;
        if (!ctx || ctx.state === 'closed') {
            try { ctx = new Ctor(); } catch (err) { ctx = null; return null; }
        }
        if (ctx.state === 'suspended' && typeof ctx.resume === 'function') {
            try { ctx.resume(); } catch (err) { /* 等用户手势后再响 */ }
        }
        return ctx;
    }

    function play(kind) {
        const audio = ensureContext();
        if (!audio || typeof audio.createBuffer !== 'function') return false;
        dispose();
        const rate = audio.sampleRate || 44100;
        const length = Math.max(1, Math.floor(rate * 2));
        const buffer = audio.createBuffer(1, length, rate);
        fillNoise(buffer.getChannelData(0), kind === 'breeze' ? 'brown' : 'white');

        const source = audio.createBufferSource();
        source.buffer = buffer;
        source.loop = true;
        const master = audio.createGain();
        master.gain.value = 0.0001;

        const filter = audio.createBiquadFilter();
        const shade = audio.createGain();
        const lfo = audio.createOscillator();
        const motion = audio.createGain();
        lfo.type = 'sine';
        lfo.connect(motion);
        let band = null;

        if (kind === 'rain') {
            filter.type = 'lowpass';
            filter.frequency.value = 920;
            filter.Q.value = 0.7;
            band = audio.createBiquadFilter();
            band.type = 'bandpass';
            band.frequency.value = 1400;
            band.Q.value = 0.65;
            lfo.frequency.value = 0.16;
            motion.gain.value = 260;
            motion.connect(filter.frequency);
            shade.gain.value = 0.2;
            source.connect(filter);
            filter.connect(band);
            band.connect(shade);
        } else {
            filter.type = 'lowpass';
            filter.frequency.value = 480;
            lfo.frequency.value = 0.045;
            motion.gain.value = 0.05;
            motion.connect(shade.gain);
            shade.gain.value = 0.14;
            source.connect(filter);
            filter.connect(shade);
        }
        shade.connect(master);
        master.connect(audio.destination);
        source.start();
        lfo.start();
        ramp(audio, master.gain, masterTarget(), 0.6);
        nodes = {source, filter, band, shade, motion, master, lfo};
        return true;
    }

    function setPreset(name) {
        const next = name === 'rain' || name === 'breeze' ? name : 'off';
        if (next === preset && (next === 'off' || nodes)) return preset;
        preset = next;
        if (next === 'off') {
            dispose();
            return preset;
        }
        play(next);
        return preset;
    }

    function setDucking(isSpeaking) {
        ducking = !!isSpeaking;
        if (nodes && nodes.master) ramp(ctx, nodes.master.gain, masterTarget(), ducking ? 0.28 : 0.45);
        return ducking;
    }

    function stop() {
        preset = 'off';
        ducking = false;
        dispose();
        const closing = ctx;
        ctx = null;
        if (closing && typeof closing.close === 'function') {
            try { closing.close(); } catch (err) { /* 上下文已关闭 */ }
        }
    }

    return {setPreset, setDucking, stop};
}

function createFocusTimer({onTick, onComplete} = {}) {
    let totalSec = 25 * 60;
    let remainingSec = totalSec;
    let label = '标准 25 分钟';
    let running = false;
    let handle = null;

    function snapshot() {
        return {running, remainingSec, totalSec, label};
    }

    function clearHandle() {
        if (handle == null) return;
        clearInterval(handle);
        handle = null;
    }

    function finishTick() {
        remainingSec -= 1;
        if (remainingSec > 0) {
            if (typeof onTick === 'function') onTick(snapshot());
            return;
        }
        remainingSec = 0;
        running = false;
        clearHandle();
        const frame = snapshot();
        if (typeof onTick === 'function') onTick(frame);
        if (typeof onComplete === 'function') onComplete(frame);
    }

    function start(minutes) {
        const demo = Number(minutes) === 1;
        totalSec = demo ? 60 : 25 * 60;
        label = demo ? '演示 1 分钟' : '标准 25 分钟';
        remainingSec = totalSec;
        running = true;
        clearHandle();
        handle = setInterval(finishTick, 1000);
        return snapshot();
    }

    function pause() {
        if (running) {
            running = false;
            clearHandle();
        }
        return snapshot();
    }

    function reset() {
        running = false;
        clearHandle();
        remainingSec = totalSec;
        return snapshot();
    }

    function resume() {
        if (!running && remainingSec > 0) {
            running = true;
            handle = setInterval(finishTick, 1000);
        }
        return snapshot();
    }

    return {start, pause, resume, reset, snapshot};
}

function computeBondLevel(input) {
    const src = input && typeof input === 'object' ? input : {};
    const xp = Math.round(
        finiteOrZero(src.daysTogether) * 10
        + finiteOrZero(src.interactions) * 1
        + finiteOrZero(src.memories) * 5
        + asRatio(src.postureRate) * 20
        + asRatio(src.affection) * 15
    );
    const band = bandFor(xp);
    return {
        level: band.level,
        title: band.title,
        xp,
        nextXp: band.nextXp,
        progressPct: progressPct(xp, band),
        nextTitle: band.nextTitle
    };
}

function readTemp(weather) {
    if (typeof weather === 'number') return weather;
    if (typeof weather === 'string' && weather.trim() !== '') return Number(weather);
    if (weather && typeof weather === 'object') {
        return Number(weather.temp != null ? weather.temp
            : weather.temperature != null ? weather.temperature
            : weather.celsius != null ? weather.celsius
            : weather.c);
    }
    return NaN;
}

function isCharging(value) {
    return value === true || value === 1 || value === '1' || value === 'true';
}

function isStudying(ctx) {
    if (ctx.focusing === true || ctx.studying === true || ctx.focus === true) return true;
    const scene = String(ctx.scene || ctx.mode || '').trim().toLowerCase();
    return scene === 'focus' || scene === 'study' || scene === 'pomodoro' || scene === 'learning'
        || ctx.scene === '专注' || ctx.scene === '专注学习';
}

function personaOf(slug) {
    const key = String(slug || '').trim().toLowerCase();
    if (!key) return '';
    if (key === 'crane' || key === '1' || key.includes('黄鹤') || key.includes('huanghe')) return 'crane';
    if (key === 'porpoise' || key === '2' || key.includes('江豚')) return 'porpoise';
    if (key === 'chime' || key === '3' || key.includes('编钟')) return 'chime';
    if (key === 'cat' || key === '0' || key.includes('萌猫')) return 'cat';
    return '';
}

function pleasureOf(pad) {
    if (typeof pad === 'number') return pad;
    if (Array.isArray(pad)) return Number(pad[0]);
    if (pad && typeof pad === 'object') {
        return Number(pad.p != null ? pad.p : pad.pleasure != null ? pad.pleasure : pad.valence);
    }
    return NaN;
}

function bondLines(title) {
    const name = Array.from(String(title || '')).slice(0, 4).join('');
    if (!name) return THOUGHTS.calm;
    const lines = [`${name}想再陪你一会儿~`, `和${name}一起慢慢长大~`];
    const safe = lines.filter(line => Array.from(line).length <= 18);
    return safe.length ? safe : THOUGHTS.calm;
}

function createThoughtCloudEngine({cooldownMs = DEFAULT_COOLDOWN_MS, displayMs = DEFAULT_DISPLAY_MS} = {}) {
    const waitMs = Math.max(0, Number(cooldownMs) || 0);
    const visibleMs = Math.max(0, Number(displayMs) || 0);
    const cursors = {};
    let lastAt = null;
    let lastText = '';

    function take(key, lines) {
        const list = lines || [];
        const n = list.length;
        if (!n) return '';
        const start = cursors[key] || 0;
        for (let i = 0; i < n; i++) {
            const line = list[(start + i) % n];
            if (line !== lastText && Array.from(line).length <= 18) {
                cursors[key] = (start + i + 1) % n;
                return line;
            }
        }
        return '';
    }

    function pick(ctx) {
        const battery = Number(ctx.battery);
        if (Number.isFinite(battery) && battery <= 25 && !isCharging(ctx.charging)) {
            return take('battery', THOUGHTS.battery);
        }
        const temp = readTemp(ctx.weather);
        if (Number.isFinite(temp) && temp <= 8) return take('cold', THOUGHTS.cold);
        if (Number.isFinite(temp) && temp >= 30) return take('hot', THOUGHTS.hot);
        if (isStudying(ctx)) return take('focus', THOUGHTS.focus);
        const persona = personaOf(ctx.personaSlug);
        if (persona && pleasureOf(ctx.pad) >= HIGH_JOY) return take(persona, THOUGHTS[persona]);
        return take('calm:' + String(ctx.bondTitle || ''), bondLines(ctx.bondTitle));
    }

    function maybeEmit(context, now) {
        const ctx = context && typeof context === 'object' ? context : {};
        const t = now == null ? Date.now() : Number(now);
        if (!Number.isFinite(t) || (lastAt != null && t - lastAt < waitMs)) {
            return {show: false, text: '', durationMs: visibleMs};
        }
        const text = pick(ctx);
        if (!text) return {show: false, text: '', durationMs: visibleMs};
        lastAt = t;
        lastText = text;
        return {show: true, text, durationMs: visibleMs};
    }

    return {maybeEmit};
}

const api = {
    createAmbientSoundscape,
    createFocusTimer,
    computeBondLevel,
    createThoughtCloudEngine
};

const root = typeof globalThis !== 'undefined' ? globalThis : this;
root.FocusCompanion = api;

if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
    module.exports.createAmbientSoundscape = createAmbientSoundscape;
    module.exports.createFocusTimer = createFocusTimer;
    module.exports.computeBondLevel = computeBondLevel;
    module.exports.createThoughtCloudEngine = createThoughtCloudEngine;
}

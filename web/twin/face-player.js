// 屏幕表情。只画 #twinDisplay，不驱动舵机。
// 烧录帧是 284×240、脸朝上的 JPEG（data/animN/0001.jpg–0040.jpg）。
// 固件把它们逆时针 90° 写进 240×284 控制器缓冲，再按玻璃安装方向看起来朝上：
// 缓冲左缘是人眼的上。开口在模型里 +Y 已经朝上，所以网格 UV 把这条边转到开口上方。
// 元素平时 hidden；无 WebGL 时直接看它，rotate(90deg) 让左缘转到上方。
// 时序跟 integrated.ino：40ms 一帧，切表情交叉淡化 500ms，单次播完后按权重待机循环。
// 帧地址是 /hardware/frames/animN/0001.jpg，不复制 JPEG 目录。

export const PANEL_W = 240;
export const PANEL_H = 284;
export const GLASS_W = 284;
export const GLASS_H = 240;
export const FRAME_MS = 40;
export const CROSSFADE_MS = 500;
export const FRAME_COUNT = 40;
export const SCALE_X = 1.2;
export const SCALE_Y = 1.1;
export const PREVIEW_ROTATION = 90;

// 顶点序：开口左下、右下、右上、左下、右上、左上。UV 把控制器缓冲转回人眼方向。
export const SCREEN_UVS = Object.freeze([1, 0, 1, 1, 0, 1, 1, 0, 0, 1, 0, 0]);

// 素材编号及待机权重来自固件 pickRandomAnim。
// 4 惊讶 / 6 哭泣 / 7 无语 / 8 犯困仍留在表里，供显式播放和旧版待机抽签。
// 温和待机只抽 1/2/3，避免没事突然大哭、惊讶或无语。
export const ANIMS = Object.freeze([
    {id: 1, name: 'idle1', weight: 15},
    {id: 2, name: 'idle2', weight: 30},
    {id: 3, name: 'idle3', weight: 15},
    {id: 4, name: 'surprise', weight: 5},
    {id: 5, name: 'happy', weight: 15},
    {id: 6, name: 'cry', weight: 5},
    {id: 7, name: 'speechless', weight: 5},
    {id: 8, name: 'boring', weight: 10}
]);

export const CALM_IDLE_IDS = Object.freeze([1, 2, 3]);

const SMILE_URL = '/static/expressions/smile.webp';

export function frameUrl(id, index, root = '/hardware/frames') {
    return `${root}/anim${id}/${String(index).padStart(4, '0')}.jpg`;
}

export function panelPoint(vx, vy, iw = GLASS_W, ih = GLASS_H) {
    return [(PANEL_W / ih) * vy, PANEL_H - (PANEL_H / iw) * vx];
}

export function pickWeighted(ids, weights, roll) {
    let total = 0;
    for (let i = 0; i < ids.length; i++) if (weights[i] > 0) total += weights[i];
    if (total <= 0) return 0;
    let cursor = 0;
    for (let i = 0; i < ids.length; i++) {
        if (weights[i] <= 0) continue;
        cursor += weights[i];
        if (roll < cursor) return ids[i];
    }
    return ids[ids.length - 1];
}

// calmIdle 为真时，待机抽签只保留眨眼 1/2/3。池子里没有这三帧时退回目录里的温和帧，
// 绝不把惊讶、哭泣、无语、犯困放回随机循环。
export function idleCandidates(pool = ANIMS, calmIdle = false) {
    const source = Array.isArray(pool) && pool.length ? pool : ANIMS;
    if (!calmIdle) return source;
    const calm = source.filter(item => CALM_IDLE_IDS.includes(item.id));
    if (calm.length) return calm;
    return ANIMS.filter(item => CALM_IDLE_IDS.includes(item.id));
}

export function pickIdleId(roll, options = {}) {
    const calm = options.calmIdleOnly === true || options.calmIdle === true;
    const pool = idleCandidates(options.pool || ANIMS, calm);
    return pickWeighted(pool.map(item => item.id), pool.map(item => item.weight), roll);
}

// frame 是刚画上的帧。单次片段结束时 expressionDone，随后固件会进入待机循环。
export function afterShown(state) {
    const frame = state.frame;
    const count = state.count;
    const anim = state.anim;
    if (frame < count) {
        return {kind: 'advance', wait: FRAME_MS, frame: frame + 1, anim, loop: state.loop, expressionDone: false};
    }
    const next = state.next;
    const same = next === anim;
    return {
        kind: same ? 'restart' : 'crossfade',
        wait: same ? FRAME_MS : CROSSFADE_MS,
        frame: same ? 1 : 2,
        anim: next,
        loop: true,
        expressionDone: state.loop === false
    };
}

// Same landscape coordinates, palette and meter envelope as usb_test.h.
const CALL_PALETTE = [[255, 92, 126], [255, 165, 100], [250, 223, 140],
    [93, 224, 187], [83, 182, 250], [167, 117, 255]];

function paintCallOverlay(ctx, level, now) {
    const glow = 17;
    const perimeter = 2 * (GLASS_W + GLASS_H);
    const span = perimeter / CALL_PALETTE.length;
    const drift = Math.floor(now / 9) % perimeter;
    function colorAt(position, white = 0) {
        const step = ((position + drift) % perimeter) / span;
        const segment = Math.floor(step);
        const index = segment % CALL_PALETTE.length;
        const first = CALL_PALETTE[index];
        const next = CALL_PALETTE[(index + 1) % CALL_PALETTE.length];
        return `rgb(${first.map((value, i) =>
            Math.round((value + (next[i] - value) * (step - segment)) * (1 - white) + 255 * white)).join(',')})`;
    }
    function edge(x1, y1, x2, y2, start, length, stripe) {
        const gradient = ctx.createLinearGradient(x1, y1, x2, y2);
        gradient.addColorStop(0, colorAt(start));
        for (let stop = span - ((start + drift) % span); stop < length; stop += span) {
            gradient.addColorStop(stop / length, colorAt(start + stop));
        }
        gradient.addColorStop(1, colorAt(start + length));
        ctx.fillStyle = gradient;
        for (let depth = 0; depth < glow; depth++) {
            ctx.globalAlpha = (depth < 6 ? 235 - 8 * depth : 175 * (glow - depth) / 11) / 256;
            stripe(depth);
        }
    }
    edge(0, 0, GLASS_W, 0, 0, GLASS_W, d => ctx.fillRect(0, d, GLASS_W, 1));
    edge(GLASS_W, 0, GLASS_W, GLASS_H, GLASS_W, GLASS_H,
        d => ctx.fillRect(GLASS_W - 1 - d, glow, 1, GLASS_H - 2 * glow));
    edge(GLASS_W, GLASS_H, 0, GLASS_H, GLASS_W + GLASS_H, GLASS_W,
        d => ctx.fillRect(0, GLASS_H - 1 - d, GLASS_W, 1));
    edge(0, GLASS_H, 0, 0, 2 * GLASS_W + GLASS_H, GLASS_H,
        d => ctx.fillRect(d, glow, 1, GLASS_H - 2 * glow));

    const bars = 15, pitch = 8, width = bars * pitch + 12, height = 27;
    const left = (GLASS_W - width) / 2, top = GLASS_H - height - glow - 5;
    ctx.globalAlpha = 212 / 256;
    ctx.fillStyle = '#0d111f';
    for (let row = 0; row < height; row++) {
        const inset = Math.max(0, 5 - Math.min(row, height - 1 - row));
        ctx.fillRect(left + inset, top + row, width - 2 * inset, 1);
    }
    ctx.globalAlpha = 1;
    for (let i = 0; i < bars; i++) {
        const x = left + 7 + i * pitch;
        const taper = 1 - .62 * Math.abs(i - 7) / 7;
        const motion = .69 + .31 * Math.sin((now % 1800) * .017 + i * 1.2);
        const size = Math.floor(3 + level * .18 * taper * motion);
        const y = top + Math.floor((height - size) / 2);
        ctx.fillStyle = colorAt(i * perimeter / bars, 100 / 256);
        ctx.fillRect(x + 1, y, 3, size);
        ctx.fillRect(x, y + 1, 5, size - 2);
    }
}

function paintFocusOverlay(ctx, seconds, border) {
    const left = (GLASS_W - 116) / 2, top = 21;
    if (border) {
        ctx.strokeStyle = '#77c6a8';
        ctx.lineWidth = 4;
        ctx.strokeRect(2, 2, GLASS_W - 4, GLASS_H - 4);
    }
    ctx.fillStyle = '#153b32';
    ctx.fillRect(left + 3, top, 110, 34);
    ctx.fillRect(left, top + 3, 116, 28);
    ctx.strokeStyle = '#b4f2d6';
    ctx.lineWidth = 2;
    const x = left + 13, y = top + 11;
    ctx.beginPath();
    ctx.moveTo(x + 9, y + 3);
    ctx.lineTo(x, y);
    ctx.lineTo(x, y + 11);
    ctx.lineTo(x + 9, y + 14);
    ctx.lineTo(x + 18, y + 11);
    ctx.lineTo(x + 18, y);
    ctx.lineTo(x + 9, y + 3);
    ctx.lineTo(x + 9, y + 14);
    ctx.stroke();
    ctx.fillStyle = '#b4f2d6';
    ctx.font = 'bold 21px monospace';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    const stamp = [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, '0')).join(':');
    ctx.fillText(stamp, left + 42, top + 18);
}

export function createFacePlayer(options = {}) {
    const onPaint = options.onPaint || (() => {});
    const canvas = takeCanvas(options.canvas);
    if (canvas.width !== PANEL_W || canvas.height !== PANEL_H) {
        canvas.width = PANEL_W;
        canvas.height = PANEL_H;
    }
    canvas.dataset.orientation = 'ccw90';
    canvas.style.transform = `rotate(${PREVIEW_ROTATION}deg)`;
    canvas.style.transformOrigin = 'center';
    const display = canvas.getContext('2d', {alpha: false}) || canvas.getContext('2d');
    if (!display) throw new Error('无法创建屏幕画布');
    let ctx = display;
    let cleanFrame, callLevel = -1, callTimer, focusSeconds = -1;
    const cache = new Map();
    const smile = new Image();
    smile.src = SMILE_URL;

    let token = 0;
    let available = ANIMS;
    let calmIdle = options.calmIdleOnly === true || options.calmIdle === true;
    let mode = 'smile';
    let waiter = null;
    let endFade = null;
    let hasPaint = false;
    let readyResolve = () => {};
    const ready = new Promise(resolve => { readyResolve = resolve; });

    function emit() {
        hasPaint = true;
        readyResolve();
        if (ctx === display) onPaint();
        else if (callLevel < 0) composeDisplay();
    }

    function enterVisual(target = ctx) {
        target.setTransform(0, -PANEL_H / GLASS_W, PANEL_W / GLASS_H, 0, 0, PANEL_H);
    }

    function composeDisplay() {
        display.drawImage(cleanFrame, 0, 0);
        if (mode !== 'solid' && (callLevel >= 0 || focusSeconds >= 0)) {
            enterVisual(display);
            if (focusSeconds >= 0) paintFocusOverlay(display, focusSeconds, callLevel < 0);
            if (callLevel >= 0) paintCallOverlay(display, callLevel, performance.now());
            display.setTransform(1, 0, 0, 1, 0, 0);
        }
        onPaint();
    }

    function updateComposition() {
        const active = callLevel >= 0 || focusSeconds >= 0;
        const wasActive = ctx !== display;
        if (active && !wasActive) {
            if (!cleanFrame) {
                cleanFrame = document.createElement('canvas');
                cleanFrame.width = PANEL_W;
                cleanFrame.height = PANEL_H;
            }
            ctx = cleanFrame.getContext('2d', {alpha: false});
            ctx.drawImage(canvas, 0, 0);
        } else if (!active && wasActive) {
            ctx = display;
        }
        if (active || wasActive) composeDisplay();
    }

    function setCallDisplay(level) {
        const active = level >= 0;
        const wasActive = callLevel >= 0;
        callLevel = active ? Math.min(100, level) : -1;
        if (active === wasActive) return;
        updateComposition();
        if (active) callTimer = setInterval(composeDisplay, FRAME_MS);
        else clearInterval(callTimer);
    }

    function setFocusDisplay(seconds) {
        focusSeconds = seconds;
        if (seconds >= 0 && mode === 'solid') reset();
        updateComposition();
    }

    function fill(color) {
        enterVisual();
        ctx.fillStyle = '#000000';
        ctx.fillStyle = color;
        ctx.fillRect(0, 0, GLASS_W, GLASS_H);
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        emit();
    }

    function drawZoomed(target, img) {
        target.setTransform(0, -PANEL_H / GLASS_W, PANEL_W / GLASS_H, 0, 0, PANEL_H);
        target.translate(GLASS_W / 2, GLASS_H / 2);
        target.scale(SCALE_X, SCALE_Y);
        target.translate(-GLASS_W / 2, -GLASS_H / 2);
        target.drawImage(img, 0, 0, GLASS_W, GLASS_H);
        target.setTransform(1, 0, 0, 1, 0, 0);
    }

    function paintSmile(my) {
        const draw = () => {
            if (my !== token) return;
            if (!smile.naturalWidth) {
                fill('#000000');
                return;
            }
            enterVisual();
            ctx.drawImage(smile, 0, 0, GLASS_W, GLASS_H);
            ctx.setTransform(1, 0, 0, 1, 0, 0);
            emit();
        };
        if (smile.complete) draw();
        else {
            smile.addEventListener('load', draw, {once: true});
            smile.addEventListener('error', () => { if (my === token) fill('#000000'); }, {once: true});
        }
    }

    function cancelAll() {
        token += 1;
        if (waiter) {
            clearTimeout(waiter.timer);
            const resolve = waiter.resolve;
            waiter = null;
            resolve(false);
        }
        if (endFade) endFade();
    }

    function wait(ms) {
        return new Promise(resolve => {
            waiter = {
                resolve,
                timer: setTimeout(() => {
                    waiter = null;
                    resolve(true);
                }, ms)
            };
        });
    }

    function pickFrom(pool) {
        const ids = pool.map(item => item.id);
        const weights = pool.map(item => item.weight);
        const total = weights.reduce((sum, weight) => sum + weight, 0);
        if (total <= 0) return 0;
        const roll = Math.floor((options.random || Math.random)() * total);
        return pickWeighted(ids, weights, roll);
    }

    function setCalmIdle(enabled) {
        calmIdle = enabled !== false;
        return calmIdle;
    }

    function pickIdle() {
        return pickFrom(idleCandidates(available, calmIdle));
    }

    function evictExcept(anim) {
        const keep = `/anim${anim}/`;
        for (const key of cache.keys()) if (!key.includes(keep)) cache.delete(key);
    }

    function loadFrame(anim, frame, my) {
        if (frame < 1 || frame > FRAME_COUNT) return Promise.resolve(null);
        const url = frameUrl(anim, frame);
        let img = cache.get(url);
        if (!img) {
            img = new Image();
            img.decoding = 'async';
            cache.set(url, img);
            img.src = url;
        }
        if (img.complete) {
            if (my !== token || !img.naturalWidth) {
                if (img.complete && !img.naturalWidth) cache.delete(url);
                return Promise.resolve(null);
            }
            return Promise.resolve(img);
        }
        return new Promise(resolve => {
            const done = () => {
                if (my !== token || !img.naturalWidth) {
                    if (!img.naturalWidth) cache.delete(url);
                    resolve(null);
                    return;
                }
                resolve(img);
            };
            img.addEventListener('load', done, {once: true});
            img.addEventListener('error', () => {
                cache.delete(url);
                resolve(null);
            }, {once: true});
        });
    }

    function prefetch(anim, frame) {
        if (frame >= 1 && frame <= FRAME_COUNT) loadFrame(anim, frame, token);
    }

    function fadeTo(next, my) {
        const old = document.createElement('canvas');
        old.width = PANEL_W;
        old.height = PANEL_H;
        old.getContext('2d').drawImage(callLevel >= 0 ? cleanFrame : canvas, 0, 0);
        const start = performance.now();
        return new Promise(resolve => {
            let done = false;
            const finish = ok => {
                if (done) return;
                done = true;
                endFade = null;
                resolve(ok);
            };
            endFade = () => finish(false);
            const step = () => {
                if (done || my !== token) {
                    finish(false);
                    return;
                }
                const t = Math.min(1, (performance.now() - start) / CROSSFADE_MS);
                if (t > 0) {
                    ctx.setTransform(1, 0, 0, 1, 0, 0);
                    ctx.globalAlpha = 1;
                    ctx.drawImage(old, 0, 0);
                    ctx.globalAlpha = t;
                    ctx.drawImage(next, 0, 0);
                    ctx.globalAlpha = 1;
                    emit();
                }
                if (t >= 1) {
                    finish(true);
                    return;
                }
                wait(FRAME_MS).then(held => {
                    if (!held || done) finish(false);
                    else step();
                });
            };
            step();
        });
    }

    function scaled(img) {
        const copy = document.createElement('canvas');
        copy.width = PANEL_W;
        copy.height = PANEL_H;
        drawZoomed(copy.getContext('2d'), img);
        return copy;
    }

    async function run(startId, my, fadeFirst, settle, loopStart) {
        let anim = startId;
        let loop = loopStart === true;
        let fade = fadeFirst;
        let started = false;
        const markStarted = () => {
            if (started) return;
            started = true;
            settle({id: startId, done: true});
        };
        const cancelled = () => ({id: startId, done: false, reason: 'stopped'});
        const missing = () => {
            if (!hasPaint) fill('#000000');
            return {id: startId, done: false, reason: 'missing'};
        };
        while (my === token) {
            evictExcept(anim);
            prefetch(anim, fade ? 2 : 1);
            prefetch(anim, fade ? 3 : 2);
            let frame = 1;
            if (fade) {
                const first = await loadFrame(anim, 1, my);
                if (my !== token) return cancelled();
                if (!first) return missing();
                markStarted();
                const ok = await fadeTo(scaled(first), my);
                if (!ok || my !== token) return cancelled();
                if (!await wait(FRAME_MS) || my !== token) return cancelled();
                frame = 2;
                fade = false;
            }
            while (frame <= FRAME_COUNT && my === token) {
                const img = await loadFrame(anim, frame, my);
                if (my !== token) return cancelled();
                if (!img) return missing();
                drawZoomed(ctx, img);
                emit();
                markStarted();
                prefetch(anim, frame + 1);
                const plan = afterShown({
                    frame,
                    count: FRAME_COUNT,
                    loop,
                    anim,
                    next: frame === FRAME_COUNT ? pickIdle() : anim
                });
                if (plan.kind === 'crossfade') {
                    anim = plan.anim;
                    loop = true;
                    fade = true;
                    break;
                }
                if (!await wait(plan.wait) || my !== token) return cancelled();
                frame = plan.frame;
                anim = plan.anim;
                loop = plan.loop;
            }
        }
        return cancelled();
    }

    function play(id, availableIds) {
        const allow = availableIds == null ? null : new Set([].concat(availableIds).map(Number));
        const pool = allow ? ANIMS.filter(item => allow.has(item.id)) : ANIMS;
        const idleStart = id == null || id === '';
        const idlePool = idleCandidates(pool, calmIdle);
        const anim = idleStart ? pickFrom(idlePool) : Number(id);
        const permitted = idleStart ? idlePool : pool;
        if (!permitted.some(item => item.id === anim)) {
            return Promise.reject(new Error('表情资源不存在'));
        }
        available = pool;
        const fade = mode === 'anim' && !idleStart;
        cancelAll();
        const my = token;
        mode = 'anim';
        let settled = false;
        let resolveOut = () => {};
        let rejectOut = () => {};
        const promise = new Promise((resolve, reject) => {
            resolveOut = resolve;
            rejectOut = reject;
        });
        const finish = (value, failed) => {
            if (settled) return;
            settled = true;
            if (failed) rejectOut(value);
            else resolveOut(value);
        };
        run(anim, my, fade, value => finish(value, false), idleStart).then(value => {
            if (settled) return;
            if (value && value.reason === 'missing') finish(new Error('表情帧加载失败'), true);
            else finish(value || {id: anim, done: false, reason: 'stopped'}, false);
        }, () => finish(new Error('表情帧加载失败'), true));
        return promise;
    }

    function stop() {
        cancelAll();
        if (!hasPaint) fill('#000000');
        mode = 'frozen';
        return Promise.resolve();
    }

    function reset() {
        cancelAll();
        const my = token;
        mode = 'smile';
        paintSmile(my);
        return Promise.resolve();
    }

    function showColor(color) {
        cancelAll();
        mode = 'solid';
        fill(String(color == null ? '#000000' : color));
        return Promise.resolve();
    }

    function showText(text) {
        cancelAll();
        mode = 'solid';
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.font = '22px sans-serif';
        const lines = wrap(ctx, text == null ? '' : String(text), GLASS_W - 28).slice(0, 6);
        enterVisual();
        ctx.fillStyle = '#0a0e16';
        ctx.fillRect(0, 0, GLASS_W, GLASS_H);
        ctx.fillStyle = '#aadff0';
        ctx.font = '22px sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        const lineH = 28;
        const top = GLASS_H / 2 - (lines.length - 1) * lineH / 2;
        lines.forEach((line, index) => ctx.fillText(line, GLASS_W / 2, top + index * lineH));
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        emit();
        return Promise.resolve();
    }

    reset();

    return {
        canvas: () => canvas,
        ready: () => ready,
        play, stop, reset, showColor, showText, setCallDisplay, setFocusDisplay,
        setCalmIdle,
        calmIdle: () => calmIdle
    };
}

function takeCanvas(given) {
    if (given) return given;
    const found = document.getElementById('twinDisplay');
    if (found) return found;
    const created = document.createElement('canvas');
    created.id = 'twinDisplay';
    created.hidden = true;
    created.setAttribute('aria-hidden', 'true');
    (document.body || document.documentElement).appendChild(created);
    return created;
}

function wrap(ctx, text, max) {
    const lines = [];
    for (const part of String(text).split('\n')) {
        let line = '';
        for (const ch of part) {
            const next = line + ch;
            if (line && ctx.measureText(next).width > max) {
                lines.push(line);
                line = ch;
            } else {
                line = next;
            }
        }
        lines.push(line);
    }
    return lines.length ? lines : [''];
}

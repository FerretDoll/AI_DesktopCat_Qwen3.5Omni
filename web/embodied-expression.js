// 情绪与对话驱动的表情控制器。
// 普通切换至少驻留 minDwellMs，避免小猫在 4/6/7/8 之间频繁大跳。
// 只有 priority === 'urgent'（隐私拦截、护眼预警、限位拦截）可以立刻打断。
// 浏览器挂到 globalThis.ExpressionGovernor；Node 侧同时支持 ESM 具名导入和 CJS require。
'use strict';

const MIN_DWELL_MS = 3500;

const FACES = Object.freeze({
    idle1: 1,
    listen: 2,
    idle3: 3,
    surprise: 4,
    happy: 5,
    cry: 6,
    guard: 7,
    sleepy: 8
});

const URGENT_REASONS = Object.freeze(['privacy_guard', 'posture_alert', 'limit_block']);

// 进入阈值与用户规格一致。保持带是回差：离开中性区后，贴着边界来回抖不会立刻掉回去。
const ENTER = Object.freeze({
    cry: (p, a, d) => p <= -0.35 && d < 0,
    guard: (p, a, d) => p <= -0.25 && d >= 0.25,
    happy: (p, a, d) => p >= 0.42 && a >= 0.15,
    sleepy: (p, a, d) => a <= -0.25
});

const HOLD = Object.freeze({
    cry: (p, a, d) => p <= -0.22 && d < 0.08,
    guard: (p, a, d) => p <= -0.12 && d >= 0.12,
    happy: (p, a, d) => p >= 0.30 && a >= 0.05,
    sleepy: (p, a, d) => a <= -0.12
});

const ZONE_ORDER = Object.freeze(['cry', 'guard', 'happy', 'sleepy']);

const ZONE_FACE = Object.freeze({
    happy: FACES.happy,
    guard: FACES.guard,
    cry: FACES.cry,
    sleepy: FACES.sleepy
});

const DIALOGUE = Object.freeze({
    listening: {faceId: FACES.listen, priority: 'normal', reason: 'listening', phase: 'listening'},
    thinking: {faceId: FACES.listen, priority: 'normal', reason: 'thinking', phase: 'thinking'},
    speaking_happy: {faceId: FACES.happy, priority: 'normal', reason: 'speaking_happy', phase: 'speaking_happy'},
    speaking_calm: {faceId: FACES.idle1, priority: 'normal', reason: 'speaking_calm', phase: 'speaking_calm'},
    blocked: {faceId: FACES.guard, priority: 'urgent', reason: 'blocked', phase: 'blocked'},
    idle: {faceId: FACES.idle1, priority: 'normal', reason: 'idle', phase: 'idle'}
});

function clock(now) {
    if (now == null || now === '') return Date.now();
    const value = Number(now);
    return Number.isFinite(value) ? value : Date.now();
}

function readPad(pad) {
    const src = pad || {};
    const p = Number(src.p != null ? src.p : src.pleasure);
    const a = Number(src.a != null ? src.a : src.arousal);
    const d = Number(src.d != null ? src.d : src.dominance);
    return {
        p: Number.isFinite(p) ? p : 0,
        a: Number.isFinite(a) ? a : 0,
        d: Number.isFinite(d) ? d : 0
    };
}

function enteredZone(pad) {
    for (let i = 0; i < ZONE_ORDER.length; i++) {
        const zone = ZONE_ORDER[i];
        if (ENTER[zone](pad.p, pad.a, pad.d)) return zone;
    }
    return '';
}

function resolveZone(pad, latched) {
    const entered = enteredZone(pad);
    if (entered) return entered;
    if (latched && HOLD[latched] && HOLD[latched](pad.p, pad.a, pad.d)) return latched;
    return 'calm';
}

function createExpressionGovernor(options = {}) {
    const minDwellMs = options.minDwellMs == null ? MIN_DWELL_MS : Number(options.minDwellMs);
    let current = Number(options.faceId != null ? options.faceId : options.initialFace);
    if (!Number.isFinite(current)) current = FACES.idle1;
    let since = options.now == null ? 0 : clock(options.now);
    let phase = options.phase || 'idle';
    let latched = 'calm';

    function faceFor(zone) {
        if (ZONE_FACE[zone]) return ZONE_FACE[zone];
        if (phase === 'listening' || phase === 'thinking') return FACES.listen;
        return FACES.idle1;
    }

    function request(faceId, requestOptions = {}) {
        const opts = requestOptions || {};
        const priority = opts.priority || 'normal';
        const reason = opts.reason == null ? '' : String(opts.reason);
        const now = clock(opts.now);
        const next = Number(faceId);
        if (!Number.isFinite(next)) {
            return {changed: false, faceId: current, reason: 'invalid'};
        }
        if (next === current) {
            return {changed: false, faceId: current, reason: 'duplicate'};
        }
        if (priority !== 'urgent' && now - since < minDwellMs) {
            return {changed: false, faceId: current, reason: 'dwell'};
        }
        current = next;
        since = now;
        return {changed: true, faceId: current, reason: reason || 'request'};
    }

    function fromEmotion(pad, now) {
        const sample = readPad(pad);
        const zone = resolveZone(sample, latched);
        const result = request(faceFor(zone), {
            priority: 'normal',
            reason: zone,
            now
        });
        if (result.changed || result.reason === 'duplicate') latched = zone;
        return result;
    }

    function fromDialogue(phaseName, now) {
        const spec = DIALOGUE[phaseName] || DIALOGUE.idle;
        const result = request(spec.faceId, {
            priority: spec.priority,
            reason: spec.reason,
            now
        });
        if (result.changed || result.reason === 'duplicate') phase = spec.phase;
        return result;
    }

    function snapshot() {
        return {
            faceId: current,
            since,
            phase,
            zone: latched,
            minDwellMs
        };
    }

    return {
        request,
        fromEmotion,
        fromDialogue,
        face: () => current,
        snapshot,
        minDwellMs
    };
}

const api = {
    MIN_DWELL_MS,
    FACES,
    URGENT_REASONS,
    createExpressionGovernor
};

const root = typeof globalThis !== 'undefined' ? globalThis : this;
root.ExpressionGovernor = api;

if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
    module.exports.MIN_DWELL_MS = MIN_DWELL_MS;
    module.exports.FACES = FACES;
    module.exports.URGENT_REASONS = URGENT_REASONS;
    module.exports.createExpressionGovernor = createExpressionGovernor;
}

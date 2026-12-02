import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import test from 'node:test';
import {
    ANIMS, CALM_IDLE_IDS, createFacePlayer, idleCandidates, pickIdleId
} from '../web/twin/face-player.js';
import {
    FACES, MIN_DWELL_MS, URGENT_REASONS, createExpressionGovernor
} from '../web/embodied-expression.js';

const require = createRequire(import.meta.url);
const required = require('../web/embodied-expression.js');

function canvas() {
    return {
        width: 240,
        height: 284,
        dataset: {},
        style: {},
        getContext() {
            return {
                setTransform() {},
                fillRect() {},
                drawImage() {},
                scale() {},
                translate() {},
                measureText() { return {width: 1}; },
                fillText() {}
            };
        }
    };
}

test('模块同时挂到浏览器全局、ESM 具名导出和 CJS require', () => {
    assert.equal(MIN_DWELL_MS, 3500);
    assert.equal(required.MIN_DWELL_MS, 3500);
    assert.equal(typeof required.createExpressionGovernor, 'function');
    assert.equal(globalThis.ExpressionGovernor.createExpressionGovernor, createExpressionGovernor);
    assert.equal(globalThis.ExpressionGovernor, required);
    assert.deepEqual(URGENT_REASONS, ['privacy_guard', 'posture_alert', 'limit_block']);
    assert.equal(FACES.happy, 5);
    assert.equal(FACES.cry, 6);
    assert.equal(FACES.guard, 7);
    assert.equal(FACES.sleepy, 8);
});

test('普通切换至少驻留 3.5 秒，未到点保持当前脸', () => {
    const governor = createExpressionGovernor();
    assert.equal(governor.face(), 1);
    assert.equal(governor.minDwellMs, 3500);

    const same = governor.request(1, {now: 3000, reason: 'idle'});
    assert.deepEqual(same, {changed: false, faceId: 1, reason: 'duplicate'});

    const early = governor.request(5, {now: 1000, reason: 'happy'});
    assert.deepEqual(early, {changed: false, faceId: 1, reason: 'dwell'});
    const edge = governor.request(6, {now: 3499, priority: 'normal', reason: 'cry'});
    assert.deepEqual(edge, {changed: false, faceId: 1, reason: 'dwell'});

    const ready = governor.request(5, {now: 3500, reason: 'happy'});
    assert.deepEqual(ready, {changed: true, faceId: 5, reason: 'happy'});
    assert.equal(governor.face(), 5);

    const again = governor.request(8, {now: 6999, reason: 'sleepy'});
    assert.deepEqual(again, {changed: false, faceId: 5, reason: 'dwell'});
    const next = governor.request(8, {now: 7000, reason: 'sleepy'});
    assert.deepEqual(next, {changed: true, faceId: 8, reason: 'sleepy'});
});

test('同表情重复请求去重，且不把驻留计时重头计算', () => {
    const governor = createExpressionGovernor();
    assert.equal(governor.request(5, {now: 4000, reason: 'happy'}).changed, true);
    const dup = governor.request(5, {now: 5000, priority: 'urgent', reason: 'happy'});
    assert.deepEqual(dup, {changed: false, faceId: 5, reason: 'duplicate'});
    const follow = governor.request(8, {now: 7500, reason: 'sleepy'});
    assert.deepEqual(follow, {changed: true, faceId: 8, reason: 'sleepy'});
});

test('紧急事件可以立刻打断当前表情', () => {
    const governor = createExpressionGovernor();
    governor.request(5, {now: 4000, reason: 'happy'});

    const privacy = governor.request(7, {now: 4100, priority: 'urgent', reason: 'privacy_guard'});
    assert.deepEqual(privacy, {changed: true, faceId: 7, reason: 'privacy_guard'});

    const posture = governor.request(7, {now: 4200, priority: 'urgent', reason: 'posture_alert'});
    assert.deepEqual(posture, {changed: false, faceId: 7, reason: 'duplicate'});

    governor.request(5, {now: 8000, reason: 'happy'});
    const limit = governor.request(7, {now: 8100, priority: 'urgent', reason: 'limit_block'});
    assert.equal(limit.changed, true);
    assert.equal(limit.faceId, 7);
    assert.equal(limit.reason, 'limit_block');
    assert.equal(governor.snapshot().faceId, 7);
});

test('温和 PAD 不乱跳，高愉悦、低激活和隐私守护按阈值进脸', () => {
    function once(pad, now = 4000) {
        return createExpressionGovernor().fromEmotion(pad, now);
    }

    const mild = [
        {p: 0, a: 0, d: 0},
        {p: 0.41, a: 0.9, d: 0},
        {p: 0.5, a: 0.14, d: 0},
        {p: -0.24, a: 0, d: 0.9},
        {p: -0.9, a: 0, d: 0.24},
        {p: -0.34, a: 0, d: -0.2},
        {p: -0.35, a: 0, d: 0},
        {p: 0.2, a: -0.24, d: 0.1}
    ];
    for (const pad of mild) {
        const result = once(pad);
        assert.equal(result.faceId, 1, JSON.stringify(pad));
        assert.equal(result.changed, false);
        assert.notEqual(result.faceId, 4);
        assert.notEqual(result.faceId, 6);
        assert.notEqual(result.faceId, 7);
        assert.notEqual(result.faceId, 8);
    }

    const happy = once({p: 0.42, a: 0.15, d: 0});
    assert.deepEqual(happy, {changed: true, faceId: 5, reason: 'happy'});
    const sleepy = once({p: 0.1, a: -0.25, d: 0});
    assert.deepEqual(sleepy, {changed: true, faceId: 8, reason: 'sleepy'});
    const guard = once({p: -0.25, a: 0.2, d: 0.25});
    assert.deepEqual(guard, {changed: true, faceId: 7, reason: 'guard'});
    const cry = once({p: -0.35, a: 0, d: -0.01});
    assert.deepEqual(cry, {changed: true, faceId: 6, reason: 'cry'});

    for (let p = -1; p <= 1; p += 0.25) {
        for (let a = -1; a <= 1; a += 0.25) {
            for (let d = -1; d <= 1; d += 0.25) {
                const face = once({p, a, d}).faceId;
                assert.notEqual(face, 4);
                assert.ok([1, 5, 6, 7, 8].includes(face));
                if (p <= -0.35 && d < 0) assert.equal(face, 6);
                else if (p <= -0.25 && d >= 0.25) assert.equal(face, 7);
                else if (p >= 0.42 && a >= 0.15) assert.equal(face, 5);
                else if (a <= -0.25) assert.equal(face, 8);
                else assert.equal(face, 1);
            }
        }
    }
});

test('PAD 迟滞把边界抖动留在原表情，驻留时间内也不连跳', () => {
    const governor = createExpressionGovernor();
    for (let i = 0; i < 6; i++) {
        const pad = i % 2 === 0 ? {p: 0.41, a: 0.2, d: 0} : {p: 0.3, a: 0.16, d: 0};
        const result = governor.fromEmotion(pad, 4000 + i * 4000);
        assert.equal(result.faceId, 1);
        assert.equal(result.changed, false);
    }

    const entered = governor.fromEmotion({p: 0.5, a: 0.4, d: 0.1}, 40000);
    assert.equal(entered.faceId, 5);
    assert.equal(entered.changed, true);

    const held = governor.fromEmotion({p: 0.3, a: 0.05, d: 0}, 45000);
    assert.deepEqual(held, {changed: false, faceId: 5, reason: 'duplicate'});
    const released = governor.fromEmotion({p: 0.29, a: 0.05, d: 0}, 50000);
    assert.deepEqual(released, {changed: true, faceId: 1, reason: 'calm'});

    const dozed = governor.fromEmotion({p: 0, a: -0.4, d: 0}, 52000);
    assert.equal(dozed.changed, false);
    assert.equal(governor.face(), 1);
    const dozedLater = governor.fromEmotion({p: 0, a: -0.3, d: 0}, 53500);
    assert.equal(dozedLater.faceId, 8);
    const stillDozing = governor.fromEmotion({p: 0, a: -0.12, d: 0}, 63000);
    assert.equal(stillDozing.faceId, 8);
    assert.equal(stillDozing.changed, false);
    const awake = governor.fromEmotion({p: 0, a: -0.11, d: 0}, 68000);
    assert.equal(awake.faceId, 1);

    const guarded = governor.fromEmotion({p: -0.4, a: 0.2, d: 0.6}, 72000);
    assert.equal(guarded.faceId, 7);
    const guardHold = governor.fromEmotion({p: -0.12, a: 0, d: 0.12}, 77000);
    assert.equal(guardHold.faceId, 7);
    assert.equal(guardHold.changed, false);
    const guardExit = governor.fromEmotion({p: -0.11, a: 0, d: 0.12}, 82000);
    assert.equal(guardExit.faceId, 1);

    const upset = governor.fromEmotion({p: -0.5, a: -0.4, d: -0.2}, 86000);
    assert.equal(upset.faceId, 6);
    const cryHold = governor.fromEmotion({p: -0.22, a: 0, d: 0.07}, 91000);
    assert.equal(cryHold.faceId, 6);
    const cryExit = governor.fromEmotion({p: -0.21, a: 0, d: 0}, 96000);
    assert.equal(cryExit.faceId, 1);
});

test('对话阶段驱动倾听、开心播报、温和播报、严肃打断和回落', () => {
    const governor = createExpressionGovernor();
    const tooSoon = governor.fromDialogue('listening', 1000);
    assert.deepEqual(tooSoon, {changed: false, faceId: 1, reason: 'dwell'});

    const listening = governor.fromDialogue('listening', 3500);
    assert.deepEqual(listening, {changed: true, faceId: 2, reason: 'listening'});
    const thinking = governor.fromDialogue('thinking', 4000);
    assert.deepEqual(thinking, {changed: false, faceId: 2, reason: 'duplicate'});
    assert.equal(governor.snapshot().phase, 'thinking');

    const mild = governor.fromEmotion({p: 0.1, a: 0.05, d: 0}, 8000);
    assert.deepEqual(mild, {changed: false, faceId: 2, reason: 'duplicate'});

    const speaking = governor.fromDialogue('speaking_happy', 9000);
    assert.deepEqual(speaking, {changed: true, faceId: 5, reason: 'speaking_happy'});
    const calm = governor.fromDialogue('speaking_calm', 13000);
    assert.deepEqual(calm, {changed: true, faceId: 1, reason: 'speaking_calm'});

    const blocked = governor.fromDialogue('blocked', 13100);
    assert.deepEqual(blocked, {changed: true, faceId: 7, reason: 'blocked'});
    const idleEarly = governor.fromDialogue('idle', 14000);
    assert.deepEqual(idleEarly, {changed: false, faceId: 7, reason: 'dwell'});
    const idle = governor.fromDialogue('idle', 16600);
    assert.deepEqual(idle, {changed: true, faceId: 1, reason: 'idle'});
    assert.equal(governor.snapshot().phase, 'idle');
});

test('倾听时的高愉悦仍切到开心，而不是停在眨眼', () => {
    const governor = createExpressionGovernor();
    governor.fromDialogue('listening', 4000);
    const happy = governor.fromEmotion({p: 0.6, a: 0.4, d: 0}, 8000);
    assert.equal(happy.faceId, 5);
    assert.equal(happy.changed, true);
    const back = governor.fromEmotion({p: 0, a: 0, d: 0}, 12000);
    assert.equal(back.faceId, 2);
    assert.equal(back.reason, 'calm');
});

test('face-player 默认待机仍含惊讶哭泣，calmIdle 只在 1/2/3 轻切换', () => {
    assert.deepEqual(CALM_IDLE_IDS, [1, 2, 3]);
    assert.deepEqual(idleCandidates(ANIMS, false).map(item => item.id), [1, 2, 3, 4, 5, 6, 7, 8]);
    assert.deepEqual(idleCandidates(ANIMS, true).map(item => item.id), [1, 2, 3]);
    assert.deepEqual(
        idleCandidates(ANIMS.filter(item => item.id >= 6), true).map(item => item.id),
        [1, 2, 3]
    );

    assert.equal(pickIdleId(60, {}), 4);
    assert.equal(pickIdleId(80, {calmIdle: false}), 6);
    assert.equal(pickIdleId(85, {}), 7);
    assert.equal(pickIdleId(90, {calmIdleOnly: false}), 8);

    const seen = new Set();
    for (let roll = 0; roll < 60; roll++) {
        const id = pickIdleId(roll, {calmIdleOnly: true});
        seen.add(id);
        assert.ok(id === 1 || id === 2 || id === 3);
    }
    assert.deepEqual([...seen].sort(), [1, 2, 3]);
    assert.equal(pickIdleId(0, {calmIdle: true}), 1);
    assert.equal(pickIdleId(15, {calmIdleOnly: true}), 2);
    assert.equal(pickIdleId(45, {calmIdle: true}), 3);
    assert.equal(pickIdleId(59, {calmIdleOnly: true}), 3);

    const ImageBackup = globalThis.Image;
    globalThis.Image = class {
        constructor() {
            this.complete = true;
            this.naturalWidth = 0;
        }
        set src(_value) {}
        addEventListener() {}
    };
    try {
        const legacy = createFacePlayer({canvas: canvas(), random: () => 0.99});
        assert.equal(legacy.calmIdle(), false);
        assert.equal(typeof legacy.setCalmIdle, 'function');
        assert.equal(legacy.setCalmIdle(true), true);
        assert.equal(legacy.calmIdle(), true);
        assert.equal(legacy.setCalmIdle(false), false);
        assert.equal(legacy.calmIdle(), false);

        const calm = createFacePlayer({canvas: canvas(), calmIdleOnly: true});
        assert.equal(calm.calmIdle(), true);
        const alias = createFacePlayer({canvas: canvas(), calmIdle: true});
        assert.equal(alias.calmIdle(), true);
    } finally {
        globalThis.Image = ImageBackup;
    }
});

'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const FM = require('../web/twin/firmware-motion.js');

const root = path.resolve(__dirname, '..');
const inoPath = path.join(root, 'upload_facial_expression/integrated/integrated.ino');
const usbPath = path.join(root, 'upload_facial_expression/integrated/usb_test.h');
const ino = fs.readFileSync(inoPath, 'utf8');
const usb = fs.readFileSync(usbPath, 'utf8');

function sliceBetween(src, start, end) {
    const from = src.indexOf(start);
    const to = src.indexOf(end, from + start.length);
    assert.ok(from !== -1 && to > from, start);
    return src.slice(from, to);
}

function constexprInt(name) {
    const matched = ino.match(new RegExp('constexpr (?:int|uint8_t|uint16_t|uint32_t) ' + name + ' = (\\d+)'));
    assert.ok(matched, name);
    return Number(matched[1]);
}

function weightsIn(signature) {
    const body = sliceBetween(ino, signature, '\n}');
    const matched = body.match(/const int weights\[\] = \{([^}]+)\}/);
    assert.ok(matched, signature);
    return matched[1].split(',').map(function (part) { return Number(part.trim()); });
}

function lround(value) {
    const x = Math.fround(value);
    if (x >= 0) return Math.floor(x + 0.5);
    return Math.ceil(x - 0.5);
}

function smootherstep(progress) {
    const t = Math.fround(Math.max(0, Math.min(1, progress)));
    const inner = Math.fround(Math.fround(t * Math.fround(Math.fround(t * Math.fround(6)) - Math.fround(15))) + Math.fround(10));
    return Math.fround(Math.fround(Math.fround(t * t) * t) * inner);
}

function interpInt(start, end, progress) {
    const product = Math.fround(Math.fround(end - start) * progress);
    return lround(Math.fround(Math.fround(start) + product));
}

function oracleTimeline(start, frames) {
    let cursor = {yaw: start.yaw, pitch: start.pitch, ear: start.ear};
    let offset = 0;
    const events = [];
    frames.forEach(function (frame) {
        const motionMs = Math.max(110, Math.min(3000, Math.trunc((frame.queuedMs * 8) / 5)));
        let span = Math.abs(frame.yaw - cursor.yaw);
        span = Math.max(span, Math.abs(frame.pitch - cursor.pitch) * 2);
        span = Math.max(span, Math.trunc(Math.abs(frame.ear - cursor.ear) / 2));
        let steps = 4 + Math.trunc(span / 7) + Math.trunc(motionMs / 260);
        steps = Math.max(4, Math.min(11, steps));
        let stepDelay = Math.trunc(motionMs / steps);
        if (stepDelay < 20) stepDelay = 20;
        let local = 0;
        for (let i = 1; i <= steps; i++) {
            const eased = smootherstep(Math.fround(Math.fround(i) / Math.fround(steps)));
            events.push({
                t: offset + local,
                yaw: interpInt(cursor.yaw, frame.yaw, eased),
                pitch: interpInt(cursor.pitch, frame.pitch, eased),
                ear: interpInt(cursor.ear, frame.ear, eased)
            });
            local += stepDelay;
        }
        events.push({t: offset + local, yaw: frame.yaw, pitch: frame.pitch, ear: frame.ear});
        offset += local;
        cursor = {yaw: frame.yaw, pitch: frame.pitch, ear: frame.ear};
    });
    const visible = [];
    events.forEach(function (event) {
        if (visible.length && visible[visible.length - 1].t === event.t) visible[visible.length - 1] = event;
        else visible.push(event);
    });
    return {events: visible, duration: offset};
}

function channels(yaw, pitch, ear) {
    return [ear, 180 - ear, yaw, pitch];
}

function visibleAt(events, time) {
    let chosen = null;
    events.forEach(function (event) {
        if (event.t <= time) chosen = event;
    });
    return chosen;
}

test('执行位置：USB 测试模式不跑姿态任务，停止保持当前角', function () {
    const setup = sliceBetween(ino, 'void setup()', 'void loop()');
    const usbIf = setup.indexOf('#if USB_TEST_MODE');
    const driver = setup.indexOf('taskCatPoseDriver');
    assert.ok(usbIf !== -1 && usbIf < driver);
    assert.match(setup.slice(usbIf, driver), /return;/);
    const stop = usb.slice(usb.indexOf('cmd == "STOP"'), usb.indexOf('cmd == "CENTER"'));
    assert.match(stop, /Hold current servo/);
    assert.doesNotMatch(stop, /queueBuiltinAction|centerCatPose|writeServoLogical/);
    assert.equal(FM.source.usbTestModeRunsDriver, false);
    assert.equal(FM.source.actionChangesExpression, false);
});

test('配方、限位、待机权重和表情编号跟固件源码一致', function () {
    assert.equal(constexprInt('HEAD_YAW_MIN'), FM.limits.yaw[0]);
    assert.equal(constexprInt('HEAD_YAW_MAX'), FM.limits.yaw[1]);
    assert.equal(constexprInt('HEAD_PITCH_MIN'), FM.limits.pitch[0]);
    assert.equal(constexprInt('HEAD_PITCH_MAX'), FM.limits.pitch[1]);
    assert.match(ino, /constexpr int EAR_LOGICAL_MIN = HEAD_YAW_MIN;/);
    assert.match(ino, /constexpr int EAR_LOGICAL_MAX = HEAD_YAW_MAX;/);
    assert.equal(FM.limits.ear[0], constexprInt('HEAD_YAW_MIN'));
    assert.equal(FM.limits.ear[1], constexprInt('HEAD_YAW_MAX'));
    assert.equal(constexprInt('SERVO_DURATION_SCALE_NUM'), 8);
    assert.equal(constexprInt('SERVO_DURATION_SCALE_DEN'), 5);
    assert.equal(constexprInt('SERVO_MIN_MOVE_MS'), 110);
    assert.equal(constexprInt('IDLE_ACTION_START_DELAY_MS'), FM.idleTiming.startDelay);
    assert.equal(constexprInt('IDLE_STATIC_MIN_MS'), FM.idleTiming.staticMin);
    assert.equal(constexprInt('IDLE_STATIC_MAX_MS'), FM.idleTiming.staticMax);
    assert.equal(constexprInt('IDLE_ACTION_GAP_MIN_MS'), FM.idleTiming.gapMin);
    assert.equal(constexprInt('IDLE_ACTION_GAP_MAX_MS'), FM.idleTiming.gapMax);
    assert.equal(constexprInt('CATPOSE_QUEUE_SIZE'), 16);
    assert.match(ino, /constexpr bool EAR_MIRROR_LEFT = false;/);
    assert.match(ino, /constexpr bool EAR_MIRROR_RIGHT = true;/);
    assert.match(ino, /constexpr bool SERVO_INVERT\[SERVO_COUNT\] = \{false, false, true, false\}/);
    assert.match(ino, /duration \*= 2;/);
    assert.match(ino, /0\.68f/);
    assert.match(ino, /0\.60f/);
    assert.match(sliceBetween(ino, 'void scheduleIdleActionIfNeeded', 'void applyExpressionPreset'), /random\(100\) < 60/);

    const names = [...ino.matchAll(/\{"([^"]+)", (true|false)\}/g)].map(function (item) {
        return [item[1], item[2] === 'true'];
    });
    assert.deepEqual(names, FM.actions().map(function (action) { return [action.name, action.idle]; }));

    const body = sliceBetween(ino, 'uint32_t queueBuiltinAction', 'int emotionToBuiltinActionId');
    const parsed = {};
    for (const item of body.matchAll(/case\s+(\d+):([\s\S]*?)break;/g)) {
        parsed[Number(item[1])] = [...item[2].matchAll(/addPose\((.*)\)\s*;/g)].map(function (pose) {
            return pose[1].replace(/\s+/g, ' ').trim();
        });
    }
    for (let id = 1; id <= 20; id++) {
        assert.deepEqual(parsed[id], FM.recipes[id].map(function (line) { return line.replace(/\s+/g, ' ').trim(); }));
        assert.ok(parsed[id].length <= 16);
    }

    const idleBody = sliceBetween(ino, 'uint8_t chooseIdleActionId', 'void scheduleIdleActionIfNeeded');
    const weights = [...idleBody.match(/kWeightedIdleActionIds\[\] = \{([\s\S]*?)\}/)[1].matchAll(/\d+/g)].map(Number);
    assert.deepEqual(weights, FM.idleWeights);

    assert.equal(constexprInt('MAX_ANIMS'), FM.expressions().length);
    assert.deepEqual(FM.expressions().map(function (item) { return item.name; }),
        ['idle1', 'idle2', 'idle3', 'surprise', 'happy', 'cry', 'speechless', 'boring']);
    assert.deepEqual(weightsIn('int pickIdleLikeAnim'), [15, 30, 15]);
    const expressionBody = sliceBetween(ino, 'int expressionToAnim', 'void startExpressionAnimation');
    const animationIds = [...expressionBody.matchAll(/return isAnimAvailable\((\d+)\) \? \1 : pickIdleLikeAnim\(\);/g)]
        .map(item => Number(item[1]));
    assert.deepEqual(animationIds, [4, 5, 6, 7, 8]);

    const markers = [
        'key == "happy" || key == "excited" || key == "love"',
        'key == "surprised" || key == "surprise") return 8',
        'key == "sleepy" || key == "boring"',
        'key == "speechless") return 10'
    ];
    let cursor = -1;
    const emotionFn = sliceBetween(ino, 'int emotionToBuiltinActionId', 'String ipToString');
    markers.forEach(function (marker) {
        const at = emotionFn.indexOf(marker);
        assert.ok(at > cursor, marker);
        cursor = at;
    });
    for (let id = 1; id <= 8; id++) {
        const dir = path.join(root, 'upload_facial_expression/data', 'anim' + id);
        assert.ok(fs.readdirSync(dir).some(function (name) { return name.endsWith('.jpg'); }), dir);
    }
});

test('标称轨迹使用配方中心，并套用限位、镜像和 8/5 插值', function () {
    FM.reset();
    assert.deepEqual(FM.at(0).angles, [90, 90, 90, 90]);
    const home = FM.plan(1, {side: 1});
    assert.equal(home.side, 1);
    assert.equal(home.frames[0].yaw, 100);
    assert.equal(home.frames[0].pitch, 84);
    assert.equal(home.frames[0].ear, 50);
    assert.equal(FM.plan(1, {side: -1}).frames[0].yaw, 80);
    assert.equal(FM.plan(1).frames[1].ear, 50);
    assert.equal(FM.plan(5).frames[1].ear, 130);
    assert.equal(FM.plan(4).frames[1].pitch, 96);
    assert.equal(FM.plan(8).frames[0].queuedMs, 260);
    assert.equal(FM.plan(11).queuedMs, 3240);

    const scaled = Math.fround((74 - 90) * Math.fround(0.68));
    const yaw12 = 90 + (scaled >= 0 ? Math.floor(scaled + 0.5) : Math.ceil(scaled - 0.5));
    assert.equal(FM.plan(12).frames[0].yaw, Math.max(50, Math.min(130, yaw12)));
    const left = FM.plan(12);
    const right = FM.plan(13);
    for (let i = 0; i < 3; i++) {
        assert.equal(left.frames[i].yaw + right.frames[i].yaw, 180);
        assert.equal(left.frames[i].pitch, right.frames[i].pitch);
        assert.equal(left.frames[i].ear, right.frames[i].ear);
    }

    FM.actions().forEach(function (action) {
        [1, -1].forEach(function (side) {
            FM.reset();
            const planned = FM.plan(action.id, {side: side});
            planned.frames.forEach(function (frame, index) {
                const timing = FM.recipes[action.id][index].match(/, (\d+), (\d+)$/);
                assert.equal(frame.queuedMs, Math.max(120, Math.min(3000, Number(timing[1]) * 2)));
                assert.equal(frame.motionMs, Math.max(110, Math.min(3000, Math.trunc((frame.queuedMs * 8) / 5))));
                assert.ok(frame.yaw >= 50 && frame.yaw <= 130);
                assert.ok(frame.pitch >= 70 && frame.pitch <= 96);
                assert.ok(frame.ear >= 50 && frame.ear <= 130);
            });
            const oracle = oracleTimeline({yaw: 90, pitch: 90, ear: 90}, planned.frames);
            assert.equal(planned.duration, oracle.duration);
            assert.equal(planned.events.length, oracle.events.length);
            planned.events.forEach(function (event, index) {
                const expect = oracle.events[index];
                assert.equal(event.t, expect.t);
                assert.deepEqual(event.angles, channels(expect.yaw, expect.pitch, expect.ear));
            });
            const last = planned.frames[planned.frames.length - 1];
            assert.ok(last.yaw !== 90 || last.pitch !== 90 || last.ear !== 90);
        });
    });
    assert.equal(FM.plan(1).frames[2].yaw, 102);
    assert.equal(FM.plan(1).frames[2].pitch, 85);
    assert.equal(FM.plan(1).frames[2].ear, 52);
});

test('固定 20ms 步长连续采样，停止保持，新动作从当前角覆盖', function () {
    FM.actions().forEach(function (action) {
        FM.reset();
        const planned = FM.plan(action.id);
        const started = FM.play(action.id);
        assert.equal(started.ok, true);
        assert.equal(started.playing, true);
        assert.equal(started.expression, null);
        assert.equal(started.actionId, action.id);
        let cursor = 0;
        let previous = started.angles.slice();
        while (cursor < planned.duration) {
            const sample = FM.tick(20);
            cursor += 20;
            const looked = FM.at(cursor);
            assert.deepEqual(sample.angles, looked.angles);
            assert.equal(sample.playing, cursor < planned.duration);
            assert.ok(sample.angles.every(function (angle, index) {
                return Number.isInteger(angle) && angle >= FM.limits[FM.channels[index]][0] && angle <= FM.limits[FM.channels[index]][1];
            }));
            assert.equal(sample.angles[0], sample.ear);
            assert.equal(sample.angles[1], 180 - sample.ear);
            const shown = visibleAt(planned.events, cursor);
            assert.deepEqual(sample.angles, shown.angles);
            previous = sample.angles;
        }
        assert.equal(previous.length, 4);
        const done = FM.at(planned.duration + 20);
        assert.equal(done.playing, false);
        assert.deepEqual(done.angles, planned.events[planned.events.length - 1].angles);
    });

    FM.reset();
    const motion = FM.plan(8);
    FM.play(8);
    const mid = FM.at(200).angles.slice();
    assert.notDeepEqual(mid, motion.events[motion.events.length - 1].angles);
    FM.stop(200);
    assert.deepEqual(FM.at(5000).angles, mid);
    assert.equal(FM.at(5000).playing, false);
    assert.equal(FM.tick(400).playing, false);
    assert.deepEqual(FM.tick(0).angles, mid);
    assert.notDeepEqual(mid, [90, 90, 90, 90]);

    FM.reset();
    const fromHome = FM.plan(1).events[0].angles.slice();
    FM.play(8);
    FM.play(1, {at: 0});
    assert.notDeepEqual(FM.at(0).angles, fromHome);

    FM.reset();
    const endYaw = FM.plan(12).frames[2].yaw;
    FM.play(12);
    const follow = FM.plan(2, {at: FM.at(0).duration, side: 1});
    assert.equal(follow.frames[0].yaw, Math.max(50, Math.min(130, endYaw + 6)));
});

test('表情只跟 EXPR 走，和动作编号不是同一张表', function () {
    FM.reset();
    const happy = FM.playEmotion('happy');
    assert.equal(happy.actionId, 1);
    assert.equal(happy.expression, 5);
    assert.equal(happy.expressionName, 'happy');
    assert.equal(happy.via, 'emotion');
    FM.play(11);
    assert.equal(FM.at(0).expression, 5);
    assert.equal(FM.at(0).actionId, 11);

    FM.reset();
    const fear = FM.playEmotion('fear');
    assert.equal(fear.actionId, 5);
    assert.equal(fear.expression, 6);
    FM.reset();
    const sad = FM.playEmotion('sad');
    assert.equal(sad.actionId, 2);
    assert.equal(sad.expression, 6);
    assert.notEqual(FM.plan(5).frames[0].ear, FM.plan(2).frames[0].ear);

    FM.reset();
    assert.equal(FM.playEmotion('sleepy').expression, 8);
    assert.equal(FM.playEmotion('confused').actionId, 6);
    assert.equal(FM.at(0).expression, 7);
    FM.reset();
    const thinking = FM.playEmotion('thinking');
    assert.equal(thinking.actionId, 6);
    assert.equal(thinking.expression, null);
    assert.deepEqual(thinking.expressionChoices, [
        {id: 1, weight: 15},
        {id: 2, weight: 30},
        {id: 3, weight: 15},
        {id: 8, weight: 10}
    ]);
    FM.reset();
    const listening = FM.playEmotion('listening');
    assert.equal(listening.actionId, 7);
    assert.equal(listening.expression, null);
    assert.equal(listening.expressionChoices.length, 4);

    FM.reset();
    const neutral = FM.playEmotion('neutral');
    assert.equal(neutral.actionId, null);
    assert.equal(neutral.via, 'center');
    assert.equal(neutral.queuedMs, 180);
    assert.notEqual(neutral.duration, 180);
    const centerOracle = oracleTimeline({yaw: 90, pitch: 90, ear: 90}, [{yaw: 90, pitch: 90, ear: 90, queuedMs: 180}]);
    assert.equal(neutral.duration, centerOracle.duration);
    assert.deepEqual(FM.at(neutral.duration).angles, [90, 90, 90, 90]);

    const seeded = FM.playEmotion('thinking', {seed: 2});
    assert.ok([1, 2, 3, 8].includes(seeded.expression));
    FM.reset();
    const again = FM.playEmotion('thinking', {seed: 2});
    assert.equal(again.expression, seeded.expression);
    assert.deepEqual(again.angles, seeded.angles);
});

test('待机调度：4500ms 后才掷骰，静止不改表情，命中才播 11-20', function () {
    const calls = [];
    function random(min, max) {
        calls.push([min, max]);
        if (max === undefined) {
            if (min === 100) return calls.filter(function (item) { return item[0] === 100; }).length === 1 ? 0 : 99;
            if (min === FM.idleWeights.length) return 0;
            if (min === 2) return 1;
            return 0;
        }
        if (min < 0 && max > 0) return 0;
        return min;
    }
    FM.reset();
    FM.playEmotion('happy');
    FM.stop(0);
    assert.equal(FM.at(0).expression, 5);
    const breathe = FM.plan(11);
    FM.setAutoIdle(true, {random: random});
    for (let i = 0; i < 224; i++) FM.tick(20);
    assert.equal(calls.length, 0);
    assert.equal(FM.tick(20).clock, 4500);
    assert.equal(FM.at().playing, false);
    assert.deepEqual(calls.slice(0, 2), [[100, undefined], [1600, 3201]]);

    let started = null;
    for (let i = 0; i < 80; i++) {
        const sample = FM.tick(20);
        if (sample.playing) {
            started = sample;
            break;
        }
    }
    assert.equal(started.clock, 6100);
    assert.equal(started.actionId, 11);
    assert.equal(started.via, 'idle');
    assert.equal(started.idle, true);
    assert.equal(started.expression, 5);
    assert.deepEqual(started.angles, breathe.events[0].angles);
    assert.deepEqual(calls.slice(2, 5), [[100, undefined], [FM.idleWeights.length, undefined], [2, undefined]]);

    FM.reset();
    FM.setAutoIdle(true, {seed: 1});
    for (let i = 0; i < 50; i++) FM.tick(20);
    const ignored = FM.play(99);
    assert.equal(ignored.ok, false);
    assert.equal(ignored.playing, false);
    let early = false;
    for (let i = 0; i < 175; i++) {
        if (FM.tick(20).playing) early = true;
    }
    assert.equal(early, false);
    assert.equal(FM.at().clock, 4500);
});

'use strict';
// 固件动作时间序列。只模拟 Wi-Fi 模式里真正在跑的舵机队列：
// taskCatPoseDriver → moveCatPoseSmooth，配方来自 queueBuiltinAction。
// USB_TEST_MODE 默认 1，setup() 在创建 cat_pose 任务前就 return；
// usb_test.h 的 STOP 保持当前角，不回中，也不播放这里的动作。
// ACTION 不改屏幕表情。EXPR 才同时套 expressionToAnim 和对应内置动作。
// 服务器 _send_ui_expression 会在 EXPR 之后 CATPOSE:CLEAR，再发 cat_motion.py 的随机帧。
// 那些帧没有固定时间序列，这里不补造。
// 角度是逻辑角：与 currentServoAngles 一致，转头的 SERVO_INVERT 只影响 PWM，不改这里的数。
// 右耳通道是 180 - 逻辑耳。随机抖动默认取区间中心（0）；要复现某一条随机轨迹请传 seed 或 random。
// 这不是 ESP32 的 esp_random。自动待机只由 tick 推动。
(function (root, factory) {
    const api = factory();
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    root.FirmwareMotion = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
    const CHANNELS = ['leftEar', 'rightEar', 'yaw', 'pitch'];
    const YAW = [50, 130];
    const PITCH = [70, 96];
    const EAR = [50, 130];
    const IDLE_YAW_SCALE = Math.fround(0.68);
    const IDLE_EAR_SCALE = Math.fround(0.60);
    const DURATION_NUM = 8;
    const DURATION_DEN = 5;
    const MIN_MOVE_MS = 110;
    const IDLE = {
        startDelay: 4500,
        staticMin: 1600,
        staticMax: 3200,
        gapMin: 900,
        gapMax: 1800,
        staticPercent: 60,
        weights: [11, 12, 13, 14, 15, 15, 15, 16, 17, 17, 17, 18, 19, 19, 19, 20, 20, 20]
    };
    const EXPRESSION_NAMES = {
        1: 'idle1',
        2: 'idle2',
        3: 'idle3',
        4: 'surprise',
        5: 'happy',
        6: 'cry',
        7: 'speechless',
        8: 'boring'
    };
    const IDLE_LIKE = [
        {id: 1, weight: 15},
        {id: 2, weight: 30},
        {id: 3, weight: 15},
        {id: 8, weight: 10}
    ];
    const RANDOM_ANIM = [
        {id: 1, weight: 15},
        {id: 2, weight: 30},
        {id: 3, weight: 15},
        {id: 4, weight: 5},
        {id: 5, weight: 15},
        {id: 6, weight: 5},
        {id: 7, weight: 5},
        {id: 8, weight: 10}
    ];
    const ACTION_DEFS = [
        ['happy bounce', false],
        ['sad droop', false],
        ['angry stare', false],
        ['shy hide', false],
        ['fear recoil', false],
        ['thinking scan', false],
        ['listening focus', false],
        ['surprised pop', false],
        ['boring slump', false],
        ['speechless freeze', false],
        ['idle breathe', true],
        ['idle left', true],
        ['idle right', true],
        ['idle ear flick', true],
        ['idle peek up', true],
        ['idle sway', true],
        ['idle double tilt', true],
        ['idle scan', true],
        ['idle nod', true],
        ['idle curious', true]
    ];
    // 与 queueBuiltinAction 的 addPose(...) 实参一致，运行时再解析。
    const RECIPES = {
        1: [
            'yawAt(90 + side * 10, 4), pitchAt(84, 2), earAt(42, 10), 260, 80',
            'yawAt(90 + side * 18, 3), pitchAt(82, 2), earAt(30, 8), 190, 70',
            'yawAt(90 + side * 12, 5), pitchAt(85, 2), earAt(52, 10), 320, 110'
        ],
        2: [
            'yawAt(currentYaw() + side * 6, 3), pitchAt(94, 1), earAt(118, 10), 340, 90',
            'yawAt(90 + side * 14, 2), pitchAt(96, 1), earAt(138, 8), 520, 120',
            'yawAt(90 + side * 10, 3), pitchAt(95, 1), earAt(126, 8), 420, 100'
        ],
        3: [
            'yawAt(90 + side * 12, 4), pitchAt(82, 1), earAt(152, 8), 180, 60',
            'yawAt(90 + side * 24, 3), pitchAt(80, 1), earAt(146, 6), 150, 50',
            'yawAt(90 + side * 24, 2), pitchAt(81, 1), earAt(158, 6), 420, 120'
        ],
        4: [
            'yawAt(90 + side * 18, 4), pitchAt(95, 2), earAt(106, 8), 280, 90',
            'yawAt(90 + side * 22, 2), pitchAt(97, 1), earAt(118, 8), 380, 120',
            'yawAt(90 + side * 14, 3), pitchAt(96, 2), earAt(110, 8), 260, 90'
        ],
        5: [
            'yawAt(90 + side * 8, 3), pitchAt(95, 1), earAt(150, 10), 170, 60',
            'yawAt(90 + side * 14, 3), pitchAt(96, 1), earAt(164, 6), 210, 70',
            'yawAt(90 + side * 10, 3), pitchAt(94, 2), earAt(148, 8), 440, 110'
        ],
        6: [
            'yawAt(90 + side * 16, 4), pitchAt(88, 2), earAt(80, 10), 320, 120',
            'yawAt(90 + side * 22, 3), pitchAt(84, 2), earAt(70, 8), 260, 90',
            'yawAt(90 + side * 18, 4), pitchAt(90, 2), earAt(86, 10), 420, 120'
        ],
        7: [
            'yawAt(90 + side * 14, 4), pitchAt(84, 1), earAt(32, 8), 220, 60',
            'yawAt(90 + side * 20, 3), pitchAt(83, 1), earAt(28, 6), 360, 110',
            'yawAt(90 + side * 16, 3), pitchAt(85, 2), earAt(40, 8), 260, 90'
        ],
        8: [
            'yawAt(90 + side * 6, 4), pitchAt(78, 1), earAt(24, 8), 130, 40',
            'yawAt(90 + side * 10, 4), pitchAt(76, 1), earAt(18, 6), 120, 30',
            'yawAt(90 + side * 10, 3), pitchAt(80, 2), earAt(32, 8), 420, 120'
        ],
        9: [
            'yawAt(90 + side * 10, 4), pitchAt(95, 1), earAt(128, 8), 420, 120',
            'yawAt(90 + side * 16, 3), pitchAt(96, 1), earAt(138, 8), 520, 150',
            'yawAt(90 + side * 12, 4), pitchAt(95, 1), earAt(126, 8), 380, 120'
        ],
        10: [
            'yawAt(90 + side * 20, 4), pitchAt(87, 1), earAt(88, 6), 260, 70',
            'yawAt(90 + side * 20, 2), pitchAt(86, 1), earAt(92, 4), 500, 140',
            'yawAt(90 + side * 24, 2), pitchAt(86, 1), earAt(84, 4), 260, 70'
        ],
        11: [
            'idleYawAt(currentYaw(), 3), idlePitchAt(91, 1), idleEarAt(94, 4), 480, 120',
            'idleYawAt(currentYaw(), 3), idlePitchAt(87, 1), idleEarAt(86, 4), 620, 160',
            'idleYawAt(currentYaw() + side * 3, 2), idlePitchAt(90, 1), idleEarAt(92, 4), 520, 140'
        ],
        12: [
            'idleYawAt(90 - 16, 5), idlePitchAt(89, 2), idleEarAt(84, 6), 360, 110',
            'idleYawAt(90 - 24, 4), idlePitchAt(90, 1), idleEarAt(76, 6), 540, 160',
            'idleYawAt(90 - 18, 4), idlePitchAt(88, 2), idleEarAt(82, 6), 360, 100'
        ],
        13: [
            'idleYawAt(90 + 16, 5), idlePitchAt(89, 2), idleEarAt(84, 6), 360, 110',
            'idleYawAt(90 + 24, 4), idlePitchAt(90, 1), idleEarAt(76, 6), 540, 160',
            'idleYawAt(90 + 18, 4), idlePitchAt(88, 2), idleEarAt(82, 6), 360, 100'
        ],
        14: [
            'idleYawAt(currentYaw() + side * 4, 3), idlePitchAt(89, 1), idleEarAt(60, 8), 160, 40',
            'idleYawAt(currentYaw() + side * 4, 3), idlePitchAt(89, 1), idleEarAt(132, 8), 180, 40',
            'idleYawAt(currentYaw() + side * 2, 2), idlePitchAt(90, 1), idleEarAt(74, 6), 140, 30',
            'idleYawAt(currentYaw() + side * 5, 2), idlePitchAt(89, 1), idleEarAt(96, 6), 360, 100'
        ],
        15: [
            'idleYawAt(90 + side * 6, 3), idlePitchAt(84, 1), idleEarAt(48, 7), 220, 70',
            'idleYawAt(90 + side * 10, 3), idlePitchAt(79, 1), idleEarAt(40, 6), 300, 90',
            'idleYawAt(90 + side * 12, 2), idlePitchAt(76, 1), idleEarAt(34, 5), 440, 120',
            'idleYawAt(90 + side * 8, 3), idlePitchAt(83, 1), idleEarAt(50, 6), 240, 80'
        ],
        16: [
            'idleYawAt(90 + side * 14, 4), idlePitchAt(92, 2), idleEarAt(116, 10), 420, 130',
            'idleYawAt(90 + altSide * 18, 4), idlePitchAt(89, 2), idleEarAt(82, 10), 520, 150',
            'idleYawAt(90 + side * 8, 4), idlePitchAt(90, 2), idleEarAt(96, 10), 420, 120'
        ],
        17: [
            'idleYawAt(90 + side * 10, 4), idlePitchAt(94, 2), idleEarAt(108, 8), 340, 100',
            'idleYawAt(90 + altSide * 12, 4), idlePitchAt(82, 2), idleEarAt(60, 8), 360, 100',
            'idleYawAt(90 + side * 6, 3), idlePitchAt(90, 2), idleEarAt(84, 8), 420, 120'
        ],
        18: [
            'idleYawAt(90 - 22, 4), idlePitchAt(88, 1), idleEarAt(46, 8), 280, 90',
            'idleYawAt(90 + 22, 4), idlePitchAt(88, 1), idleEarAt(46, 8), 420, 120',
            'idleYawAt(90 + side * 10, 4), idlePitchAt(89, 1), idleEarAt(72, 8), 360, 100'
        ],
        19: [
            'idleYawAt(currentYaw() + side * 3, 2), idlePitchAt(94, 1), idleEarAt(118, 6), 160, 40',
            'idleYawAt(currentYaw() + side * 3, 2), idlePitchAt(84, 1), idleEarAt(76, 6), 120, 30',
            'idleYawAt(currentYaw() + side * 2, 2), idlePitchAt(95, 1), idleEarAt(120, 6), 120, 30',
            'idleYawAt(currentYaw() + side * 3, 2), idlePitchAt(84, 1), idleEarAt(74, 6), 120, 30',
            'idleYawAt(currentYaw() + side * 2, 2), idlePitchAt(95, 1), idleEarAt(122, 6), 120, 30',
            'idleYawAt(currentYaw() + side * 1, 2), idlePitchAt(90, 1), idleEarAt(94, 5), 260, 70'
        ],
        20: [
            'idleYawAt(90 + side * 12, 3), idlePitchAt(84, 1), idleEarAt(50, 7), 220, 70',
            'idleYawAt(90 + side * 16, 3), idlePitchAt(79, 1), idleEarAt(40, 6), 280, 90',
            'idleYawAt(90 + altSide * 8, 3), idlePitchAt(87, 1), idleEarAt(98, 7), 260, 80',
            'idleYawAt(90 + side * 8, 3), idlePitchAt(85, 1), idleEarAt(62, 7), 260, 80'
        ]
    };

    function clamp(value, lo, hi) {
        if (value < lo) return lo;
        if (value > hi) return hi;
        return value;
    }

    function lround(value) {
        const x = Math.fround(value);
        if (x >= 0) return Math.floor(x + 0.5);
        return Math.ceil(x - 0.5);
    }

    function smootherstep(progress) {
        const t = Math.fround(clamp(progress, 0, 1));
        const six = Math.fround(6);
        const fifteen = Math.fround(15);
        const ten = Math.fround(10);
        const inner = Math.fround(Math.fround(t * Math.fround(Math.fround(t * six) - fifteen)) + ten);
        return Math.fround(Math.fround(Math.fround(t * t) * t) * inner);
    }

    function interpInt(start, end, progress) {
        const product = Math.fround(Math.fround(end - start) * progress);
        return lround(Math.fround(Math.fround(start) + product));
    }

    function scaleAround(value, neutral, factor) {
        return neutral + lround(Math.fround((value - neutral) * factor));
    }

    function createRandom(seed) {
        let x = seed >>> 0;
        function next() {
            x = (Math.imul(1664525, x) + 1013904223) >>> 0;
            return x;
        }
        return function random(min, max) {
            if (max === undefined) {
                const howbig = min | 0;
                if (howbig <= 0) return 0;
                return next() % howbig;
            }
            const howsmall = min | 0;
            const howbig = max | 0;
            if (howsmall >= howbig) return howsmall;
            return howsmall + (next() % (howbig - howsmall));
        };
    }

    function randRange(min, max, random) {
        if (min > max) {
            const swap = min;
            min = max;
            max = swap;
        }
        if (!random) {
            if (min > 0 || max < 0) throw new Error('nominal jitter is only defined for a range around 0');
            return 0;
        }
        return random(min, max + 1);
    }

    function splitTop(text) {
        const parts = [];
        let depth = 0;
        let start = 0;
        for (let i = 0; i < text.length; i++) {
            const ch = text[i];
            if (ch === '(') depth++;
            else if (ch === ')') depth--;
            else if (ch === ',' && depth === 0) {
                parts.push(text.slice(start, i).trim());
                start = i + 1;
            }
        }
        parts.push(text.slice(start).trim());
        return parts;
    }

    function parseOffset(rest) {
        rest = rest.trim();
        if (!rest) return {alt: false, side: 0, literal: 0};
        let matched = rest.match(/^\+\s*altSide\s*\*\s*(\d+)$/);
        if (matched) return {alt: true, side: Number(matched[1]), literal: 0};
        matched = rest.match(/^\+\s*side\s*\*\s*(\d+)$/);
        if (matched) return {alt: false, side: Number(matched[1]), literal: 0};
        matched = rest.match(/^([+-])\s*(\d+)$/);
        if (matched) return {alt: false, side: 0, literal: (matched[1] === '-' ? -1 : 1) * Number(matched[2])};
        throw new Error('无法解析偏移 ' + rest);
    }

    function parseCenter(expr) {
        if (expr.indexOf('currentYaw()') !== -1) {
            const rest = expr.replace('currentYaw()', '').trim();
            return Object.assign({current: true, base: 0}, parseOffset(rest));
        }
        const matched = expr.match(/^(-?\d+)\s*(.*)$/);
        if (!matched) throw new Error('无法解析中心 ' + expr);
        return Object.assign({current: false, base: Number(matched[1])}, parseOffset(matched[2]));
    }

    function parseAxis(expr) {
        const matched = expr.match(/^(idle)?([Yy]aw|[Pp]itch|[Ee]ar)At\((.*)\)$/);
        if (!matched) throw new Error('无法解析轴 ' + expr);
        const inner = splitTop(matched[3]);
        if (inner.length !== 2) throw new Error('轴参数数量不对 ' + expr);
        return Object.assign({
            idle: Boolean(matched[1]),
            kind: matched[2].toLowerCase(),
            delta: Number(inner[1])
        }, parseCenter(inner[0]));
    }

    function parsePose(line) {
        const parts = splitTop(line);
        if (parts.length !== 5) throw new Error('addPose 参数数量不对 ' + line);
        return {
            yaw: parseAxis(parts[0]),
            pitch: parseAxis(parts[1]),
            ear: parseAxis(parts[2]),
            baseMs: Number(parts[3]),
            jitterMs: Number(parts[4])
        };
    }

    const PARSED = {};
    for (let id = 1; id <= 20; id++) {
        if (!RECIPES[id]) throw new Error('缺少动作 ' + id);
        PARSED[id] = RECIPES[id].map(parsePose);
    }

    function resolveAxis(axis, sideSign, currentYaw, random) {
        if (axis.kind !== 'yaw' && (axis.current || axis.alt || axis.side || axis.literal)) {
            throw new Error('俯仰和耳朵配方不应带转头偏移');
        }
        let center = axis.current ? currentYaw : axis.base;
        center += axis.literal;
        center += (axis.alt ? -sideSign : sideSign) * axis.side;
        let delta = axis.delta;
        if (axis.idle && axis.kind === 'yaw') {
            center = scaleAround(center, 90, IDLE_YAW_SCALE);
            delta = Math.max(1, lround(Math.fround(axis.delta * IDLE_YAW_SCALE)));
        } else if (axis.idle && axis.kind === 'ear') {
            center = scaleAround(center, 90, IDLE_EAR_SCALE);
            delta = Math.max(1, lround(Math.fround(axis.delta * IDLE_EAR_SCALE)));
        }
        let value = center + randRange(-delta, delta, random);
        value = clamp(value, 0, 180);
        if (axis.kind === 'yaw') return clamp(value, YAW[0], YAW[1]);
        if (axis.kind === 'pitch') return clamp(value, PITCH[0], PITCH[1]);
        return clamp(value, EAR[0], EAR[1]);
    }

    function queuedDuration(baseMs, jitterMs, random, doubled) {
        let duration = baseMs + randRange(-jitterMs, jitterMs, random);
        if (doubled) {
            duration *= 2;
            duration = clamp(duration, 120, 3000);
        }
        return clamp(duration, 60, 3000);
    }

    function compileFrames(id, start, sideSign, random) {
        return PARSED[id].map(function (pose) {
            return {
                yaw: resolveAxis(pose.yaw, sideSign, start.yaw, random),
                pitch: resolveAxis(pose.pitch, sideSign, start.yaw, random),
                ear: resolveAxis(pose.ear, sideSign, start.yaw, random),
                queuedMs: queuedDuration(pose.baseMs, pose.jitterMs, random, true)
            };
        });
    }

    function segmentOf(start, target, queuedMs) {
        const yaw = clamp(target.yaw, YAW[0], YAW[1]);
        const pitch = clamp(target.pitch, PITCH[0], PITCH[1]);
        const ear = clamp(target.ear, EAR[0], EAR[1]);
        const scaled = Math.trunc((queuedMs * DURATION_NUM) / DURATION_DEN);
        const motionMs = clamp(scaled, MIN_MOVE_MS, 3000);
        let span = Math.abs(yaw - start.yaw);
        span = Math.max(span, Math.abs(pitch - start.pitch) * 2);
        span = Math.max(span, Math.trunc(Math.abs(ear - start.ear) / 2));
        let steps = 4 + Math.trunc(span / 7) + Math.trunc(motionMs / 260);
        steps = clamp(steps, 4, 11);
        let stepDelay = Math.trunc(motionMs / Math.max(1, steps));
        if (stepDelay < 20) stepDelay = 20;
        const events = [];
        let local = 0;
        for (let i = 1; i <= steps; i++) {
            const progress = Math.fround(Math.fround(i) / Math.fround(steps));
            const eased = smootherstep(progress);
            events.push({
                t: local,
                yaw: interpInt(start.yaw, yaw, eased),
                pitch: interpInt(start.pitch, pitch, eased),
                ear: interpInt(start.ear, ear, eased)
            });
            local += stepDelay;
        }
        events.push({t: local, yaw: yaw, pitch: pitch, ear: ear});
        return {
            events: events,
            wall: local,
            motionMs: motionMs,
            steps: steps,
            stepDelay: stepDelay,
            target: {yaw: yaw, pitch: pitch, ear: ear}
        };
    }

    function buildTimeline(start, frames) {
        let cursor = {yaw: start.yaw, pitch: start.pitch, ear: start.ear};
        let offset = 0;
        let queuedMs = 0;
        const events = [];
        const segments = [];
        frames.forEach(function (frame) {
            const segment = segmentOf(cursor, frame, frame.queuedMs);
            segment.events.forEach(function (event) {
                events.push({t: event.t + offset, yaw: event.yaw, pitch: event.pitch, ear: event.ear});
            });
            segments.push({
                yaw: segment.target.yaw,
                pitch: segment.target.pitch,
                ear: segment.target.ear,
                queuedMs: frame.queuedMs,
                motionMs: segment.motionMs,
                steps: segment.steps,
                stepDelay: segment.stepDelay,
                wall: segment.wall
            });
            offset += segment.wall;
            queuedMs += frame.queuedMs;
            cursor = segment.target;
        });
        const visible = [];
        events.forEach(function (event) {
            if (visible.length && visible[visible.length - 1].t === event.t) visible[visible.length - 1] = event;
            else visible.push(event);
        });
        return {events: visible, segments: segments, duration: offset, queuedMs: queuedMs};
    }

    function toChannels(yaw, pitch, ear) {
        const y = clamp(yaw, YAW[0], YAW[1]);
        const p = clamp(pitch, PITCH[0], PITCH[1]);
        const e = clamp(ear, EAR[0], EAR[1]);
        return {
            yaw: y,
            pitch: p,
            ear: e,
            angles: [clamp(e, 0, 180), clamp(180 - e, 0, 180), y, p]
        };
    }

    function normalizeKey(emotion) {
        return String(emotion == null ? '' : emotion).trim().toLowerCase();
    }

    function actionForEmotion(key) {
        if (key === 'happy' || key === 'excited' || key === 'love') return 1;
        if (key === 'sad' || key === 'cry') return 2;
        if (key === 'angry') return 3;
        if (key === 'shy') return 4;
        if (key === 'fear') return 5;
        if (key === 'thinking' || key === 'confused') return 6;
        if (key === 'listening') return 7;
        if (key === 'surprised' || key === 'surprise') return 8;
        if (key === 'sleepy' || key === 'boring') return 9;
        if (key === 'speechless') return 10;
        return 0;
    }

    function expressionFor(emotion) {
        const key = normalizeKey(emotion);
        function fixed(anim) {
            return {anim: anim, name: EXPRESSION_NAMES[anim], choices: null};
        }
        function choices(list) {
            return {anim: null, name: null, choices: list.map(function (item) { return {id: item.id, weight: item.weight}; })};
        }
        if (key === 'surprised' || key === 'surprise') return fixed(4);
        if (key === 'happy' || key === 'excited' || key === 'love') return fixed(5);
        if (key === 'sad' || key === 'fear' || key === 'cry') return fixed(6);
        if (key === 'speechless' || key === 'shy' || key === 'confused' || key === 'angry') return fixed(7);
        if (key === 'boring' || key === 'sleepy' || key === 'tired') return fixed(8);
        if (key === 'neutral' || key === 'thinking' || key === 'sleepy' || key === 'confused' || key === 'idle' || key === 'listening') {
            return choices(IDLE_LIKE);
        }
        return choices(RANDOM_ANIM);
    }

    function emotionsFor(actionId) {
        const keys = ['happy', 'excited', 'love', 'sad', 'cry', 'angry', 'shy', 'fear', 'thinking', 'confused', 'listening', 'surprised', 'surprise', 'sleepy', 'boring', 'speechless'];
        return keys.filter(function (key) { return actionForEmotion(key) === actionId; });
    }

    function pickWeighted(list, random) {
        let total = 0;
        list.forEach(function (item) { total += item.weight; });
        if (total <= 0 || !random) return null;
        let roll = random(total);
        let cursor = 0;
        for (let i = 0; i < list.length; i++) {
            cursor += list[i].weight;
            if (roll < cursor) return list[i].id;
        }
        return null;
    }

    const state = {
        yaw: 90,
        pitch: 90,
        ear: 90,
        expression: null,
        expressionChoices: null,
        now: 0,
        autoIdle: false,
        nextIdleAt: 0,
        idleRng: null,
        clip: null
    };

    function held() {
        return {yaw: state.yaw, pitch: state.pitch, ear: state.ear};
    }

    function clipRelative() {
        if (!state.clip) return 0;
        return state.now - state.clip.origin;
    }

    function readLogical(rel) {
        if (!state.clip || state.clip.stopped) return held();
        const start = state.clip.start;
        if (rel < 0) return {yaw: start.yaw, pitch: start.pitch, ear: start.ear};
        let chosen = {yaw: start.yaw, pitch: start.pitch, ear: start.ear};
        const events = state.clip.events;
        for (let i = 0; i < events.length; i++) {
            if (events[i].t <= rel) chosen = events[i];
            else break;
        }
        return {yaw: chosen.yaw, pitch: chosen.pitch, ear: chosen.ear};
    }

    function originPose(options) {
        const timed = options && options.at != null && Number.isFinite(Number(options.at))
            ? readLogical(Number(options.at))
            : (state.clip && !state.clip.stopped ? readLogical(clipRelative()) : held());
        return {
            yaw: options && options.yaw != null ? Number(options.yaw) : timed.yaw,
            pitch: options && options.pitch != null ? Number(options.pitch) : timed.pitch,
            ear: options && options.ear != null ? Number(options.ear) : timed.ear
        };
    }

    function resolveRng(options) {
        if (!options) return null;
        if (typeof options.random === 'function') return options.random;
        if (options.seed != null) return createRandom(options.seed);
        return null;
    }

    function resolveSide(options, random) {
        if (options && (options.side === 1 || options.side === -1)) return options.side;
        if (random) return random(2) === 0 ? -1 : 1;
        return 1;
    }

    function noteInteraction() {
        state.nextIdleAt = state.now + IDLE.startDelay;
    }

    function snapshot(rel) {
        const clip = state.clip;
        const stopped = Boolean(clip && clip.stopped);
        const logical = stopped || !clip ? held() : readLogical(rel);
        const channels = toChannels(logical.yaw, logical.pitch, logical.ear);
        const duration = clip ? clip.duration : 0;
        return {
            angles: channels.angles,
            ear: channels.ear,
            expression: state.expression,
            expressionName: state.expression == null ? null : EXPRESSION_NAMES[state.expression],
            expressionChoices: state.expressionChoices
                ? state.expressionChoices.map(function (item) { return {id: item.id, weight: item.weight}; })
                : null,
            actionId: clip ? clip.actionId : null,
            name: clip ? clip.name : null,
            idle: clip ? clip.idle : false,
            via: clip ? clip.via : null,
            playing: Boolean(clip && !stopped && rel < duration),
            stopped: stopped,
            time: rel,
            duration: duration,
            queuedMs: clip ? clip.queuedMs : 0,
            clock: state.now
        };
    }

    function latch(pose) {
        const channels = toChannels(pose.yaw, pose.pitch, pose.ear);
        state.yaw = channels.yaw;
        state.pitch = channels.pitch;
        state.ear = channels.ear;
    }

    function finishIfDue() {
        const clip = state.clip;
        if (!clip || clip.stopped || clip.finished) return;
        if (state.now < clip.origin + clip.duration) return;
        const end = clip.events[clip.events.length - 1];
        latch(end || clip.start);
        clip.finished = true;
    }

    function clipActive() {
        const clip = state.clip;
        return Boolean(clip && !clip.stopped && !clip.finished && state.now < clip.origin + clip.duration);
    }

    function installClip(start, built, meta) {
        latch(start);
        state.clip = {
            origin: state.now,
            duration: built.duration,
            events: built.events,
            start: {yaw: state.yaw, pitch: state.pitch, ear: state.ear},
            actionId: meta.actionId,
            name: meta.name,
            idle: meta.idle,
            via: meta.via,
            queuedMs: built.queuedMs,
            stopped: false,
            finished: built.duration <= 0
        };
    }

    function plan(id, options) {
        const actionId = Number(id);
        if (!(actionId >= 1 && actionId <= 20)) return null;
        const rng = resolveRng(options);
        const side = resolveSide(options, rng);
        const start = originPose(options);
        const frames = compileFrames(actionId, start, side, rng);
        const built = buildTimeline(start, frames);
        return {
            actionId: actionId,
            name: ACTION_DEFS[actionId - 1][0],
            idle: ACTION_DEFS[actionId - 1][1],
            side: side,
            frames: built.segments,
            events: built.events.map(function (event) {
                const channels = toChannels(event.yaw, event.pitch, event.ear);
                return {t: event.t, yaw: channels.yaw, pitch: channels.pitch, ear: channels.ear, angles: channels.angles};
            }),
            duration: built.duration,
            queuedMs: built.queuedMs
        };
    }

    function startAction(actionId, options, via, fromScheduler) {
        const rng = options.random || null;
        const side = options.side;
        const start = {yaw: state.yaw, pitch: state.pitch, ear: state.ear};
        const frames = compileFrames(actionId, start, side, rng);
        const built = buildTimeline(start, frames);
        installClip(start, built, {
            actionId: actionId,
            name: ACTION_DEFS[actionId - 1][0],
            idle: ACTION_DEFS[actionId - 1][1],
            via: via
        });
        if (!fromScheduler) noteInteraction();
        return built.queuedMs;
    }

    function startCenter(via) {
        const start = held();
        const frames = [{yaw: 90, pitch: 90, ear: 90, queuedMs: 180}];
        const built = buildTimeline(start, frames);
        installClip(start, built, {actionId: null, name: null, idle: false, via: via});
        noteInteraction();
        return built.queuedMs;
    }

    function play(id, options) {
        const rng = resolveRng(options);
        const side = resolveSide(options, rng);
        const actionId = Number(id);
        if (!(actionId >= 1 && actionId <= 20)) {
            noteInteraction();
            return Object.assign({ok: false}, snapshot(clipRelative()));
        }
        latch(originPose(options));
        startAction(actionId, {random: rng, side: side}, 'action', false);
        return Object.assign({ok: true}, snapshot(0));
    }

    function playEmotion(emotion, options) {
        const key = normalizeKey(emotion);
        const rng = resolveRng(options);
        const side = resolveSide(options, rng);
        latch(originPose(options));
        const actionId = actionForEmotion(key);
        if (actionId) startAction(actionId, {random: rng, side: side}, 'emotion', false);
        else startCenter('center');
        const face = expressionFor(key);
        if (face.choices) {
            state.expressionChoices = face.choices;
            state.expression = rng ? pickWeighted(face.choices, rng) : null;
        } else {
            state.expressionChoices = null;
            state.expression = face.anim;
        }
        return Object.assign({ok: true}, snapshot(0));
    }

    function stop(timeMs) {
        const rel = timeMs == null ? clipRelative() : Number(timeMs);
        if (state.clip && !state.clip.stopped) {
            latch(readLogical(rel));
            state.clip.stopped = true;
            state.clip.finished = true;
        }
        noteInteraction();
        return snapshot(rel);
    }

    function serviceIdle() {
        const rng = state.idleRng;
        if (rng(100) < IDLE.staticPercent) {
            state.nextIdleAt = state.now + rng(IDLE.staticMin, IDLE.staticMax + 1);
            return;
        }
        const actionId = IDLE.weights[rng(IDLE.weights.length)];
        const side = rng(2) === 0 ? -1 : 1;
        const queuedMs = startAction(actionId, {random: rng, side: side}, 'idle', true);
        state.nextIdleAt = state.now + Math.max(queuedMs, 300) + rng(IDLE.gapMin, IDLE.gapMax + 1);
    }

    function tick(dtMs) {
        const step = Number(dtMs);
        const end = state.now + (step > 0 ? step : 0);
        let guard = 0;
        while (state.now < end && guard++ < 10000) {
            finishIfDue();
            let boundary = end;
            if (state.autoIdle && !clipActive()) {
                if (state.nextIdleAt > state.now && state.nextIdleAt < end) boundary = state.nextIdleAt;
            } else if (clipActive()) {
                const clipEnd = state.clip.origin + state.clip.duration;
                if (clipEnd > state.now && clipEnd < end) boundary = clipEnd;
            }
            if (boundary === state.now) break;
            state.now = boundary;
            finishIfDue();
            if (state.autoIdle && !clipActive() && state.now >= state.nextIdleAt) serviceIdle();
        }
        return snapshot(clipRelative());
    }

    function setAutoIdle(enabled, options) {
        state.autoIdle = Boolean(enabled);
        if (!state.autoIdle) return snapshot(clipRelative());
        if (options && typeof options.random === 'function') state.idleRng = options.random;
        else if (options && options.seed != null) state.idleRng = createRandom(options.seed);
        else if (!state.idleRng) state.idleRng = createRandom(1);
        if (state.nextIdleAt <= state.now) state.nextIdleAt = state.now + IDLE.startDelay;
        return snapshot(clipRelative());
    }

    function reset({yaw = 90, pitch = 90, ear = 90} = {}) {
        latch({yaw, pitch, ear});
        state.expression = null;
        state.expressionChoices = null;
        state.now = 0;
        state.autoIdle = false;
        state.nextIdleAt = 0;
        state.idleRng = null;
        state.clip = null;
        return snapshot(0);
    }

    function actions() {
        return ACTION_DEFS.map(function (def, index) {
            const id = index + 1;
            return {id: id, name: def[0], idle: def[1], emotions: emotionsFor(id)};
        });
    }

    function expressions() {
        return [1, 2, 3, 4, 5, 6, 7, 8].map(function (id) {
            return {id: id, name: EXPRESSION_NAMES[id]};
        });
    }

    return {
        channels: CHANNELS,
        limits: {
            leftEar: EAR.slice(),
            rightEar: EAR.slice(),
            yaw: YAW.slice(),
            pitch: PITCH.slice(),
            ear: EAR.slice()
        },
        recipes: RECIPES,
        idleWeights: IDLE.weights.slice(),
        idleTiming: {
            startDelay: IDLE.startDelay,
            staticMin: IDLE.staticMin,
            staticMax: IDLE.staticMax,
            gapMin: IDLE.gapMin,
            gapMax: IDLE.gapMax,
            staticPercent: IDLE.staticPercent
        },
        source: {
            firmware: 'upload_facial_expression/integrated/integrated.ino',
            driver: 'taskCatPoseDriver',
            recipes: 'queueBuiltinAction',
            idle: 'scheduleIdleActionIfNeeded',
            expression: 'expressionToAnim',
            emotionAction: 'emotionToBuiltinActionId',
            usbTestModeRunsDriver: false,
            actionChangesExpression: false
        },
        actions: actions,
        expressions: expressions,
        expressionFor: expressionFor,
        plan: plan,
        play: play,
        playEmotion: playEmotion,
        stop: stop,
        at: function (timeMs) {
            const rel = timeMs == null ? clipRelative() : Number(timeMs);
            return snapshot(rel);
        },
        tick: tick,
        setAutoIdle: setAutoIdle,
        reset: reset,
        createRandom: createRandom
    };
});

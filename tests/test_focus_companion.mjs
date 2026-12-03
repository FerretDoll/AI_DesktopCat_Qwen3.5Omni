import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import test from 'node:test';
import {
    computeBondLevel,
    createAmbientSoundscape,
    createFocusTimer,
    createThoughtCloudEngine
} from '../web/focus-companion.js';

const require = createRequire(import.meta.url);
const required = require('../web/focus-companion.js');

function chars(text) {
    return Array.from(text).length;
}

test('模块同时挂到浏览器全局、ESM 具名导出和 CJS require', () => {
    assert.equal(typeof computeBondLevel, 'function');
    assert.equal(typeof createAmbientSoundscape, 'function');
    assert.equal(typeof createFocusTimer, 'function');
    assert.equal(typeof createThoughtCloudEngine, 'function');
    assert.equal(required.computeBondLevel, computeBondLevel);
    assert.equal(required.createThoughtCloudEngine, createThoughtCloudEngine);
    assert.equal(globalThis.FocusCompanion.createFocusTimer, createFocusTimer);
    assert.equal(globalThis.FocusCompanion, required);
});

test('羁绊等级按经验跨过四阶边界，进度停在本阶内', () => {
    const blank = computeBondLevel({});
    assert.deepEqual(blank, {
        level: 1, title: '萌芽小猫', xp: 0, nextXp: 100, progressPct: 0, nextTitle: '楚韵学徒'
    });

    const almost = computeBondLevel({interactions: 99});
    assert.equal(almost.level, 1);
    assert.equal(almost.title, '萌芽小猫');
    assert.equal(almost.xp, 99);
    assert.equal(almost.progressPct, 99);
    assert.equal(almost.nextXp, 100);

    const apprentice = computeBondLevel({interactions: 100});
    assert.equal(apprentice.level, 2);
    assert.equal(apprentice.title, '楚韵学徒');
    assert.equal(apprentice.xp, 100);
    assert.equal(apprentice.progressPct, 0);
    assert.equal(apprentice.nextXp, 250);
    assert.equal(apprentice.nextTitle, '灵动挚友');

    const apprenticeEdge = computeBondLevel({daysTogether: 24, interactions: 9});
    assert.equal(apprenticeEdge.xp, 249);
    assert.equal(apprenticeEdge.level, 2);
    assert.equal(apprenticeEdge.progressPct, 99.3);

    const friend = computeBondLevel({interactions: 250});
    assert.equal(friend.level, 3);
    assert.equal(friend.title, '灵动挚友');
    assert.equal(friend.progressPct, 0);
    assert.equal(friend.nextXp, 500);
    assert.equal(friend.nextTitle, '荆楚智者');

    const friendEdge = computeBondLevel({interactions: 499});
    assert.equal(friendEdge.level, 3);
    assert.equal(friendEdge.xp, 499);
    assert.equal(friendEdge.progressPct, 99.6);

    const sage = computeBondLevel({memories: 100});
    assert.equal(sage.xp, 500);
    assert.deepEqual(sage, {
        level: 4, title: '荆楚智者', xp: 500, nextXp: null, progressPct: 100, nextTitle: null
    });

    const beyond = computeBondLevel({interactions: 800});
    assert.equal(beyond.level, 4);
    assert.equal(beyond.xp, 800);
    assert.equal(beyond.progressPct, 100);
    assert.equal(beyond.nextXp, null);

    const mixed = computeBondLevel({
        daysTogether: 2,
        memories: 2,
        postureRate: 0.5,
        affection: 80,
        interactions: -4
    });
    assert.equal(mixed.xp, 52);
    assert.equal(mixed.level, 1);

    assert.equal(computeBondLevel({daysTogether: -3, postureRate: -1, affection: 0}).xp, 0);
});

test('思考云朵默认冷却 30 秒，到点才再次浮现且不重复上一句', () => {
    const engine = createThoughtCloudEngine();
    const first = engine.maybeEmit({scene: 'focus'}, 10000);
    assert.equal(first.show, true);
    assert.equal(first.text, '陪主人一起悄悄变厉害~');
    assert.equal(first.durationMs, 4200);
    assert.ok(chars(first.text) <= 18);

    const held = engine.maybeEmit({weather: 2}, 10000 + 29999);
    assert.deepEqual(held, {show: false, text: '', durationMs: 4200});

    const second = engine.maybeEmit({scene: 'focus'}, 10000 + 30000);
    assert.equal(second.show, true);
    assert.equal(second.text, '我在这儿，陪你把这页读完~');
    assert.notEqual(second.text, first.text);
    assert.ok(chars(second.text) <= 18);
});

test('低电、冷热天气、专注和文创人格各自挑对应想法，连续两句不重复', () => {
    const cases = [
        {
            ctx: {battery: 25, charging: false, weather: 3},
            first: '好想吃一小口电电呀…',
            second: '电量小小，想被主人充饱~'
        },
        {
            ctx: {battery: 10, charging: true, weather: 8},
            first: '外面好冷，希望主人记得穿厚外套~',
            second: '风凉凉的，主人记得多穿衣~'
        },
        {
            ctx: {weather: {temperature: 30}, scene: 'study'},
            first: '想请主人喝一杯清凉的小水~',
            second: '太阳好晒，想和主人躲阴凉~'
        },
        {
            ctx: {scene: '专注学习', battery: 90, weather: 22},
            first: '陪主人一起悄悄变厉害~',
            second: '我在这儿，陪你把这页读完~'
        },
        {
            ctx: {personaSlug: 'crane', pad: {p: 0.4, a: 0.2, d: 0.1}},
            first: '想陪主人去黄鹤楼看看~',
            second: '愿主人像黄鹤一样轻快~'
        },
        {
            ctx: {personaSlug: 'porpoise', pad: [0.66, 0.1, 0.1]},
            first: '想和主人去江边看江豚~',
            second: '愿江风轻轻护着主人~'
        },
        {
            ctx: {personaSlug: '编钟', pad: {pleasure: 0.55}},
            first: '想听一声编钟那样稳~',
            second: '愿主人心安如楚地礼乐~'
        },
        {
            ctx: {personaSlug: '萌猫', pad: {p: 0.9}, bondTitle: '萌芽小猫'},
            first: '想窝在主人掌心打盹~',
            second: '把小开心分给主人~'
        }
    ];

    for (const item of cases) {
        const engine = createThoughtCloudEngine({cooldownMs: 30000, displayMs: 4200});
        const a = engine.maybeEmit(item.ctx, 0);
        const blocked = engine.maybeEmit(item.ctx, 4200);
        const b = engine.maybeEmit(item.ctx, 30000);
        assert.equal(blocked.show, false, item.first);
        assert.equal(a.show, true, item.first);
        assert.equal(a.text, item.first);
        assert.equal(b.show, true, item.second);
        assert.equal(b.text, item.second);
        assert.notEqual(a.text, b.text);
        assert.ok(chars(a.text) <= 18);
        assert.ok(chars(b.text) <= 18);
        assert.equal(a.durationMs, 4200);
    }

    const quiet = createThoughtCloudEngine();
    const shy = quiet.maybeEmit({personaSlug: '江豚', pad: {p: 0.39}, battery: 26, weather: 9}, 0);
    assert.equal(shy.show, true);
    assert.equal(shy.text.includes('江豚'), false);
    assert.equal(shy.text.includes('电'), false);
});

test('番茄钟可以开始、暂停、复位，并在走完后只完成一次', (t) => {
    t.mock.timers.enable({apis: ['setInterval']});
    const ticks = [];
    const completed = [];
    const timer = createFocusTimer({
        onTick: frame => ticks.push(frame.remainingSec),
        onComplete: frame => {
            completed.push(frame.demo);
            assert.equal(frame.running, false);
            assert.equal(frame.remainingSec, 0);
        }
    });

    const standard = timer.start(25);
    assert.deepEqual(standard, {
        running: true, remainingSec: 1500, totalSec: 1500, demo: false, label: '标准 25 分钟'
    });
    t.mock.timers.tick(5000);
    assert.deepEqual(ticks, [1499, 1498, 1497, 1496, 1495]);
    const paused = timer.pause();
    assert.equal(paused.running, false);
    assert.equal(paused.remainingSec, 1495);
    t.mock.timers.tick(5000);
    assert.equal(timer.snapshot().remainingSec, 1495);
    assert.equal(timer.resume().remainingSec, 1495);
    timer.resume();
    t.mock.timers.tick(1000);
    assert.equal(timer.snapshot().remainingSec, 1494);
    assert.equal(timer.reset().remainingSec, 1500);
    assert.equal(timer.snapshot().running, false);

    const demo = timer.start(1);
    assert.deepEqual(demo, {
        running: true, remainingSec: 60, totalSec: 60, demo: true, label: '演示 1 分钟'
    });
    t.mock.timers.tick(59000);
    assert.equal(timer.snapshot().remainingSec, 1);
    assert.deepEqual(completed, []);
    t.mock.timers.tick(1000);
    assert.deepEqual(completed, [true]);
    assert.deepEqual(timer.snapshot(), {
        running: false, remainingSec: 0, totalSec: 60, demo: true, label: '演示 1 分钟'
    });
    t.mock.timers.tick(5000);
    assert.deepEqual(completed, [true]);
    assert.equal(ticks.at(-1), 0);
    timer.start(25);
    t.mock.timers.tick(1500000);
    assert.deepEqual(completed, [true, false]);
});

test('没有 AudioContext 时声景预设和压低都不抛错', () => {
    const sound = createAmbientSoundscape();
    assert.equal(sound.setPreset('rain'), 'rain');
    assert.equal(sound.setDucking(true), true);
    assert.equal(sound.setDucking(false), false);
    sound.setPreset('breeze');
    sound.stop();
    assert.equal(sound.setPreset('off'), 'off');
});

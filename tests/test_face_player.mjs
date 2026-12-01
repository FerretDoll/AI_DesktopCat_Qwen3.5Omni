import assert from 'node:assert/strict';
import test from 'node:test';
import {
    ANIMS, CROSSFADE_MS, FRAME_COUNT, FRAME_MS, GLASS_H, GLASS_W,
    PANEL_H, PANEL_W, PREVIEW_ROTATION, SCALE_X, SCALE_Y, SCREEN_UVS,
    afterShown, frameUrl, panelPoint, pickWeighted
} from '../web/twin/face-player.js';

const ids = ANIMS.map(item => item.id);
const weights = ANIMS.map(item => item.weight);

test('烧录帧地址和固件时序', () => {
    assert.equal(frameUrl(4, 1), '/hardware/frames/anim4/0001.jpg');
    assert.equal(frameUrl(8, 40), '/hardware/frames/anim8/0040.jpg');
    assert.equal(FRAME_COUNT, 40);
    assert.equal(FRAME_MS, 40);
    assert.equal(CROSSFADE_MS, 500);
    assert.equal(PANEL_W, 240);
    assert.equal(PANEL_H, 284);
    assert.equal(GLASS_W, 284);
    assert.equal(GLASS_H, 240);
    assert.equal(SCALE_X, 1.2);
    assert.equal(SCALE_Y, 1.1);
    assert.equal(PREVIEW_ROTATION, 90);
    assert.equal(weights.reduce((sum, weight) => sum + weight, 0), 100);
});

test('待机权重与固件 pickWeightedAnim 对齐', () => {
    const bounds = [0, 15, 45, 60, 65, 80, 85, 90, 100];
    for (let i = 0; i < ids.length; i++) {
        assert.equal(pickWeighted(ids, weights, bounds[i]), ids[i]);
        assert.equal(pickWeighted(ids, weights, bounds[i + 1] - 1), ids[i]);
    }
});

test('片段中间只前进一帧，不换动画', () => {
    const plan = afterShown({frame: 7, count: 40, loop: false, anim: 5, next: 5});
    assert.deepEqual(plan, {kind: 'advance', wait: 40, frame: 8, anim: 5, loop: false, expressionDone: false});
});

test('单次表情播完后标记结束，并按固件进入待机', () => {
    const changed = afterShown({frame: 40, count: 40, loop: false, anim: 6, next: 2});
    assert.equal(changed.expressionDone, true);
    assert.equal(changed.kind, 'crossfade');
    assert.equal(changed.anim, 2);
    assert.equal(changed.frame, 2);
    assert.equal(changed.loop, true);
    assert.equal(changed.wait, 500);

    const same = afterShown({frame: 40, count: 40, loop: false, anim: 2, next: 2});
    assert.equal(same.expressionDone, true);
    assert.equal(same.kind, 'restart');
    assert.equal(same.wait, 40);
    assert.equal(same.frame, 1);
    assert.equal(same.loop, true);
});

test('待机循环结束不再次报告表情完成', () => {
    const plan = afterShown({frame: 40, count: 40, loop: true, anim: 1, next: 8});
    assert.equal(plan.expressionDone, false);
    assert.equal(plan.kind, 'crossfade');
    assert.equal(plan.anim, 8);
});

test('控制器缓冲的左缘是玻璃的上方', () => {
    const [left, bottom] = panelPoint(0, 0);
    const [rightTopX, rightTopY] = panelPoint(GLASS_W, 0);
    const [leftBottomX, leftBottomY] = panelPoint(0, GLASS_H);
    assert.equal(left, 0);
    assert.equal(bottom, PANEL_H);
    assert.equal(rightTopX, 0);
    assert.equal(rightTopY, 0);
    assert.equal(leftBottomX, PANEL_W);
    assert.equal(leftBottomY, PANEL_H);
    assert.equal(SCREEN_UVS.length, 12);
    assert.deepEqual(SCREEN_UVS.slice(10, 12), [0, 0]);
});

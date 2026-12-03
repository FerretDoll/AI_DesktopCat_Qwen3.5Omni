import assert from 'node:assert/strict';
import test from 'node:test';
import {setImmediate as nextTurn} from 'node:timers/promises';
import {MaterialsPanel} from '../web/learning-materials.js';

test('the materials camera closes on a lost track and can open a new stream', async t => {
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) {
      elements.set(id, {textContent: '', width: 640, play: async () => {},
        getAttribute() {}, setAttribute() {}, replaceChildren() {}});
    }
    return elements.get(id);
  };
  class Track extends EventTarget {
    readyState = 'live';
    stop() { this.readyState = 'ended'; }
  }
  const oldNavigator = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const tracks = [];
  Object.defineProperty(globalThis, 'navigator', {configurable: true, value: {mediaDevices: {
    async getUserMedia() {
      const track = new Track();
      tracks.push(track);
      return {getTracks: () => [track], getVideoTracks: () => [track]};
    },
  }}});
  globalThis.document = {getElementById: element, createElement: () => ({})};
  const panel = MaterialsPanel({
    api: async () => ({pages: [{id: 1}], glyphs: [{id: 20, strokes: []}], progress: {book: [], stroke: []}}),
    activeLearner: () => null, mediaMode: () => 'laptop', stopSpeech() {},
  });
  t.after(() => {
    panel.leave();
    delete globalThis.document;
    if (oldNavigator) Object.defineProperty(globalThis, 'navigator', oldNavigator);
    else delete globalThis.navigator;
  });
  panel.select('book');
  await nextTurn();
  const button = element('materialCamera');
  const preview = element('materialPreview');
  assert.equal(button.disabled, false);
  await button.onclick();
  preview.width = 640;
  assert.equal(button.textContent, '关闭摄像头');

  tracks[0].stop();
  tracks[0].dispatchEvent(new Event('ended'));
  assert.equal(button.textContent, '开启摄像头');
  assert.equal(preview.hidden, true);
  assert.equal(preview.width, 0);
  assert.equal(element('materialVideo').srcObject, null);
  assert.match(element('materialCameraStatus').textContent, /摄像头已断开/);

  await button.onclick();
  tracks[0].dispatchEvent(new Event('ended'));
  assert.equal(tracks[1].readyState, 'live');
  assert.equal(button.textContent, '关闭摄像头');
  await button.onclick();
  assert.equal(tracks[1].readyState, 'ended');
});

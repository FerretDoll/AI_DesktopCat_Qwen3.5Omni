import test from 'node:test';
import assert from 'node:assert/strict';
import {SpeechTurns} from '../web/media.js';

test('duplex capture ignores silence, keeps speech onset and splits consecutive turns', () => {
  let starts = 0;
  const turns = [];
  const gate = new SpeechTurns(() => starts++, pcm => turns.push(pcm));
  const blocks = (n, value) => {
    for (let i = 0; i < n; i++) gate.push(new Int16Array(1600).fill(value));
  };
  blocks(130, 0);
  blocks(1, 1000);
  blocks(8, 0);
  assert.equal(starts, 0);
  for (let turn = 0; turn < 2; turn++) {
    blocks(4, 1600);
    blocks(7, 0);
    const samples = new Int16Array(turns[turn].buffer);
    assert.equal(samples.filter(x => x === 1600).length, 6400);
  }
  assert.equal(starts, 2);
  blocks(85, 1200);
  assert.equal(turns[2].byteLength, 256000);
});

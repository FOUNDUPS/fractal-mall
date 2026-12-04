/** Proposed acceptance rules. Synthetic inputs only. Run with node --test. */
import assert from 'node:assert/strict';
import test from 'node:test';

function exact(approved, ...stages) {
  const wanted = new Set(approved);
  return stages.every(pages => {
    const actual = pages.flat();
    return actual.length === wanted.size && new Set(actual).size === actual.length &&
      actual.every(id => wanted.has(id));
  });
}

test('check every emitted and visible edition, even on an unscrollable first page', () => {
  const ids = Array.from({length: 53}, (_, i) => 'edition-' + i);
  const pages = [ids.slice(0, 6), ids.slice(6)];
  assert.ok(exact(ids, pages, pages.toReversed()));
  assert.ok(!exact(ids, pages, [pages[0]]));
  assert.ok(!exact(ids, [ids.slice(0, 52), ['wrong']], pages));
  assert.ok(!exact(ids, pages, [ids.slice(0, 52), [ids[0]]]));
  assert.ok(!exact(ids, [ids, ['hidden']], pages));
  assert.ok(exact([], [], [[]]));
});

function entry(width, hover, fine, saved) {
  if (['Floating', 'WikiTube', 'Fullscreen'].includes(saved)) return saved;
  return width >= 900 && hover && fine ? 'WikiTube' : 'Floating';
}

test('the tile choice precedes the responsive default', () => {
  for (const [width, hover, fine, expected] of [
    [899, true, true, 'Floating'], [900, true, true, 'WikiTube'],
    [1280, true, true, 'WikiTube'], [1280, false, true, 'Floating'],
    [1280, true, false, 'Floating'], [390, false, false, 'Floating'],
  ]) {
    for (const invalid of [undefined, 'unknown']) assert.equal(entry(width, hover, fine, invalid), expected);
    for (const saved of ['Floating', 'WikiTube', 'Fullscreen']) {
      assert.equal(entry(width, hover, fine, saved), saved);
    }
  }
});

function action(start, direction, canceled) {
  if (canceled) return 'none';
  if (start === 'dock' && direction === 'right') return 'advance';
  if (start === 'search' && direction === 'up') return 'HUD';
  if (start === 'dog' && direction === 'up') return 'WAVE';
  return 'other';
}

test('three accepted Dock swipes advance once each, independent of other surfaces', () => {
  const eligible = ['A', 'C', 'D'];
  const sequence = [
    ['dock', 'right'], ['dock', 'right', true], ['grid', 'right'],
    ['dock', 'right'], ['player', 'right'], ['dock', 'right'],
  ];
  let index = -1;
  const seen = sequence.map(args => {
    if (action(...args) === 'advance') index++;
    return eligible[index];
  });
  assert.deepEqual(seen, ['A', 'A', 'A', 'C', 'C', 'D']);
  assert.equal(action('search', 'up'), 'HUD');
  assert.equal(action('dog', 'up'), 'WAVE');
  assert.equal(action('search', 'up', true), 'none');
});

function classify(before, after) {
  if (!after.authorized) return 'deny';
  if (before.id !== after.id || before.revision !== after.revision ||
      before.caller !== after.caller || before.pausedTime !== after.pausedTime) return 'mismatch';
  if (before.origin !== after.origin || before.document !== after.document) return 'restored';
  return before.provider === after.provider ? 'continuous' : 'remounted';
}

test('a restored paused position cannot establish uninterrupted playback', () => {
  const state = {origin: 'play', document: 1, provider: 1, id: 'clip', revision: 3,
    caller: 'HPC', pausedTime: 10, authorized: true};
  const next = changes => classify(state, {...state, ...changes});
  assert.equal(next({}), 'continuous');
  assert.equal(next({provider: 2}), 'remounted');
  assert.equal(next({document: 2, provider: 2}), 'restored');
  assert.equal(next({origin: 'hpc', document: 2, provider: 2}), 'restored');
  assert.equal(next({origin: 'hpc', authorized: false}), 'deny');
  for (const change of [{id: 'other'}, {revision: 4}, {caller: 'Vote'}, {pausedTime: 0}]) {
    assert.equal(next(change), 'mismatch');
  }
});

/** A proposed transition model for one visitor. No DOM, media, network or service calls. */
import assert from 'node:assert/strict';
import test from 'node:test';

const root = {path: ['Play'], id: 'root', rev: 1, view: 'All', anchor: 'grid', focus: 'first'};
const clip = {path: ['Play', 'HPC'], id: 'clip7', rev: 2, view: 'Video', anchor: 'queue3', focus: 'pause'};
const brief = {path: ['Play', 'ClassAction', 'caseA'], id: 'overview', rev: 4,
  view: 'Canvas', anchor: 'ch2.p3', focus: 'line4', scroll: 185, query: 'overview'};
const key = f => JSON.stringify([f.path, f.id, f.rev, f.anchor]);
const parent = f => f.path.length === 2 ? root :
  {...root, path: f.path.slice(0, -1), id: f.path.at(-2)};

class Visit {
  constructor(allowed, bound = 4) {
    this.allowed = allowed;
    this.bound = bound;
    this.frame = root;
    this.media = null;
    this.history = [];
    this.events = [];
    this.drafts = new Map();
  }
  record(action) {
    this.events.push(action);
    if (this.events.length > this.bound) this.events.shift();
  }
  resolve(f) {
    while (!this.allowed(f) && f.path.length > 1) f = parent(f);
    return this.allowed(f) ? f : root; // The fixture always grants the public root.
  }
  go(next) {
    this.history.push(this.frame);
    if (this.history.length > this.bound) this.history.shift();
    this.frame = this.resolve(next);
    this.record('open');
  }
  back() {
    const previous = this.history.pop() ?? root;
    this.frame = this.resolve(previous);
    this.record(this.frame === previous ? 'back' : 'fallback');
  }
  tick(seconds) {
    if (this.media?.playing) this.media.time += seconds;
  }
  wave(text) {
    if (!this.allowed(this.frame)) return undefined;
    const address = key(this.frame);
    if (text !== undefined) this.drafts.set(address, text);
    return this.drafts.get(address);
  }
  recheck() {
    for (const address of this.drafts.keys()) {
      const [path, id, rev, anchor] = JSON.parse(address);
      if (!this.allowed({path, id, rev, anchor})) this.drafts.delete(address);
    }
    if (this.media && !this.allowed(this.media.source)) this.media = null;
    this.frame = this.resolve(this.frame);
    this.history = this.history.map(f => this.resolve(f));
    this.record('recheck');
  }
}

for (const playing of [false, true]) {
  test(playing ? 'HPC continues under ClassAction' : 'paused clip retains 0:10', () => {
    const v = new Visit(() => true);
    v.go(clip);
    v.media = {source: clip, time: 10, playing};
    const original = v.media;
    const expectedClip = structuredClone(clip), expectedBrief = structuredClone(brief);
    for (let round = 0; round < 2; round++) {
      v.go({...clip, view: 'Canvas', anchor: 'about'});
      v.back();
      assert.deepEqual(v.frame, expectedClip);
      v.go(brief);
      v.wave('local draft');
      v.tick(7);
      assert.deepEqual(v.frame, expectedBrief);
      v.back();
      assert.deepEqual(v.frame, expectedClip);
      assert.equal(v.media, original);
      assert.deepEqual(v.media, {source: clip, time: playing ? 10 + 7 * (round + 1) : 10, playing});
      assert.equal(v.wave(), undefined);
      v.go(brief);
      assert.equal(v.wave(), 'local draft');
      v.back();
    }
  });
}

test('WAVE is local to path, source revision and anchor at any depth', () => {
  const v = new Visit(() => true);
  for (const f of [root, clip, brief, {...brief, path: [...brief.path, 'subcase']}]) {
    v.go(f);
    assert.equal(v.wave(), undefined);
    v.wave(f.id);
    for (const next of [{...f, rev: f.rev + 1}, {...f, anchor: 'another'}, {...f, path: ['Other']}]) {
      v.go(next);
      assert.equal(v.wave(), undefined);
      v.back();
      assert.equal(v.wave(), f.id);
    }
  }
});

test('access loss removes the draft and blocks stale history and direct reopen', () => {
  let deny = false;
  const v = new Visit(f => !deny || !f.path.includes('ClassAction'));
  v.go(brief);
  v.wave('restricted');
  v.go(clip);
  deny = true;
  v.recheck();
  assert.equal(v.drafts.size, 0);
  v.back();
  assert.deepEqual(v.frame.path, ['Play']);
  v.go(brief);
  assert.deepEqual(v.frame.path, ['Play']);
  assert.equal(v.wave(), undefined);
});

test('retired edition falls back without attaching to its replacement', () => {
  let valid = true;
  const v = new Visit(f => valid || f.id !== brief.id || f.rev !== brief.rev);
  v.go(brief);
  v.wave('old text');
  v.go(clip);
  valid = false;
  v.recheck();
  v.back();
  assert.deepEqual(v.frame.path, ['Play', 'ClassAction']);
  v.go({...brief, rev: 5});
  assert.equal(v.wave(), undefined);
});

test('media revocation leaves the permitted document intact and history is bounded', () => {
  let allow = true;
  const v = new Visit(f => allow || f.id !== clip.id, 3);
  v.go(clip);
  v.media = {source: clip, time: 10, playing: true};
  v.go(brief);
  allow = false;
  v.recheck();
  assert.equal(v.media, null);
  assert.deepEqual(v.frame, brief);
  for (let i = 0; i < 10; i++) v.go({...brief, scroll: i});
  assert.equal(v.history.length, 3);
  assert.equal(v.events.length, 3);
  for (let i = 8; i >= 6; i--) { v.back(); assert.equal(v.frame.scroll, i); }
  v.back();
  assert.equal(v.frame.id, 'root');
});

test('scope precedes membership and rank, including off-title papers and empty scopes', () => {
  const records = [
    {id: 'a', owner: 'HPC', title: 'Field notes', paper: true, allowed: true},
    {id: 'b', owner: 'HPC', title: 'Papers menu', paper: false, allowed: true},
    {id: 'c', owner: 'ClassAction', title: 'External paper', paper: true, allowed: true},
    {id: 'd', owner: 'HPC', title: 'Private paper', paper: true, allowed: false},
  ];
  const papers = scope => records.filter(r => r.allowed && (!scope || scope === r.owner))
    .filter(r => r.paper).sort((a, b) => Number(b.title.includes('paper')) -
      Number(a.title.includes('paper'))).map(r => r.id);
  assert.deepEqual(papers(null), ['c', 'a']);
  assert.deepEqual(papers('HPC'), ['a']);
  assert.deepEqual(papers('Empty'), []);
});

test('Play defaults to every public venture and root Canvas stays at the root', () => {
  const projects = [
    {id: 'HPC', public: true}, {id: 'ClassAction', public: true},
    {id: 'hidden', public: false}, {id: 'other', public: true},
  ];
  const docs = [
    ['readme', 'Play', true], ['roadmap', 'Play', true], ['vision', 'Play', true],
    ['papers', 'Play', true], ['internal', 'Play', false], ['overview', 'ClassAction', true],
  ];
  const v = new Visit(() => true);
  const list = () => v.frame.view === 'All'
    ? projects.filter(p => p.public).map(p => p.id)
    : docs.filter(([, scope, visible]) => scope === v.frame.path.at(-1) && visible)
      .map(([id]) => id);
  assert.deepEqual(list(), ['HPC', 'ClassAction', 'other']);
  v.go({...root, view: 'Canvas'});
  assert.deepEqual(v.frame.path, ['Play']);
  assert.deepEqual(list(), ['readme', 'roadmap', 'vision', 'papers']);
  v.back();
  assert.deepEqual(list(), ['HPC', 'ClassAction', 'other']);
});

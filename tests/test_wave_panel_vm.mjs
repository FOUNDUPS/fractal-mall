import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));
const PANEL_JS_PATH = join(ROOT, 'engine/viewer/wave_panel.js');
const PANEL_CSS_PATH = join(ROOT, 'engine/viewer/wave_panel.css');
const PANEL_JS = readFileSync(PANEL_JS_PATH, 'utf8');
const PANEL_CSS = readFileSync(PANEL_CSS_PATH, 'utf8');

let checks = 0;
async function check(name, fn) {
  await fn();
  checks += 1;
  console.log('PASS ' + name);
}

function createDomMock() {
  let htmlTrapHits = 0;

  class MockElement {
    constructor(tagName, ownerDocument) {
      this.tagName = String(tagName).toUpperCase();
      this.ownerDocument = ownerDocument;
      this.children = [];
      this.parentNode = null;
      this.attributes = new Map();
      this.listeners = new Map();
      this.className = '';
      this.hidden = false;
      this.disabled = false;
      this.type = '';
      this.value = '';
      this.min = '';
      this.max = '';
      this.maxLength = 4000;
      this.rows = 0;
      this.placeholder = '';
      this.href = '';
      this.target = '';
      this.rel = '';
      this._textContent = '';

      for (const forbidden of ['innerHTML', 'outerHTML']) {
        Object.defineProperty(this, forbidden, {
          configurable: true,
          get() { return ''; },
          set() {
            htmlTrapHits += 1;
            throw new Error(`Forbidden HTML sink ${forbidden} accessed`);
          },
        });
      }
    }

    insertAdjacentHTML() {
      htmlTrapHits += 1;
      throw new Error('Forbidden HTML sink insertAdjacentHTML accessed');
    }

    get textContent() {
      if (this.children.length === 0) return this._textContent;
      return this.children.map((c) => c.textContent).join('');
    }

    set textContent(val) {
      this.children = [];
      this._textContent = val === undefined || val === null ? '' : String(val);
    }

    get firstChild() {
      return this.children[0] || null;
    }

    appendChild(child) {
      if (!child) return child;
      if (child.parentNode && typeof child.parentNode.removeChild === 'function') {
        child.parentNode.removeChild(child);
      }
      child.parentNode = this;
      this.children.push(child);
      return child;
    }

    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx !== -1) {
        this.children.splice(idx, 1);
        child.parentNode = null;
      }
      return child;
    }

    replaceChildren(...nodes) {
      for (const c of this.children) c.parentNode = null;
      this.children = [];
      this._textContent = '';
      for (const n of nodes) this.appendChild(n);
    }

    setAttribute(name, value) {
      this.attributes.set(String(name), String(value));
    }

    getAttribute(name) {
      return this.attributes.has(String(name)) ? this.attributes.get(String(name)) : null;
    }

    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }

    dispatchEvent(eventOrType) {
      const ev = typeof eventOrType === 'string'
        ? { type: eventOrType, preventDefault() {} }
        : eventOrType;
      const list = this.listeners.get(ev.type) || [];
      for (const fn of list) fn(ev);
    }

    focus() {}
  }

  const document = {
    createElement(tag) {
      return new MockElement(tag, document);
    },
    write() {
      htmlTrapHits += 1;
      throw new Error('Forbidden document.write accessed');
    },
  };

  function walk(node, predicate, out = []) {
    if (!node) return out;
    if (predicate(node)) out.push(node);
    for (const c of node.children || []) walk(c, predicate, out);
    return out;
  }

  function findAllByClass(root, cls) {
    return walk(root, (n) => String(n.className || '').split(/\s+/).includes(cls));
  }

  function findByClass(root, cls) {
    return findAllByClass(root, cls)[0] || null;
  }

  function collectVisibleText(node) {
    if (!node || node.hidden) return '';
    if (node.children.length === 0) return node._textContent;
    return node.children.map((c) => collectVisibleText(c)).filter(Boolean).join('\n');
  }

  const container = document.createElement('div');
  return {
    document,
    container,
    walk,
    findByClass,
    findAllByClass,
    collectVisibleText,
    htmlTrapHits: () => htmlTrapHits,
  };
}

function bootPanel(options = {}) {
  const dom = createDomMock();
  const window = { location: { href: 'http://127.0.0.1:8765/' } };
  runInNewContext(PANEL_JS, { window, document: dom.document, URL });
  assert.ok(window.FractalWavePanel, 'window.FractalWavePanel exported');
  const panel = window.FractalWavePanel.createWavePanel({
    container: dom.container,
    ...options,
  });
  return { dom, window, panel };
}

function makeRoomA(overrides = {}) {
  return {
    authorized: true,
    wavelet: {
      tenant_id: 'tenant_a',
      context_resource_id: 'tile:tenant_a:root',
      audience_policy: 'member',
      thread_id: 'main',
      uri: 'wave://tenant_a/tile:tenant_a:root/member/main',
    },
    version: 4,
    history_hash: 'abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890',
    sourceAnchor: {
      foundup_id: 'tenant_a',
      tile_id: 'tile:tenant_a:root',
      level: 1,
      source_revision: '1111222233334444555566667777888899990000',
      anchor_ref: 'sec-1',
    },
    participants: [
      { participant_id: 'alice', kind: 'human', role: 'owner' },
      { participant_id: 'agent_alpha', kind: 'agent_0102', role: 'curator', delegated_by: 'alice' },
      { participant_id: 'bob', kind: 'human', role: 'contributor' },
      { participant_id: 'carol', kind: 'human', role: 'stakeholder' },
    ],
    blips: {
      b1: {
        blip_id: 'b1',
        author_id: 'alice',
        author_kind: 'human',
        title: 'Root Plan',
        body: 'Initial scope text for review.',
        thread_id: 'main',
        version: 1,
      },
    },
    threads: {
      main: { thread_id: 'main', blip_ids: ['b1'] },
    },
    ...overrides,
  };
}

function makeRoomB(overrides = {}) {
  return {
    authorized: true,
    wavelet: {
      tenant_id: 'tenant_b',
      context_resource_id: 'tile:tenant_b:root',
      audience_policy: 'steward',
      thread_id: 'review',
      uri: 'wave://tenant_b/tile:tenant_b:root/steward/review',
    },
    version: 2,
    history_hash: '9999888877776666555544443333222211110000999988887777666655554444',
    participants: [{ participant_id: 'dave', kind: 'human', role: 'owner' }],
    blips: {
      b_b1: {
        blip_id: 'b_b1',
        author_id: 'dave',
        body: 'Room B private note',
        thread_id: 'review',
      },
    },
    threads: {
      review: { thread_id: 'review', blip_ids: ['b_b1'] },
    },
    ...overrides,
  };
}

await check('source purity: zero canary word, zero HTML sinks, zero tenant tokens', async () => {
  const canaryWord = 'us' + 'er';
  const canaryWordRe = new RegExp('\\b' + canaryWord + '\\b', 'i');
  assert.equal(canaryWordRe.test(PANEL_JS), false, 'wave_panel.js must not contain canary token');
  assert.equal(canaryWordRe.test(PANEL_CSS), false, 'wave_panel.css must not contain canary token');
  assert.equal(new RegExp(canaryWord + '-select', 'i').test(PANEL_CSS), false, 'wave_panel.css must not contain selection canary');

  for (const sink of ['innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(', 'new Function']) {
    assert.equal(PANEL_JS.includes(sink), false, `wave_panel.js must not contain ${sink}`);
  }
  for (const token of ['observatory', 'workshop', 'botanical_atlas', 'SECRET_CANARY', 'gotjunk']) {
    assert.equal(PANEL_JS.toLowerCase().includes(token.toLowerCase()), false, `JS token leak: ${token}`);
    assert.equal(PANEL_CSS.toLowerCase().includes(token.toLowerCase()), false, `CSS token leak: ${token}`);
  }
});

await check('XSS payloads stay plain textContent and never invoke innerHTML; unsafe hrefs blocked', async () => {
  let searched = null;
  const { dom, panel } = bootPanel({
    onSearch(query) {
      searched = query;
      return [
        {
          id: 'hit1',
          title: '<img onerror=alert(1) src=x>',
          author_id: '<script>alert(1)</script>',
          snippet: '<script>alert("xss")</script>',
        },
      ];
    },
  });

  const xssBody = '<script>alert(1)</script><img onerror=alert(1) src=x>';
  const xssAuthor = '<img onerror=alert(2) src=x>';
  const xssTitle = '<script>alert(3)</script>';

  panel.setRoom(makeRoomA({
    participants: [{ participant_id: xssAuthor, kind: 'human', role: 'owner' }],
    blips: {
      b_xss: {
        blip_id: 'b_xss',
        author_id: xssAuthor,
        title: xssTitle,
        body: xssBody,
        thread_id: 'main',
        links: [
          { label: 'bad', href: 'javascript:alert(1)' },
          { label: 'good', href: 'https://example.com/docs' },
          { label: 'rel', href: '/local/doc' },
        ],
        gadget: {
          kind: 'kitchen_ticket',
          state: { status: 'BUILDING', note: '<script>alert(4)</script>' },
        },
      },
    },
    threads: { main: { thread_id: 'main', blip_ids: ['b_xss'] } },
  }));

  const searchInput = dom.findByClass(dom.container, 'wave-search-input');
  const searchForm = dom.findByClass(dom.container, 'wave-search-form');
  searchInput.value = 'alert';
  searchForm.dispatchEvent('submit');

  assert.equal(searched, 'alert');
  assert.equal(dom.htmlTrapHits(), 0);

  const bodyNode = dom.findByClass(dom.container, 'wave-blip-body');
  assert.equal(bodyNode.textContent, xssBody);
  const titleNode = dom.findByClass(dom.container, 'wave-blip-title');
  assert.equal(titleNode.textContent, xssTitle);
  const authorNode = dom.findByClass(dom.container, 'wave-blip-author');
  assert.equal(authorNode.textContent, xssAuthor);

  // Verify no <script> or <img> elements were ever created
  const allTags = dom.walk(dom.container, () => true).map((n) => n.tagName);
  assert.equal(allTags.includes('SCRIPT'), false);
  assert.equal(allTags.includes('IMG'), false);

  const anchors = dom.walk(dom.container, (n) => n.tagName === 'A');
  assert.deepEqual(anchors.map((a) => a.href), ['https://example.com/docs', '/local/doc']);
  assert.ok(dom.findByClass(dom.container, 'wave-blip-link-blocked'));
});

await check('header badges, participants, collapsed orphan thread, and Kitchen gadget render safely', async () => {
  const { dom, panel } = bootPanel();
  panel.setRoom(makeRoomA({
    blips: {
      b1: { blip_id: 'b1', author_id: 'alice', author_kind: 'human', body: 'Parent text', thread_id: 'main' },
      b2: { blip_id: 'b2', author_id: 'agent_alpha', author_kind: 'agent_0102', body: 'Orphaned reply', thread_id: 't_inline' },
    },
    threads: {
      main: { thread_id: 'main', blip_ids: ['b1'] },
      t_inline: {
        thread_id: 't_inline',
        parent_blip_id: 'b1',
        start_offset: 0,
        end_offset: 6,
        collapsed: true,
        orphan_reason: 'TARGET_TEXT_DELETED',
        blip_ids: ['b2'],
      },
    },
    gadgets: {
      g1: {
        gadget_id: 'g1',
        kind: 'kitchen_ticket',
        ticket_id: 'K-101',
        state: { stage: 'REVIEW', claim_owner: 'agent_alpha' },
      },
    },
  }));

  assert.equal(
    dom.findByClass(dom.container, 'wave-room-badge').textContent,
    'tenant_a / tile:tenant_a:root / member / main'
  );
  assert.equal(dom.findByClass(dom.container, 'wave-version-badge').textContent, 'v4 · abcdef1234');
  assert.ok(dom.findByClass(dom.container, 'wave-anchor-badge').textContent.includes('tenant_a / tile:tenant_a:root L1'));

  const participantItems = dom.findAllByClass(dom.container, 'wave-participant');
  assert.equal(participantItems.length, 4);
  assert.equal(participantItems[0].getAttribute('data-participant-kind'), 'human');
  assert.equal(participantItems[0].getAttribute('data-participant-role'), 'owner');
  assert.equal(participantItems[1].getAttribute('data-participant-kind'), 'agent_0102');
  assert.equal(participantItems[1].getAttribute('data-participant-role'), 'curator');

  const orphan = dom.findByClass(dom.container, 'wave-thread-orphan');
  assert.ok(orphan);
  assert.ok(orphan.textContent.includes('TARGET_TEXT_DELETED'));

  const gadget = dom.findByClass(dom.container, 'wave-gadget');
  assert.ok(gadget);
  assert.ok(gadget.textContent.includes('REVIEW'));
  assert.ok(gadget.textContent.includes('K-101'));
});

await check('drafts isolate per room, survive close/reopen, invoke callbacks, and wipe on revokeRoom', async () => {
  const saved = [];
  const reads = [];
  const externalStore = new Map();
  let closedCount = 0;

  const { dom, panel } = bootPanel({
    onSaveDraft(entry) {
      saved.push(entry);
      externalStore.set(entry.roomKey, entry.body);
    },
    onReadDraft(query) {
      reads.push(query);
      return externalStore.get(query.roomKey) || '';
    },
    onClose() {
      closedCount += 1;
    },
  });

  const roomA = makeRoomA();
  const roomB = makeRoomB();
  const uriA = roomA.wavelet.uri;
  const composerInput = dom.findByClass(dom.container, 'wave-composer-input');

  panel.setRoom(roomA);
  assert.equal(composerInput.value, '');
  assert.equal(reads.length, 1);

  composerInput.value = 'Unsent draft for Room A';
  composerInput.dispatchEvent('input');
  assert.equal(saved.at(-1).roomKey.startsWith(uriA + '::'), true);
  assert.equal(saved.at(-1).body, 'Unsent draft for Room A');

  // Switch to Room B: must not leak Room A's draft
  panel.setRoom(roomB);
  assert.equal(composerInput.value, '');

  composerInput.value = 'Unsent draft for Room B';
  composerInput.dispatchEvent('input');

  // Close panel and reopen Room A -> Room A's draft survives
  panel.close();
  assert.equal(closedCount, 1);
  assert.equal(panel.isOpen(), false);

  panel.setRoom(roomA);
  assert.equal(panel.isOpen(), true);
  assert.equal(composerInput.value, 'Unsent draft for Room A');

  // Revoke Room A -> wipes draft and shows opaque denial
  panel.revokeRoom(uriA);
  assert.equal(composerInput.value, '');
  assert.equal(panel.getDraft(uriA, 'tenant_a:tile:tenant_a:root:1:sec-1'), '');
  const visible = dom.collectVisibleText(dom.container);
  assert.ok(visible.includes('Room is redacted, revoked, or unavailable.'));
  assert.equal(visible.includes('Initial scope text'), false);
  assert.equal(visible.includes('tenant_a'), false);
});

await check('composer is read-only on open and generates deterministic client_op_id on explicit submit', async () => {
  const deltas = [];
  const { dom, panel } = bootPanel({
    onSubmitDelta(delta) {
      deltas.push(delta);
    },
  });

  panel.setRoom(makeRoomA());
  assert.equal(deltas.length, 0, 'opening room must not submit');

  const input = dom.findByClass(dom.container, 'wave-composer-input');
  const form = dom.findByClass(dom.container, 'wave-composer');

  // 1. create_blip
  input.value = 'First committed blip';
  input.dispatchEvent('input');
  form.dispatchEvent('submit');
  assert.equal(deltas.length, 1);
  assert.equal(deltas[0].action, 'create_blip');
  assert.equal(deltas[0].base_version, 4);
  assert.equal(deltas[0].client_op_id, 'op:tenant_a:main:v4:1');
  assert.equal(input.value, '');

  // 2. reply_inline
  const actionButtons = dom.findAllByClass(dom.container, 'wave-blip-action-btn');
  const replyBtn = actionButtons.find((b) => b.textContent === 'Reply inline');
  replyBtn.dispatchEvent('click');
  input.value = 'Inline reply body';
  input.dispatchEvent('input');
  form.dispatchEvent('submit');
  assert.equal(deltas.length, 2);
  assert.equal(deltas[1].action, 'reply_inline');
  assert.equal(deltas[1].target_blip_id, 'b1');
  assert.equal(deltas[1].client_op_id, 'op:tenant_a:main:v4:2');

  // 3. edit_blip
  const editBtn = actionButtons.find((b) => b.textContent === 'Edit');
  editBtn.dispatchEvent('click');
  assert.equal(input.value, 'Initial scope text for review.');
  input.value = 'Updated scope text';
  form.dispatchEvent('submit');
  assert.equal(deltas.length, 3);
  assert.equal(deltas[2].action, 'edit_blip');
  assert.equal(deltas[2].target_blip_id, 'b1');
  assert.equal(deltas[2].client_op_id, 'op:tenant_a:main:v4:3');
});

await check('history playback slider invokes onPlayback without wiping unsent live draft', async () => {
  const playbackCalls = [];
  const { dom, panel } = bootPanel({
    onPlayback(wavelet, targetVersion) {
      playbackCalls.push({ uri: wavelet.uri, targetVersion });
    },
  });

  const roomA = makeRoomA({ version: 5 });
  panel.setRoom(roomA);

  const composerInput = dom.findByClass(dom.container, 'wave-composer-input');
  composerInput.value = 'Draft in progress at live v5';
  composerInput.dispatchEvent('input');

  const slider = dom.findByClass(dom.container, 'wave-playback-slider');
  assert.equal(slider.min, '0');
  assert.equal(slider.max, '5');

  slider.value = '2';
  slider.dispatchEvent('input');
  assert.deepEqual(playbackCalls.at(-1), { uri: roomA.wavelet.uri, targetVersion: 2 });

  // Simulate caller rendering historical snapshot for v2 while liveVersion=5
  panel.setRoom(makeRoomA({ version: 2, isPlayback: true, liveVersion: 5 }));
  assert.equal(slider.max, '5');
  assert.equal(composerInput.value, 'Draft in progress at live v5');

  const liveBtn = dom.findByClass(dom.container, 'wave-live-btn');
  liveBtn.dispatchEvent('click');
  assert.deepEqual(playbackCalls.at(-1), { uri: roomA.wavelet.uri, targetVersion: 5 });
  assert.equal(composerInput.value, 'Draft in progress at live v5');
});

await check('setRoom({ authorized: false }) wipes room and cross-room revoke preserves active room', async () => {
  const { dom, panel } = bootPanel();
  const roomA = makeRoomA();
  const roomB = makeRoomB();
  const input = dom.findByClass(dom.container, 'wave-composer-input');

  panel.setRoom(roomA);
  input.value = 'Secret draft A';
  input.dispatchEvent('input');

  // Switch to Room B and revoke Room A -> Room B remains active and intact, Room A draft is wiped
  panel.setRoom(roomB);
  input.value = 'Active draft B';
  input.dispatchEvent('input');

  panel.revokeRoom(roomA.wavelet.uri);
  assert.equal(panel.getDraft(roomA.wavelet.uri, 'tenant_a:tile:tenant_a:root:1:sec-1'), '');
  assert.equal(panel.getState().authorized, true);
  assert.equal(panel.getState().uri, roomB.wavelet.uri);
  assert.equal(input.value, 'Active draft B');

  // Now deny Room B via setRoom({ authorized: false, ... })
  panel.setRoom({ authorized: false, wavelet: roomB.wavelet });
  assert.equal(input.value, '');
  assert.equal(panel.getDraft(roomB.wavelet.uri, 'root'), '');
  const deniedEl = dom.findByClass(dom.container, 'wave-denied');
  assert.equal(deniedEl.hidden, false);
  assert.equal(deniedEl.textContent, 'Room is redacted, revoked, or unavailable.');
  const visible = dom.collectVisibleText(dom.container);
  assert.ok(visible.includes('Room is redacted, revoked, or unavailable.'));
  assert.equal(visible.includes('Room B private note'), false);
  assert.equal(visible.includes('tenant_b'), false);
  assert.equal(visible.includes('dave'), false);
});

console.log(JSON.stringify({ checks, suite: 'test_wave_panel_vm', passed: true }));

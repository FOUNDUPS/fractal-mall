(() => {
  'use strict';

  const ROOT_ID = 'tile:mall:root';
  const docEl = document.documentElement;
  const el = id => document.getElementById(id);

  const state = {
    graph: null,
    principal: new URLSearchParams(window.location.search).get('principal') || '',
    currentTileId: ROOT_ID,
    surface: 'document',
    chapterIndex: 0,
    searchQuery: '',
    searchResults: null,
    history: [],
    activeMediaTime: 0,
    waveOpen: false,
    waveThreadId: 'main',
    waveLastRoom: null,
  };

  let navigationEpoch = 0;
  let wavePanel = null;

  function resolveWaveContext(overrides = {}) {
    const tile = currentTile();
    const tid = overrides.context_resource_id || state.currentTileId || ROOT_ID;
    const tenantId = overrides.tenant_id || (tid === ROOT_ID ? 'mall' : (tile?.owner_namespace || 'mall'));
    let audience = overrides.audience_policy || tile?.visibility_scope || 'public';
    if (audience === 'private') audience = 'private_principal';
    const threadId = overrides.thread_id || state.waveThreadId || 'main';
    let anchorRef = state.surface || 'document';
    if (tid === ROOT_ID) {
      anchorRef = 'mall_root';
    } else if (tile?.chapters?.length && (state.surface === 'document' || state.surface === 'chapters')) {
      anchorRef = 'ch:' + String(state.chapterIndex + 1);
    } else if (state.surface === 'media') {
      const media = el('engineStageBody')?.querySelector('video, audio');
      const sec = media ? Math.floor(Number(media.currentTime || 0)) : Math.floor(state.activeMediaTime || 0);
      anchorRef = 'media:' + String(sec) + 's';
    }
    return {
      tenant_id: tenantId,
      context_resource_id: tid,
      audience_policy: audience,
      thread_id: threadId,
      resource_owner_tenant: overrides.resource_owner_tenant || undefined,
      sourceAnchor: {
        foundup_id: tenantId,
        tile_id: tid,
        level: tid === ROOT_ID ? 0 : (tile?.parent_tile_id === ROOT_ID ? 1 : 2),
        source_revision: tile?.source_pin?.commit || undefined,
        anchor_ref: anchorRef,
      },
    };
  }

  async function openWaveContext(overrides = {}) {
    if (!wavePanel) return null;
    const ctx = resolveWaveContext(overrides);
    const resp = await fetch('/api/wave/room' + apiParams({
      tenant_id: ctx.tenant_id,
      context_resource_id: ctx.context_resource_id,
      audience_policy: ctx.audience_policy,
      thread_id: ctx.thread_id,
      resource_owner_tenant: ctx.resource_owner_tenant,
    }), { cache: 'no-store' });
    const data = await resp.json().catch(() => ({ authorized: false }));
    if (!resp.ok || data.authorized !== true) {
      wavePanel.setRoom({
        authorized: false,
        wavelet: {
          tenant_id: ctx.tenant_id,
          context_resource_id: ctx.context_resource_id,
          audience_policy: ctx.audience_policy,
          thread_id: ctx.thread_id,
        },
        sourceAnchor: ctx.sourceAnchor,
      });
      state.waveOpen = true;
      return data;
    }
    data.sourceAnchor = ctx.sourceAnchor;
    state.waveLastRoom = data;
    wavePanel.setRoom(data);
    state.waveOpen = true;
    return data;
  }

  function toggleWave() {
    if (!wavePanel) return Promise.resolve(null);
    if (wavePanel.isOpen()) {
      wavePanel.close();
      state.waveOpen = false;
      return Promise.resolve(null);
    }
    return openWaveContext();
  }

  function apiParams(extra = {}) {
    const p = new URLSearchParams();
    if (state.principal) p.set('principal', state.principal);
    Object.entries(extra).forEach(([k, v]) => {
      if (v !== null && v !== undefined && v !== '') p.set(k, String(v));
    });
    const qs = p.toString();
    return qs ? '?' + qs : '';
  }

  function currentTile() {
    return state.graph?.tiles?.[state.currentTileId] || null;
  }

  function captureViewFrame() {
    const body = el('engineStageBody');
    const media = body?.querySelector('video, audio');
    return {
      tileId: state.currentTileId,
      surface: state.surface,
      chapterIndex: state.chapterIndex,
      scrollTop: body ? body.scrollTop : 0,
      mediaTime: media ? Number(media.currentTime || 0) : state.activeMediaTime,
      searchQuery: state.searchQuery,
      searchResults: Boolean(state.searchResults),
    };
  }

  function teardownStageMedia() {
    const body = el('engineStageBody');
    if (!body) return;
    body.querySelectorAll('video, audio').forEach(node => {
      try { node.pause(); } catch {}
      node.removeAttribute('src');
      node.load?.();
      node.remove();
    });
  }

  async function loadGraph(epoch) {
    const resp = await fetch('/api/graph' + apiParams(), { cache: 'no-store' });
    const graph = await resp.json();
    if (epoch !== undefined && epoch !== navigationEpoch) return;
    if (!resp.ok || !graph?.tiles?.[ROOT_ID]) throw new Error('Projection unavailable');
    state.graph = graph;
    el('engineRevision').textContent = 'rev ' + String(state.graph.revision ?? 0);
    el('engineScopeTag').textContent = state.graph.scope || 'public';
  }

  function clearSearch() {
    ++navigationEpoch;
    state.searchQuery = '';
    state.searchResults = null;
    el('engineSearchInput').value = '';
    el('engineBtnClear').hidden = true;
    el('engineSearchStatus').hidden = true;
    el('engineSearchStatus').replaceChildren();
    render();
  }

  async function runSearch(query) {
    const epoch = ++navigationEpoch;
    const cleaned = String(query || '').trim();
    if (!cleaned) {
      clearSearch();
      return;
    }
    const scope = state.currentTileId !== ROOT_ID ? state.currentTileId : '';
    const resp = await fetch('/api/search' + apiParams({ q: cleaned, scope }), { cache: 'no-store' });
    const data = await resp.json();
    if (epoch !== navigationEpoch) return;
    state.searchQuery = cleaned;
    state.searchResults = data.results || [];
    el('engineBtnClear').hidden = false;
    el('engineBtnClear').onclick = clearSearch;
    if (currentTile()?.tile_kind === 'module') {
      state.history.push(captureViewFrame());
      state.currentTileId = scope || ROOT_ID;
    }
    render();
  }

  async function openTile(tileId, options = {}) {
    if (!tileId) return;
    const epoch = ++navigationEpoch;
    const prev = captureViewFrame();
    if (options.pushHistory !== false && state.currentTileId !== tileId) {
      state.history.push(prev);
    }

    if (tileId === ROOT_ID) {
      teardownStageMedia();
      state.currentTileId = ROOT_ID;
      state.chapterIndex = 0;
      state.surface = 'document';
      state.searchQuery = '';
      state.searchResults = null;
      el('engineSearchInput').value = '';
      el('engineBtnClear').hidden = true;
      render();
      return;
    }

    const resp = await fetch('/api/tile' + apiParams({ id: tileId }), { cache: 'no-store' }).catch(() => null);
    const payload = await resp?.json().catch(() => null);
    if (epoch !== navigationEpoch) return;
    if (!resp?.ok || !payload?.authorized || payload.tile?.tile_id !== tileId || !state.graph) {
      teardownStageMedia();
      state.currentTileId = tileId;
      renderDenied(tileId, payload?.reason || 'Tile unavailable.');
      return;
    }
    const tile = payload.tile;
    state.graph.tiles[tileId] = tile;
    teardownStageMedia();
    state.currentTileId = tileId;
    state.searchQuery = '';
    state.searchResults = null;
    el('engineSearchInput').value = '';
    el('engineBtnClear').hidden = true;
    const surfaces = tile.metadata?.fixture_surfaces || [];
    if (options.surface) {
      state.surface = options.surface;
    } else if (surfaces.includes('video') || surfaces.includes('audio')) {
      state.surface = 'media';
    } else if (surfaces.includes('code')) {
      state.surface = 'code';
    } else {
      state.surface = 'document';
    }
    state.chapterIndex = Number.isFinite(options.chapterIndex) ? options.chapterIndex : 0;
    state.activeMediaTime = Number.isFinite(options.mediaTime) ? options.mediaTime : 0;
    render();
    if (Number.isFinite(options.scrollTop) && el('engineStageBody')) {
      el('engineStageBody').scrollTop = options.scrollTop;
    }
  }

  function renderDenied(tileId, reason) {
    for (const id of ['engineGrid', 'engineRail', 'engineSearchStatus']) el(id).replaceChildren();
    docEl.dataset.engineState = 'denied';
    el('engineBreadcrumb').textContent = 'Access denied';
    el('engineGridWrap').hidden = true;
    el('engineRail').hidden = true;
    const stage = el('engineStage');
    stage.hidden = false;
    el('engineStageTitle').textContent = 'Restricted or Unavailable';
    el('engineStagePin').textContent = tileId;
    el('engineSurfaceTabs').replaceChildren();

    const body = el('engineStageBody');
    body.replaceChildren();
    const box = document.createElement('div');
    box.className = 'engine-denied-poster';
    box.setAttribute('role', 'status');
    const heading = document.createElement('strong');
    heading.textContent = 'Unavailable for current principal';
    const msg = document.createElement('p');
    msg.textContent = reason;
    const back = document.createElement('button');
    back.type = 'button';
    back.className = 'engine-action-btn';
    back.textContent = 'Return to Caller';
    back.onclick = goBack;
    box.append(heading, msg, back);
    body.append(box);
  }

  // Grants can change without a registry revision. The caller's own tile
  // cannot establish permission for the sibling rail, counts or cross-links.
  async function refreshCallerProjection(epoch) {
    try {
      await loadGraph(epoch);
    } catch {
      if (epoch !== navigationEpoch) return false;
      state.graph = null;
      el('engineRevision').textContent = '';
      el('engineScopeTag').textContent = '';
      state.currentTileId = ROOT_ID;
      state.searchQuery = '';
      state.searchResults = null;
      el('engineSearchInput').value = '';
      el('engineBtnClear').hidden = true;
      renderDenied('', 'Access unavailable.');
      return false;
    }
    return epoch === navigationEpoch;
  }

  async function goBack() {
    const epoch = ++navigationEpoch;
    if (!(await refreshCallerProjection(epoch))) return;
    if (!state.history.length) return openTile(ROOT_ID, { pushHistory: false });
    const prev = state.history.pop();
    if (!state.graph.tiles[prev.tileId]) return openTile(ROOT_ID, { pushHistory: false });
    if (prev.searchResults) {
      teardownStageMedia();
      state.currentTileId = prev.tileId || ROOT_ID;
      state.searchQuery = prev.searchQuery || '';
      const scope = state.currentTileId !== ROOT_ID ? state.currentTileId : '';
      try {
        const resp = await fetch('/api/search' + apiParams({ q: state.searchQuery, scope }), { cache: 'no-store' });
        const fresh = resp.ok ? await resp.json() : { authorized: false, results: [] };
        if (epoch !== navigationEpoch) return;
        state.searchResults = fresh.authorized ? (fresh.results || []) : [];
      } catch {
        if (epoch !== navigationEpoch) return;
        state.searchResults = [];
      }
      el('engineSearchInput').value = state.searchQuery;
      el('engineBtnClear').hidden = !state.searchQuery;
      render();
      return;
    }
    return openTile(prev.tileId || ROOT_ID, {
      pushHistory: false,
      surface: prev.surface,
      chapterIndex: prev.chapterIndex,
      scrollTop: prev.scrollTop,
      mediaTime: prev.mediaTime,
    });
  }

  function makeTileButton(tile) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'engine-tile';
    btn.dataset.tileId = tile.tile_id;
    const kind = document.createElement('span');
    kind.className = 'engine-tile-kind';
    kind.textContent = tile.tile_kind === 'system_cube' ? 'CUBE' : 'LEAF';
    const name = document.createElement('span');
    name.className = 'engine-tile-name';
    name.textContent = tile.display_name;
    const sub = document.createElement('span');
    sub.className = 'engine-tile-sub';
    const childrenCount = (tile.children_tile_ids || []).length;
    sub.textContent = childrenCount ? `${childrenCount} items` : (tile.owner_namespace || '');
    btn.append(kind, name, sub);
    btn.onclick = () => openTile(tile.tile_id);
    return btn;
  }

  function renderGrid(tilesToShow) {
    for (const id of ['engineStageTitle', 'engineStagePin', 'engineSurfaceTabs', 'engineRail']) {
      el(id).replaceChildren();
    }
    el('engineStageBody').replaceChildren();
    el('engineStage').hidden = true;
    el('engineRail').hidden = true;
    el('engineGridWrap').hidden = false;

    const status = el('engineSearchStatus');
    if (state.searchResults) {
      status.hidden = false;
      status.replaceChildren();
      const label = document.createElement('span');
      label.textContent = `Search "${state.searchQuery}": ${state.searchResults.length} match(es)`;
      const clr = document.createElement('button');
      clr.type = 'button';
      clr.className = 'engine-action-btn';
      clr.textContent = 'Clear search';
      clr.onclick = clearSearch;
      status.append(label, clr);
    } else {
      status.hidden = true;
      status.replaceChildren();
    }

    const grid = el('engineGrid');
    grid.replaceChildren();
    if (!tilesToShow.length) {
      docEl.dataset.engineState = state.searchResults ? 'empty-search' : 'empty';
      const empty = document.createElement('div');
      empty.className = 'engine-empty';
      empty.setAttribute('role', 'status');
      const title = document.createElement('strong');
      title.textContent = state.searchResults ? 'No matching permitted tiles' : 'No FoundUps attached';
      const hint = document.createElement('span');
      hint.textContent = state.searchResults
        ? 'Try another query or clear search.'
        : 'Engine booted empty. Attach packages through the declarative contract to browse.';
      empty.append(title, hint);
      if (state.searchResults) {
        const reset = document.createElement('button');
        reset.type = 'button';
        reset.className = 'engine-action-btn';
        reset.textContent = 'Clear search';
        reset.onclick = clearSearch;
        empty.append(reset);
      }
      grid.append(empty);
      return;
    }

    docEl.dataset.engineState = 'grid';
    tilesToShow.forEach(tile => grid.append(makeTileButton(tile)));
  }

  function renderRail(tile) {
    const rail = el('engineRail');
    rail.replaceChildren();
    const chapters = tile.chapters || [];
    if (chapters.length && (state.surface === 'document' || state.surface === 'chapters')) {
      rail.hidden = false;
      rail.dataset.railMode = 'chapters';
      chapters.forEach((ch, idx) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'engine-rail-btn';
        btn.dataset.chapterIndex = String(idx);
        if (idx === state.chapterIndex) btn.setAttribute('aria-current', 'true');
        const lbl = document.createElement('span');
        lbl.className = 'engine-rail-label';
        lbl.textContent = `CH ${ch.index}`;
        const t = document.createElement('span');
        t.className = 'engine-rail-title';
        t.textContent = ch.title;
        btn.append(lbl, t);
        btn.onclick = () => {
          state.chapterIndex = idx;
          render();
        };
        rail.append(btn);
      });
      return;
    }

    const parent = state.graph.tiles[tile.parent_tile_id];
    const siblingIds = (parent?.children_tile_ids || []).filter(id => state.graph.tiles[id]);
    if (!siblingIds.length) {
      rail.hidden = true;
      return;
    }
    rail.hidden = false;
    rail.dataset.railMode = 'siblings';
    siblingIds.forEach(sid => {
      const sib = state.graph.tiles[sid];
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'engine-rail-btn';
      btn.dataset.tileId = sid;
      if (sid === tile.tile_id) btn.setAttribute('aria-current', 'true');
      const lbl = document.createElement('span');
      lbl.className = 'engine-rail-label';
      lbl.textContent = sib.tile_kind === 'system_cube' ? 'CUBE' : 'LEAF';
      const t = document.createElement('span');
      t.className = 'engine-rail-title';
      t.textContent = sib.display_name;
      btn.append(lbl, t);
      btn.onclick = () => openTile(sid);
      rail.append(btn);
    });
  }

  function renderLeaf(tile) {
    el('engineGrid').replaceChildren();
    el('engineSearchStatus').replaceChildren();
    docEl.dataset.engineState = 'leaf';
    el('engineGridWrap').hidden = true;
    el('engineStage').hidden = false;

    el('engineStageTitle').textContent = tile.display_name;
    const pin = tile.source_pin;
    el('engineStagePin').textContent = pin?.path
      ? `${pin.path} @ ${(pin.commit || '').slice(0, 8)} · ${(pin.sha256 || '').slice(0, 10)}`
      : tile.tile_id;

    const tabs = el('engineSurfaceTabs');
    tabs.replaceChildren();
    const choices = ['document'];
    if ((tile.chapters || []).length) choices.push('chapters');
    if ((tile.metadata?.fixture_surfaces || []).includes('code')) choices.push('code');
    if (tile.metadata?.media_url || tile.metadata?.denied_embed) choices.push('media');

    choices.forEach(mode => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'engine-tab-btn';
      btn.dataset.surface = mode;
      btn.setAttribute('role', 'tab');
      btn.setAttribute('aria-selected', state.surface === mode ? 'true' : 'false');
      btn.textContent = mode.charAt(0).toUpperCase() + mode.slice(1);
      btn.onclick = () => {
        teardownStageMedia();
        state.surface = mode;
        render();
      };
      tabs.append(btn);
    });

    const body = el('engineStageBody');
    body.replaceChildren();

    if (state.surface === 'media') {
      const frame = document.createElement('div');
      frame.className = 'engine-media-frame';
      if (tile.metadata?.denied_embed) {
        const poster = document.createElement('div');
        poster.className = 'engine-denied-poster';
        const h = document.createElement('strong');
        h.textContent = `Embed unavailable: ${tile.metadata.embed_provider || 'provider'}`;
        const p = document.createElement('p');
        p.textContent = tile.metadata.fallback_note || 'Fallback poster active inside stable stage.';
        poster.append(h, p);
        frame.append(poster);
      } else if (tile.metadata?.media_url) {
        const isVideo = tile.metadata.media_kind === 'video';
        const media = document.createElement(isVideo ? 'video' : 'audio');
        media.controls = true;
        media.preload = 'metadata';
        media.src = tile.metadata.media_url;
        media.addEventListener('loadedmetadata', () => {
          if (state.activeMediaTime > 0) {
            try { media.currentTime = state.activeMediaTime; } catch {}
          }
        }, { once: true });
        frame.append(media);
      } else {
        const p = document.createElement('p');
        p.className = 'engine-prose';
        p.textContent = tile.metadata?.summary || 'No media stream attached.';
        frame.append(p);
      }
      body.append(frame);
    } else if (state.surface === 'code') {
      const pre = document.createElement('pre');
      pre.className = 'engine-code';
      pre.textContent = tile.metadata?.body || tile.metadata?.summary || '';
      body.append(pre);
    } else if ((tile.chapters || []).length && (state.surface === 'chapters' || state.surface === 'document')) {
      const chapter = tile.chapters[state.chapterIndex] || tile.chapters[0];
      const heading = document.createElement('h2');
      heading.textContent = `${chapter.index}. ${chapter.title}`;
      const para = document.createElement('div');
      para.className = 'engine-prose';
      para.textContent = chapter.body || tile.metadata?.body || '';
      body.append(heading, para);
    } else {
      const para = document.createElement('div');
      para.className = 'engine-prose';
      para.textContent = tile.metadata?.body || tile.metadata?.summary || '';
      body.append(para);
    }

    const crossLinks = (tile.dag_edges?.cross_links || []).filter(id => state.graph.tiles[id]);
    if (crossLinks.length) {
      const row = document.createElement('div');
      row.className = 'engine-crosslinks';
      crossLinks.forEach(targetId => {
        const targetTile = state.graph.tiles[targetId];
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'engine-action-btn';
        btn.dataset.crossLinkTarget = targetId;
        btn.textContent = `Open linked: ${targetTile.display_name}`;
        btn.onclick = () => openTile(targetId);
        row.append(btn);
      });
      body.append(row);
    }

    renderRail(tile);
  }

  function render() {
    if (!state.graph) return;
    if (state.searchResults) {
      const resolved = state.searchResults
        .map(r => state.graph.tiles[r.tile_id])
        .filter(Boolean);
      el('engineBreadcrumb').textContent = `Search: ${state.searchQuery}`;
      renderGrid(resolved);
      return;
    }

    const tile = currentTile();
    if (!tile) {
      renderDenied(state.currentTileId, 'Tile not found in current projection.');
      return;
    }
    el('engineBreadcrumb').textContent = tile.tile_id === ROOT_ID ? 'Mall Root' : tile.display_name;

    if (tile.tile_kind === 'module') {
      renderLeaf(tile);
      return;
    }

    const childTiles = (tile.children_tile_ids || [])
      .map(id => state.graph.tiles[id])
      .filter(Boolean);
    renderGrid(childTiles);
  }

  function initWavePanel() {
    const host = el('wavePanelHost');
    if (!host || !window.FractalWavePanel) return;
    wavePanel = window.FractalWavePanel.createWavePanel({
      container: host,
      onClose: () => {
        state.waveOpen = false;
      },
      onReadDraft: async ({ wavelet, anchorKey }) => {
        const resp = await fetch('/api/wave/draft' + apiParams({
          tenant_id: wavelet.tenant_id,
          context_resource_id: wavelet.context_resource_id,
          audience_policy: wavelet.audience_policy,
          thread_id: wavelet.thread_id,
          anchor_key: anchorKey,
        }), { cache: 'no-store' });
        if (!resp.ok) return { authorized: false, draft: '' };
        return await resp.json();
      },
      onSaveDraft: async ({ wavelet, anchorKey, body }) => {
        const resp = await fetch('/api/wave/draft', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            ...(state.principal ? { 'X-Mall-Principal': state.principal } : {}),
          },
          body: JSON.stringify({
            principal: state.principal,
            tenant_id: wavelet.tenant_id,
            context_resource_id: wavelet.context_resource_id,
            audience_policy: wavelet.audience_policy,
            thread_id: wavelet.thread_id,
            anchor_key: anchorKey,
            body,
          }),
        });
        return resp.ok;
      },
      onSubmitDelta: async delta => {
        const w = delta.wavelet;
        const mappedOps = [];
        for (const raw of (delta.ops || [])) {
          if (raw.op === 'create_blip') {
            mappedOps.push({
              kind: 'create_blip',
              blip_id: 'b_' + String(delta.client_op_id || '').replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 32),
              thread_id: raw.thread_id || w.thread_id,
              body: raw.body,
            });
          } else if (raw.op === 'reply_inline') {
            mappedOps.push({
              kind: 'reply_inline',
              blip_id: raw.blip_id,
              thread_id: ('th_' + String(delta.client_op_id || '').replace(/[^A-Za-z0-9_-]/g, '_')).slice(0, 36),
              start_offset: 0,
              end_offset: 0,
              reply_blip_id: 'r_' + String(delta.client_op_id || '').replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 32),
              body: raw.body,
            });
          } else if (raw.op === 'edit_blip') {
            const oldBody = String(state.waveLastRoom?.blips?.[raw.blip_id]?.body || '');
            const oldLen = Array.from(oldBody).length;
            const textOp = oldLen > 0 ? [['delete', oldLen], ['insert', raw.body]] : [['insert', raw.body]];
            mappedOps.push({
              kind: 'edit_blip',
              blip_id: raw.blip_id,
              text_op: textOp,
            });
          }
        }
        const resp = await fetch('/api/wave/delta', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            ...(state.principal ? { 'X-Mall-Principal': state.principal } : {}),
          },
          body: JSON.stringify({
            principal: state.principal,
            tenant_id: w.tenant_id,
            context_resource_id: w.context_resource_id,
            audience_policy: w.audience_policy,
            thread_id: w.thread_id,
            base_version: delta.base_version,
            actor_kind: 'human',
            client_op_id: delta.client_op_id,
            ops: mappedOps,
            source_anchor: delta.source_anchor || null,
          }),
        });
        const data = await resp.json().catch(() => ({ ok: false }));
        if (!resp.ok || !data.ok) {
          if (resp.status === 403) wavePanel.revokeRoom(w.uri);
          return { ok: false };
        }
        if (data.room) {
          data.room.sourceAnchor = delta.source_anchor || null;
          state.waveLastRoom = data.room;
          wavePanel.setRoom(data.room);
        }
        return { ok: true };
      },
      onPlayback: async (wavelet, targetVersion) => {
        const resp = await fetch('/api/wave/playback' + apiParams({
          tenant_id: wavelet.tenant_id,
          context_resource_id: wavelet.context_resource_id,
          audience_policy: wavelet.audience_policy,
          thread_id: wavelet.thread_id,
          version: String(targetVersion),
        }), { cache: 'no-store' });
        const data = await resp.json().catch(() => ({ authorized: false }));
        if (!resp.ok || data.authorized !== true) {
          wavePanel.revokeRoom(wavelet.uri);
          return;
        }
        data.sourceAnchor = resolveWaveContext().sourceAnchor;
        state.waveLastRoom = data;
        wavePanel.setRoom(data);
      },
      onSearch: async (query, wavelet) => {
        const resp = await fetch('/api/wave/search' + apiParams({
          q: query,
          candidates: wavelet?.uri || '',
        }), { cache: 'no-store' });
        if (!resp.ok) return [];
        const data = await resp.json().catch(() => ({ hits: [] }));
        return data.hits || [];
      },
    });
  }

  async function init() {
    el('engineBtnHome').onclick = async () => {
      if (await refreshCallerProjection(++navigationEpoch)) return openTile(ROOT_ID);
    };
    el('engineBtnBack').onclick = goBack;
    if (el('engineBtnWave')) {
      el('engineBtnWave').onclick = () => toggleWave();
    }
    el('engineDock').onsubmit = event => {
      event.preventDefault();
      runSearch(el('engineSearchInput').value);
    };
    initWavePanel();
    await loadGraph();
    const initialTile = new URLSearchParams(window.location.search).get('tile');
    if (initialTile) {
      await openTile(initialTile, { pushHistory: false });
    } else {
      render();
    }
    window.fractalEngine = {
      getState: () => ({
        engineState: docEl.dataset.engineState || '',
        currentTileId: state.currentTileId,
        surface: state.surface,
        chapterIndex: state.chapterIndex,
        revision: state.graph?.revision ?? 0,
        historyDepth: state.history.length,
        activeMediaElements: document.querySelectorAll('video, audio').length,
        waveOpen: Boolean(wavePanel?.isOpen()),
      }),
      openTile,
      goBack,
      runSearch,
      clearSearch,
      toggleWave,
      openWaveContext,
      getWaveState: () => (wavePanel ? wavePanel.getState() : null),
      getWavePanel: () => wavePanel,
    };
  }

  init().catch(err => {
    docEl.dataset.engineState = 'error';
    el('engineBreadcrumb').textContent = 'Engine load error';
    console.error('[FractalEngine] Boot failed:', err);
  });
})();

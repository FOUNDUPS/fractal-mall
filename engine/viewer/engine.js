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
  };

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
      searchResults: state.searchResults,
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

  async function loadGraph() {
    const resp = await fetch('/api/graph' + apiParams(), { cache: 'no-store' });
    state.graph = await resp.json();
    el('engineRevision').textContent = 'rev ' + String(state.graph.revision ?? 0);
    el('engineScopeTag').textContent = state.graph.scope || 'public';
  }

  function clearSearch() {
    state.searchQuery = '';
    state.searchResults = null;
    el('engineSearchInput').value = '';
    el('engineBtnClear').hidden = true;
    el('engineSearchStatus').hidden = true;
    el('engineSearchStatus').replaceChildren();
    render();
  }

  async function runSearch(query) {
    const cleaned = String(query || '').trim();
    if (!cleaned) {
      clearSearch();
      return;
    }
    const scope = state.currentTileId !== ROOT_ID ? state.currentTileId : '';
    const resp = await fetch('/api/search' + apiParams({ q: cleaned, scope }), { cache: 'no-store' });
    const data = await resp.json();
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

    const resp = await fetch('/api/tile' + apiParams({ id: tileId }), { cache: 'no-store' });
    if (!resp.ok) {
      const denied = await resp.json().catch(() => ({ reason: 'Tile unavailable.' }));
      teardownStageMedia();
      state.currentTileId = tileId;
      renderDenied(tileId, denied.reason || 'Denied or unavailable.');
      return;
    }
    const payload = await resp.json();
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

  function goBack() {
    if (!state.history.length) {
      openTile(ROOT_ID, { pushHistory: false });
      return;
    }
    const prev = state.history.pop();
    if (prev.searchResults) {
      teardownStageMedia();
      state.currentTileId = prev.tileId || ROOT_ID;
      state.searchQuery = prev.searchQuery || '';
      state.searchResults = prev.searchResults;
      el('engineSearchInput').value = state.searchQuery;
      el('engineBtnClear').hidden = !state.searchQuery;
      render();
      return;
    }
    openTile(prev.tileId || ROOT_ID, {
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

  async function init() {
    el('engineBtnHome').onclick = () => openTile(ROOT_ID);
    el('engineBtnBack').onclick = goBack;
    el('engineDock').onsubmit = event => {
      event.preventDefault();
      runSearch(el('engineSearchInput').value);
    };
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
      }),
      openTile,
      goBack,
      runSearch,
      clearSearch,
    };
  }

  init().catch(err => {
    docEl.dataset.engineState = 'error';
    el('engineBreadcrumb').textContent = 'Engine load error';
    console.error('[FractalEngine] Boot failed:', err);
  });
})();

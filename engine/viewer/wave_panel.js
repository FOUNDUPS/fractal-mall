(function (root) {
  'use strict';

  var MAX_DRAFT_CHARS = 4000;
  var MAX_THREAD_DEPTH = 12;
  var FORBIDDEN_KEYS = { __proto__: true, constructor: true, prototype: true };
  var DENIED_TEXT = 'Room is redacted, revoked, or unavailable.';

  function sanitizeIdPart(raw, fallback) {
    var cleaned = String(raw || fallback || 'x').replace(/[^A-Za-z0-9:._-]/g, '_');
    if (!cleaned || !/^[A-Za-z0-9]/.test(cleaned)) {
      cleaned = 'x' + cleaned;
    }
    return cleaned.slice(0, 32);
  }

  function isSafeHref(raw) {
    if (typeof raw !== 'string') return false;
    var trimmed = raw.trim();
    if (!trimmed) return false;
    if (trimmed.charAt(0) === '/' && trimmed.charAt(1) !== '/') return true;
    if (!/^https?:\/\//i.test(trimmed)) return false;
    if (typeof URL === 'function') {
      try {
        var parsed = new URL(trimmed);
        return parsed.protocol === 'http:' || parsed.protocol === 'https:';
      } catch (_) {
        return false;
      }
    }
    return /^https?:\/\/[^\s"'<>]+$/i.test(trimmed);
  }

  function setAttr(node, name, value) {
    if (node && typeof node.setAttribute === 'function') {
      node.setAttribute(name, String(value));
    }
  }

  function clearChildren(node) {
    if (!node) return;
    if (typeof node.replaceChildren === 'function') {
      node.replaceChildren();
      return;
    }
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function makeEl(doc, tag, className, text) {
    var el = doc.createElement(tag);
    if (className) {
      el.className = className;
    }
    if (text !== undefined && text !== null) {
      el.textContent = String(text);
    }
    return el;
  }

  function cloneWavelet(w) {
    if (!w || typeof w !== 'object') return null;
    var tenantId = String(w.tenant_id || '');
    var resourceId = String(w.context_resource_id || '');
    var policy = String(w.audience_policy || '');
    var threadId = String(w.thread_id || 'main');
    var uri = typeof w.uri === 'string' && w.uri
      ? w.uri
      : (tenantId && resourceId && policy
        ? 'wave://' + tenantId + '/' + resourceId + '/' + policy + '/' + threadId
        : '');
    return {
      tenant_id: tenantId,
      context_resource_id: resourceId,
      audience_policy: policy,
      thread_id: threadId,
      uri: uri,
    };
  }

  function computeAnchorKey(roomState) {
    if (roomState && typeof roomState.anchorKey === 'string' && roomState.anchorKey) {
      return roomState.anchorKey;
    }
    var anchor = roomState && (roomState.sourceAnchor || roomState.source_anchor);
    if (!anchor || typeof anchor !== 'object') return 'root';
    var foundupId = anchor.foundup_id || anchor.foundupId || '';
    var tileId = anchor.tile_id || anchor.tileId || '';
    var level = anchor.level !== undefined && anchor.level !== null ? String(anchor.level) : '0';
    var ref = anchor.anchor_ref || anchor.anchorRef || '';
    return foundupId + ':' + tileId + ':' + level + (ref ? ':' + ref : '');
  }

  function formatSourceAnchor(anchor) {
    if (!anchor || typeof anchor !== 'object') return '';
    var foundupId = anchor.foundup_id || anchor.foundupId || '';
    var tileId = anchor.tile_id || anchor.tileId || '';
    var level = anchor.level !== undefined && anchor.level !== null ? String(anchor.level) : '0';
    var rev = anchor.source_revision || anchor.sourceRevision || '';
    var ref = anchor.anchor_ref || anchor.anchorRef || '';
    var parts = [];
    if (foundupId || tileId) {
      parts.push((foundupId || '?') + ' / ' + (tileId || '?'));
    }
    parts.push('L' + level);
    if (rev) {
      parts.push('@' + String(rev).slice(0, 8));
    }
    if (ref) {
      parts.push('#' + String(ref));
    }
    return parts.join(' ');
  }

  function normalizeCollectionMap(input, idField) {
    var map = new Map();
    var order = [];
    if (!input) return { map: map, order: order };
    if (Array.isArray(input)) {
      for (var i = 0; i < input.length; i++) {
        var item = input[i];
        if (!item || typeof item !== 'object') continue;
        var key = String(item[idField] || item.id || ('item_' + i));
        map.set(key, item);
        order.push(key);
      }
      return { map: map, order: order };
    }
    if (typeof input === 'object') {
      var keys = Object.keys(input);
      for (var j = 0; j < keys.length; j++) {
        var k = keys[j];
        if (FORBIDDEN_KEYS[k]) continue;
        var val = input[k];
        if (!val || typeof val !== 'object') continue;
        map.set(k, val);
        order.push(k);
      }
    }
    return { map: map, order: order };
  }

  function formatScalarValue(value) {
    if (value === null) return 'null';
    if (value === undefined) return '';
    if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
      return String(value);
    }
    try {
      return JSON.stringify(value);
    } catch (_) {
      return String(value);
    }
  }

  function renderGadgetCard(doc, gadget, fallbackLabel) {
    var card = makeEl(doc, 'div', 'wave-gadget');
    setAttr(card, 'data-wave-gadget', 'true');
    var titleText = (gadget && (gadget.kind || gadget.type || gadget.title || gadget.name)) || fallbackLabel || 'Gadget';
    var titleEl = makeEl(doc, 'div', 'wave-gadget-title', titleText);
    card.appendChild(titleEl);

    var dl = makeEl(doc, 'dl', 'wave-gadget-kv');
    if (gadget && typeof gadget === 'object') {
      var stateObj = (gadget.state && typeof gadget.state === 'object' && !Array.isArray(gadget.state))
        ? gadget.state
        : gadget;
      var keys = Object.keys(stateObj);
      for (var i = 0; i < keys.length; i++) {
        var key = keys[i];
        if (FORBIDDEN_KEYS[key]) continue;
        var dt = makeEl(doc, 'dt', 'wave-gadget-key', key);
        var dd = makeEl(doc, 'dd', 'wave-gadget-val', formatScalarValue(stateObj[key]));
        dl.appendChild(dt);
        dl.appendChild(dd);
      }
      if (stateObj !== gadget && gadget.ticket_id) {
        dl.appendChild(makeEl(doc, 'dt', 'wave-gadget-key', 'ticket_id'));
        dl.appendChild(makeEl(doc, 'dd', 'wave-gadget-val', String(gadget.ticket_id)));
      }
    }
    card.appendChild(dl);
    return card;
  }

  function createWavePanel(options) {
    if (!options || !options.container || typeof options.container.appendChild !== 'function') {
      throw new Error('createWavePanel requires a DOM container');
    }
    var container = options.container;
    var doc = container.ownerDocument || (typeof document !== 'undefined' ? document : null);
    if (!doc || typeof doc.createElement !== 'function') {
      throw new Error('createWavePanel requires a Document');
    }

    var onSubmitDelta = typeof options.onSubmitDelta === 'function' ? options.onSubmitDelta : null;
    var onPlayback = typeof options.onPlayback === 'function' ? options.onPlayback : null;
    var onSearch = typeof options.onSearch === 'function' ? options.onSearch : null;
    var onSaveDraft = typeof options.onSaveDraft === 'function' ? options.onSaveDraft : null;
    var onReadDraft = typeof options.onReadDraft === 'function' ? options.onReadDraft : null;
    var onClose = typeof options.onClose === 'function' ? options.onClose : null;

    var drafts = new Map();
    var opSeqByUri = new Map();
    var roomGeneration = 0;
    var activeRoom = null;
    var activeRoomKey = '';
    var activeAnchorKey = 'root';
    var liveVersion = 0;
    var displayVersion = 0;
    var isPlayback = false;
    var lastPlaybackDispatched = null;
    var isOpenState = false;
    var composerMode = 'create_blip';
    var targetBlipId = null;
    var targetThreadId = null;

    clearChildren(container);

    var panel = makeEl(doc, 'aside', 'wave-panel');
    setAttr(panel, 'role', 'complementary');
    setAttr(panel, 'aria-label', 'WAVE discussion panel');
    panel.hidden = true;

    // Header
    var header = makeEl(doc, 'div', 'wave-panel-header');
    var headerInfo = makeEl(doc, 'div', 'wave-panel-header-info');
    var roomBadge = makeEl(doc, 'div', 'wave-room-badge', 'Unavailable');
    var metaRow = makeEl(doc, 'div', 'wave-meta-row');
    var versionBadge = makeEl(doc, 'span', 'wave-version-badge', '');
    var anchorBadge = makeEl(doc, 'span', 'wave-anchor-badge', '');
    metaRow.appendChild(versionBadge);
    metaRow.appendChild(anchorBadge);
    headerInfo.appendChild(roomBadge);
    headerInfo.appendChild(metaRow);

    var closeBtn = makeEl(doc, 'button', 'wave-close-btn', 'Close');
    closeBtn.type = 'button';
    setAttr(closeBtn, 'aria-label', 'Close WAVE panel');
    header.appendChild(headerInfo);
    header.appendChild(closeBtn);
    panel.appendChild(header);

    // Denied banner
    var deniedBanner = makeEl(doc, 'div', 'wave-denied', DENIED_TEXT);
    setAttr(deniedBanner, 'role', 'status');
    deniedBanner.hidden = true;
    panel.appendChild(deniedBanner);

    // Authorized workspace wrapper
    var workspace = makeEl(doc, 'div', 'wave-workspace');
    panel.appendChild(workspace);

    // Participants bar
    var participantsSection = makeEl(doc, 'section', 'wave-section wave-participants-section');
    setAttr(participantsSection, 'aria-label', 'Participants');
    var participantsTitle = makeEl(doc, 'div', 'wave-section-label', 'Participants');
    var participantsList = makeEl(doc, 'div', 'wave-participants');
    setAttr(participantsList, 'role', 'list');
    participantsSection.appendChild(participantsTitle);
    participantsSection.appendChild(participantsList);
    workspace.appendChild(participantsSection);

    // Scoped search form & results
    var searchSection = makeEl(doc, 'section', 'wave-section wave-search-section');
    setAttr(searchSection, 'aria-label', 'Scoped room search');
    var searchForm = makeEl(doc, 'form', 'wave-search-form');
    var searchInput = makeEl(doc, 'input', 'wave-search-input');
    searchInput.type = 'search';
    searchInput.placeholder = 'Search room blips...';
    setAttr(searchInput, 'aria-label', 'Search room');
    var searchBtn = makeEl(doc, 'button', 'wave-btn wave-search-btn', 'Search');
    searchBtn.type = 'submit';
    var searchClearBtn = makeEl(doc, 'button', 'wave-btn wave-search-clear-btn', 'Clear');
    searchClearBtn.type = 'button';
    searchClearBtn.hidden = true;
    searchForm.appendChild(searchInput);
    searchForm.appendChild(searchBtn);
    searchForm.appendChild(searchClearBtn);
    var searchResultsBox = makeEl(doc, 'div', 'wave-search-results');
    searchResultsBox.hidden = true;
    searchSection.appendChild(searchForm);
    searchSection.appendChild(searchResultsBox);
    workspace.appendChild(searchSection);

    // History playback bar
    var playbackBar = makeEl(doc, 'section', 'wave-section wave-playback-bar');
    setAttr(playbackBar, 'aria-label', 'History playback');
    var playbackLabel = makeEl(doc, 'span', 'wave-playback-label', 'v0 / v0');
    var playbackSlider = makeEl(doc, 'input', 'wave-playback-slider');
    playbackSlider.type = 'range';
    playbackSlider.min = '0';
    playbackSlider.max = '0';
    playbackSlider.value = '0';
    setAttr(playbackSlider, 'aria-label', 'History playback version');
    var liveBtn = makeEl(doc, 'button', 'wave-btn wave-live-btn', 'Live');
    liveBtn.type = 'button';
    playbackBar.appendChild(playbackLabel);
    playbackBar.appendChild(playbackSlider);
    playbackBar.appendChild(liveBtn);
    workspace.appendChild(playbackBar);

    // Scrollable thread & blips body
    var threadBody = makeEl(doc, 'div', 'wave-thread-body');
    setAttr(threadBody, 'role', 'region');
    setAttr(threadBody, 'aria-label', 'WAVE conversation thread');
    workspace.appendChild(threadBody);

    // Gadgets container (room-level gadgets not bound to a specific rendered blip)
    var gadgetsContainer = makeEl(doc, 'div', 'wave-room-gadgets');
    gadgetsContainer.hidden = true;
    workspace.appendChild(gadgetsContainer);

    // Composer form
    var composerForm = makeEl(doc, 'form', 'wave-composer');
    var composerModeBar = makeEl(doc, 'div', 'wave-composer-mode-bar');
    var composerModeLabel = makeEl(doc, 'span', 'wave-composer-mode-label', 'New blip');
    var composerCancelTarget = makeEl(doc, 'button', 'wave-btn wave-composer-cancel', 'Cancel');
    composerCancelTarget.type = 'button';
    composerCancelTarget.hidden = true;
    composerModeBar.appendChild(composerModeLabel);
    composerModeBar.appendChild(composerCancelTarget);

    var composerInput = makeEl(doc, 'textarea', 'wave-composer-input');
    composerInput.maxLength = MAX_DRAFT_CHARS;
    composerInput.rows = 3;
    composerInput.placeholder = 'Write a WAVE blip (draft auto-saved per room)...';
    setAttr(composerInput, 'aria-label', 'Compose WAVE blip');

    var composerActions = makeEl(doc, 'div', 'wave-composer-actions');
    var composerStatus = makeEl(doc, 'span', 'wave-composer-status', '');
    var composerSubmitBtn = makeEl(doc, 'button', 'wave-btn wave-composer-submit', 'Post Blip');
    composerSubmitBtn.type = 'submit';
    composerActions.appendChild(composerStatus);
    composerActions.appendChild(composerSubmitBtn);

    composerForm.appendChild(composerModeBar);
    composerForm.appendChild(composerInput);
    composerForm.appendChild(composerActions);
    workspace.appendChild(composerForm);

    container.appendChild(panel);

    function setComposerMode(mode, blipId, threadId, initialText) {
      composerMode = mode || 'create_blip';
      targetBlipId = blipId || null;
      targetThreadId = threadId || (activeRoom && activeRoom.wavelet ? activeRoom.wavelet.thread_id : 'main');
      if (composerMode === 'edit_blip') {
        composerModeLabel.textContent = 'Editing blip ' + String(targetBlipId || '');
        composerSubmitBtn.textContent = 'Save Edit';
        composerCancelTarget.hidden = false;
        if (typeof initialText === 'string') {
          composerInput.value = initialText;
          if (activeRoomKey) {
            drafts.set(activeRoomKey, initialText);
          }
        }
      } else if (composerMode === 'reply_inline') {
        composerModeLabel.textContent = 'Inline reply to ' + String(targetBlipId || '');
        composerSubmitBtn.textContent = 'Post Reply';
        composerCancelTarget.hidden = false;
      } else {
        composerMode = 'create_blip';
        targetBlipId = null;
        composerModeLabel.textContent = 'New blip';
        composerSubmitBtn.textContent = 'Post Blip';
        composerCancelTarget.hidden = true;
      }
      if (typeof composerInput.focus === 'function' && mode !== 'create_blip') {
        composerInput.focus();
      }
    }

    function updateComposerAvailability() {
      var canWrite = !!(activeRoom && activeRoom.authorized && activeRoom.canWrite !== false && !activeRoom.readOnly && !isPlayback);
      composerSubmitBtn.disabled = !canWrite;
      composerInput.disabled = !!(activeRoom && activeRoom.authorized && (activeRoom.canWrite === false || activeRoom.readOnly));
      if (isPlayback) {
        composerStatus.textContent = 'History view (live draft preserved)';
      } else if (activeRoom && (activeRoom.canWrite === false || activeRoom.readOnly)) {
        composerStatus.textContent = 'Read-only access';
      } else {
        composerStatus.textContent = '';
      }
    }

    function renderParticipants(participants) {
      clearChildren(participantsList);
      var list = Array.isArray(participants) ? participants : [];
      if (!list.length) {
        participantsList.appendChild(makeEl(doc, 'span', 'wave-empty-hint', 'No participants listed'));
        return;
      }
      for (var i = 0; i < list.length; i++) {
        var p = list[i];
        if (!p || typeof p !== 'object') continue;
        var pid = p.participant_id || p.id || 'unknown';
        var kind = p.kind || 'human';
        var role = p.role || 'stakeholder';
        var item = makeEl(doc, 'div', 'wave-participant');
        setAttr(item, 'role', 'listitem');
        setAttr(item, 'data-participant-kind', kind);
        setAttr(item, 'data-participant-role', role);

        var nameSpan = makeEl(doc, 'span', 'wave-participant-id', pid);
        var kindBadge = makeEl(
          doc,
          'span',
          'wave-badge ' + (kind === 'agent_0102' ? 'wave-kind-agent' : (kind === 'system' ? 'wave-kind-system' : 'wave-kind-human')),
          kind
        );
        var roleBadge = makeEl(doc, 'span', 'wave-badge wave-role-badge', role);
        item.appendChild(nameSpan);
        item.appendChild(kindBadge);
        item.appendChild(roleBadge);
        if (p.delegated_by) {
          item.appendChild(makeEl(doc, 'span', 'wave-delegated-by', 'via ' + String(p.delegated_by)));
        }
        participantsList.appendChild(item);
      }
    }

    function renderSearchResults(payload) {
      clearChildren(searchResultsBox);
      if (!activeRoom || !activeRoom.authorized) {
        searchResultsBox.hidden = true;
        return;
      }
      if (payload && !Array.isArray(payload) && payload.authorized === false) {
        searchResultsBox.hidden = false;
        searchResultsBox.appendChild(makeEl(doc, 'div', 'wave-search-denied', DENIED_TEXT));
        return;
      }
      var items = Array.isArray(payload) ? payload : (payload && Array.isArray(payload.results) ? payload.results : null);
      if (!items) {
        searchResultsBox.hidden = true;
        return;
      }
      searchResultsBox.hidden = false;
      searchClearBtn.hidden = false;
      if (!items.length) {
        searchResultsBox.appendChild(makeEl(doc, 'div', 'wave-search-empty', 'No matching blips'));
        return;
      }
      for (var i = 0; i < items.length; i++) {
        var r = items[i];
        if (!r || typeof r !== 'object') continue;
        var card = makeEl(doc, 'div', 'wave-search-item');
        var head = makeEl(doc, 'div', 'wave-search-item-head',
          String(r.title || r.blip_id || r.id || 'Match') +
          (r.author_id || r.author ? ' — ' + String(r.author_id || r.author) : '')
        );
        var snippet = makeEl(doc, 'div', 'wave-search-item-body', String(r.snippet || r.body || r.text || ''));
        card.appendChild(head);
        card.appendChild(snippet);
        searchResultsBox.appendChild(card);
      }
    }

    function renderBlipsAndThreads(roomState) {
      clearChildren(threadBody);
      clearChildren(gadgetsContainer);
      gadgetsContainer.hidden = true;

      var blipNorm = normalizeCollectionMap(roomState.blips, 'blip_id');
      var threadNorm = normalizeCollectionMap(roomState.threads, 'thread_id');
      var gadgetNorm = normalizeCollectionMap(roomState.gadgets, 'gadget_id');
      var wavelet = activeRoom.wavelet;
      var rootThreadId = roomState.root_thread_id || wavelet.thread_id || 'main';
      var renderedBlipIds = new Set();
      var renderedGadgetKeys = new Set();
      var canWrite = activeRoom.canWrite !== false && !activeRoom.readOnly && !isPlayback;

      function getChildThreadsForBlip(blipId) {
        var out = [];
        for (var i = 0; i < threadNorm.order.length; i++) {
          var tid = threadNorm.order[i];
          var t = threadNorm.map.get(tid);
          if (!t) continue;
          var anchorBlip = t.parent_blip_id || t.blip_id;
          if (anchorBlip === blipId && tid !== rootThreadId) {
            out.push({ id: tid, thread: t });
          }
        }
        return out;
      }

      function renderBlipNode(blipId, blip, depth) {
        if (!blip || renderedBlipIds.has(blipId) || depth > MAX_THREAD_DEPTH) return null;
        renderedBlipIds.add(blipId);

        var card = makeEl(doc, 'article', 'wave-blip');
        setAttr(card, 'data-blip-id', blipId);

        var head = makeEl(doc, 'div', 'wave-blip-head');
        var authorText = String(blip.author_id || blip.author || 'anonymous');
        var authorEl = makeEl(doc, 'span', 'wave-blip-author', authorText);
        head.appendChild(authorEl);

        if (blip.author_kind) {
          head.appendChild(makeEl(
            doc,
            'span',
            'wave-badge ' + (blip.author_kind === 'agent_0102' ? 'wave-kind-agent' : 'wave-kind-human'),
            blip.author_kind
          ));
        }

        if (blip.version !== undefined && blip.version !== null) {
          head.appendChild(makeEl(doc, 'span', 'wave-blip-meta', 'v' + String(blip.version)));
        }
        card.appendChild(head);

        if (blip.title) {
          card.appendChild(makeEl(doc, 'div', 'wave-blip-title', blip.title));
        }

        var bodyText = blip.body !== undefined ? blip.body : (blip.text !== undefined ? blip.text : (blip.content || ''));
        card.appendChild(makeEl(doc, 'div', 'wave-blip-body', bodyText));

        if (Array.isArray(blip.links) && blip.links.length) {
          var linkRow = makeEl(doc, 'div', 'wave-blip-links');
          for (var l = 0; l < blip.links.length; l++) {
            var linkItem = blip.links[l];
            var rawHref = typeof linkItem === 'string' ? linkItem : (linkItem && linkItem.href);
            var linkLabel = (linkItem && typeof linkItem === 'object' && linkItem.label) ? linkItem.label : rawHref;
            if (isSafeHref(rawHref)) {
              var a = makeEl(doc, 'a', 'wave-blip-link', linkLabel);
              a.href = String(rawHref).trim();
              a.target = '_blank';
              a.rel = 'noopener noreferrer';
              linkRow.appendChild(a);
            } else {
              linkRow.appendChild(makeEl(doc, 'span', 'wave-blip-link-blocked', '[blocked unsafe link]'));
            }
          }
          card.appendChild(linkRow);
        }

        // Inline gadgets on blip or matched in roomState.gadgets
        if (blip.gadget && typeof blip.gadget === 'object') {
          card.appendChild(renderGadgetCard(doc, blip.gadget, 'Blip Gadget'));
        }
        if (Array.isArray(blip.gadgets)) {
          for (var bg = 0; bg < blip.gadgets.length; bg++) {
            if (blip.gadgets[bg] && typeof blip.gadgets[bg] === 'object') {
              card.appendChild(renderGadgetCard(doc, blip.gadgets[bg], 'Blip Gadget'));
            }
          }
        }
        for (var gi = 0; gi < gadgetNorm.order.length; gi++) {
          var gk = gadgetNorm.order[gi];
          var gObj = gadgetNorm.map.get(gk);
          if (gObj && (gObj.blip_id === blipId || gk === blipId)) {
            renderedGadgetKeys.add(gk);
            card.appendChild(renderGadgetCard(doc, gObj, gk));
          }
        }

        // Blip actions (reply inline / edit)
        var actions = makeEl(doc, 'div', 'wave-blip-actions');
        var replyBtn = makeEl(doc, 'button', 'wave-btn wave-blip-action-btn', 'Reply inline');
        replyBtn.type = 'button';
        replyBtn.disabled = !canWrite;
        replyBtn.addEventListener('click', (function (bid, btid) {
          return function () {
            setComposerMode('reply_inline', bid, btid);
          };
        })(blipId, blip.thread_id || rootThreadId));

        var editBtn = makeEl(doc, 'button', 'wave-btn wave-blip-action-btn', 'Edit');
        editBtn.type = 'button';
        editBtn.disabled = !canWrite;
        editBtn.addEventListener('click', (function (bid, btid, btext) {
          return function () {
            setComposerMode('edit_blip', bid, btid, String(btext || ''));
          };
        })(blipId, blip.thread_id || rootThreadId, bodyText));

        actions.appendChild(replyBtn);
        actions.appendChild(editBtn);
        card.appendChild(actions);

        // Nested inline threads anchored to this blip
        var childThreads = getChildThreadsForBlip(blipId);
        for (var ct = 0; ct < childThreads.length; ct++) {
          var entry = childThreads[ct];
          var tEl = renderThreadBlock(entry.id, entry.thread, depth + 1, bodyText);
          if (tEl) card.appendChild(tEl);
        }

        // Direct child blips via parent_blip_id without explicit thread entry
        for (var bi = 0; bi < blipNorm.order.length; bi++) {
          var childBid = blipNorm.order[bi];
          var childBlip = blipNorm.map.get(childBid);
          if (childBlip && childBlip.parent_blip_id === blipId && !renderedBlipIds.has(childBid)) {
            var childThreadContainer = makeEl(doc, 'div', 'wave-inline-thread');
            var childNode = renderBlipNode(childBid, childBlip, depth + 1);
            if (childNode) {
              childThreadContainer.appendChild(childNode);
              card.appendChild(childThreadContainer);
            }
          }
        }

        return card;
      }

      function renderThreadBlock(threadId, thread, depth, parentBodyText) {
        if (depth > MAX_THREAD_DEPTH) return null;
        var wrap = makeEl(doc, 'div', 'wave-inline-thread');
        setAttr(wrap, 'data-thread-id', threadId);

        var isCollapsed = !!(thread && thread.collapsed === true);
        if (isCollapsed) {
          setAttr(wrap, 'data-collapsed', 'true');
          var orphanReason = (thread && thread.orphan_reason) ? String(thread.orphan_reason) : 'TARGET_TEXT_DELETED';
          var indicatorText = orphanReason.indexOf('TARGET_TEXT_DELETED') !== -1
            ? orphanReason
            : 'TARGET_TEXT_DELETED (' + orphanReason + ')';
          var orphanBanner = makeEl(doc, 'div', 'wave-thread-orphan', 'Orphaned inline thread: ' + indicatorText);
          wrap.appendChild(orphanBanner);
        } else if (thread && (thread.start_offset !== undefined || thread.end_offset !== undefined)) {
          var s = Number(thread.start_offset || 0);
          var e = Number(thread.end_offset !== undefined ? thread.end_offset : s);
          var anchorInfo = 'Inline anchor [' + s + ':' + e + ']';
          if (typeof parentBodyText === 'string' && e > s) {
            var chars = Array.from(parentBodyText);
            var snippet = chars.slice(Math.max(0, s), Math.max(0, e)).join('');
            if (snippet) {
              anchorInfo += ' "' + snippet + '"';
            }
          }
          wrap.appendChild(makeEl(doc, 'div', 'wave-thread-anchor-info', anchorInfo));
        }

        var threadBlips = [];
        if (thread && Array.isArray(thread.blip_ids)) {
          for (var i = 0; i < thread.blip_ids.length; i++) {
            var bid = thread.blip_ids[i];
            if (blipNorm.map.has(bid)) {
              threadBlips.push({ id: bid, blip: blipNorm.map.get(bid) });
            }
          }
        }
        for (var j = 0; j < blipNorm.order.length; j++) {
          var candId = blipNorm.order[j];
          var cand = blipNorm.map.get(candId);
          if (cand && cand.thread_id === threadId && (!thread || !Array.isArray(thread.blip_ids) || thread.blip_ids.indexOf(candId) === -1)) {
            threadBlips.push({ id: candId, blip: cand });
          }
        }

        for (var k = 0; k < threadBlips.length; k++) {
          var node = renderBlipNode(threadBlips[k].id, threadBlips[k].blip, depth);
          if (node) wrap.appendChild(node);
        }
        return wrap;
      }

      // 1. Render root thread blips if root thread has explicit blip_ids
      var rootThread = threadNorm.map.get(rootThreadId);
      if (rootThread && Array.isArray(rootThread.blip_ids)) {
        for (var ri = 0; ri < rootThread.blip_ids.length; ri++) {
          var rbid = rootThread.blip_ids[ri];
          if (blipNorm.map.has(rbid) && !renderedBlipIds.has(rbid)) {
            var rnode = renderBlipNode(rbid, blipNorm.map.get(rbid), 0);
            if (rnode) threadBody.appendChild(rnode);
          }
        }
      }

      // 2. Render remaining root-level blips (not anchored to a child thread / parent_blip_id)
      for (var bi = 0; bi < blipNorm.order.length; bi++) {
        var bid = blipNorm.order[bi];
        if (renderedBlipIds.has(bid)) continue;
        var b = blipNorm.map.get(bid);
        var bThreadId = b.thread_id || rootThreadId;
        var bThread = threadNorm.map.get(bThreadId);
        var isInlineChild = !!(b.parent_blip_id && blipNorm.map.has(b.parent_blip_id)) ||
          !!(bThread && (bThread.parent_blip_id || bThread.blip_id) && bThreadId !== rootThreadId);
        if (!isInlineChild) {
          var bnode = renderBlipNode(bid, b, 0);
          if (bnode) threadBody.appendChild(bnode);
        }
      }

      // 3. Render any remaining threads or unrendered blips so nothing authorized is silently dropped
      for (var ti = 0; ti < threadNorm.order.length; ti++) {
        var tid = threadNorm.order[ti];
        var thr = threadNorm.map.get(tid);
        if (!thr || tid === rootThreadId) continue;
        var parentBid = thr.parent_blip_id || thr.blip_id;
        if (!parentBid || !renderedBlipIds.has(parentBid)) {
          var fallbackThread = renderThreadBlock(tid, thr, 1, '');
          if (fallbackThread) threadBody.appendChild(fallbackThread);
        }
      }

      for (var rem = 0; rem < blipNorm.order.length; rem++) {
        var remId = blipNorm.order[rem];
        if (!renderedBlipIds.has(remId)) {
          var remNode = renderBlipNode(remId, blipNorm.map.get(remId), 0);
          if (remNode) threadBody.appendChild(remNode);
        }
      }

      if (!renderedBlipIds.size) {
        threadBody.appendChild(makeEl(doc, 'div', 'wave-empty-hint', 'No blips in this WAVE room yet.'));
      }

      // Render room-level gadgets
      var hasRoomGadgets = false;
      for (var gi = 0; gi < gadgetNorm.order.length; gi++) {
        var gk = gadgetNorm.order[gi];
        if (renderedGadgetKeys.has(gk)) continue;
        hasRoomGadgets = true;
        gadgetsContainer.appendChild(renderGadgetCard(doc, gadgetNorm.map.get(gk), gk));
      }
      gadgetsContainer.hidden = !hasRoomGadgets;
    }

    function renderDeniedView() {
      activeRoom = null;
      activeRoomKey = '';
      activeAnchorKey = 'root';
      liveVersion = 0;
      displayVersion = 0;
      isPlayback = false;
      lastPlaybackDispatched = null;
      composerMode = 'create_blip';
      targetBlipId = null;
      targetThreadId = null;

      roomBadge.textContent = 'Unavailable';
      versionBadge.textContent = '';
      anchorBadge.textContent = '';
      anchorBadge.hidden = true;

      clearChildren(participantsList);
      clearChildren(threadBody);
      clearChildren(searchResultsBox);
      clearChildren(gadgetsContainer);
      searchResultsBox.hidden = true;
      searchClearBtn.hidden = true;
      searchInput.value = '';
      gadgetsContainer.hidden = true;
      composerInput.value = '';
      composerStatus.textContent = '';
      playbackSlider.min = '0';
      playbackSlider.max = '0';
      playbackSlider.value = '0';
      playbackLabel.textContent = '';

      workspace.hidden = true;
      deniedBanner.textContent = DENIED_TEXT;
      deniedBanner.hidden = false;
      panel.hidden = false;
      isOpenState = true;
      setAttr(panel, 'data-wave-authorized', 'false');
    }

    function wipeUriState(waveletUri) {
      if (!waveletUri) return;
      var prefix = waveletUri + '::';
      var keys = Array.from(drafts.keys());
      for (var i = 0; i < keys.length; i++) {
        if (keys[i].indexOf(prefix) === 0) {
          drafts.delete(keys[i]);
        }
      }
    }

    function applyReadDraftResult(result, gen, expectedKey) {
      if (gen !== roomGeneration || !activeRoom || !activeRoom.authorized || activeRoomKey !== expectedKey) {
        return;
      }
      var text = null;
      if (typeof result === 'string') {
        text = result;
      } else if (result && typeof result === 'object' && result.authorized !== false && typeof result.draft === 'string') {
        text = result.draft;
      }
      if (text !== null && (!drafts.has(expectedKey) || drafts.get(expectedKey) === '')) {
        var clipped = text.slice(0, MAX_DRAFT_CHARS);
        drafts.set(expectedKey, clipped);
        composerInput.value = clipped;
      }
    }

    function setRoom(roomState) {
      roomGeneration += 1;
      var gen = roomGeneration;

      // Save current unsent draft before switching away from previous authorized room
      if (activeRoom && activeRoom.authorized && activeRoomKey) {
        drafts.set(activeRoomKey, String(composerInput.value || '').slice(0, MAX_DRAFT_CHARS));
      }

      var wavelet = roomState && roomState.wavelet ? cloneWavelet(roomState.wavelet) : null;
      if (!roomState || roomState.authorized !== true || !wavelet || !wavelet.uri) {
        var targetUri = wavelet && wavelet.uri ? wavelet.uri : (activeRoom && activeRoom.wavelet ? activeRoom.wavelet.uri : '');
        wipeUriState(targetUri);
        renderDeniedView();
        return;
      }

      var nextAnchorKey = computeAnchorKey(roomState);
      var nextRoomKey = wavelet.uri + '::' + nextAnchorKey;
      var sameUri = !!(activeRoom && activeRoom.wavelet && activeRoom.wavelet.uri === wavelet.uri);

      var incomingVersion = Number.isFinite(Number(roomState.version)) ? Math.max(0, Math.floor(Number(roomState.version))) : 0;
      var explicitLive = roomState.liveVersion !== undefined ? roomState.liveVersion : roomState.live_version;
      if (explicitLive !== undefined && Number.isFinite(Number(explicitLive))) {
        liveVersion = Math.max(0, Math.floor(Number(explicitLive)));
      } else if (roomState.isPlayback === true && sameUri) {
        liveVersion = Math.max(liveVersion, incomingVersion);
      } else {
        liveVersion = incomingVersion;
      }
      displayVersion = incomingVersion;
      isPlayback = roomState.isPlayback === true || displayVersion < liveVersion;
      lastPlaybackDispatched = null;

      activeRoom = {
        authorized: true,
        wavelet: wavelet,
        version: displayVersion,
        liveVersion: liveVersion,
        history_hash: String(roomState.history_hash || ''),
        participants: Array.isArray(roomState.participants) ? roomState.participants : [],
        sourceAnchor: roomState.sourceAnchor || roomState.source_anchor || null,
        canWrite: roomState.canWrite,
        readOnly: roomState.readOnly,
      };
      activeAnchorKey = nextAnchorKey;
      activeRoomKey = nextRoomKey;

      deniedBanner.hidden = true;
      workspace.hidden = false;
      panel.hidden = false;
      isOpenState = true;
      setAttr(panel, 'data-wave-authorized', 'true');
      setAttr(panel, 'data-wavelet-uri', wavelet.uri);

      // Header badge & metadata
      roomBadge.textContent = wavelet.tenant_id + ' / ' + wavelet.context_resource_id + ' / ' + wavelet.audience_policy + ' / ' + wavelet.thread_id;
      var shortHash = activeRoom.history_hash ? activeRoom.history_hash.slice(0, 10) : 'genesis';
      versionBadge.textContent = 'v' + displayVersion + ' · ' + shortHash;

      var anchorStr = formatSourceAnchor(activeRoom.sourceAnchor);
      if (anchorStr) {
        anchorBadge.textContent = anchorStr;
        anchorBadge.hidden = false;
      } else {
        anchorBadge.textContent = '';
        anchorBadge.hidden = true;
      }

      // Playback bar
      playbackSlider.min = '0';
      playbackSlider.max = String(liveVersion);
      playbackSlider.value = String(displayVersion);
      playbackLabel.textContent = isPlayback
        ? ('Playback v' + displayVersion + ' / v' + liveVersion)
        : ('Live v' + liveVersion);
      liveBtn.disabled = !isPlayback;

      renderParticipants(activeRoom.participants);
      renderBlipsAndThreads(roomState);
      if (!sameUri) {
        clearChildren(searchResultsBox);
        searchResultsBox.hidden = true;
        searchClearBtn.hidden = true;
        searchInput.value = '';
        setComposerMode('create_blip', null, wavelet.thread_id);
      }

      // Restore room-partitioned draft
      var localDraft = drafts.has(nextRoomKey) ? drafts.get(nextRoomKey) : '';
      composerInput.value = localDraft;
      updateComposerAvailability();

      if (onReadDraft && !roomState.skipDraftRead && !drafts.has(nextRoomKey)) {
        try {
          var readResult = onReadDraft({
            wavelet: cloneWavelet(wavelet),
            wavelet_uri: wavelet.uri,
            anchorKey: nextAnchorKey,
            roomKey: nextRoomKey,
          });
          if (readResult && typeof readResult.then === 'function') {
            readResult.then(function (resolved) {
              applyReadDraftResult(resolved, gen, nextRoomKey);
            }, function () {});
          } else {
            applyReadDraftResult(readResult, gen, nextRoomKey);
          }
        } catch (_) {
          // Fail closed on draft read error without breaking room view
        }
      }
    }

    function revokeRoom(waveletUri) {
      var uri = waveletUri ? String(waveletUri) : (activeRoom && activeRoom.wavelet ? activeRoom.wavelet.uri : '');
      if (!uri) return;
      wipeUriState(uri);
      if (activeRoom && activeRoom.wavelet && activeRoom.wavelet.uri === uri) {
        roomGeneration += 1;
        renderDeniedView();
      }
    }

    function open() {
      panel.hidden = false;
      isOpenState = true;
    }

    function close() {
      if (activeRoom && activeRoom.authorized && activeRoomKey) {
        drafts.set(activeRoomKey, String(composerInput.value || '').slice(0, MAX_DRAFT_CHARS));
      }
      roomGeneration += 1;
      panel.hidden = true;
      isOpenState = false;
      if (onClose) {
        onClose({ uri: activeRoom && activeRoom.wavelet ? activeRoom.wavelet.uri : null });
      }
    }

    // Event wiring (strictly explicit interaction)
    closeBtn.addEventListener('click', function () {
      close();
    });

    composerCancelTarget.addEventListener('click', function () {
      setComposerMode('create_blip', null, activeRoom && activeRoom.wavelet ? activeRoom.wavelet.thread_id : 'main');
    });

    composerInput.addEventListener('input', function () {
      if (!activeRoom || !activeRoom.authorized || !activeRoomKey) return;
      var text = String(composerInput.value || '').slice(0, MAX_DRAFT_CHARS);
      drafts.set(activeRoomKey, text);
      if (onSaveDraft) {
        onSaveDraft({
          wavelet: cloneWavelet(activeRoom.wavelet),
          wavelet_uri: activeRoom.wavelet.uri,
          anchorKey: activeAnchorKey,
          roomKey: activeRoomKey,
          body: text,
        });
      }
    });

    function clearDraftAfterSubmit(submittedKey, submittedGen, submittedBody) {
      var unchangedText = String(composerInput.value || '') === String(submittedBody || '');
      if (submittedGen !== roomGeneration && !(activeRoomKey === submittedKey && unchangedText)) {
        return;
      }
      roomGeneration += 1;
      drafts.set(submittedKey, '');
      if (activeRoomKey === submittedKey && unchangedText) {
        composerInput.value = '';
        setComposerMode('create_blip', null, activeRoom && activeRoom.wavelet ? activeRoom.wavelet.thread_id : 'main');
      }
      if (onSaveDraft && activeRoom && activeRoom.authorized && activeRoomKey === submittedKey) {
        onSaveDraft({
          wavelet: cloneWavelet(activeRoom.wavelet),
          wavelet_uri: activeRoom.wavelet.uri,
          anchorKey: activeAnchorKey,
          roomKey: submittedKey,
          body: '',
        });
      }
    }

    composerForm.addEventListener('submit', function (event) {
      if (event && typeof event.preventDefault === 'function') {
        event.preventDefault();
      }
      if (!activeRoom || !activeRoom.authorized || activeRoom.canWrite === false || activeRoom.readOnly || isPlayback) {
        return;
      }
      var bodyText = String(composerInput.value || '');
      if (!bodyText.trim()) return;

      var wavelet = activeRoom.wavelet;
      var prevSeq = opSeqByUri.get(wavelet.uri) || 0;
      var nextSeq = prevSeq + 1;
      opSeqByUri.set(wavelet.uri, nextSeq);

      var clientOpId = ('op:' + sanitizeIdPart(wavelet.tenant_id, 't') + ':' + sanitizeIdPart(wavelet.thread_id, 'main') + ':v' + liveVersion + ':' + nextSeq).slice(0, 128);
      var opPayload = {
        op: composerMode,
        thread_id: targetThreadId || wavelet.thread_id,
        body: bodyText,
      };
      if (targetBlipId) {
        opPayload.blip_id = targetBlipId;
      }

      var delta = {
        wavelet_uri: wavelet.uri,
        wavelet: cloneWavelet(wavelet),
        action: composerMode,
        base_version: liveVersion,
        client_op_id: clientOpId,
        target_blip_id: targetBlipId || null,
        thread_id: targetThreadId || wavelet.thread_id,
        body: bodyText,
        ops: [opPayload],
        source_anchor: activeRoom.sourceAnchor ? Object.assign({}, activeRoom.sourceAnchor) : null,
        anchor_key: activeAnchorKey,
      };

      var submittedKey = activeRoomKey;
      var submittedGen = roomGeneration;
      if (onSubmitDelta) {
        var res = onSubmitDelta(delta);
        if (res && typeof res.then === 'function') {
          res.then(function (resolved) {
            if (!resolved || resolved.ok !== false) {
              clearDraftAfterSubmit(submittedKey, submittedGen, bodyText);
            }
          }, function () {});
        } else if (!res || res.ok !== false) {
          clearDraftAfterSubmit(submittedKey, submittedGen, bodyText);
        }
      } else {
        clearDraftAfterSubmit(submittedKey, submittedGen, bodyText);
      }
    });

    function handlePlaybackTrigger() {
      if (!activeRoom || !activeRoom.authorized || !onPlayback) return;
      var raw = Number(playbackSlider.value);
      var targetVersion = Number.isFinite(raw) ? Math.max(0, Math.min(liveVersion, Math.floor(raw))) : liveVersion;
      if (lastPlaybackDispatched === targetVersion) return;
      lastPlaybackDispatched = targetVersion;
      displayVersion = targetVersion;
      isPlayback = targetVersion < liveVersion;
      playbackLabel.textContent = isPlayback
        ? ('Playback v' + targetVersion + ' / v' + liveVersion)
        : ('Live v' + liveVersion);
      liveBtn.disabled = !isPlayback;
      updateComposerAvailability();
      onPlayback(cloneWavelet(activeRoom.wavelet), targetVersion);
    }

    playbackSlider.addEventListener('input', handlePlaybackTrigger);
    playbackSlider.addEventListener('change', handlePlaybackTrigger);

    liveBtn.addEventListener('click', function () {
      if (!activeRoom || !activeRoom.authorized) return;
      playbackSlider.value = String(liveVersion);
      lastPlaybackDispatched = null;
      displayVersion = liveVersion;
      isPlayback = false;
      playbackLabel.textContent = 'Live v' + liveVersion;
      liveBtn.disabled = true;
      updateComposerAvailability();
      if (onPlayback) {
        onPlayback(cloneWavelet(activeRoom.wavelet), liveVersion);
      }
    });

    searchForm.addEventListener('submit', function (event) {
      if (event && typeof event.preventDefault === 'function') {
        event.preventDefault();
      }
      if (!activeRoom || !activeRoom.authorized) return;
      var query = String(searchInput.value || '').trim();
      if (!query) {
        clearChildren(searchResultsBox);
        searchResultsBox.hidden = true;
        searchClearBtn.hidden = true;
        return;
      }
      if (!onSearch) return;
      var searchGen = roomGeneration;
      var res = onSearch(query, cloneWavelet(activeRoom.wavelet));
      if (res && typeof res.then === 'function') {
        res.then(function (resolved) {
          if (searchGen === roomGeneration && activeRoom && activeRoom.authorized) {
            renderSearchResults(resolved);
          }
        }, function () {});
      } else if (res !== undefined) {
        renderSearchResults(res);
      }
    });

    searchClearBtn.addEventListener('click', function () {
      searchInput.value = '';
      clearChildren(searchResultsBox);
      searchResultsBox.hidden = true;
      searchClearBtn.hidden = true;
    });

    return Object.freeze({
      setRoom: setRoom,
      revokeRoom: revokeRoom,
      setSearchResults: renderSearchResults,
      open: open,
      close: close,
      isOpen: function () { return isOpenState; },
      getDraft: function (waveletUri, anchorKey) {
        return drafts.get(String(waveletUri || '') + '::' + String(anchorKey || 'root')) || '';
      },
      getState: function () {
        return {
          open: isOpenState,
          authorized: !!(activeRoom && activeRoom.authorized),
          uri: activeRoom && activeRoom.wavelet ? activeRoom.wavelet.uri : null,
          anchorKey: activeAnchorKey,
          version: displayVersion,
          liveVersion: liveVersion,
          isPlayback: isPlayback,
          composerMode: composerMode,
          targetBlipId: targetBlipId,
        };
      },
    });
  }

  var api = Object.freeze({
    createWavePanel: createWavePanel,
    isSafeHref: isSafeHref,
  });

  if (typeof window !== 'undefined' && window) {
    window.FractalWavePanel = api;
  }
  if (root && root !== (typeof window !== 'undefined' ? window : null)) {
    root.FractalWavePanel = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);

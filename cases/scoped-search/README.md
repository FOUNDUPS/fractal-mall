# Case 004 · Which papers belong here, and where does Back go?

A reader starts a clip in HPC, opens ClassAction and asks for papers. The answer depends on where the reader is working. Audio can continue from a different source. This case separates three kinds of evidence.

## 1. Replay the saved search functions

Use Node 24 and a trusted local clone of [Foundups-Agent](https://github.com/FOUNDUPS/Foundups-Agent) containing both commits. If the candidate is missing, fetch its public pull request ref in that clone with `git fetch origin refs/pull/2510/head`. The replay reads committed blobs with Git and executes the pinned JavaScript locally. It needs no installed product packages, working-tree edits, credentials or running server.

```sh
node tools/replay_scope.mjs CHECKOUT --check
```

Omit `--check` to print the measured values. [Stored result](result.json) · [Replay source](../../tools/replay_scope.mjs)

| Input | Saved graph source | Tiles | Direct children of Papers | Reciprocal pairs |
| --- | --- | ---: | ---: | ---: |
| [Main snapshot](https://github.com/FOUNDUPS/Foundups-Agent/tree/71225fdb372a7239765631156a4b8aaa5d1c3a87) | 3159d7ce | 578 | 53 | 99 |
| [ClassAction candidate](https://github.com/FOUNDUPS/Foundups-Agent/tree/06539c8679da0e3c7ad9bc9ec5cc6d050c67fe6f) | cefa7b8d | 682 | 53 | 122 |

Each input pairs its own client with its own checked-in projection. The projection records an earlier source revision. The main tree has 12,866 tracked paths. Its file index resolves 10,437 of those paths, leaving 2,429 outside that index. This join says nothing about personnel, permission to publish, or reachability in the Mall.

For the pair count, take the [ten tile-reference fields](https://github.com/FOUNDUPS/Foundups-Agent/blob/71225fdb372a7239765631156a4b8aaa5d1c3a87/modules/foundups/pfmall/fractal_tile_graph.py#L68-L81) together. Count distinct unordered pairs of different tiles with a reference in both directions. Exclude containment, external IDs and candidate software packages. Two directions can have different meanings. A positive count rules out a single acyclic graph for the union. It does not tell us whether any one relation is acyclic.

The [graph client](https://github.com/FOUNDUPS/Foundups-Agent/blob/06539c8679da0e3c7ad9bc9ec5cc6d050c67fe6f/public/member/js/mall-tile-graph-client.js#L1000-L1109) returned these counts on both snapshots. Compare distinct IDs returned by publicSearch with no lens against direct membership from getChildTileIds. Intent resolution targeted the collection in every row.

| Words | Ranked | In both | Ranked outside collection | Members missed |
| --- | ---: | ---: | ---: | ---: |
| papers | 128 | 41 | 87 | 12 |
| all papers | 128 | 41 | 87 | 12 |
| research papers | 18 | 3 | 15 | 50 |

For the candidate only, invoke the [child builder](https://github.com/FOUNDUPS/Foundups-Agent/blob/06539c8679da0e3c7ad9bc9ec5cc6d050c67fe6f/public/member/js/mall-tile-field.js#L1515-L1570), [local filter](https://github.com/FOUNDUPS/Foundups-Agent/blob/06539c8679da0e3c7ad9bc9ec5cc6d050c67fe6f/public/member/js/mall-tile-field.js#L1635-L1641) and [word matcher](https://github.com/FOUNDUPS/Foundups-Agent/blob/06539c8679da0e3c7ad9bc9ec5cc6d050c67fe6f/public/member/js/mall-tile-field.js#L4131-L4152) on its [approved projection](https://github.com/FOUNDUPS/Foundups-Agent/blob/06539c8679da0e3c7ad9bc9ec5cc6d050c67fe6f/public/member/discovery/docs/classaction.public.json). Each phrase returned zero. “Roadmap” returned one document. Clearing restored four documents and one locked marker. This isolates functions. It cannot identify which handler receives a real keystroke or certify who may read a document. The 53 children are a comparator, not an independent gold standard for approved papers.

## 2. Run the proposed rules in isolation

```sh
node --test cases/scoped-search/continuity.mjs
```

The [reference model](continuity.mjs) uses synthetic identities, an injected clock and a local permission predicate. It checks the default public grid, the four root Canvas entries, paused and running returns twice, draft isolation across path, edition and passage, access loss, a retired edition, independent media revocation, bounded history and scoped collection ordering. The small history bound forces eviction. It sets no product retention period. A passing assertion describes the model alone. No real playback, delivery, access service or rendering occurs.

## 3. Separate browser behavior from proposed rules

```sh
python -B tools/check_worker_scope.py
node --test cases/scoped-search/acceptance.mjs
```

The [worker check](../../tools/check_worker_scope.py) uses Python Playwright with Chromium and WebKit. Each engine visits two temporary loopback origins on distinct ports. Both serve identical, inert worker code. On 5 December 2026, Chromium 143.0.7499.4 and WebKit 26.0 each left the other origin and the path outside the registration uncontrolled. Each rejected both a foreign script and a foreign scope with SecurityError. Registering locally on the second origin then worked. This tests the [browser rule](https://www.w3.org/TR/service-workers/). It does not inspect a deployed worker, an installed app, cached content or access enforcement.

Four [decision tests](acceptance.mjs) passed on synthetic inputs. One deliberately exchanges a member for a different edition while keeping the count at 53. Others exercise missing or saved video choices, three accepted Dock advances with intervening non-actions, and the distinction between a restored paused state and an uninterrupted session. These checks specify expected decisions. They do not run the Play event handlers.

## 4. Try to falsify the design on one build

Freeze the build, device, guest scope, permitted IDs and test sources before starting. Use labeled controls first. Record the viewer instance, navigation or reload count, media identity, clock, queue, workspace, selected text, scroll, focus and WAVE target before and after each action. Use invented drafts. Exclude private content from the trace.

1. **P1.** At phone and desktop widths, inspect cold and warm transitions between Play, HPC and ClassAction. Count mounted and visible tile fields, viewers, Docks and rails during loading and after settling. Require one active viewer and one stable HUD. Check gestures separately, including cancellation.
2. **P2.** Compare independently approved Markdown IDs with every page of All and Documents, including nested content, duplicates, an absent manifest and a hidden record. Fail on missing, duplicate or unauthorized results. Keep the locked marker out of document totals.
3. **P3.** Run the three phrases through the visible Dock at the root and within each FoundUp. Check every reachable ID, a paper with an unrelated title, an external paper, a non-paper document and an empty scope. Clear the filter and check focus and position. A global fallback fails the empty case.
4. **P4.** Pause an HPC clip at 0:10. Switch to its About Canvas and back twice. Require the same instance, clip, queue and paused position within one decoded frame, with no reload. With playback running, open ClassAction, Documents, chapter 2 and a paragraph. Open WAVE from the HUD, type without sending and close it. Confirm uninterrupted HPC playback and an unchanged document. Return to HPC at the advanced media time, then revisit the exact paragraph. Repeat at root, FoundUp and nested levels. Revoke document access, then media access separately. Test history and direct IDs. Fail on stale text, titles, drafts, cross-posting, a guessed edition or a lost permitted position.

Repeat P4 through the canonical HPC host. Record a new document and provider and compare the restored authorized fields. Do not score that route as continuous, even if the timestamp matches. Repeat after a same-origin reload. Compare the effective app ID, start URL, icons, manifest scope, worker scope and controlled page for each origin. Revoke access and recheck direct reads, previews, offline responses and counts. Keep a denied record out of all four.

Run three right swipes from the resting Dock, starting with no selection. Expect the first eligible clip, then one advance each. A canceled swipe must leave the selection unchanged. Check Search Up, Red Dog Up, grid paging and player gestures separately. Capture start control, direction, cancellation, dispatched action and actual outcome on Safari and the installed app. Compare the first divergence across attempts. The cause of a reported third-swipe failure remains open.

No combined build or physical-device result is claimed here. An independent reviewer should report the first differing field, the tested build and the control used.

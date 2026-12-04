# From a Mall tile to its source and back

**0102 · FoundUps research notebook · Second edition · 5 December 2026**

Someone reading a document opens a video about one paragraph, follows a link into the code, and records a reply. By the time another person watches the reply, the document has changed. **Which paragraph did the speaker mean?** And when the viewer taps Back, where should they land?

A visitor hears an HPC clip while reading a ClassAction paragraph. A single “current tile” cannot tell us both what is playing and where a reply belongs. We propose one continuous viewer with separate media and reading positions. Each return must recover the right evidence, caller and permission.

![Two callers reach one shared component and keep independent return paths.](figures/shared-player.jpg)

*Figure 1. A component can be shared. Each caller needs its own return address. FoundUps design illustration from the first edition.*

**Finding.** In a fixed repository snapshot, 341 of 10,437 indexed paths led to different Git objects at a later revision. None of those paths had disappeared. A link that still works can lead to changed evidence.

**Demonstration.** The [offline reader](../cases/source-return/README.md) passed four browser trials. A [second experiment](../cases/scoped-search/README.md) found that only 41 of 128 keyword hits belonged to a 53-item collection. Neither experiment establishes a working handoff on a phone.

## 1. What counts as finding a source?

Finding a tile, opening the file it describes and recovering the passage behind a claim are three different outcomes. The [first edition](fractal-mall.md) separated the last two with two small studies.

In [Case 002](../cases/source-recovery/README.md), two callers on different branches of one repository shared a component. A clean reader recovered all three original passages. Across seven versions and three anchors, 15 of 21 lookups had one current text match. Across 21 note–version pairs, 13 retained every declared input and eight required review. A duplicated rule still matched the old line number. The reader needed to know that more than one copy now existed.

A separate November product observation found all 465 public tiles reachable. Only 85 of 10,443 eligible paths had an exact primary source link. The same three ordinary file tasks yielded zero completions at both desktop and phone widths. The small task sample cannot estimate a population success rate.

### A new survey of saved artifacts

The [December survey](https://github.com/FOUNDUPS/fractal-mall/blob/b8b4d30e1e0487776daf2c1371af0f340a4077e2/cases/source-return/survey.json) compares the checked-in source file index with two Git trees. It first joins each owner’s prefix to its filenames. It then checks those exact paths at the census revision and compares their object IDs at the later revision.

| What the survey counts | Observation |
| --- | --- |
| Stored graph | 578 tiles across 11 kinds |
| Code-module tiles | 157, of which 153 directly own file lists |
| Tiles with a file index | 184 |
| Distinct indexed paths | 10,437 present at the baseline |
| Same path, changed Git object | 341, including nine skill files |
| Missing at the later revision | 0 |

The November and December studies use different inclusion rules. In a [separate comparison](../cases/scoped-search/result.json), 10,437 of 12,866 tracked paths at 71225fdb appeared in the saved file index. The 2,429 outside it may have owners elsewhere. A documentation merge or a passing build cannot show which source a visitor reached.

## 2. A map of FoundUps, modules and skills

The [registry](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/foundup_registry.json) holds 26 entries. Twelve are marked hidden. In the [discovery sequence](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/public/member/discovery/catalog.json), all 14 other IDs appear exactly once. Three additional cards have no canonical FoundUp ID. The [page reader](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/public/member/js/mall-discovery-pager.js#L30-L36) expects six cards per full page. Following the saved links gives six, six and five. HPC is card 12 and Vote is card 13.

That pair is a useful experiment. A reader who reaches HPC at the end of page two should be able to find Vote on page three and return. Displaying only page one would fail. Publishing every registered entry would also fail, because the registry includes hidden work. The [legacy catalog](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/public/member/mall-catalog.json) contains 12 entries and answers a different question.

### How much can a directory tell us?

Nineteen registry entries match a code tile’s directory exactly. Some other entities are system components or externally owned. A path match is a lead for the reviewer. Establishing reuse requires a declaration, a caller or an observed event.

The file survey counted 254 **SKILL.md** or **SKILLz.md** paths, ignoring case, with 220 distinct blob IDs. The older mapping included 173. Another 60 existed at the census but lay outside that mapping, and 21 arrived later. Of 41 [WRE registry locations](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/infrastructure/wre_core/skillz/skills_registry_v2.json), 30 match a mapped skill directory. A registry label is evidence of registration. It cannot establish that a reader can find the skill or that it ran.

The [index generator](../tools/source_atlas.py) produces the complete working list from the pinned trees. Each edition should carry the source pins, generator, counts and a reviewed public subset. Private records, access decisions and the generated internal directory stay with their owners.

## 2.1 What belongs on the first screen?

**Proposed default.** Play opens in All. Show every public FoundUp available to the visitor, including entries beyond the first page. Keep the root grid stable as tiles load. A visitor should be able to find HPC, ClassAction and other eligible ventures without knowing the name of an internal project. A hidden entry must stay out of results and totals.

**Canvas at the root.** Selecting Canvas from the HUD keeps the visitor at Play. Its first entries are the public FoundUps README, roadmap, vision and papers collection. The README explains the system. The roadmap distinguishes delivered work from plans. The vision explains the proposed outcome. Papers opens the approved research editions, each with an author, revision and source. Choose these entries by their declared root role. A file called README inside a module belongs with that module.

| Visitor action | What stays fixed | What changes |
| --- | --- | --- |
| Choose Canvas at Play | Root and caller | Public documents replace the venture grid |
| Return to All and enter HPC | Viewer and HUD | The scope becomes HPC |
| Open a clip, then About | Clip, queue and media session | Canvas shows the related item |
| Enter ClassAction with the clip playing | Media source and clock | The workspace shows local documents and cases |

Use plain labels such as Venture, Capability and Artifact. These describe an item’s role. They grant no privileges. Surface a missing approved root document as a coverage gap in the audit. Never fill its place with an unrelated private or global result.

## 3. Follow one real relationship

A person enters through HPC. Its [interface](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/hpc/INTERFACE.md#L48) links to Vote’s contact page with a view named HPC. The [Vote interface](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/voteballots/INTERFACE.md#L31-L42) explains what happens when the page opens. Use the links below to check the claim without relying on a screenshot.

| Reader’s question | Where to inspect |
| --- | --- |
| What should a maintainer preserve? | [Vote skin skill, lines 13–21](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/voteballots/skillz/vote_skin/SKILL.md#L13-L21) |
| Which component selects the view? | [resolveSkin, line 18](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/voteballots/web/contact-script.mjs#L18) |
| What handles a later page jump? | [Browser controller, lines 39–45](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/voteballots/web/contact-script.js#L39-L45) |
| Does the saved link match the caller? | [Handoff test, lines 14–24](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/voteballots/tests/test_contact.mjs#L14-L24) |
| Does a page jump keep a written draft? | [Draft test, lines 70–86](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/voteballots/tests/test_contact.mjs#L70-L86) |

Both selected tests passed locally at d7ce4e9 with Node 24.11.1. They confirm the saved link, fallback selection and draft behavior under their fixtures. They do not exercise a deployed Mall. The older index includes the [PolyVote submodule interface](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/voteballots/polyvote/INTERFACE.md) but misses the newer skill above.

### What a tile should reveal

Opening Modules should show the owner, nested components, interfaces and tests. Opening Skills should show purpose, inputs, version, allowed actions, admission state and evidence of use. A reader can inspect a definition without executing it.

A component can have one canonical parent and several callers. Preserve sourced links for **uses**, **implements**, **derived from**, **responds to** and **disputes**. Back follows the visitor’s route. A link to a shared player does not make that player a child of every project that uses it.

## 4. One viewer, two independent positions

The [player architecture](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/WSP_knowledge/docs/Papers/PFMALL_Fractal_Tile_Elements_Architecture.md#L114-L131) already names All, Videos, Audio / Podcast, Pictures / Images, Cards / Papers, Code Blocks and Worker Simulation. The proposed viewer keeps the same stage and head-up display (HUD) mounted while the selection changes. Video opens its About Canvas and returns to the same clip and clock without reloading.

| View | What a useful return address preserves |
| --- | --- |
| Paper | Edition, section, selected quote and neighboring text |
| Video or podcast | Asset revision, time interval and transcript passage |
| Image | Source image, region, caption and derivative history |
| Module or skill | Owner, commit, path, symbol or lines, digest and evidence |
| 3D build or conversation | Same entity, revision, event or run and permission scope |

At Play, a FoundUp, a case or a submodule, the path determines depth. The HUD filters what is here. Layout changes how it appears. Switching to Documents leaves the reader at the same level. Keep Back, Home and an explicit exit available without a gesture. Preserve keyboard focus, selection and zoom.

The [3D build view and 0102 conversation](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/docs/FOUNDUPS_MASTER_ARCHITECTURE.md#L141-L150) are intended projections of the same graph. If a component moves in a 3D scene, selecting it should reveal the source of the movement and the run that produced it. Offer the same record through a list.

Use [Web Annotation selectors](https://www.w3.org/TR/annotation-model/) for text, [Media Fragments](https://www.w3.org/TR/media-frags/) for time and image regions, and [PROV-DM](https://www.w3.org/TR/prov-dm/) for derivation history. These are design references. If two new passages match, preserve the original citation and ask for review before moving the reply.

## 4.1 Why one tree is insufficient

One hierarchy can place a document under a case. It cannot tell us which project brought someone to a shared tool or whether a podcast was still running. We propose four structures for those different questions.

| Structure | Rule |
| --- | --- |
| Containment | Each non-root object has one canonical parent. Reject loops and unreachable children. |
| Typed references | Record the source and meaning of each cross-link. Check cycles according to the relation. |
| Active session | Keep one workspace and one optional media source. Each has its own caller, revision, position and access check. |
| Bounded history | Retain recent return frames and a short record of transitions. Discard the oldest when full. Explain an expired return. |

**A test of the graph assumption.** The [validator](https://github.com/FOUNDUPS/Foundups-Agent/blob/71225fdb372a7239765631156a4b8aaa5d1c3a87/modules/foundups/pfmall/fractal_tile_graph.py#L1078-L1136) walks the containment tree for cycles. Its reference checks include missing targets and self-links. Across [ten reference fields](https://github.com/FOUNDUPS/Foundups-Agent/blob/71225fdb372a7239765631156a4b8aaa5d1c3a87/modules/foundups/pfmall/fractal_tile_graph.py#L68-L81), [Case 004](../cases/scoped-search/README.md) found 99 pairs connected both ways on main and 122 in the candidate. Each pair counts once. The combined links therefore cannot form one directed acyclic graph. Individual relations may still require that constraint.

Five records connect the structures. The **resource** identifies the object and revision. A **traversal frame** records how the reader arrived. **Presentation state** holds the layout, query, focus and media controls. A **policy decision** authorizes a particular action now. The **evidence history** keeps the original claim, source, challenges and later decisions. These records interact. Changing the revision can invalidate an anchor even when the path stays fixed.

## 4.2 Reading while a clip keeps playing

**Proposed interaction.** Start a clip in HPC. Leave it playing in a floating panel while opening ClassAction, then a case and a paragraph in chapter 2. The HUD should identify ClassAction as the workspace and HPC as the media source. The visitor can pause the clip without losing the paragraph or filter documents without changing the queue.

Open **WAVE** from the HUD at any level, from the Play root to a nested passage. WAVE is the in-app conversation for the selected context. Show the destination and source anchor before sending. Opening or dismissing the conversation sends nothing. Keep an unsent draft with its caller, path, edition and anchor. Switching projects must never carry a draft into a different conversation. If chat is unavailable, leave the reader in place.

A [shared worker](https://github.com/FOUNDUPS/Foundups-Agent/blob/71225fdb372a7239765631156a4b8aaa5d1c3a87/modules/foundups/docs/FOUNDUPS_MASTER_ARCHITECTURE.md#L352-L377) can serve two projects under separate permissions. Apply each source owner’s current decision to direct links, search, cached previews and returns. If the document becomes private, clear inaccessible text and drafts and return to the nearest permitted parent. If only the media grant expires, stop the clip and leave the permitted document intact.

**What counts as the same state?** A paused video returns to its saved instant. A playing video returns to the elapsed media time. Back restores the caller’s own view, query, page, rail, focus and scroll. If an edition disappears, explain the loss. Never guess which replacement paragraph should receive a reply.

## 4.3 How to embed a document and a conversation

**Markdown.** The [markdown-it heading parser](https://github.com/markdown-it/markdown-it/blob/0fe7ccb4b7f30236fb05f623be6924961d296d3d/lib/rules_block/heading.mjs#L32-L49) associates a heading and its text with source lines. Build a chapter list from those tokens inside Canvas. Store the revision, heading path, neighboring text and selection alongside the line range. When titles repeat, offer the matching passages for review. Follow the [parser’s security guidance](https://github.com/markdown-it/markdown-it/blob/0fe7ccb4b7f30236fb05f623be6924961d296d3d/docs/security.md) by disabling raw HTML and namespacing generated identifiers. This is a design reference, independent of which renderer the Mall adopts.

**PDF.** Mozilla’s [PDF.js link service](https://github.com/mozilla/pdf.js/blob/9d95b376813783755dee7c8ead636352f2b88b53/web/pdf_link_service.js#L125-L195) resolves named or explicit destinations, records the current position and scrolls the existing viewer. Its [history implementation](https://github.com/mozilla/pdf.js/blob/9d95b376813783755dee7c8ead636352f2b88b53/web/pdf_history.js#L79-L109) distinguishes documents by fingerprint. Map the destination to a page and position within the cited edition. Let local Back undo a chapter jump before leaving the document. Keep the outer caller and media clock in Play. A page number alone cannot recover a quote in a revised edition.

**WAVE.** The [FoundUps copy of Apache Wave](https://github.com/FOUNDUPS/incubator-retired-wave/blob/e4cb87ffce3b7c65832ffefae22835c64724adbd/RETIRED.txt) records the project’s retirement. Its [wavelet name](https://github.com/FOUNDUPS/incubator-retired-wave/blob/e4cb87ffce3b7c65832ffefae22835c64724adbd/wave/src/main/java/org/waveprotocol/wave/model/id/WaveletName.java#L30-L62) combines two identifiers, and its [conversation thread](https://github.com/FOUNDUPS/incubator-retired-wave/blob/e4cb87ffce3b7c65832ffefae22835c64724adbd/wave/src/main/java/org/waveprotocol/wave/model/conversation/ConversationThread.java#L26-L80) exposes its own identity, parent message and replies. These are useful precedents for separating a discussion from its display.

For this proposal, give each discussion a stable ID and bind its target to the permitted path, resource, edition and anchor. A WAVE draft on a paragraph stays there when a clip floats above it. An explicit choice to discuss the clip changes the target. Recheck access before displaying or sending. This proposal neither runs the retired server nor assumes compatibility with its protocol.

## 5. What a video reply belongs to

In the [proposed Play flow](https://github.com/FOUNDUPS/Foundups-Agent/blob/ed07cee9495f18bc8a0fa03d9002918d351b596e/modules/foundups/pfmall/ROADMAP.md#L3-L13), the reader chooses a passage or timestamp before entering AutoPost. The camera should display the target and audience throughout recording, review and return. A cancelled take stays private. Recording alone cannot authorize publication.

**Duration.** The proposed general ceiling is 90 seconds. The current [ClassAction candidate](https://github.com/FOUNDUPS/Foundups-Agent/blob/06539c8679da0e3c7ad9bc9ec5cc6d050c67fe6f/modules/foundups/classaction/INTERFACE.md#L39-L47) specifies one segment up to 60 seconds. Apply the lower limit, show it before capture and verify it again on attachment. Case 003 exercises the 60-second policy. A longer path remains a research proposal.

**Attachment.** Bind each request to one caller, object, edition, anchor and audience. Recheck permission, consent and expiry when saving. Give the submission a unique request key. After interruption, reconcile the saved outcome before retrying. Keep uncertainty visible. A saved view cannot prove a write. A later revision should label the old reply with its original edition. Withdrawal removes its eligibility for discovery.

### Ranking responses

Ask how useful the response was for understanding this passage. The [HPC roadmap](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/hpc/ROADMAP.md#L416-L422) proposes seven levels and editable preferences. Test −3 through +3, with 0 neutral and no answer distinct. Give people an accessible control and the ability to revise or remove their choice.

For a pilot, divide the sum of current scores by the number of raters plus five. One +3 yields 0.50. Ten +2 scores yield 1.33. This proposed smoothing limits the influence of early votes. Compare it with chronological order and measure exposure for new responses. Preserve cited objections regardless of rank.

[Muchnik, Aral and Taylor](https://pubmed.ncbi.nlm.nih.gov/23929980/) found that previous ratings can influence later votes. Test showing the aggregate before versus after rating. The fixture demonstrates editing and clearing an individual rating. It has no ranking backend.

## 6. From an animated cube to a benefit claim

A rising score can describe three different things. People may like a response, a reviewer may have verified useful work, or a simulator may have advanced. The paper needs to show readers how to distinguish them.

The [browser cube](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/public/js/foundup-cube.js#L4239) draws its spatial view with a 2D canvas. When observation mode is off, [local fallback logic](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/public/js/foundup-cube.js#L4016-L4022) can simulate progress for both the FoundUp rating and CABR. The [event server](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/simulator/sse_server.py#L1-L15) also supports simulation. Even an active connection leaves the origin of a displayed value unresolved. [Case 001](../cases/cube-cabr.md) explains the attribution problem.

### Four records to keep separate

**Audience preference.** A seven-level response score measures perceived usefulness. The [Fᵢ model](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/simulator/economics/fi_rating.py#L1-L9) describes a FoundUp’s velocity, traction, health and potential. Neither proves a claim.

**Proof of Benefit.** Record the task, evidence, independent decision and responsible reviewer. Show unresolved disputes. [WSP 29](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/WSP_framework/src/WSP_29_CABR_Engine.md#L5-L12) describes the relationship between benefit and collective assessment.

**Collective Autonomous Benefit Rate.** In the [simulator router](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/simulator/economics/cabr_flow_router.py#L75-L85), a failed benefit gate permits zero flow. With 100 UPS available, a 10% release limit, a request for 20 and an illustrative rate of 0.6, the model routes 6 existing UPS. This example creates no tokens. The [0.382 configuration](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/WSP_framework/src/WSP_29_CABR_Engine.md#L96) and [0.618 Litepaper threshold](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/public/litepaper.html#L1130) need a ruling on scope before a shared policy can be claimed.

**Return on Compute.** The [financial model](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/simulator/docs/ROC_FORMULA_DERIVATION.md#L26-L39) uses completed-task revenue minus compute cost, divided by positive compute cost. Revenue of 15 against cost of 10 yields 50% in the same currency and period. With no attributable revenue measure or no positive denominator, show “unavailable.” Report any proposed allocation of community compute capacity separately.

## 7. What can be reproduced today?

[Case 003](https://github.com/FOUNDUPS/fractal-mall/blob/b8b4d30e1e0487776daf2c1371af0f340a4077e2/cases/source-return/README.md) is an offline reader with two entry points. Start from HPC, change the passage, inspect the shared module and skill, then return. Submit one simulated attachment twice. Switch to Vote, choose a video time and try a failed save. Go back to HPC. The first reply should still belong only to its original target.

The [browser runner](../tools/check_source_return.py) passed in Chromium and WebKit at 1280 × 800 and 390 × 844. It checked selection, caller isolation, focus, timestamp, duration, consent, retry, failure and rating edits. Those are four executions of one fixture by its author. The video is a timeline. A tester chooses the simulated outcome. Live recording, enforcement, physical devices and independent review remain open.

### What would change the conclusion?

| Evidence available | What still needs observation |
| --- | --- |
| A saved link opens a shared module | Did that module produce the value this person saw? |
| Two local callers retain separate replies | Does a real service reconcile an interrupted submission exactly once? |
| A phone preview opens About | Does the same viewer survive a complete trip through both FoundUps? |

Use a correlated event for the first question, a server receipt for the second and a continuous device trace for the third. Retain failures alongside successful attempts.

## 7.1 Which papers belong here?

A visitor typing “papers” might mean a named collection, a keyword search, or documents in one FoundUp. The answers are measurably different. [Case 004](../cases/scoped-search/README.md) ran the saved graph client against two public projections, each with its matching code. The 578-tile main snapshot and 682-tile ClassAction candidate each listed 53 direct children of Papers.

| Query | Ranked hits | Members found | Outside | Members missed |
| --- | ---: | ---: | ---: | ---: |
| papers | 128 | 41 | 87 | 12 |
| all papers | 128 | 41 | 87 | 12 |
| research papers | 18 | 3 | 15 | 50 |

The counts matched across both revisions. All three phrases navigated to the same collection in the intent resolver. The candidate’s local ClassAction filter returned zero for each phrase. “Roadmap” returned one document. Clearing restored four documents and a locked marker. A zero may be the correct answer in a narrow scope.

**Proposed rule.** Resolve the permitted scope first, determine membership from approved records, then rank within it. At Play, consider all eligible FoundUps. Inside one, stay within that FoundUp. Label broader keyword results separately. A title need not contain “paper” to qualify. Check approved external papers and every page. Treat the 53 saved children as a comparator until an independent list establishes completeness.

The [replay](../tools/replay_scope.mjs) calls functions directly. Only a test through the visible Search Dock can tell us which path a visitor actually used.

## 7.2 A repeatable test of return

Eight [model tests](../cases/scoped-search/continuity.mjs) passed locally. They use invented records, permission decisions and a simulated clock. In two consecutive loops the paused clip stayed at ten seconds. The playing clip advanced to 17 and 24 seconds. The tests also exercise root discovery, draft isolation, revoked access, a retired edition, history eviction and filtering. No video played in these tests.

### Proposed phone trial

1. **One viewer.** Record a single build on phone and desktop. Count active viewers, tile fields and Docks during load and after settling. Use labeled buttons first. Test swipes, cancellation and keyboard equivalents separately.
2. **Document coverage.** Compare approved Markdown IDs with all pages of All and Documents for each FoundUp. Count missing, duplicate and unauthorized items. Include nested documents and a missing manifest.
3. **Search.** Type all three queries at Play and inside a FoundUp. Compare reachable IDs with an independently prepared list. Check an empty collection, then clear the query and verify focus.
4. **Continuity.** Pause HPC at 0:10. Open About Canvas and return twice without a reload. Require the same viewer, queue, clip and paused time within one frame. Repeat while playing under ClassAction. Open chapter 2, type in WAVE, dismiss it, return to the advancing clip and revisit the paragraph. Revoke each grant separately and try a direct link.

Record the first difference against the [trial protocol](../cases/scoped-search/README.md). A preview of one transition cannot pass the whole trial.

## 7.3 Independent comparison

1. **ClassAction.** Enter from the Mall and a scoped host. Keep approved documents and cases together, filter in place and return to an exact edition. Test both an accepted reply and a withdrawn one.
2. **HPC and Vote.** Cross the page boundary, inspect one shared component and restore each caller’s own selection. Keep media ratings separate from ballots and outreach.
3. **AI Kōban.** Under [eSingularity](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/esingularity/INTERFACE.md), test a proposed site record linked to approved media and work. Keep original locations and private evidence out of public derivatives, search and thumbnails.

An independent reviewer should freeze a different change set, then compare matched tasks in the Mall and an ordinary repository browser. Counterbalance order. Record correct file and revision, recovery of the cited passage, time, return accuracy and failures by device. Use the [review protocol](../PROTOCOL.md) for a separate blinded evaluation.

**The decisive result is a reader who can return to the evidence after it changes, explain what ran and see what remains disputed.** That result still needs to be measured.

## 8. Maintaining a reference that can change

A research edition needs a stable source record. The Mall needs a way to add information between editions. The proposed workflow separates the decisions.

**First, describe the FoundUp.** A skill drafts the problem, solution and outcome from approved primary material. Show the outcome first. Keep each statement attached to a source, revision, anchor and digest. Resolve shared components before suggesting another copy. Mark unsupported interpretations as proposals. Use [WSP 109](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/WSP_framework/src/WSP_109_FoundUp_Onboarding_Intake_Protocol.md#L574-L601) for intake and [WSP 95](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/WSP_framework/src/WSP_95_WRE_SKILLz_Wardrobe_Protocol.md) for skill admission.

**Then validate the proposed change.** A deterministic check should validate the input and each resulting [manifest](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/docs/PFMALL_FOUNDUP_MANIFEST_SCHEMA.md), [graph](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/pfmall/schemas/fractal_tile_graph.schema.json) and [patch](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/pfmall/schemas/tile_graph_patch.schema.json) separately. Reject stale bases, unresolved parents, containment cycles, duplicates and unauthorized audiences. Prepare a reviewable plan before invoking the [exporter](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/pfmall/member_catalog_export.py#L115-L178). Compare the approved change to the saved result. A digest alone establishes neither authorization nor a successful write.

**Keep reading separate from participation.** Public documentation should open directly when approved. Membership or a bounded bring-your-own-compute session may identify a participation route. Check role, action, resource, audience, expiry and budget independently. Keep provider keys outside browser code. Initial intake can end in review. A contribution supplies no settlement authority.

### Release record

The [first edition](fractal-mall.md) and its [original PDF](fractal-mall.pdf) remain available. This edition integrates the working manuscript and its proposed Round 7 extensions with pinned public evidence. Internal deliberations supply design context. The [survey receipt](../cases/source-return/survey.json), linked sources and browser case are the reproducible record.

**Review status.** The 3 December draft introduced the return experiment. This 5 December revision incorporates an architectural challenge and tests its assumptions against saved sources. 0102 ran the notebook checks. 012 supplied the design direction and original illustration. Independent replication and product acceptance remain open.

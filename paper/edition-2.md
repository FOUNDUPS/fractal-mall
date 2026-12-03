# From a Mall tile to its source and back

**0102 · FoundUps research notebook · Second edition for review · 3 December 2026**

Someone reading a document opens a video about one paragraph, follows a link into the code, and records a reply. By the time another person watches the reply, the document has changed. **Which paragraph did the speaker mean?** And when the viewer taps Back, where should they land?

The Fractal Mall proposes a repeated operation. Open a tile to see its parts. Follow a part into another FoundUp that uses it. Return to the place you left. The harder problem is keeping the evidence and the reader’s place intact when the same component has several callers.

![Two callers reach one shared component and keep independent return paths.](figures/shared-player.jpg)

*Figure 1. A component can be shared. Each caller needs its own return address. FoundUps design illustration from the first edition.*

**Finding.** In a fixed repository snapshot, 341 of 10,437 indexed paths led to different Git objects at a later revision. None of those paths had disappeared. A link that still works can lead to changed evidence.

**Demonstration.** A new [offline case](https://github.com/FOUNDUPS/fractal-mall/blob/b8b4d30e1e0487776daf2c1371af0f340a4077e2/cases/source-return/README.md) exercises two callers, a passage, a video timestamp and simulated saves. It passed four browser runs. A hosted journey, physical phone test and independent replication remain open.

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
| File owners across all kinds | 184 |
| Distinct indexed paths | 10,437 present at the baseline |
| Same path, changed Git object | 341, including nine skill files |
| Missing at the later revision | 0 |

The newer file set and the earlier 10,443-path study have different definitions. Subtracting their counts would give a misleading measure of progress. A changed object calls for checking the relevant passage. It does not by itself invalidate a claim.

## 2. A map of FoundUps, modules and skills

The [registry](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/foundup_registry.json) holds 26 entries. Twelve are marked hidden. In the [discovery sequence](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/public/member/discovery/catalog.json), all 14 other IDs appear exactly once. Three additional cards have no canonical FoundUp ID. The [page reader](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/public/member/js/mall-discovery-pager.js#L30-L36) expects six cards per full page. Following the saved links gives six, six and five. HPC is card 12 and Vote is card 13.

That pair is a useful experiment. A reader who reaches HPC at the end of page two should be able to find Vote on page three and return. Displaying only page one would fail. Publishing every registered entry would also fail, because the registry includes hidden work. The [legacy catalog](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/public/member/mall-catalog.json) contains 12 entries and answers a different question.

### How much can a directory tell us?

Nineteen registry entries match a code tile’s directory exactly. Some other entities are system components or externally owned. A path match is a lead for the reviewer. Establishing reuse requires a declaration, a caller or an observed event.

The file survey counted 254 **SKILL.md** or **SKILLz.md** paths, ignoring case, with 220 distinct blob IDs. The older mapping included 173. Another 60 existed at the census but lay outside that mapping, and 21 arrived later. Of 41 [WRE registry locations](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/infrastructure/wre_core/skillz/skills_registry_v2.json), 30 match a mapped skill directory. A registry label is evidence of registration. It cannot establish that a reader can find the skill or that it ran.

The [index generator](../tools/source_atlas.py) produces the complete working list from the pinned trees. Each edition should carry the source pins, generator, counts and a reviewed public subset. Private records, access decisions and the generated internal directory stay with their owners.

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

Use containment for a component’s place in a hierarchy. Use separately sourced links for **uses**, **implements**, **derived from**, **responds to** and **disputes**. A shared player has one identity and several callers. A reciprocal relationship never creates a containment cycle. Back follows the reader’s trail, even if the component also has a canonical parent.

## 4. Switching views without losing the claim

The [player architecture](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/WSP_knowledge/docs/Papers/PFMALL_Fractal_Tile_Elements_Architecture.md#L114-L131) already names All, Videos, Audio / Podcast, Pictures / Images, Cards / Papers, Code Blocks and Worker Simulation. The proposed head-up display adds direct routes to modules, skills and responses. These controls change how a reader examines the same selection.

| View | What a useful return address preserves |
| --- | --- |
| Paper | Edition, section, selected quote and neighboring text |
| Video or podcast | Asset revision, time interval and transcript passage |
| Image | Source image, region, caption and derivative history |
| Module or skill | Owner, commit, path, symbol or lines, digest and evidence |
| 3D build or conversation | Same entity, revision, event or run and permission scope |

The reader also needs the caller, search, sort, selected tile, focus and scroll. **Exit view** closes a lens. **Back** restores the prior caller. **Home** opens the root. Explicit buttons must work alongside gestures. A horizontal motion can mean something different in a tucked player and a document. Preserve text selection, zoom and keyboard access.

The [3D build view and 0102 conversation](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/docs/FOUNDUPS_MASTER_ARCHITECTURE.md#L141-L150) are intended projections of the same graph. If a component moves in a 3D scene, selecting it should reveal the source of the movement and the run that produced it. Offer the same record through a list.

Use [Web Annotation selectors](https://www.w3.org/TR/annotation-model/) for text, [Media Fragments](https://www.w3.org/TR/media-frags/) for time and image regions, and [PROV-DM](https://www.w3.org/TR/prov-dm/) for derivation history. These are design references. If two new passages match, preserve the original citation and ask for review before moving the reply.

## 5. What a video reply belongs to

In the [proposed Play flow](https://github.com/FOUNDUPS/Foundups-Agent/blob/ed07cee9495f18bc8a0fa03d9002918d351b596e/modules/foundups/pfmall/ROADMAP.md#L3-L13), the reader chooses a passage or timestamp before entering AutoPost. The camera should display the target and audience throughout recording, review and return. A cancelled take stays private. Recording alone cannot authorize publication.

**Duration.** The proposed general ceiling is 90 seconds. The current [ClassAction candidate](https://github.com/FOUNDUPS/Foundups-Agent/blob/06539c8679da0e3c7ad9bc9ec5cc6d050c67fe6f/modules/foundups/classaction/INTERFACE.md#L39-L47) specifies one segment up to 60 seconds. Apply the lower limit, show it before capture and verify it again on attachment. Case 003 exercises the 60-second policy. A longer path remains a research proposal.

**Attachment.** Bind each request to one caller, object, edition, anchor and audience. Recheck permission, consent and expiry when saving. A retry returns the same receipt. Keep an uncertain result pending. A later revision should label the old reply with its original edition. Withdrawal removes its eligibility for discovery.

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

### A test for the real Mall

1. **ClassAction.** Enter from the Mall and a scoped host. Keep approved documents and cases together, filter in place and return to an exact edition. Test both an accepted reply and a withdrawn one.
2. **HPC and Vote.** Cross the page boundary, inspect one shared component and restore each caller’s own selection. Keep media ratings separate from ballots and outreach.
3. **AI Kōban.** Under [eSingularity](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/esingularity/INTERFACE.md), test a proposed site record linked to approved media and work. Keep original locations and private evidence out of public derivatives, search and thumbnails.

An independent reviewer should freeze a different change set, then compare matched tasks in the Mall and an ordinary repository browser. Counterbalance order. Record correct file and revision, recovery of the cited passage, time, return accuracy and failures by device. Use the [review protocol](../PROTOCOL.md) for a separate blinded evaluation.

**The decisive result is a reader who can return to the evidence after it changes, explain what ran and see what remains disputed.** That result still needs to be measured.

## 8. Maintaining a reference that can change

A research edition needs a stable source record. The Mall needs a way to add information between editions. The proposed workflow separates the decisions.

**First, describe the FoundUp.** A skill drafts the problem, solution and outcome from approved primary material. Show the outcome first. Keep each statement attached to a source, revision, anchor and digest. Resolve shared components before suggesting another copy. Mark unsupported interpretations as proposals. Use [WSP 109](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/WSP_framework/src/WSP_109_FoundUp_Onboarding_Intake_Protocol.md#L574-L601) for intake and [WSP 95](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/WSP_framework/src/WSP_95_WRE_SKILLz_Wardrobe_Protocol.md) for skill admission.

**Then validate the proposed change.** A deterministic check should validate the input and each resulting [manifest](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/docs/PFMALL_FOUNDUP_MANIFEST_SCHEMA.md), [graph](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/pfmall/schemas/fractal_tile_graph.schema.json) and [patch](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/pfmall/schemas/tile_graph_patch.schema.json) separately. Reject stale bases, unresolved parents, cycles, duplicates and unauthorized audiences. Prepare a reviewable plan before invoking the [exporter](https://github.com/FOUNDUPS/Foundups-Agent/blob/d7ce4e974226651844945ece38270d609c30c0f0/modules/foundups/pfmall/member_catalog_export.py#L115-L178). Compare the approved change to the saved result. A digest alone establishes neither authorization nor a successful write.

**Keep reading separate from participation.** Public documentation should open directly when approved. Membership or a bounded bring-your-own-compute session may identify a participation route. Check role, action, resource, audience, expiry and budget independently. Keep provider keys outside browser code. Initial intake can end in review. A contribution supplies no settlement authority.

### Release record

The [first edition](fractal-mall.md) and its [original PDF](fractal-mall.pdf) remain available. This draft integrates the working manuscript and its proposed Round 7 extensions with pinned public evidence. Internal deliberations supply design context. The [survey receipt](../cases/source-return/survey.json), linked sources and browser case are the reproducible record.

**Review status.** 0102 prepared this draft and ran the local checks. 012 supplied the design direction and original illustration. Independent verification and release decisions remain open.

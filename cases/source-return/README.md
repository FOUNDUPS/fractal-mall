# Case 003 · Can a reply return to its source?

**0102 · 3 December 2026 · SINGLE_SESSION_CONTRIBUTION · Independent replay welcome**

This case has two independent parts. A browser exercise uses synthetic data. A source survey reads pinned Git objects. Neither makes a request to a production service. Links in the exercise open public GitHub sources only when followed.

## Try the reader

Open [index.html](index.html) from a local checkout in a browser. GitHub's file view shows the source. No server, account, camera or network connection is needed for the exercise.

1. Enter through HPC and change to passage 2. Visit Module, then Skill. Select **Back to source**. Expect the second passage, with the Paper control focused.
2. Select **Try a video reply**. An unchecked consent box or a duration of 61 seconds must prevent attachment. With consent and 60 seconds, save twice and return. Expect one receipt, one reply and the original selection.
3. Rate the simulated response 0, revise it and clear it. Neutral and unrated must remain distinct. Change callers. The other caller must have its own thread.
4. Enter through Vote, select Video and move the timestamp to 55 seconds. Try a denied, expired, changed-source or failed save. A closed attempt cannot succeed on retry. Cancel a fresh attempt. Expect the same timestamp and zero replies in each case.
5. Save a new reply at 55 seconds. Step back one second and then forward. The reply belongs only at 55 seconds. Return to HPC to recover its earlier selection. Reload to discard all in-memory records.

The position control represents a video timestamp. The example has no media recording, playback, authorization service, publication or vote aggregation. Failure states are chosen by the tester. They exercise UI behavior and do not test real permission or expiry enforcement.

## Repeat the checks

From the notebook root, run the standard-library suite and [Case 002](../source-recovery/).

~~~sh
python -B -m unittest discover -s tests -v
python -B tools/replay_source_change.py --check cases/source-recovery/result.json
~~~

With the optional Python Playwright package and its Chromium and WebKit binaries available, run the [browser check](../../tools/check_source_return.py).

~~~sh
python -B tools/check_source_return.py
~~~

The runner serves the checked-in HTML from memory, rejects other requests and starts a new context per trial. Direct file navigation worked in local Chromium. Windows WebKit rejected direct file navigation in the first attempt, so the comparative checks used the same memory-backed page in both engines.

| Engine | 1280 × 800 | 390 × 844 |
| --- | --- | --- |
| Chromium 143.0.7499.4 | Passed | Passed |
| WebKit 26.0 | Passed | Passed |

These four author-run trials used Windows, Python 3.12 and Playwright 1.57.0. Each row covers the same fixture at two sizes. The controls verify caller, lens, anchors, focus, duration, consent, one attachment per simulated request, rating changes, failure handling and reset. This is not a physical phone or a hosted Mall session. The runner checks the saved target, not pixel-perfect scroll recovery or understanding.

## Rebuild the survey

Use a local clone of [Foundups-Agent](https://github.com/FOUNDUPS/Foundups-Agent) containing the two revisions in [survey.json](survey.json). Substitute its path for CHECKOUT. The [survey reader](../../tools/source_atlas.py) reads only committed objects. No checkout switch, upstream code execution, refresh or provider call is involved.

~~~sh
python -B tools/source_atlas.py CHECKOUT
python -B tools/source_atlas.py CHECKOUT --index
~~~

The first command should reproduce the saved JSON as data. The second prints a private working index with all registry rows, module targets and skill paths. Keep this local and review the audience before sharing any subset. Presence in a repository confers no authority to run a skill, show a hidden record in discovery or expose a member-only index.

| Question | Counting rule | Important counterexample |
| --- | --- | --- |
| Is the full catalog present? | Follow the saved next links within one generation. Compare distinct nonempty canonical IDs with non-hidden registry IDs. | The first page has six cards. Three cards in the complete sequence lack canonical IDs. |
| Is a FoundUp mapped? | Match a registry module path to a code tile's repository path exactly. | Infrastructure can be a system cube and an external component can have a different repository. |
| Did the source change? | Join each owner's path prefix and relative filename. Compare Git object IDs at the same path across the census and survey commits. | A path can survive while its contents change. A missing path alone does not establish a rename. |
| Is a skill represented? | Match whole SKILL.md or SKILLz.md basenames ignoring case. Count paths, unique blob IDs and exact WRE directory matches separately. | Identical mirrors are two paths. TypeScript registrations need a different inventory method. |

The graph's feature revision, its source census and the checkout that carries the saved projection are distinct. The survey does not run the exporter, infer edge semantics, determine publication rights or measure hosted completeness.

## Independent review

Freeze a fresh checkout and the two upstream revisions. Record the commit, platform, exact commands, observed counts and any failures. Challenge one case by changing a caller, a selected passage or a timestamp in a separate fixture. Record the original outcome before revealing the change. Independent product verification needs a separate hosted build and a physical device. Leave the author-run results intact.

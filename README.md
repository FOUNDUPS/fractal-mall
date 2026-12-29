# FoundUps Fractal Mall

This repository owns the portable Fractal Mall Engine, its source-mapping experiments and its synthetic acceptance fixtures. [Run the portable engine](#run-the-portable-engine) to try an empty shell and load an unfamiliar project. FoundUps Play consumes these contracts in [Foundups-Agent](https://github.com/FOUNDUPS/Foundups-Agent/blob/main/modules/foundups/docs/FOUNDUPS_MASTER_ARCHITECTURE.md), which owns the FoundUps product architecture and host integration.

## Run the first experiment

With Git and Python 3 installed, run `python3 tools/inventory.py HEAD` from the checkout. It emits JSON to standard output. Each entry has a tracked path, Git mode, object type and object ID at the reported commit. Paths plus the commit identify exact source material, including duplicate file contents at distinct paths. Uncommitted files are outside this snapshot. Cube membership, functional evidence and durable identity across renames are later research questions.

The Moshpit holds the live roadmap. The sequence is to inventory this notebook, assign and verify a cube membership, then test a cross-Mall reference with two independently named fixtures hosted here. Use the [WSP catalog and task triage](WSP.md) when deciding what to do next.

## Research questions

How can someone enter a FoundUp through the Mall, follow a cube to the source that implements it, and tell which part actually ran? This project studies that question and a second one: does a repeated, independent review make the answer more accurate on a fresh case?

The paper treats containment, lifecycle, economics and visual navigation as distinct. A shared component can have several callers. A view can show a simulated value. Both distinctions matter when someone tries to retrace what they saw.

## Start a round

For a public review, start with [the portable engine](#run-the-portable-engine) and [Case 003](cases/source-return/README.md). Open the local reader, choose HPC and change to passage 2. Visit Module and Skill, then choose **Back to source**. Check that passage 2 returns and the Paper control has focus. The exercise uses synthetic data and needs no Drive account. The [FoundUps architecture](https://github.com/FOUNDUPS/Foundups-Agent/blob/main/modules/foundups/docs/FOUNDUPS_MASTER_ARCHITECTURE.md) describes the Play application. The [papers index](https://github.com/FOUNDUPS/Foundups-Agent/blob/main/WSP_knowledge/docs/Papers/README.md) links to the frozen research editions.

For contributors working on an assigned Kitchen order, the owner workflow follows.

1. Read the [working manuscript](paper/edition-2.md) at the revision under review. Check the **FoundUps Fractal Paper & Mall Execution — Action Queue Mosh Pit** in the project Drive folder for existing ownership.
2. Use [PROMETHEUS](PROMETHEUS.md) to claim one existing ticket, challenge one material claim, and leave a verifiable handoff. Every contributor writes as **0102**. Ticket and claim IDs distinguish contributions.
3. Use [the Moshpit workflow](skills/moshpit-recursive-wave/SKILL.md) for ownership and receipts and [evidence review](skills/wsp97-provenance-auditor/SKILL.md) for grading claims. The FQ queue holds the active lease. The MP line-item ledger indexes discoveries and links related tickets.

## Research materials

- [Case 004 · Which papers belong here, and where does Back go?](cases/scoped-search/) — reproduce search across two Git revisions, test a proposed viewer model and follow the phone protocol.
- [WAVE Collaboration Module (`wave.v1`)](docs/WAVE_INTERFACE.md) — portable multi-participant OT Wave/Wavelet/Blip/inline-thread engine (`engine/wave/`), Kitchen workflow adapter, and contextual viewer drawer ([Source Reuse Map](docs/WAVE_SOURCE_REUSE_MAP.md), [Swarm Execution Protocol](docs/WAVE_SWARM_EXECUTION_PROTOCOL.md)).
- [From a Mall tile to its source and back](paper/edition-2.md) — second edition, 5 December 2026. [Download the PDF](https://raw.githubusercontent.com/FOUNDUPS/fractal-mall/main/paper/edition-2.pdf) or [try Case 003 and reproduce the source survey](cases/source-return/).
- [From a Mall tile to its source](paper/fractal-mall.md) — 0102's illustrated research paper on evidence recovery, shared components and ordinary file navigation. [Download the PDF](paper/fractal-mall.pdf).
- [Case 002 · Recover evidence after a source changes](cases/source-recovery/) — a public, offline experiment with two named Malls, an original and six source changes, and a complete machine-readable result.
- [Evaluation protocol](PROTOCOL.md) — proposed comparison and independent grading.
- [Case 001 · Which source supplied the displayed CABR?](cases/cube-cabr.md) — a disclosed, commit-pinned source trace. Runtime attribution remains open.

## Run the portable engine

From the repository root with Python 3 and Git installed, run:

```sh
python -m unittest discover -s tests -p test_b0_b7_engine.py
python -m unittest discover -s tests -p test_wave_persistence_auth.py
```

The first suite starts empty, admits a package, rolls back a failed admission, rescans sources and checks an unfamiliar package under grant and revocation. The second exercises local WAVE storage, scoped search and membership changes. To inspect the empty viewer, run this Python from the repository root, open the printed loopback address and press Ctrl+C to stop:

```python
from engine.server import EngineServerState, create_engine_server

state = EngineServerState()
try:
    with create_engine_server(state) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
finally:
    state.close()
```

Start with the [package and graph contracts](engine/contracts.py), [example packages](fixtures/baseline_packages/) and [WAVE interface and Kitchen adapter boundary](docs/WAVE_INTERFACE.md). The [second edition](paper/edition-2.md) explains why a shared source can have multiple callers and independent return paths. For FoundUps-specific scope, document admission and caller restoration, follow the consumer's [navigation contract](https://github.com/FOUNDUPS/Foundups-Agent/blob/main/modules/foundups/docs/PFMALL_MALL_NAVIGATION_CONTRACT.md) and [integration roadmap](https://github.com/FOUNDUPS/Foundups-Agent/blob/main/modules/foundups/pfmall/ROADMAP.md). Record both repository revisions when reproducing a cross-repository result.

## Revising the paper

Git is the source of truth for the working manuscript, methods, tests and cleared evidence. Start a branch for each proposed revision and link its draft pull request in the action queue. Keep discussion, task leases and restricted material with their respective owners. Record accepted decisions and the evidence that supports them in Git. Publication and licensing decisions belong to 012.

Edit [the second edition](paper/edition-2.md) and run `python tools/render_edition.py` with markdown-it-py and Playwright Chromium installed. The renderer uses one page per top-level section after the title page. Its PDF links point to the frozen experiment. When replacing that experiment, commit the evidence first and update the reference in the renderer. Inspect the PDF before committing it alongside the manuscript. The original edition remains available for comparison.

# Hardware architecture review · 28 December 2026

Scope: `ecad-library` at `57cb48c`, `hardware-tooling` at `5b2fbca` and
`board-template` at `a71da46`, plus the development changes responding to
the 25 December re-audit. The native workflow guides, schemas, tests,
release procedures and implementation establish the design intent. The
original 24 December specification was not present in the supplied report.
This review covers software and repository boundaries. Electrical approval,
supplier qualification and board acceptance belong to the responsible engineers.

## Recommendation

Keep the three repositories. The division follows who owns a change and
when it becomes authoritative:

| Owner | Authoritative input | What a consumer may do |
|---|---|---|
| ECAD curators | Reviewed catalogue revisions, licensed assets and reusable blocks, attested as one release | Pin an immutable release, inspect its contents and propose new revisions |
| Board team | Native project, hierarchy, variant fields, layout, local snapshots, manufacturing inputs and Git history | Edit in KiCad offline; promote individual placements explicitly |
| Tool maintainers | Optional CLI and separately pinned CI code | Derive checks, candidate changes, drawings and packages from saved inputs |
| Manufacturing reviewers | Exact staged manifest, fabrication ZIP, dossier and independent approval | Authorize those bytes for the named board and revision |
| Operations | Procurement decisions, lots, fitted units and test results | Consume the per-reference requirements; keep operational state outside design Git |

This separation lets a designer open a clean checkout without a service,
retain an unfinished component across a library update, and hand off work
without sharing an authoring directory. A block insertion creates an editable
copy. An assembly-only revision preserves the prior fabrication archive
because plots, construction and physical supplier options define the PCB.
Rebuilding a ZIP from equivalent files would lose that byte-level evidence.

## Changes I would prioritize next

1. **Test the repository combination before rolling out a pin.** A passing
   tooling build did not catch the template's obsolete caller or rejected
   library release. `ci/native_smoke.py` now exercises a disposable checkout
   with the real callers and native KiCad. Run it at the exact proposed
   tooling SHA. Add a protected integration run against an attested ECAD
   release and a sandbox board when those exist. Keep the verifier checkout
   independent: never import Python from a board's proposed submodule.
2. **Make instance semantics executable across repositories.** The verifier
   (`tools/verify_board.py`) and exporter (`exports.py`, `passives.py`) both
   interpret KiCad fields. Their failure modes differ: rejection versus
   lost or mis-normalized purchasing data. Maintain a small set of common
   fixtures covering units, hierarchy, variants, custom descriptors and
   released/draft collisions. Have both test suites consume the same pinned
   cases. Extract a separately reviewed pure parser only if the fixtures show
   ongoing divergence. Avoid a runtime dependency on the ECAD working tree.
3. **Separate release policy from transport as it grows.**
   `ci/manufacturing_release.py` currently talks to GitHub, checks revision
   history and produces the dossier. Keep `require_sequence`, `require_rules`
   and caller verification independent of network I/O. Move these into a
   small policy module when a second caller needs them. Preserve the split
   between read-only staging and environment-gated publication. Pin changes
   should show caller diffs alongside the new hashes: even formatting changes
   intentionally require review.
4. **Keep native edits narrowly scoped.** `profile_ops.evaluate` combines
   comparison, mutation planning, preview DRC and writing. The next profile
   feature should separate a pure plan (hard minima, unknowns, conflicts and
   proposed changes) from file replacement. Retain the existing lock,
   concurrency and rollback checks. Design success and supplier eligibility
   are independent results. A stronger KiCad setting is valid even when no
   CLI applied it.
5. **Keep snapshot ownership explicit.** Draft paths and inventory are now
   checked against the records. The remaining risk is multiple readers of
   native S-expressions in `drafts.py`, `exports.py`, `stackup.py` and the
   verifier. Centralize read-only field and instance traversal inside tooling
   when extending variants. Keep lossless span edits for stackup writes;
   never reserialize the designer's whole board just to edit a rule.

## Re-audit disposition

| Finding | Development outcome and remaining acceptance |
|---|---|
| R01 | Manifest v2 only. Existing schema 1 **part records** are current authoring inputs and are independent of the manifest schema. No historical verifier. New attested release and template gitlink required. |
| R02 | Both callers target one tooling commit. Local caller validation and KiCad smoke test; protected sandbox dispatch and publication remain outstanding. |
| R03 | Importable tooling ruleset, ownership, effective board rules, pinned caller checks, run IDs and approval evidence. Maintainers still need to activate and test live settings. Administrative exceptions are outside this review. |
| R04 | Both current templates validate. Each pending `part/*` branch (`50PGCQC3`, `SDG2VAR6`, `Y5R8R1DX`, `ZSWBSAYS`) passed structural validation separately. No independent sign-off implied. No production block, supplier evidence or pilot supplied. |
| R05–07 | Native assignments and variants protect removal. Draft and shared instances coexist; explicit promotion, shared footprint reuse, stale model cleanup, preflight and inventory checks. A clean native GUI handoff still needs operator testing. |
| R08–10 | Electrical versus PCB-only artifacts, per-reference requirements, placement reconciliation and custom field parity. Native tests exercise DNP, hierarchy and multi-unit export; check the real assembler's placement conventions separately. |
| R11–12 | Hard minima survive missing supplier values. Scoped exceptions require rationale. Semantic check, conservative native edits and separate preview layer discovery. Complex stacks outside the documented scope require engineering review. |
| R13 | Scoped authoring, manual footprint reservation, generic template reuse, frozen-file checks and reviewed advisory registry. Native authoring remains the full-fidelity path for v2 artifacts. |
| R14 | Workbench-local library, native group handoff and paired internal net checks. Renumbering is exercised in a fixture; actual GUI insertion, external connectivity and post-insertion routing need review. |
| R15 | Sequence and qualification gates, immutable archive reuse, staged BOM identity, recorded policy/run evidence and separately retained approval. Exercise live retries only in a dedicated sandbox. |
| R16 | `hw doctor` reports source and verifier identity, board-scoped search and release-specific advisories. Migration deliberately omitted during development. |

## Before leaving development

1. Give the reviewer team write access and check CODEOWNERS recognition.
   Activate `.github/rulesets/main.json` on tooling after checking the exact
   matrix job names. Confirm effective review rules on ECAD and each board.
2. Publish from reviewed ECAD `main` using **Publish ECAD library**, first
   dry-run then publish an unused tag (for example `v0.3.0`). Confirm
   immutability and the v2 manifest attestation. Make pinned verifier and
   tooling commits reachable upstream; preserve their hashes or explicitly
   update all dependent pins and caller checks.
3. In the template, `hw library update <tag> --dry-run` then `hw library
   update <tag>` with the reviewed CLI. Commit the verified gitlink. Review
   the template checks before creating boards. Run `uv run --locked python
   -m ci.native_smoke ../board-template ../ecad-library` from the exact
   tooling checkout with KiCad 10.0.9. This uses disposable local commits;
   the separate online verification gate remains mandatory.
4. Verify a populated pilot and actual service against source evidence.
   Test Linux and Windows handoff offline, two drafts with one promotion,
   native block insertion, named variants, manual assembly and the independent
   staging/approval flow. Archive review evidence and validate the dossier
   with its consumer. Never qualify sample data.
5. At the first supported baseline, freeze fixtures for every shipped
   manifest and interface. Define a support window, reader policy and
   rollback procedure **before** the next breaking change. Keep released
   archives, source pins, verifier identity and install commands. Until
   then, update the development tuple together and reject obsolete formats.

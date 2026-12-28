# Native hardware workflows

Hardware Tools (`hw`) is optional. KiCad 10 and Git are sufficient to open,
edit and commit a board with its exact shared-library pin. Online review,
release attestation and publication still require GitHub. Do not treat a local
export or a green local check as manufacturing approval.

For rollout order, support boundaries and the architectural rationale see
the [architecture review](architecture-audit.md). Record the board SHA,
ECAD release tag and commit, independent verifier SHA, tooling SHA and
KiCad version with each review. `hw doctor` reports the verifier and
installed source commit for Git installs or editable checkouts. A wheel
without source metadata reports `unavailable`.

## Board designer

### New board

1. Create a repository from `board-template`, clone it and inspect
   `git ls-tree HEAD design/ecad-library`. The template normally includes the
   approved submodule pin and portable KiCad library tables.
2. With `hw`, run `hw board init <assigned-ID> --name ...`; without it, rename
   the four same-stem KiCad project files and set `DESIGN_ID`, `PCB_REV`,
   `DESIGN_NAME` and drawing credits in KiCad. The team assigns IDs; syntax
   validation does not reserve one.
3. Use a short feature branch for work. Add sheets and edit the PCB in KiCad.
   Run ERC, DRC and **Update PCB from Schematic** as appropriate. Coordinate
   concurrent PCB editing and resolve geometry conflicts manually.
   Instance values and fields belong to the board. A changed shared symbol or
   footprint is a new library revision or a clearly identified board-local
   prototype, never an edit falsely presented as the released asset.
4. Select released parts from the pinned library. For a provisional part,
   snapshot the record, symbol, footprint and declared models under tracked
   `design/drafts/` paths. `hw library add` does this automatically. Without
   `hw`, follow the [native snapshot layout](https://github.com/Hyperloop-UPV/ecad-library/blob/main/docs/boards.md#try-a-draft);
   the board's draft library-table entries are already present. Do not write
   into the ECAD submodule.
5. Commit board source and snapshots together. A fresh clone with submodules
   and committed draft files is enough to open WIP offline; no authoring clone
   or remote draft branch is required to restore the board state.

If `design/ecad-library` is unexpectedly absent, stop and inspect
`.gitmodules`, `git status` and the target directory before changing anything.
For an empty missing path, add the canonical ECAD submodule, check out an
explicit approved release commit in detached state, then stage `.gitmodules`
and the gitlink. Never pin an unreviewed branch head or discard existing files.
The strict **Verified parts** workflow checks publication and attestation.

### Draft handoff and promotion

- Commit WIP snapshots before handing a board to another designer. Normal
  Git branches and worktrees are supported; preserve uncommitted changes
  before switching. Never force-reset a board or its submodule as a recovery
  shortcut.
- Non-main WIP checks may accept tracked drafts provisionally. A PR targeting
  `main`, merge queue and main push are strict and reject unresolved snapshots.
- After a component release, `hw library update <tag>` stages only the exact
  verified ECAD pin. Promote each symbol and footprint deliberately in KiCad,
  preserve placement and instance fields, then remove only the unused local
  snapshot. With Git alone, check out the approved pin and perform the same
   explicit per-instance update; do not globally replace pending drafts.
- `hw part search --board <query>` searches the clean pin and committed or
  working draft records separately. It works offline without an authoring
  clone. After committing a new pin, `hw library status` lists changed
  metadata fields and CAD files for identities now in both namespaces.
  Inspect any differences and current retirement advisories before promotion.
  Use `hw part new --footprint NAME --no-submit` to reserve a new footprint
  for editor-first authoring. Finish the model, provenance and CAD before
  checking or submitting the part.
- For a failed draft submission, the local draft and board snapshot remain
  usable. `hw part retry <ID>` retries a saved part submission; Git-only users
  can push the existing part branch and open/update its PR in GitHub.

## ECAD curator

1. Search for an existing identity and geometry. Author a new revision in a
   feature branch of the full ECAD checkout, not in a board submodule.
2. Use `hw part new/check/submit` for convenience, or edit the versioned JSON,
   KiCad symbol, footprint and provenance directly. Keep each PR scoped to one
   part. A block change uses a versioned `.kicad_block` directory and the
   same PR review discipline.
3. Validate with `hw part check` or the repository's `uv run --locked python
   tools/library.py check --base origin/main`, then inspect the CAD in KiCad.
   Publish only through the protected **Publish ECAD library** workflow after
   merge and independent review. A published tag and assets are immutable.
4. For a failed push or PR operation, retain the local branch and use
   `hw part retry` or ordinary `git push`/GitHub PR actions. Do not recreate
   the draft under a new ID just to retry transport.

## Reviewer

1. Review the exact PR commit and its target. Confirm trusted workflow pins
   have not been changed without review.
2. Inspect the board-review artifact's commit identities, ERC/DRC reports,
   schematic and PCB PDFs, per-reference requirements BOM, positions and
   named variants. WIP artifacts are provisional; they are not order files.
3. For an independent local review, clone/check out the exact commit with
   submodules, open the project in KiCad and run ERC/DRC. `hw check` and
   `hw export` are optional conveniences. A local tag or matching commit is
   not proof of ECAD publication; rely on the trusted **Verified parts**
   result for approval evidence.
4. Leave review comments against the exact snapshot. Requested changes get a
   new commit and rerun checks. Do not reuse stale approval after changes.

## Manufacturing owner

1. Establish engineering limits before supplier selection. Compare supplier
   capabilities and source evidence; record known, unknown and not-applicable
   data separately, plus explicit physical supplier configuration (material,
   finish, copper, mask, panelization and impedance options).
2. Use `hw profile compare/apply/check` where available. Native KiCad Board
   Setup and a committed profile snapshot remain reviewable without `hw`.
   Missing applicable supplier data blocks fabrication qualification.
3. Use `hw package` or native KiCad exports for non-orderable local previews.
   Review every named variant and the supplier's configuration. Do not send a
   preview ZIP as an authorized order.
4. Stage and publish through the protected **Manufacturing release** workflow
   from reviewed `main`. Review the staged Gerber/drill archive, dossier,
   variant outputs and manifest; publication uploads those exact staged bytes.
   Local commands cannot authorize manufacturing.
5. A changed bare-board image, construction or physical supplier configuration
   requires a new PCB revision. An assembly-only revision must reuse and
   digest-check the exact prior fabrication ZIP. Repeat orders reuse the
   existing release and are tracked outside design Git. A failed stage is
   retried with a fresh workflow dispatch; published releases are never edited.

## Branch policy

Use ordinary Git branches that fit the team's collaboration. The names
`develop` and `review/*` are supported conventions, not mandatory permanent
branches. A single designer can work on a short feature branch and open a PR
to `main`; concurrent teams may keep `develop` and a frozen `review/<topic>`
snapshot. The target and trusted workflow rules, not a branch name alone,
determine whether CI is provisional or strict. Protect `main`, require
independent review and required checks, and keep workflow/verifier changes
under code-owner review.

## Covered operating cases

| Case | Supported path |
|---|---|
| Clean released clone, with or without `hw` | Exact committed gitlink plus relative KiCad tables |
| Install, update or roll back optional tooling | Use a known successful pinned install command; board source and released pins are independent of CLI version |
| Open an older board commit or tag | Check out the exact board commit and restore its committed submodule gitlink |
| Offline WIP handoff | Board-owned committed draft assets and native tables |
| Missing or changed library checkout | Inspect first; `hw library sync` or exact Git submodule update |
| New design family versus board revision | New assigned design ID/repository for a new family; keep revisions of one design in its existing history |
| Rename project/repository or transfer ownership | Preserve released identity; rename same-stem KiCad files and review variables, references, permissions and CI |
| Independent draft parts | Separate snapshots and per-part PRs; promote one without disturbing others |
| WIP review versus release review | Provisional non-main checks; strict main and merge queue |
| Shared passive, exact part, generic template or schematic-only item | Native KiCad placement and instance fields; see the [ECAD part guide](https://github.com/Hyperloop-UPV/ecad-library/blob/main/CONTRIBUTING.md) |
| Reusable circuit block | Native KiCad Design Blocks insertion from the pinned release; copied design is board-owned |
| Conflicting schematic/PCB edits | Native KiCad/Git review; coordinate and resolve manually |
| Multiple checkouts, stash, undo or bisect | Standard Git worktrees and per-repository status; preserve edits in both board and library before switching |
| Design preview without a supplier | Native exports or `hw package`, visibly non-orderable |
| Assembly-only change, new PCB or repeat order | Exact prior fabrication reuse, next PCB revision, or existing release respectively |
| Tool or network unavailable | Continue local KiCad/Git work; defer remote review/publication until available |
| Repository access or protected settings | Authorized maintainers provision GitHub teams, rulesets and release environment; local CLI does not change policy |

This guide covers current new-design workflows. It intentionally does not
prescribe a migration procedure for older boards.

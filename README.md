# Hyperloop UPV Hardware Tools

`hw` is a small Python CLI for KiCad 10 projects generated from
[board-template](https://github.com/Hyperloop-UPV/board-template).
The engineering operations in `src/hlupv_hardware/` can also be called directly.

## Get started

Install [uv](https://docs.astral.sh/uv/), Git and KiCad 10. Run these commands
from the `hardware-tooling` checkout on Windows or Linux:

```sh
uv tool install .
hw doctor
```

If `hw` is outside your shell's search path, run `uv tool update-shell` and
open a new terminal. To work directly from source without installing a command
globally, use `uv run --locked hw -C /path/to/board board status`.

`doctor` looks for Git and runs `kicad-cli version`. On Windows it also checks
the default KiCad 10 installation under Program Files. Set `HW_KICAD_CLI` to
the executable's full path to select another installation. GitHub CLI and
ngspice are optional. Diagnostics work offline and do not test account access.

## Initialize a new design

Create a repository from the template, clone it and close KiCad. From the
new checkout, use your assigned design ID and the intended drawing credit:

```sh
hw board init DEMO-01 --name "Example Controller" --designer "A. Designer" --dry-run
hw board init DEMO-01 --name "Example Controller" --designer "A. Designer"
git diff --cached
git commit -m "Initialize the example controller"
```

Omit `--designer` to use your Git author name. The ID is supplied by the
designer; this command does not reserve IDs across repositories.

Initialization requires a clean working tree. It restores the pinned library
if missing, creates a local `develop` branch from `main` or stays on your
current working branch, then stages the four renamed project files. If
`develop` already exists, switch to it first. Review and commit with your
usual Git client. Board initialization never commits or pushes.
If staging fails, the original project files are restored; a newly created
branch and fetched library may remain.

Open the renamed `.kicad_pro`. Choose the fabrication process and stackup
before routing. The blank template starts with two layers, `DRAFT` and no
board outline.

## Work on an existing board

Run from the board root or a directory inside it. Use `hw -C PATH ...` to
select another checkout. The library submodule is a separate repository.

| Command | Behavior |
|---|---|
| `hw board status` | Show design identity, current branch and commit, local edits and library state. |
| `hw library status` | Compare the library checkout with the board's committed pin, including staged pin changes and library edits. |
| `hw library sync --dry-run` | Preview an exact restore without fetching. |
| `hw library sync` | Restore `design/ecad-library` to the commit in `HEAD` and rebuild any listed drafts from available Git objects. |
| `hw check` | Run local ERC, DRC and schematic–PCB parity. Refill zones in memory. Write reports to `build/erc.json` and `build/drc.json`. |

Sync never upgrades the pin. It refuses to overwrite local library edits,
pending dependency changes, a different working branch or a detached commit
without a reference. Keep draft work on a library branch. You can continue
using Git directly at any time.

Save changes in KiCad before checking. The check uses the files on disk and
the current library checkout, even during draft work. The initial missing
`Edge.Cuts` error is expected until the outline is drawn. Inspect warnings
and full reports before review. Only use reports from a completed run.
GitHub's **Verified parts** workflow separately verifies approval, including
the signed release evidence. A matching local commit or tag cannot prove it.

Use `hw --json -C PATH board status` for structured output. Exit codes:
`0` completed, `1` diagnostic failure or KiCad errors, `2` invalid arguments
or an operation that could not complete. Warnings alone return `0`.

## Work on components

Use one **separate, full clone** of `Hyperloop-UPV/ecad-library` to author
all drafts. Keep local `main` aligned with `origin/main`. Work on a private
authoring branch if you want to commit work in progress. Never push a mixed
authoring branch for component review. Use `--workspace PATH` before the
command, or set `HW_ECAD_LIBRARY` once:

```sh
export HW_ECAD_LIBRARY="$HOME/Projects/ecad-library"  # Bash
```

```powershell
$env:HW_ECAD_LIBRARY = "$HOME\Projects\ecad-library"
```

With neither set, `hw part` uses the current library clone. The board
submodule is for consumption only. The CLI loads the validator and schema
from the pinned `v0.1.0` commit in the clone, ignoring edits to library tools.

### Create and inspect

These are synthetic examples. Supply the actual engineering requirements,
footprint name and CAD provenance for each draft.

```sh
hw part search "10k 0603"
hw part new resistor --value 10k --package 0603 --tolerance 10 --power 100mW --voltage 50V --footprint Test_R --dry-run
hw part new capacitor --value 4u7 --package 0805 --tolerance 10 --voltage 25V --dielectric X7R --footprint Test_C --dry-run
hw part new --description "Synthetic device" --manufacturer Example --mpn TEST-123 --datasheet https://example.invalid/test --footprint Test_Device --dry-run
hw part status
```

Remove `--dry-run` to write the revision 1 record and, for passives, the
two-pin symbol. Pass `--source` and `--license` or finish provenance in the
record. Check licenses for both assets. `other` (default) accepts `--spec`
for a custom purchasing specification. Author its standalone symbol in
KiCad with the record's fields. Draw any missing land pattern in the
authoring clone. The CLI never infers safe ratings or pads from package size.

IDs are generated locally. Search by description, footprint, MPN, manufacturer,
ID or value. Commands accept full IDs, unique prefixes (at least four characters)
or an exact MPN. Add `@1` to select revision 1. Substitute actual search results
for the example prefixes below.

```sh
hw part check 7M3K 2H8X
hw part compare 7M3K 2H8X
```

`compare REQUIREMENT CANDIDATE` checks the controlled passive `purchase_spec`
format emitted by `new`. A tighter tolerance can satisfy a looser one. The
nominal value, package, footprint and ceramic dielectric must match; voltage
and resistor power must meet the specified minima. Exact MPNs and custom
specifications return `unknown`. A match covers only those listed limits.
Check derating, bias, temperature and other application constraints separately.
This command neither approves substitutions nor allocates inventory.

### Develop offline, submit independently

From the board, save and close KiCad before rebuilding a preview:

```sh
hw library add 7M3K 2H8X
hw library status
hw check
hw library remove 2H8X
hw library sync
```

`add` validates each part against `main` in a temporary worktree, then
creates or reuses a local commit on `part/<ID>-r<revision>` in the authoring
clone. Only the record, symbol and referenced footprint enter the snapshot.
Shared footprints must be identical. Run `add` again to adopt a correction.
`remove` changes the dependency list only; remove any placements in KiCad.

The board stores only IDs, revisions and full commits in `design/drafts.json`.
Review and commit this file with your board work on `develop`. No combined
library branch or changed gitlink is needed. The submodule shows untracked
files while the preview is active. A checksum list inside the board's Git
directory protects local edits. Edit originals in the authoring clone.
Avoid `git clean` in the submodule. Keep the referenced commits reachable.

```sh
hw part share 7M3K
hw part submit 7M3K 2H8X --dry-run
hw part submit 7M3K 2H8X
hw part submit 2H8X -m "Correct the reviewed pin mapping"
```

Only `share` and `submit` push. Both publish the selected branch **and its
history** to the public library. Review the snapshots first. `share` opens
no PR; pushing to an already submitted branch also updates its PR.
`submit` requires an authenticated GitHub CLI and opens or reuses an
independent PR per part. `-m` applies when creating a new snapshot. The
board continues to use the previous snapshot until you run `add` again.

A hash alone cannot distribute an offline draft. Share the corresponding
branches before handing off a board. In the receiving full library clone,
run `git fetch origin` if needed, then `hw library sync` in the board.
Without an authoring path, sync looks for the objects in the submodule.

### Adopt a publication

After independent review, merge and immutable publication, specify the
actual release tag. Both commands contact GitHub and require `gh`.

```sh
hw library update v0.2.0 --dry-run
hw library update v0.2.0
git diff --cached
hw check
```

The CLI checks the release evidence and compares all draft records and CAD
files with the attested manifest. Missing or changed files stop the update.
Reconcile differences with the designer and update affected instances in
KiCad explicitly. The command stages the new submodule pin and removal of
the tracked draft list. Review and commit these together. The board's
**Verified parts** check remains authoritative for actual placed instances.

## Development

```sh
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
uv build
```

The tests use disposable local Git repositories and synthetic reports.
Set `HW_TEST_ECAD` to a full library clone to exercise the real pinned
validator, as in CI. Without it, local tests stub catalogue validation.
GitHub PR calls and release evidence are simulated in the tests.
Windows and Linux CI run the same suite without requiring KiCad or remote
credentials. For a live check, use a throwaway template clone, confirm
the staged changes with Git, and run `hw check` before and after drawing
a closed outline.

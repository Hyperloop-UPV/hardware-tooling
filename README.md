# Hyperloop UPV Hardware Tools

`hw` is a small Python CLI for KiCad 10 projects generated from
[board-template](https://github.com/Hyperloop-UPV/board-template).
The engineering operations in `src/hlupv_hardware/` can also be called directly.

## Get started

### 1. Install the tools

Install [KiCad 10](https://www.kicad.org/download/). Keep the official symbol
and footprint libraries selected if you plan to create components. Install
[Git](https://git-scm.com/downloads) and [uv](https://docs.astral.sh/uv/getting-started/installation/).
`uv` manages Python for you.

**Windows PowerShell** with WinGet:

```powershell
winget install --exact --id Git.Git
winget install --exact --id astral-sh.uv
```

**Linux**: install Git with your distribution's package manager. If `uv` is
unavailable there, the [official installer](https://docs.astral.sh/uv/getting-started/installation/)
works without administrator access:

```sh
curl -LsSf https://astral.sh/uv/0.13.15/install.sh | sh
```

Open a new terminal. Go to the [successful main builds](https://github.com/Hyperloop-UPV/hardware-tooling/actions/workflows/test.yml?query=branch%3Amain+event%3Apush+is%3Asuccess)
and open the run (click on it) recommended by your team, or the latest one. Copy the
**Install or update hw** command from its summary and run it in PowerShell
or Bash. It installs the tested commit and its pinned runtime dependencies
for your user. You can use the same command to update or return to an earlier
tested build. Keep the command with your release notes.

### 2. Check your installation

```sh
hw --version
hw doctor
```

If `hw` is outside your shell's search path, run `uv tool update-shell` and
open a new terminal. If the version looks wrong, compare `uv tool list` with
`Get-Command hw -All` (PowerShell) or `type -a hw` (Bash). A different `hw`
on your PATH can take priority. `uv tool uninstall hlupv-hardware` removes
the tool and preserves your board files, authoring clone and saved path.

**`ok: True` means Git and KiCad 10 are available.** Optional tools and
the authoring workspace can be missing. Pick your next step:

| I need to… | Next step |
|---|---|
| Inspect an existing design | [Open a board](#open-a-board) |
| Start a board from the team template | [Initialize a new design](#initialize-a-new-design) |
| Create components or use shared drafts | [Set up component authoring](#work-on-components) |

Four role-based native and `hw` walkthroughs, offline handoff notes and the
branch policy are in [Native hardware workflows](docs/native-workflows.md).

### Open a board

Clone the board using your normal Git client. In the board folder, switch
to the branch you need. A board with tracked files under `design/drafts/`
opens its local snapshots directly; an authoring clone is needed only to
import or refresh them. Close KiCad and run:

```sh
hw library sync
hw board status
```

Look for `state: matched` and open the `.kicad_pro` path printed under
`project` in KiCad. The project already maps the shared libraries. Repeat
`hw library sync` after pulling or switching branches.

### Git identity and GitHub access

Before your first commit or draft snapshot, set your Git name and email if
needed. These examples apply to all your repositories. Replace both values,
using your [GitHub no-reply address](https://github.com/settings/emails) if
you want to keep your personal address private.

```sh
git config --global user.name "Your Name"
git config --global user.email "your-address@example.invalid"
```

Public clones and local checks work without GitHub sign-in. Private boards
and pushes need Git access. To submit component PRs or verify a release,
install [GitHub CLI](https://cli.github.com/) and run `gh auth login --web`,
then `gh auth status`. Git pushes use the authoring clone's `origin`, which may
use HTTPS, `git@github.com:...`, or `ssh://git@github.com/...`; keep an existing
SSH key/agent setup if preferred. GitHub CLI authentication is still needed to
open PRs. Repository permissions are managed separately by the team.

### Installation diagnostics

`doctor` looks for Git and runs `kicad-cli version`. On Windows it also checks
the default KiCad 10 installation under Program Files. Set `HW_KICAD_CLI` to
the executable's full path to select another installation. GitHub CLI and
ngspice are optional. Diagnostics work offline and do not test account access.

`doctor` also locates the installed KiCad 10 symbols, footprints and 3D models.
These are optional for ordinary board operations. For custom installations,
set `KICAD10_SYMBOL_DIR`, `KICAD10_FOOTPRINT_DIR` and `KICAD10_3DMODEL_DIR`
in the shell to the corresponding **official** library directories. Otherwise
the CLI checks `share/kicad` under the installation prefix and standard
Linux locations. It does not read KiCad's graphical path preferences.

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

Open the renamed `.kicad_pro`. The blank template starts with two layers,
`DRAFT` and no board outline. Set the copper layer count in KiCad before
layout. Save and close KiCad before applying manufacturing settings.

## Configure manufacturing

```sh
hw profile init
hw profile list
hw profile validate supplier.json
hw profile compare supplier.json --drc
hw profile apply supplier.json --dry-run
hw profile apply supplier.json
hw check
```

`supplier.json` stands for an independently reviewed service and stackup.
The initial distribution has **no qualified supplier profiles**. Use
`hw profile template example.json` to try the workflow on a disposable
two-layer board. The example is synthetic and unsuitable for ordering.

Review `manufacturing/board.json` after initialization. Applying a profile
saves `manufacturing/manufacturer.json` and updates native KiCad settings.
Commit both JSON files and the affected design files together. No profile
command stages or commits files. See [comparison, adoption and checks](docs/manufacturing-profiles.md)
and the [profile authoring guide](src/hlupv_hardware/profiles/manufacturers/AUTHORING.md).

## Work on an existing board

Run from the board root or a directory inside it. Use `hw -C PATH ...` to
select another checkout. The library submodule is a separate repository.

| Command | Behavior |
|---|---|
| `hw board status` | Show design identity, current branch and commit, local edits and library state. |
| `hw library status` | Compare the library checkout with the board's committed pin, including staged pin changes and library edits. |
| `hw library sync --dry-run` | Preview an exact restore without fetching. |
| `hw library sync` | Restore `design/ecad-library` to the commit in `HEAD`; board-local draft files are untouched. |
| `hw profile check` | Verify saved manufacturing inputs and managed KiCad settings offline. |
| `hw check` | Run local ERC, DRC and schematic–PCB parity, plus profile verification when configured. Refill zones in memory. Write reports to `build/erc.json` and `build/drc.json`. |
| `hw export` | Export the base design to `build/`: `schematic.pdf`, `pcb.pdf`, `bom.csv` and `positions.csv`. |
| `hw export --variant Lab` | Export the same files for a named KiCad variant to `build/variants/Lab/`. |
| `hw package` | Preview a bare-board Gerber and drill ZIP under `build/fabrication/` and export review files for all variants. |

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

## Board review automation

The [reusable GitHub Actions workflow](.github/workflows/board-review.yml)
runs checks and PDF exports in a pinned KiCad 10.0.9 environment. WIP reviews
for non-main pull requests and review branches include tracked local drafts
and label them provisional. Pull requests targeting `main`, merge queues and
pushes to `main` are strict: unresolved drafts fail. The independent
**Verified parts** workflow checks release approval and validates provisional
assets only on non-main pull requests.
Boards without a manufacturer run all ordinary checks; once a profile is
selected, a difference between the saved inputs and native settings fails CI.

The [board template](https://github.com/Hyperloop-UPV/board-template) calls
the workflow by commit SHA. Review updates to that single reference in the
board repository. The workflow uses GitHub.com's
[job context](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#job-context)
to check out its own tools at that same commit. This does not restrict local
CLI installations. The `job.workflow_*` fields require GitHub.com.

The review artifact contains the raw ERC and DRC JSON reports and
`review.json` with the evaluated commits, tool version, check results
and PCB page order. CI exports PDFs, BOMs and positions for the base design
and every named KiCad variant. Keep variant names unique across Windows and Linux.
PRs check GitHub's proposed merge commit. Review
warnings, exclusions and ignored checks even when the job passes. Design
errors still produce drawings when KiCad can read the files. A process
failure or incomplete export fails the job. Only the original unassigned
`Hyperloop-UPV/board-template` may pass with its missing-outline error.

The PCB PDF shows each copper layer in order, followed by front and back
silkscreen and fabrication layers. Each page includes `Edge.Cuts`. The
print theme is loaded in a temporary configuration directory. Exporting
leaves the designer's KiCad preferences and board files alone. These
drawings and exports are previews only.

`requirements-bom.json` and `bom.csv` preserve one row per reference instead
of trusting a fixed grouping preset. The JSON keeps Part ID/revision,
footprint, populated requirements and exact Manufacturer/MPN fields; custom
schematic fields are retained as raw requirements too. Output is versioned,
variant-specific, marked `preview`, and only claims a board commit when the
board worktree is clean. `positions.csv` uses native KiCad coordinates in mm,
both sides and the default origin. BOM and position exports omit DNP parts.
The schematic controls BOM inclusion; the PCB controls placement inclusion.
A schematic-only item can appear in the BOM without a placement. Confirm
supplier conventions before using any position file for assembly.

## Work on components

Run this once to prepare the separate, full clone of
`Hyperloop-UPV/ecad-library` used for all drafts. If you already have one,
use `hw setup "path/to/ecad-library"` instead, or run the commands inside
that clone. Never use a board's `design/ecad-library` for authoring.

```sh
hw setup --dry-run
hw setup
hw part status
```

On a fresh machine `setup` clones into `Hyperloop-UPV/ecad-library` under
your home directory. To choose another location, give `hw setup PATH` a
new directory outside any repository (e.g. `hw setup Projects/Hardware/ecad-library`). Existing clones are checked offline;
setup leaves their branches, index and drafts alone. Keep local `main`
aligned with `origin/main`. Avoid pushing mixed work in progress for review.

`setup` prints the location of a per-user file containing only the absolute
clone path (`%APPDATA%\hlupv-hardware\workspace` or
`$XDG_CONFIG_HOME/hlupv-hardware/workspace`, normally under `~/.config`).
Run `hw setup PATH` again if the clone moves. Delete the settings file to
forget it. From highest to lowest priority, the CLI uses `--workspace PATH`
before the command, `HW_ECAD_LIBRARY`, a library clone you're working inside,
then the saved path. Unset the variable before changing the default.

The board submodule is for consumption only. The CLI loads the validator and schema
from the exact ECAD commit pinned by the hardware-tooling release, ignoring edits
to library tools in the working clone.

### Create and inspect

Search the shared catalogue first. The other searches work outside a Git
checkout and show up to 50 matching installed identifiers plus the total.
These examples preview drafts; choose actual requirements from your circuit.

```sh
hw part search "10k 0603"
hw symbol search Device:R
hw footprint search Resistor_SMD 0603
hw part new resistor --value 10k --package 0603 --tolerance 10 --power 100mW --voltage 50V --dry-run
hw part new capacitor --value 4u7 --package 0805 --tolerance 10 --voltage 25V --dielectric X7R --dry-run
hw part new resistor --template --package 0603 --dry-run
hw part new capacitor --template --package 0603 --dry-run
hw part new --template --symbol Device:Q_NPN_BCE --footprint Package_TO_SOT_SMD:SOT-23 \
  --instance-field "Collector current" --instance-field "Voltage rating" --dry-run
hw part new resistor --template --package 0603 --no-submit
hw part status
```

Remove `--dry-run` to write a revision 1 draft and automatically try to submit
it as a GitHub draft PR. Use `--no-submit` to keep it local. If validation,
authentication or publication prevents submission, the local draft remains and
the command reports how to continue after completing it. For ordinary chip
resistors and ceramic capacitors, `new` imports `Device:R` or `Device:C`. It looks
first for one shared nominal footprint such as `R_0603_1608Metric`, then
in KiCad's `Resistor_SMD` or `Capacitor_SMD` library. Package codes here
are imperial. Hand-solder and specialized variants require explicit selection.
The CLI never guesses ratings or chooses between ambiguous footprints.

Use `--template` for a reusable passive CAD template rather than a purchasable
passive specification. A resistor template carries blank `Value`, `Tolerance`,
`Voltage` and `Power` properties; a capacitor template carries blank `Value`,
`Tolerance`, `Voltage` and `Dielectric` properties. Populate these properties
on each placed schematic instance. The board's Verified parts check verifies
that these fields are populated and valid, so the schematic is the requirements
source; no separate requirements file is needed. A template cannot claim a
manufacturer or MPN. Create a regular part record instead when the library
should identify a specific approved component or a reusable controlled passive
specification.

For a non-passive template, use `hw part new --template` with an explicit
`--symbol`, optional `--footprint`, and one or more repeatable `--instance-field`
options. Each listed property is added blank to the shared symbol and must be
populated on every schematic instance. These generic fields are required but
otherwise free-form; choose names that describe the design requirement.

### Select or import CAD

| Input to `hw part new` | Meaning |
|---|---|
| `--footprint R_0603_1608Metric` | Use an existing shared name, or reserve the name for manual drawing. |
| `--footprint Resistor_SMD:R_0603_1608Metric` | Copy this installed footprint, including its 3D reference. Existing different geometry stops the import. |
| `--symbol Device:R_Small` | Use the selected installed symbol. |
| `--symbol ./vendor.kicad_sym --symbol-name Example` | Select a downloaded symbol. Omit the name only for a single-symbol file. |
| `--footprint ./vendor.kicad_mod --footprint-name Example` | Import a downloaded footprint. The optional new name changes the library identifier only. |
| `--cad-download ./provider.zip` | Import one native KiCad symbol library and one footprint from a provider ZIP or extracted folder, plus matching referenced 3D models. |
| `--cad-provider snapmagic` | Use a known provider name as the provenance source for `--cad-download`. Also available: `samacsys`, `ultralibrarian`, `digikey`, and `mouser`. |
| `--no-footprint` | Author a schematic-only physical part, such as a replaceable fuse. The imported symbol has a blank footprint and **Exclude from board** enabled. |

```sh
hw part new --manufacturer Example --mpn TEST-123 --datasheet https://example.invalid/test --symbol ./vendor.kicad_sym --symbol-name Test --footprint ./vendor.kicad_mod --source "Example CAD rev 3" --license "Example license" --dry-run
```

Use the actual source and redistribution terms for downloaded files. The
two flags apply to both downloaded assets; check each record before sharing.
For official `Library:Name` imports the CLI records KiCad attribution, the
[library license](https://www.kicad.org/libraries/license/) and a SHA-256
digest of the upstream file. Use file paths for third-party or modified
libraries. Review redistribution rights before publishing. Input file paths
are relative to the shell's working directory.

For a provider download, `--cad-download` accepts ZIP archives or extracted
folders containing exactly one `.kicad_sym` and one `.kicad_mod`. Use
`--symbol-name` when the symbol library contains multiple symbols, and
`--footprint-name` to choose the shared footprint name. The importer copies
only 3D files referenced by the footprint (`.step`, `.stp` or `.wrl`) into its
`.3dshapes` directory and rewrites those references to the shared library.
Ambiguous symbol/footprint files or missing referenced models are errors, not
guesses. Provider PDFs and unrelated files are ignored.
Every imported footprint must resolve to at least one 3D model. Models
referenced through KiCad's `KICAD*_3DMODEL_DIR` are copied automatically from
the installed KiCad model library; provider bundles can supply their own
models. A missing model is an error. `--no-footprint` remains exempt.

`--cad-provider` is a source-label preset, not a license preset: terms can vary
between a provider, a component, and individual CAD assets. Always inspect the
download's applicable license and pass its exact terms with `--license`.
Optionally add a source detail such as a product URL with `--source`; it is
appended to the provider label.

```sh
hw part new --manufacturer Example --mpn TEST-123 \
  --datasheet https://example.invalid/test \
  --cad-download ./provider-download.zip --cad-provider snapmagic \
  --symbol-name TestSymbol --footprint-name TestPackage \
  --license "exact license terms shown for this download" --dry-run
```

Each import keeps one standalone symbol with its original graphics and
pin layout. The tool resolves inherited properties within the source library,
renames units and sets catalogue fields. Unsupported inheritance needs a
standalone export. Footprints and referenced 3D models are shared.
Review model paths, orientation, pins and pads against the package drawing.
`other` (default) accepts `--spec` for a custom purchasing specification.
Omit `--symbol` on `other` for manual symbol authoring. Complete any missing
CAD files and record fields in the authoring clone before `hw part check`.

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

From the board, save and close KiCad before importing or refreshing snapshots:

```sh
hw library add 7M3K 2H8X
hw library refresh 7M3K
hw library status
hw check
hw library remove 2H8X
hw library sync
```

`add` copies the selected part record, symbol, footprint and declared 3D model
assets into tracked, board-local paths under `design/drafts/`. It does not
write to the ECAD submodule or create a hidden cache. `refresh` deliberately
replaces selected snapshots from the authoring workspace. `remove` deletes
selected snapshot files; first remove any schematic and PCB placements.
Review and commit the `design/drafts/` files with your board work. The native
KiCad library tables make the snapshots available in a clean clone.

```sh
hw part share 7M3K
hw part submit 7M3K 2H8X --dry-run
hw part submit 7M3K 2H8X --draft
hw part submit 2H8X -m "Correct the reviewed pin mapping"
```

`share`, `submit`, and the automatic submit after `part new` can push. They
publish the selected branch **and its history** to the public library. Review
the snapshots first. `share` opens no PR; pushing to an already submitted
branch also updates its PR.
`submit` requires an authenticated GitHub CLI and opens or reuses an
independent PR per part. `--draft` marks a newly created PR as a draft; an
existing PR is left unchanged. `-m` applies when creating a new snapshot.

After publication, advance the shared-library pin without disturbing other
pending snapshots:

```sh
hw library update v1.2.3 --dry-run
hw library update v1.2.3
git diff --cached
```

This verifies the release evidence and stages only the submodule pin. Drafts
remain board-local, including any parts not yet released. To promote one
released part, update only that symbol from the library in KiCad while
preserving its reference and instance fields; update its PCB footprint from
the released footprint while preserving placement and routing. Run `hw check`
and `hw export`, inspect the diff, then `hw library remove <part>` to delete
that part's local snapshot. The remove guard confirms no schematic or PCB
instance still uses the local draft library identity. Repeat per part; do not
globally replace pending components.

## Develop design blocks

Design blocks are authored in KiCad and stored in the ECAD library. Create a
small standalone workbench outside the authoring checkout; it pins an ECAD
submodule for ordinary parts and points its `HLUPV_Blocks` table at the
authoring checkout:

```sh
hw --workspace ~/Projects/HyperloopUPV/hardware/ecad-library \
  block init ~/Projects/HyperloopUPV/block-workbench --library-tag "$ECAD_TAG"
cd ~/Projects/HyperloopUPV/block-workbench
hw --workspace ~/Projects/HyperloopUPV/hardware/ecad-library library add HLUPV-PART-ID
```

Workbench setup verifies the selected immutable release and records its exact
commit as the ECAD submodule pin. To deliberately use an unreleased base, pass
`--preview-commit <full-SHA>` instead; the resulting workbench is provisional.
Never rely on the current default branch as an implicit base.

Set `ECAD_TAG` to a published release with an attested v2 manifest.
The editable block library lives in `design/blocks/HLUPV_Blocks.kicad_blocks`
inside the workbench. Commit it for handoff. Copy completed new revisions to
the authoring clone's `blocks/HLUPV_Blocks.kicad_blocks` for independent review.

Create draft parts in the authoring checkout with `hw part new ... --no-submit`.
Then use `hw library add` in the workbench to preview those parts while
designing the block. The workbench is a disposable KiCad project, not a board
for fabrication.

Save the native schematic and, when needed, its matching PCB layout into a
versioned `.kicad_block` folder in the authoring checkout. Include the
KiCad-generated `<block-name>.json` metadata and a `README.md` describing its
interface and assumptions. Validate from the ECAD checkout:

```sh
uv run --locked python tools/library.py check
```

For reproducible checkpoints, commit work-in-progress block files to the
workbench alongside its pin and draft snapshots. Collaborators can check out
that commit with submodules. Submit
component PRs with `hw part submit`; submit block changes through a normal
`ecad-library` PR. Published block revisions are immutable, so revise them
under a new `_R2`, `_R3`, etc. name.

## Development

See the [architecture audit and rollout checks](docs/architecture-audit.md)
for the supported repository combination, test scope and remaining
qualification work.

From a tooling checkout, `uv run --locked hw ...` runs that source directly.
To test the installer locally before publication:

```sh
uv tool install --python 3.12 -c constraints.txt .
hw --version
```

This replaces a previous `uv` install for the same package. To isolate a
trial, choose temporary `UV_TOOL_DIR` and `UV_TOOL_BIN_DIR` paths and run
the executable in that bin directory. The constraints are generated from
`uv.lock` because `uv tool install` resolves dependencies independently.
After a lockfile change, regenerate them and check the package:

```sh
uv export --locked --no-dev --no-emit-project --no-hashes --no-annotate --no-header -o constraints.txt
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

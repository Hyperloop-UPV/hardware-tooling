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
usual Git client. No command in this version commits, pushes or opens a PR.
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
| `hw library sync` | Initialize or restore `design/ecad-library` to the commit in `HEAD`. Fetch missing objects if needed. |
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

## Development

```sh
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
uv build
```

The tests use disposable local Git repositories and synthetic reports.
Windows and Linux CI run the same suite without requiring KiCad or remote
credentials. For a live check, use a throwaway template clone, confirm
the staged changes with Git, and run `hw check` before and after drawing
a closed outline.

"""Initialize a disposable KiCad project for developing shared design blocks."""

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from . import library, workspaces
from .tools import HardwareError, git

TEMPLATE = Path(__file__).parent / "templates" / "block-workbench"
BLOCKS = Path("blocks") / "HLUPV_Blocks.kicad_blocks"


def initialize(directory: Path, target: Path, workspace=None, *, dry_run=False) -> dict:
    authoring = workspaces.select(directory, workspace)
    if not (authoring / BLOCKS).is_dir():
        raise HardwareError(f"Missing design block library: {authoring / BLOCKS}")

    requested = target if target.is_absolute() else directory / target
    if requested.exists() or requested.is_symlink():
        raise HardwareError(f"Workbench destination already exists: {requested}")
    destination = requested.resolve()
    if destination == authoring or destination.is_relative_to(authoring):
        raise HardwareError("Keep the block workbench outside the ECAD authoring checkout.")
    if not TEMPLATE.is_dir():
        raise HardwareError(f"Missing packaged workbench template: {TEMPLATE}")
    if dry_run:
        return {
            "action": "would initialize design-block workbench",
            "workbench": str(destination),
            "authoring_workspace": str(authoring),
            "library": library.REMOTE,
        }

    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".hw-block-", dir=destination.parent) as temp:
        staging = Path(temp) / "workbench"
        shutil.copytree(TEMPLATE, staging)
        _point_blocks_at_authoring(staging, authoring)
        git(staging, "init", "--initial-branch=main")
        git(staging, "add", "--", ".")
        git(staging, "commit", "-m", "Initialize design-block workbench")
        git(
            staging,
            "submodule",
            "add",
            "--",
            library.REMOTE,
            library.LIBRARY,
            timeout=180,
        )
        git(staging, "add", "--", ".gitmodules", library.LIBRARY)
        git(staging, "commit", "-m", "Pin shared ECAD library")
        state = library.status(staging)
        if state["state"] != "matched" or state["dirty"] or state["staged_change"]:
            raise HardwareError("The initialized ECAD submodule did not match its committed pin.")
        staging.rename(destination)

    return {
        "action": "initialized design-block workbench",
        "workbench": str(destination),
        "project": str(destination / "design/Board.kicad_pro"),
        "authoring_workspace": str(authoring),
        "library_pin": state["pin"],
        "next": (
            "Set KiCad environment variable HLUPV_ECAD_AUTHORING to "
            f"{authoring}, then open {destination / 'design/Board.kicad_pro'}. "
            "Use `hw library add <part IDs>` here to preview draft parts."
        ),
    }


def _point_blocks_at_authoring(root: Path, authoring: Path) -> None:
    # Keep project data portable. KiCad expands this variable at runtime;
    # never commit a machine-specific authoring path into the table.
    table = root / "design/design-block-lib-table"
    text = table.read_text(encoding="utf-8")
    expected = '"${HLUPV_ECAD_AUTHORING}/blocks/HLUPV_Blocks.kicad_blocks"'
    if text.count(expected) != 1 or not (authoring / BLOCKS).is_dir():
        raise HardwareError(f"Unexpected design-block table template: {table}")

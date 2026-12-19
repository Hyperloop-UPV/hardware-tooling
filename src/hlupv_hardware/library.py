"""Inspect or restore the board's Git dependency. Approval is checked separately."""

import re
from pathlib import Path

from .tools import HardwareError, git

LIBRARY = "design/ecad-library"
REMOTE = "https://github.com/Hyperloop-UPV/ecad-library.git"


def pin(root: Path) -> str:
    modules = root / ".gitmodules"
    if modules.is_symlink() or not modules.is_file():
        raise HardwareError("Expected the template's .gitmodules file.")
    config = ["config", "--no-includes", "--file", ".gitmodules", "--get-all"]
    for key, value in (("path", LIBRARY), ("url", REMOTE)):
        if git(root, *config, f"submodule.{LIBRARY}.{key}") != value:
            raise HardwareError(f"Unexpected {key} for {LIBRARY}; expected {value}.")
    paths = git(
        root,
        "config",
        "--no-includes",
        "--file",
        ".gitmodules",
        "--get-regexp",
        r"^submodule\..*\.path$",
    )
    if sum(line.endswith(f" {LIBRARY}") for line in paths.splitlines()) != 1:
        raise HardwareError(f"Ambiguous Git submodule mapping for {LIBRARY}.")
    entry = git(root, "ls-tree", "HEAD", "--", LIBRARY)
    match = re.fullmatch(rf"160000 commit ([a-f0-9]+)\t{LIBRARY}", entry)
    if not match:
        raise HardwareError(f"Missing committed submodule at {LIBRARY}.")
    return match[1]


def status(root: Path) -> dict:
    expected = pin(root)
    folder = root / LIBRARY
    if folder.is_symlink() or folder.parent.is_symlink():
        raise HardwareError("Refusing a linked design or library directory.")
    index = git(root, "ls-files", "--stage", "--", LIBRARY)
    staged = index != f"160000 {expected} 0\t{LIBRARY}"
    result = {"pin": expected, "staged_change": staged, "checkout": None, "dirty": False}
    if not (folder / ".git").exists():
        if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
            raise HardwareError(f"{LIBRARY} contains files but is not a submodule checkout.")
        return {**result, "state": "uninitialized"}
    if Path(git(folder, "rev-parse", "--show-toplevel")).resolve() != folder:
        raise HardwareError(f"Expected a Git working tree at {folder}.")
    actual = git(folder, "rev-parse", "HEAD")
    dirty = bool(git(folder, "status", "--porcelain", "--untracked-files=all"))
    tags = git(folder, "tag", "--points-at", "HEAD", "--list", "v*")
    return {
        **result,
        "state": "matched" if actual == expected else "different",
        "checkout": actual,
        "local_tags": ", ".join(tags.splitlines()) or None,
        "dirty": dirty,
    }


def sync(root: Path, *, dry_run: bool = False) -> dict:
    before = status(root)
    if before["staged_change"] or git(root, "status", "--porcelain", "--", ".gitmodules"):
        raise HardwareError("Resolve the pending library pin or .gitmodules changes before sync.")
    if before["dirty"]:
        raise HardwareError("Library has local edits. Save them in the library before syncing.")
    if before["state"] == "matched":
        return {"action": "already at pin", **before}

    folder = root / LIBRARY
    if before["checkout"]:
        if git(folder, "branch", "--show-current"):
            raise HardwareError("Library is on a working branch. Detach it explicitly before sync.")
        if not git(folder, "for-each-ref", "--contains=HEAD", "--format=%(refname)"):
            raise HardwareError("Save the detached library commit on a branch before syncing.")
        if git(folder, "remote", "get-url", "origin") != REMOTE:
            raise HardwareError("Library origin differs from the shared repository.")
    # Git uses the local URL after initialization, even if .gitmodules later changes.
    key = f"submodule.{LIBRARY}.url"
    configured = git(root, "config", "--name-only", "--list").splitlines()
    if key in configured and git(root, "config", "--get-all", key) != REMOTE:
        raise HardwareError("Local submodule URL differs from the shared repository.")
    if dry_run:
        return {"action": "would restore pin", **before}
    git(root, "submodule", "update", "--init", "--checkout", "--", LIBRARY, timeout=180)
    after = status(root)
    if after["state"] != "matched" or after["dirty"] or after["staged_change"]:
        raise HardwareError("Library changed during sync. Inspect `hw library status`.")
    return {"action": "restored pin", **after}

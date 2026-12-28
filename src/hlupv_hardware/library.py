"""Inspect or restore the board's Git dependency. Approval is checked separately."""

import json
import re
from pathlib import Path

from . import catalogue, drafts, review, workspaces
from .tools import HardwareError, git

LIBRARY = "design/ecad-library"
REMOTE = workspaces.REMOTE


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
    result["drafts"] = [catalogue.label(row) for row in drafts.dependencies(root)]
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


def ready(root):
    before = status(root)
    if before["staged_change"] or git(root, "status", "--porcelain", "--", ".gitmodules"):
        raise HardwareError("Resolve the pending library pin or .gitmodules changes before sync.")
    return before


def edit(root, queries, workspace=None, *, remove=False, refresh=False, dry_run=False):
    state = ready(root)
    if state["state"] != "matched" or state["dirty"]:
        raise HardwareError("Run `hw library sync` before editing the draft list.")
    return drafts.edit(
        root,
        root / LIBRARY,
        queries,
        workspace,
        remove=remove,
        refresh=refresh,
        dry_run=dry_run,
    )


def sync(root: Path, *, workspace=None, dry_run: bool = False) -> dict:
    before = ready(root)
    folder = root / LIBRARY
    drafts.local_mode(root)
    if before["state"] == "matched":
        if before["dirty"]:
            raise HardwareError("Library has local edits. Save them in the library before syncing.")
        return {"action": "already at pin; board-local drafts retained", **before}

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
    return {"action": "restored pin; board-local drafts retained", **after}


def published(folder: Path, tag: str) -> dict:
    if not re.fullmatch(r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", tag):
        raise HardwareError("Specify a release tag, e.g. v1.2.3.")
    remote = git(folder, "ls-remote", "--refs", REMOTE, "refs/tags/" + tag)
    if not remote:
        raise HardwareError(f"No published tag {tag}.")
    commit = remote.split()[0]
    try:
        git(folder, "--no-replace-objects", "cat-file", "-e", review.VERIFIER + "^{commit}")
    except HardwareError:
        git(
            folder,
            "fetch",
            "--no-tags",
            "--no-write-fetch-head",
            REMOTE,
            review.VERIFIER,
            timeout=180,
        )
    evidence = review.verifier(
        folder,
        """
from tools.approval import verify_release
import json
manifest = verify_release(Path(sys.argv[1]) / "release", sys.argv[2])
print(json.dumps(manifest))
""",
        commit,
    )
    manifest = json.loads(evidence)
    if manifest["release_tag"] != tag or manifest["source_commit"] != commit:
        raise HardwareError(f"Release evidence differs from {tag}.")
    return manifest


def update(root: Path, tag: str, *, dry_run: bool = False) -> dict:
    """Stage an attested library pin while preserving all board-local drafts."""
    before = ready(root)
    folder = root / LIBRARY
    drafts.local_mode(root)
    if before["state"] != "matched" or before["dirty"]:
        raise HardwareError("Start with a clean library checkout at the board pin.")
    if git(folder, "branch", "--show-current"):
        raise HardwareError("Start with a detached library checkout at the board pin.")
    if git(folder, "remote", "get-url", "origin") != REMOTE:
        raise HardwareError("Library origin differs from the shared repository.")
    if git(root, "status", "--porcelain", "--", "design/drafts"):
        raise HardwareError("Commit or stash board-local draft changes before updating the pin.")

    manifest = published(folder, tag)
    target = manifest["source_commit"]
    result = {
        "tag": tag,
        "commit": target,
        "drafts": before["drafts"],
        "promotion": "board-local drafts are unchanged; promote released parts manually in KiCad",
    }
    if dry_run:
        return {"action": "verified release; checkout unchanged", **result}

    git(folder, "fetch", "--no-tags", REMOTE, f"refs/tags/{tag}:refs/tags/{tag}", timeout=180)
    if git(folder, "rev-parse", "refs/tags/" + tag) != target:
        raise HardwareError("Fetched release tag differs from verified release evidence.")
    if git(folder, "merge-base", target, before["pin"]) != before["pin"]:
        raise HardwareError("Expected a verified descendant of the current pin.")
    if ready(root) != before:
        raise HardwareError("Board or library changed during release verification. Retry update.")
    git(folder, "switch", "--detach", target)
    try:
        git(root, "add", "--", LIBRARY)
    except HardwareError:
        git(folder, "switch", "--detach", before["pin"])
        raise
    return {"action": "staged verified dependency; review and commit", **result}

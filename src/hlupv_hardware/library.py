"""Inspect or restore the board's Git dependency. Approval is checked separately."""

import hashlib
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


def edit(root, queries, workspace=None, *, remove=False, dry_run=False):
    if ready(root)["state"] != "matched":
        raise HardwareError("Run `hw library sync` before editing the draft list.")
    return drafts.edit(root, root / LIBRARY, queries, workspace, remove=remove, dry_run=dry_run)


def sync(root: Path, *, workspace=None, dry_run: bool = False) -> dict:
    before = ready(root)
    folder = root / LIBRARY
    rows = drafts.dependencies(root)
    if before["state"] == "matched":
        if rows or drafts.cache_path(root).exists():
            action = "would rebuild drafts" if dry_run else "restored pin and rebuilt drafts"
            preview = drafts.restore(root, folder, rows, workspace, dry_run=dry_run)
            return {"action": action, **status(root), **preview}
        if before["dirty"]:
            raise HardwareError("Library has local edits. Save them in the library before syncing.")
        return {"action": "already at pin", **before}

    previous = {}
    if before["checkout"]:
        previous = drafts.check_edits(root, folder)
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
    if previous:
        drafts.apply(root, folder, {}, [])
    try:
        git(root, "submodule", "update", "--init", "--checkout", "--", LIBRARY, timeout=180)
    except HardwareError:
        if previous and git(folder, "rev-parse", "HEAD") == before["checkout"]:
            drafts.apply(root, folder, previous, rows)
        raise
    after = status(root)
    if after["state"] != "matched" or after["dirty"] or after["staged_change"]:
        raise HardwareError("Library changed during sync. Inspect `hw library status`.")
    if rows or drafts.cache_path(root).exists():
        return sync(root, workspace=workspace)
    return {"action": "restored pin", **after}


def published(folder, tag):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise HardwareError("Specify a release tag, e.g. v0.2.0.")
    remote = git(folder, "ls-remote", "--refs", REMOTE, "refs/tags/" + tag)
    if not remote:
        raise HardwareError(f"No published tag {tag}.")
    commit = remote.split()[0]
    try:
        git(folder, "--no-replace-objects", "cat-file", "-e", review.VERIFIER + "^{commit}")
    except HardwareError:
        # A board pinned to an earlier release may not have the new tooling's validator yet.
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


def update(root, tag, *, workspace=None, dry_run=False):
    """Only retire the draft list when every snapshot is identical to published content."""
    before = ready(root)
    folder = root / LIBRARY
    if before["state"] != "matched" or git(folder, "branch", "--show-current"):
        raise HardwareError("Start with a detached library checkout at the board pin.")
    if git(folder, "remote", "get-url", "origin") != REMOTE:
        raise HardwareError("Library origin differs from the shared repository.")
    if git(root, "diff", "--cached", "--name-only", "--", drafts.LOCK.as_posix()):
        raise HardwareError("Commit or unstage the draft list before updating.")
    rows = drafts.dependencies(root)
    previous = drafts.check_edits(root, folder)
    files = drafts.materialize(drafts.source(root, folder, rows, workspace), rows)
    if any(files.get(path) != data for path, data in previous.items()):
        raise HardwareError("The preview differs from the draft list. Run `hw library sync` first.")
    manifest = published(folder, tag)
    target = manifest["source_commit"]
    differences = [
        p.as_posix()
        for p, data in files.items()
        if manifest["files"].get(p.as_posix()) != hashlib.sha256(data).hexdigest()
    ]
    if differences:
        raise HardwareError(
            "Missing or changed in release; review before updating: " + ", ".join(differences)
        )
    result = {"tag": tag, "commit": target, "drafts": before["drafts"]}
    if dry_run:
        return {"action": "verified release; checkout unchanged", **result}
    git(folder, "fetch", "--no-tags", REMOTE, f"refs/tags/{tag}:refs/tags/{tag}", timeout=180)
    if (
        git(folder, "rev-parse", "refs/tags/" + tag) != target
        or git(folder, "merge-base", target, before["pin"]) != before["pin"]
    ):
        raise HardwareError("Expected a verified descendant of the current pin.")
    lock = root / drafts.LOCK
    old_lock = lock.read_bytes() if rows else None
    if drafts.dependencies(root) != rows or ready(root) != before:
        raise HardwareError("Library changed during verification. Retry update.")
    drafts.apply(root, folder, {}, [], change_lock=True)
    try:
        git(folder, "switch", "--detach", target)
        paths = [LIBRARY]
        if git(root, "ls-files", "--", drafts.LOCK.as_posix()):
            paths.append(drafts.LOCK.as_posix())
        git(root, "add", "--", *paths)
    except HardwareError:
        git(folder, "switch", "--detach", before["pin"])
        if old_lock:
            lock.write_bytes(old_lock)
        drafts.apply(root, folder, previous, rows)
        raise
    return {"action": "staged verified dependency; review and commit", **result}

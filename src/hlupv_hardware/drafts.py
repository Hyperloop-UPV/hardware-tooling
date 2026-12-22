"""Rebuild a local draft overlay over the board's unchanged, committed library."""

import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from . import catalogue, kicad_assets, review, workspaces
from .tools import HardwareError, git

LOCK = Path("design/drafts.json")


def dependencies(root):
    path = catalogue.safe_path(root, LOCK)
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_bytes())
        if not isinstance(rows, list) or not rows:
            raise ValueError("expected a nonempty list")
        seen = set()
        for row in rows:
            if set(row) != {"part_id", "revision", "commit"}:
                raise ValueError("expected part_id, revision and commit")
            catalogue.paths(row["part_id"], row["revision"], None)
            if not re.fullmatch("[0-9a-f]{40}", row["commit"]) or catalogue.label(row) in seen:
                raise ValueError("invalid or duplicate draft")
            seen.add(catalogue.label(row))
        return rows
    except (ValueError, KeyError, TypeError) as exc:
        raise HardwareError(f"{LOCK}: {exc}") from exc


def cache_path(root):
    return Path(git(root, "rev-parse", "--absolute-git-dir")) / "hw-draft-files.json"


def managed(root):
    cache = cache_path(root)
    if not cache.exists():
        return {}
    data = json.loads(cache.read_bytes())
    allowed = {
        "parts": (".json",),
        catalogue.SYMBOLS.as_posix(): (".kicad_sym",),
        catalogue.FOOTPRINTS.as_posix(): (".kicad_mod", ".step", ".stp", ".wrl"),
    }
    if not isinstance(data, dict):
        raise HardwareError(f"Invalid managed file list: {cache}")
    files = {}
    for key, digest in data.items():
        path = Path(key)
        if (
            path.is_absolute()
            or ".." in path.parts
            or not any(
                path.is_relative_to(folder) and path.suffix in extensions
                for folder, extensions in allowed.items()
            )
        ):
            raise HardwareError(f"Unexpected managed path: {key}")
        files[path] = digest
    return files


def check_edits(root, folder):
    """Only untracked files we wrote, with their original bytes, may be removed."""
    old = managed(root)
    for line in git(folder, "status", "--porcelain", "--untracked-files=all").splitlines():
        if not line.startswith("?? ") or Path(line[3:]) not in old:
            raise HardwareError(f"Library has local edits: {line}. Preserve them before syncing.")
    previous = {}
    for path, digest in old.items():
        file = catalogue.safe_path(folder, path)
        if not file.exists():
            continue
        if git(folder, "ls-files", "--", path.as_posix()):
            raise HardwareError(f"Managed path is now tracked: {path}. Inspect the library.")
        data = file.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise HardwareError(
                f"Edited draft {path}. Save the changes in the authoring workspace first."
            )
        previous[path] = data
    return previous


def materialize(source, rows, pending=None):
    files = {}
    for row in rows:
        key, revision, commit = row["part_id"], row["revision"], row["commit"]
        if commit is None:
            assets = pending[catalogue.label(row)]
        else:
            record_path = Path("parts") / key / f"{revision}.json"
            data = review.blob(source, commit, record_path)
            record = catalogue.read_record(data, record_path)
            paths = catalogue.paths(
                key, revision, record["footprint"], record.get("models", [])
            )
            assets = {record_path: data, **{p: review.blob(source, commit, p) for p in paths[1:]}}
        for path, content in assets.items():
            if files.setdefault(path, content) != content:
                raise HardwareError(f"Drafts disagree on {path}. Resolve this in ecad-library.")
    if files:
        with TemporaryDirectory() as temp:
            for path, content in files.items():
                target = Path(temp) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            review.validate(source, Path(temp))
    return files


def _write(path, data):
    if data is None:
        path.unlink(missing_ok=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(data)


def apply(root, folder, files, rows, *, dry_run=False, change_lock=False):
    previous = check_edits(root, folder)
    if change_lock and git(root, "diff", "--cached", "--name-only", "--", LOCK.as_posix()):
        raise HardwareError(f"Commit or unstage {LOCK} before changing the draft list.")
    wanted = {}
    for path, data in files.items():
        target = catalogue.safe_path(folder, path)
        if path not in previous and target.exists():
            existing_data = target.read_bytes().replace(b"\r\n", b"\n")
            model_path = (
                path.parent.is_relative_to(catalogue.FOOTPRINTS)
                and path.suffix in {".step", ".stp", ".wrl"}
            )
            matching_model = model_path and existing_data == data
            matching_footprint = (
                path.parent == catalogue.FOOTPRINTS
                and path.suffix == ".kicad_mod"
                and kicad_assets.same_footprint(existing_data, data)
            )
            if not (matching_model or matching_footprint):
                raise HardwareError(f"Draft conflicts with existing library file: {path}")
            if existing_data == data:
                continue
        wanted[path] = data
    if dry_run:
        return
    cache = cache_path(root)
    lock = catalogue.safe_path(root, LOCK)
    before = {folder / path: data for path, data in previous.items()}
    after = {folder / path: data for path, data in wanted.items()}
    for path, value in [
        (cache, {p.as_posix(): hashlib.sha256(d).hexdigest() for p, d in wanted.items()}),
        (lock, rows),
    ]:
        if path == lock and not change_lock:
            continue
        if path.is_symlink():
            raise HardwareError(f"Refusing a linked file: {path}")
        if path.exists():
            before[path] = path.read_bytes()
        if value:
            after[path] = (json.dumps(value, indent=2) + "\n").encode()
    changed = []
    try:
        for path in sorted(before.keys() | after.keys()):
            if before.get(path) == after.get(path):
                continue
            if path in before:
                if path.read_bytes() != before[path]:
                    raise HardwareError(f"Concurrent edit to {path}")
                path.unlink()
            elif path.exists():
                raise HardwareError(f"Refusing to overwrite {path}")
            changed.append(path)
            _write(path, after.get(path))
    except (OSError, HardwareError):
        for path in reversed(changed):
            path.unlink(missing_ok=True)
            _write(path, before.get(path))
        raise


def source(root, folder, rows, workspace):
    if rows:
        return workspaces.select(root, workspace, fallback=folder)
    return folder


def restore(root, folder, rows, workspace=None, *, dry_run=False, change_lock=False):
    files = materialize(source(root, folder, rows, workspace), rows)
    apply(root, folder, files, rows, dry_run=dry_run, change_lock=change_lock)
    return {"drafts": [catalogue.label(row) for row in rows], "files": len(files)}


def edit(root, folder, queries, workspace=None, *, remove=False, dry_run=False):
    before = dependencies(root)
    selected = {catalogue.label(row): row for row in before}
    check_edits(root, folder)
    if remove:
        for query in queries:
            record = catalogue.resolve(before, query)
            selected.pop(catalogue.label(record), None)
    else:
        workspace = workspaces.select(root, workspace)
        items = list(catalogue.records(workspace, incomplete={}))
        pending = {}
        for query in queries:
            record = catalogue.resolve(items, query)
            pending[catalogue.label(record)] = review.assets(workspace, record)
            selected[catalogue.label(record)] = {
                "part_id": record["part_id"],
                "revision": record["revision"],
                "commit": None,
            }
        files = materialize(workspace, selected.values(), pending)
        apply(root, folder, files, [], dry_run=True, change_lock=True)
        for key in pending:
            record = catalogue.resolve(items, key)
            snapshot = review.snapshot(workspace, record, dry_run=dry_run)
            selected[key]["commit"] = snapshot.get("commit")
    rows = [selected[key] for key in sorted(selected)]
    if dry_run and not remove:
        return {"action": "would snapshot and apply", "drafts": sorted(selected)}
    result = restore(root, folder, rows, workspace, dry_run=dry_run, change_lock=True)
    return {
        "action": "would change draft list" if dry_run else "updated local preview",
        "dependency_file": LOCK.as_posix(),
        **result,
    }

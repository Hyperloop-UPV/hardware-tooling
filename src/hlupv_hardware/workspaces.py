"""One local authoring checkout, independent of board submodules."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import review
from .tools import HardwareError, git

REMOTE = f"https://github.com/{review.REPOSITORY}.git"


def settings_path() -> Path:
    base = os.environ.get("APPDATA" if os.name == "nt" else "XDG_CONFIG_HOME")
    if base and Path(base).is_absolute():
        return Path(base) / "hlupv-hardware/workspace"
    return Path.home() / ".config/hlupv-hardware/workspace"


def saved() -> Path | None:
    file = settings_path()
    if not file.exists():
        return None
    value = file.read_text(encoding="utf-8").removesuffix("\n")
    if not Path(value).is_absolute() or not value.isprintable():
        raise HardwareError(f"Invalid workspace in {file}. Run `hw setup PATH`.")
    return Path(value)


def _remember(root: Path) -> None:
    file = settings_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=file.parent, delete_on_close=False) as handle:
        handle.write((str(root) + "\n").encode())
        handle.close()
        Path(handle.name).replace(file)


def _local(directory: Path) -> Path | None:
    """Prefer an explicitly visited library over a saved default."""
    directory = directory.resolve()
    for path in (directory, *directory.parents):
        if (path / ".git").exists():
            if (path / "schemas/part.schema.json").is_file() and not (path / "design").exists():
                return path
            break
    return None


def _checkout(path: Path) -> Path:
    if not path.is_dir():
        raise HardwareError(f"Missing workspace: {path}. Run `hw setup PATH` to select a clone.")
    root = Path(git(path, "rev-parse", "--show-toplevel")).resolve()
    if (
        not (root / "schemas/part.schema.json").is_file()
        or (root / "design").exists()
        or git(root, "rev-parse", "--show-superproject-working-tree")
    ):
        raise HardwareError("Use a separate ecad-library authoring clone. Run `hw setup`.")
    return root


def select(directory: Path, explicit=None, *, fallback=None) -> Path:
    path = explicit or os.environ.get("HW_ECAD_LIBRARY") or _local(directory)
    if path:
        return _checkout(Path(path).expanduser())
    if root := saved():
        if root.resolve() != root or not root.is_dir():
            raise HardwareError(f"Workspace moved: {root}. Run `hw setup PATH` to select a clone.")
        _validate(root)
        return root
    if fallback is not None:
        return fallback
    raise HardwareError("Run `hw setup` to prepare a separate ecad-library authoring clone.")


def _validate(root: Path) -> None:
    if not (root / ".git").exists() or _checkout(root) != root:
        raise HardwareError(
            f"Expected a separate ecad-library clone at {root}. Choose another path."
        )
    origin = git(root, "config", "--default", "", "--get", "remote.origin.url").removesuffix(".git")
    if origin not in (REMOTE.removesuffix(".git"), f"git@github.com:{review.REPOSITORY}"):
        raise HardwareError(f"Expected {review.REPOSITORY} as origin. Choose another clone.")
    if git(root, "rev-parse", "--is-shallow-repository") != "false":
        raise HardwareError("Use a full clone. Run `git fetch --unshallow origin` in the library.")
    try:
        git(
            root,
            "--no-replace-objects",
            "merge-base",
            "--is-ancestor",
            review.VERIFIER,
            "refs/heads/main",
        )
    except HardwareError as exc:
        raise HardwareError(
            "Expected local main with the pinned ECAD validator in its history."
        ) from exc


def setup(directory: Path, target: Path | None, *, dry_run=False) -> dict:
    env = os.environ.get("HW_ECAD_LIBRARY")
    if target and env and target.expanduser().resolve() != Path(env).expanduser().resolve():
        raise HardwareError("Unset HW_ECAD_LIBRARY before selecting a different default.")
    selected = target or env or _local(directory) or saved()
    path = Path(selected).expanduser() if selected else Path.home() / "Hyperloop-UPV/ecad-library"
    if path.is_symlink() or not str(path.resolve()).isprintable():
        raise HardwareError("Choose a direct, printable workspace path.")
    root = path.resolve()
    result = {"workspace": str(root), "settings": str(settings_path())}
    clone = not root.exists()
    if clone:
        if selected and not target:
            raise HardwareError(
                f"Missing workspace: {root}. Use `hw setup PATH` to confirm cloning."
            )
        if any((parent / ".git").exists() for parent in root.parents):
            raise HardwareError("Choose a workspace outside existing Git repositories.")
        if dry_run:
            return {"action": "would clone and remember", "origin": REMOTE, **result}
        root.parent.mkdir(parents=True, exist_ok=True)
        git(root.parent, "clone", "--branch", "main", "--", REMOTE, str(root), timeout=180)
    _validate(root)
    if not dry_run:
        _remember(root)
    action = "cloned and remembered" if clone else "remembered existing clone"
    if dry_run:
        action = "would remember existing clone"
    try:
        git(root, "var", "GIT_AUTHOR_IDENT")
        git(root, "var", "GIT_COMMITTER_IDENT")
        identity = "ready"
    except HardwareError:
        identity = "Set Git user.name and user.email before committing or snapshotting drafts."
    return {"action": action, **result, "git_identity": identity, "next": "hw part status"}

"""Discover a template-based board and initialize it once."""

import json
import re
from pathlib import Path

from . import library
from .tools import HardwareError, git

DESIGN_ID = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-[0-9]{2,}")


def repository(directory: Path) -> Path:
    root = Path(git(directory, "rev-parse", "--show-toplevel")).resolve()
    design = root / "design"
    if not design.is_dir() or design.is_symlink():
        raise HardwareError(f"{root} is not a board repository with a design/ directory.")
    return root


def output_directory(root: Path, output: Path | None = None) -> Path:
    directory = output or root / "build"
    if directory.is_symlink() or directory.is_junction():
        raise HardwareError(f"Expected a local output directory: {directory}")
    directory.mkdir(exist_ok=True)
    return directory


def project(root: Path) -> tuple[Path, dict]:
    files = list((root / "design").glob("*.kicad_pro"))
    if len(files) != 1:
        raise HardwareError("Expected one KiCad project in design/.")
    path = files[0]
    for suffix in (".kicad_pro", ".kicad_sch", ".kicad_pcb", ".kicad_dru"):
        file = path.with_suffix(suffix)
        if file.is_symlink() or not file.is_file():
            raise HardwareError(f"Expected a regular file: {file}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        sheet = data["schematic"]["top_level_sheets"][0]
        if (
            data["meta"]["filename"] != path.name
            or sheet["filename"] != path.with_suffix(".kicad_sch").name
            or not isinstance(data["text_variables"], dict)
        ):
            raise HardwareError(f"Check project filenames and text variables in {path.name}.")
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise HardwareError(f"Invalid KiCad 10 project {path.name}: {exc}") from exc
    return path, data


def status(root: Path) -> dict:
    path, data = project(root)
    fields = data["text_variables"]
    return {
        "project": str(path),
        "design_id": fields.get("DESIGN_ID"),
        "name": fields.get("BOARD_NAME"),
        "designer": fields.get("DESIGNER"),
        "pcb_revision": fields.get("PCB_REV"),
        "branch": git(root, "branch", "--show-current") or "detached HEAD",
        "commit": git(root, "rev-parse", "HEAD"),
        "changes": git(root, "status", "--short").splitlines(),
        "library": library.status(root),
    }


def initialize(
    root: Path, design_id: str, name: str, designer: str | None = None, *, dry_run: bool = False
) -> dict:
    path, data = project(root)
    fields = data["text_variables"]
    if path.stem != "Board" or fields.get("DESIGN_ID") != "UNASSIGNED":
        raise HardwareError("Initialization requires an unassigned Board.kicad_pro template.")
    if not DESIGN_ID.fullmatch(design_id):
        raise HardwareError("Use an uppercase family and sequential design ID such as LCU-02.")
    name = name.strip()
    if designer is None:
        try:
            designer = git(root, "var", "GIT_AUTHOR_IDENT").rsplit(" <", 1)[0]
        except HardwareError as exc:
            raise HardwareError("Set your Git author identity or pass --designer.") from exc
    designer = designer.strip()
    for label, value in (("name", name), ("designer", designer)):
        if not value or not value.isprintable() or "${" in value:
            raise HardwareError(f"Provide a non-empty, literal, single-line {label}.")

    branch = git(root, "branch", "--show-current")
    if not branch or git(root, "status", "--porcelain", "--untracked-files=all"):
        raise HardwareError("Start initialization on a clean, named Git branch.")
    if branch == "main" and git(root, "branch", "--all", "--list", "develop", "*/develop"):
        raise HardwareError("A develop branch exists. Switch to it before initializing.")
    if any(path.parent.glob("*.lck")):
        raise HardwareError("Close KiCad before initializing this board.")

    files = {}
    for suffix in (".kicad_pro", ".kicad_sch", ".kicad_pcb", ".kicad_dru"):
        src = path.with_suffix(suffix)
        dst = src.with_stem(design_id)
        if dst.exists() or dst.is_symlink():
            raise HardwareError(f"Destination already exists: {dst}")
        files[src] = dst
    git(root, "ls-files", "--error-unmatch", "--", *(p.relative_to(root).as_posix() for p in files))
    data["meta"]["filename"] = files[path].name
    data["schematic"]["top_level_sheets"][0]["filename"] = f"{design_id}.kicad_sch"
    fields.update(DESIGN_ID=design_id, BOARD_NAME=name, DESIGNER=designer)
    result = {
        "branch": "develop" if branch == "main" else branch,
        "design_id": design_id,
        "name": name,
        "designer": designer,
        "files": [p.name for p in files.values()],
        "library": library.sync(root, dry_run=dry_run),
    }
    if dry_run:
        return {"action": "would stage initialization", **result}

    # Create all destinations exclusively before removing a single source.
    originals = {p: p.read_bytes() for p in files}
    if branch == "main":
        git(root, "switch", "-c", "develop")
    created = []
    try:
        for src, dst in files.items():
            with dst.open("xb") as stream:
                created.append(dst)
                if src == path:
                    stream.write((json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode())
                else:
                    stream.write(originals[src])
        for src in files:
            src.unlink()
        paths = [p.relative_to(root).as_posix() for p in (*files, *created)]
        git(root, "add", "-A", "--", *paths)
    except (OSError, HardwareError) as exc:
        for src, content in originals.items():
            if not src.exists():
                src.write_bytes(content)
        for dst in created:
            dst.unlink(missing_ok=True)
        raise HardwareError(f"{exc}. Original files restored on {result['branch']}.") from exc
    return {"action": "staged initialization; review with git diff --cached", **result}

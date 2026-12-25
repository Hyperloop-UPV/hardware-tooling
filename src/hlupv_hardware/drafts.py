"""Manage tracked, board-local snapshots of draft ECAD parts."""

import json
from pathlib import Path

import sexpdata

from . import catalogue, review, workspaces
from .tools import HardwareError

DRAFT_PARTS = Path("design/drafts/parts")
DRAFT_SYMBOLS = Path("design/drafts/symbols/HLUPV_Drafts.kicad_symdir")
DRAFT_FOOTPRINTS = Path("design/drafts/footprints/HLUPV_DraftFootprints.pretty")
DRAFT_MODELS = Path("design/drafts/footprints/HLUPV_DraftFootprints.3dshapes")


def local_mode(root):
    """Validate the required board-local draft directories; there is no overlay mode."""
    for relative in (DRAFT_PARTS, DRAFT_SYMBOLS, DRAFT_FOOTPRINTS):
        path = root / relative
        if path.is_symlink() or path.is_junction() or not path.is_dir():
            raise HardwareError(f"Expected a tracked board-local draft directory: {path}")
    return True


def _local_records(root):
    records = []
    folder = catalogue.safe_path(root, DRAFT_PARTS)
    if folder.is_symlink() or folder.is_junction():
        raise HardwareError(f"Refusing linked draft records: {folder}")
    for path in sorted(folder.glob("*/*.json")):
        relative = path.relative_to(root)
        if path.is_symlink() or path.is_junction():
            raise HardwareError(f"Refusing linked draft record: {path}")
        try:
            record = json.loads(path.read_bytes())
            expected = DRAFT_PARTS / record["part_id"] / f"{record['revision']}.json"
            if expected != relative:
                raise ValueError(f"expected record path {expected}")
            catalogue.paths(
                record["part_id"], record["revision"], record["footprint"], record.get("models", [])
            )
        except (ValueError, KeyError, TypeError) as error:
            raise HardwareError(f"Invalid board-local draft {path}: {error}") from error
        records.append(record)
    return records


def dependencies(root):
    local_mode(root)
    return [
        {"part_id": record["part_id"], "revision": record["revision"], "commit": None}
        for record in _local_records(root)
    ]


def _draft_footprint_name(record):
    return f"HLUPV_DRAFT_{record['part_id']}_R{record['revision']}"


def _direct(node, name):
    tag = sexpdata.Symbol(name)
    return [
        item for item in node[1:]
        if isinstance(item, list) and item and item[0] == tag
    ]


def _local_assets(root, workspace, record):
    source_assets = review.assets(workspace, record)
    record_path = Path("parts") / record["part_id"] / f"{record['revision']}.json"
    symbol_path = catalogue.SYMBOLS / f"{record['part_id']}_R{record['revision']}.kicad_sym"
    footprint_path = (
        catalogue.FOOTPRINTS / f"{record['footprint']}.kicad_mod"
        if record["footprint"] is not None
        else None
    )
    result = {
        DRAFT_PARTS / record["part_id"] / f"{record['revision']}.json":
            source_assets[record_path],
    }

    try:
        symbol_data = source_assets.get(symbol_path)
        draft_footprint = _draft_footprint_name(record) if footprint_path else None
        if symbol_data is not None:
            symbol = sexpdata.loads(symbol_data.decode("utf-8-sig"))
            symbol_forms = _direct(symbol, "symbol")
            if len(symbol_forms) != 1:
                raise ValueError("expected one symbol")
            for field in _direct(symbol_forms[0], "property"):
                if len(field) >= 3 and field[1] == "Footprint":
                    field[2] = (
                        f"HLUPV_DraftFootprints:{draft_footprint}" if draft_footprint else ""
                    )
                    break
            result[DRAFT_SYMBOLS / symbol_path.name] = (
                sexpdata.dumps(symbol).replace("\r\n", "\n") + "\n"
            ).encode()

        if footprint_path:
            footprint = sexpdata.loads(source_assets[footprint_path].decode("utf-8-sig"))
            if not isinstance(footprint, list) or not footprint or footprint[0] != sexpdata.Symbol("footprint"):
                raise ValueError("expected a KiCad footprint")
            source_name = record["footprint"]
            footprint[1] = draft_footprint
            models = {
                path.name: data
                for path, data in source_assets.items()
                if path.parent == catalogue.FOOTPRINTS / f"{source_name}.3dshapes"
            }
            for model in _direct(footprint, "model"):
                if len(model) < 2 or not isinstance(model[1], str):
                    raise ValueError("malformed 3D model reference")
                filename = model[1].replace("\\", "/").rsplit("/", 1)[-1]
                if filename not in models:
                    raise ValueError(f"missing model bytes for {filename}")
                model[1] = (
                    "${KIPRJMOD}/drafts/footprints/HLUPV_DraftFootprints.3dshapes/"
                    f"{draft_footprint}/{filename}"
                )
                result[DRAFT_MODELS / draft_footprint / filename] = models[filename]
            result[DRAFT_FOOTPRINTS / f"{draft_footprint}.kicad_mod"] = (
                sexpdata.dumps(footprint).replace("\r\n", "\n") + "\n"
            ).encode()
            local_record = json.loads(source_assets[record_path])
            local_record["footprint"] = draft_footprint
            result[DRAFT_PARTS / record["part_id"] / f"{record['revision']}.json"] = (
                json.dumps(local_record, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
            ).encode()
    except Exception as error:
        if isinstance(error, HardwareError):
            raise
        raise HardwareError(f"Cannot prepare board-local snapshot for {catalogue.label(record)}: {error}") from error
    return result


def _write_local(root, files, *, replace=False):
    targets = {catalogue.safe_path(root, path): data for path, data in files.items()}
    previous = {}
    for path, data in targets.items():
        if path.is_symlink() or path.is_junction():
            raise HardwareError(f"Refusing linked draft asset: {path}")
        if path.exists() and path.read_bytes() != data:
            if not replace:
                raise HardwareError(f"Board-local draft asset already differs: {path}")
            previous[path] = path.read_bytes()
    created = []
    changed = []
    try:
        for path, data in targets.items():
            if path.exists() and path not in previous:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            mode = "wb" if path in previous else "xb"
            if path in previous:
                changed.append(path)
            else:
                created.append(path)
            with path.open(mode) as stream:
                stream.write(data)
    except OSError as error:
        for path in reversed(changed):
            path.write_bytes(previous[path])
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise HardwareError(f"Could not write board-local draft snapshot: {error}") from error


def _draft_is_used(root, record):
    part_id = record["part_id"]
    revision = record["revision"]
    symbol_id = f"HLUPV_Drafts:{part_id}_R{revision}"
    footprint_id = _draft_footprint_name(record)
    for suffix in (".kicad_sch", ".kicad_pcb"):
        for path in (root / "design").rglob(f"*{suffix}"):
            if path.is_symlink() or path.is_junction():
                raise HardwareError(f"Refusing linked design file while checking draft use: {path}")
            try:
                parsed = sexpdata.loads(path.read_text(encoding="utf-8-sig"))
            except Exception as error:
                raise HardwareError(f"Cannot check draft references in {path}: {error}") from error
            tag = "symbol" if suffix == ".kicad_sch" else "footprint"
            for node in _walk_forms(parsed, tag):
                if suffix == ".kicad_sch":
                    if any(
                        len(item) >= 2
                        and item[0] in {sexpdata.Symbol("lib_id"), sexpdata.Symbol("lib_name")}
                        and item[1] == symbol_id
                        for item in node[1:]
                        if isinstance(item, list)
                    ):
                        return True
                elif len(node) >= 2 and node[1] == footprint_id:
                    return True
    return False


def _remove_local(root, records):
    for record in records:
        if _draft_is_used(root, record):
            raise HardwareError(
                f"{catalogue.label(record)} is still placed in a schematic or PCB; "
                "replace/remove the instance before removing its snapshot."
            )
    targets = []
    for record in records:
        targets.extend(
            [
                DRAFT_PARTS / record["part_id"] / f"{record['revision']}.json",
                DRAFT_SYMBOLS / f"{record['part_id']}_R{record['revision']}.kicad_sym",
            ]
        )
        footprint = record.get("footprint")
        if footprint:
            targets.append(DRAFT_FOOTPRINTS / f"{footprint}.kicad_mod")
            targets.extend((DRAFT_MODELS / footprint).glob("*"))
    for relative in targets:
        path = catalogue.safe_path(root, relative)
        if path.is_symlink() or path.is_junction():
            raise HardwareError(f"Refusing linked draft asset: {path}")
    for relative in targets:
        path = root / relative
        path.unlink(missing_ok=True)


def _walk_forms(node, name):
    if not isinstance(node, list):
        return
    if node and node[0] == sexpdata.Symbol(name):
        yield node
    for item in node:
        yield from _walk_forms(item, name)


def edit(root, folder, queries, workspace=None, *, remove=False, refresh=False, dry_run=False):
    local_mode(root)
    before = _local_records(root)
    if remove:
        removals = []
        for query in queries:
            removals.append(catalogue.resolve(before, query))
        if dry_run:
            for record in removals:
                if _draft_is_used(root, record):
                    raise HardwareError(f"{catalogue.label(record)} is still placed; remove its instances first.")
            return {"action": "would remove board-local draft snapshots",
                    "drafts": [catalogue.label(record) for record in removals]}
        _remove_local(root, removals)
        return {
            "action": "removed board-local draft snapshots",
            "drafts": [catalogue.label(record) for record in removals],
            "files": len(removals),
        }
    else:
        workspace = workspaces.select(root, workspace)
        items = list(catalogue.records(workspace, incomplete={}))
        selected_assets = {}
        selected_records = []
        current = {catalogue.label(record): record for record in before}
        for query in queries:
            record = catalogue.resolve(items, query)
            if refresh and catalogue.label(record) not in current:
                raise HardwareError(f"{catalogue.label(record)} is not a board-local draft; use add first.")
            selected_records.append(record)
            for path, data in _local_assets(root, workspace, record).items():
                previous = selected_assets.setdefault(path, data)
                if previous != data:
                    raise HardwareError(f"Draft snapshots disagree on {path}.")
        if dry_run:
            return {
                "action": "would add board-local snapshots",
                "drafts": [catalogue.label(record) for record in selected_records],
            }
        _write_local(root, selected_assets, replace=refresh)
        return {
            "action": (
                "refreshed board-local draft snapshots"
                if refresh
                else "added board-local draft snapshots"
            ),
            "drafts": [catalogue.label(record) for record in selected_records],
            "files": len(selected_assets),
        }

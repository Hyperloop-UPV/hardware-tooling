"""Native KiCad review PDFs, BOM and placement files from the same saved variant."""

import csv
import json
import re
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import sexpdata

from . import board, stackup
from .passives import quantity
from .tools import HardwareError, git, kicad, run

BOM_FIELDS = (
    "Reference", "Value", "Footprint", "Part ID", "Part Revision", "Description",
    "Manufacturer", "MPN", "Tolerance", "Voltage", "Power", "Dielectric", "QUANTITY",
)
BOM_LABELS = (
    "Refs", "Value", "Footprint", "Part ID", "Part Revision", "Description",
    "Manufacturer", "MPN", "Tolerance", "Voltage", "Power", "Dielectric", "Qty",
)
BOM_GROUP_BY = (
    "Reference",
)
BOM_HEADER = ",".join(BOM_LABELS)
POSITION_HEADER = "Ref,Val,Package,PosX,PosY,Rot,Side"


def variant_names(settings):
    """KiCad 10 silently falls back to the base population for an unknown name."""
    names = []
    seen = set()
    for entry in settings["schematic"].get("variants", []):
        name = entry.get("name") if isinstance(entry, dict) else None
        if (
            not isinstance(name, str)
            or not name.strip()
            or not name.isprintable()
            or name.startswith((".", "-"))
            or name.endswith((".", " "))
            or re.search(r'[<>:"/\\|?*]', name)
            or re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name)
            or name.casefold() in seen
        ):
            raise HardwareError(f"Expected a unique portable KiCad variant name, got {name!r}.")
        seen.add(name.casefold())
        names.append(name)
    return names


def _validate_csv(path, header):
    if path.is_symlink() or not path.is_file():
        raise HardwareError(f"KiCad did not create {path.name}.")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        if next(csv.reader(stream), None) != header.split(","):
            raise HardwareError(f"Unexpected columns in {path.name}; check the KiCad preset.")


def _schematic_bom_fields(project, identities=None):
    fields = set(BOM_FIELDS)
    for path in project.parent.rglob("*.kicad_sch"):
        if path.is_relative_to(project.parent / "ecad-library"):
            continue
        if path.is_symlink() or path.is_junction():
            raise HardwareError(f"Refusing linked schematic while discovering BOM fields: {path}")
        try:
            root = sexpdata.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as error:
            raise HardwareError(f"Cannot read schematic fields from {path}: {error}") from error
        if identities is not None:
            for placed in _children(root, "symbol"):
                lib = next((p[1] for p in _children(placed, "lib_id")), "")
                props = {p[1]: p[2] for p in _children(placed, "property")}
                for instances in _children(placed, "instances"):
                    for design in _children(instances, "project"):
                        for instance in _children(design, "path"):
                            for ref in _children(instance, "reference"):
                                identities[ref[1]] = (
                                    props.get("Part ID"), props.get("Part Revision"),
                                    lib.startswith("HLUPV_Drafts:"),
                                )

        def symbols(value):
            if not isinstance(value, list):
                return
            if value and str(value[0]) == "symbol":
                for item in value[1:]:
                    if (
                        isinstance(item, list)
                        and len(item) > 2
                        and str(item[0]) == "property"
                        and isinstance(item[1], str)
                        and item[1]
                    ):
                        name = item[1]
                        if any(char in name for char in ",\r\n"):
                            raise HardwareError(
                                f"Unsupported comma or newline in BOM field name: {name!r}"
                            )
                        fields.add(name)
            for item in value:
                symbols(item)

        symbols(root)
    additional = sorted(fields - set(BOM_FIELDS), key=lambda value: (value.casefold(), value))
    return (*BOM_FIELDS, *additional)


def _bom_labels(fields):
    labels = dict(zip(BOM_FIELDS, BOM_LABELS, strict=True))
    result = tuple(labels.get(name, name) for name in fields)
    if len({name.casefold() for name in result}) != len(result):
        raise HardwareError("A custom schematic field collides with a BOM export label.")
    return result


def _commit_if_clean(repository):
    try:
        if git(repository, "status", "--porcelain"):
            return None
        return git(repository, "rev-parse", "HEAD")
    except HardwareError:
        return None


def _children(node, name):
    return [v for v in node[1:] if isinstance(v, list) and v and str(v[0]) == name]


def _catalogue_records(root):
    records = {}
    for location in (
        root / "design/drafts/parts",
        root / "design/ecad-library/parts",
    ):
        if not location.is_dir():
            continue
        if location.is_symlink() or location.is_junction():
            raise HardwareError(f"Refusing linked catalogue records: {location}")
        for path in location.glob("*/*.json"):
            if path.is_symlink() or path.is_junction():
                raise HardwareError(f"Refusing linked catalogue record: {path}")
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                key = (record["part_id"], str(record["revision"]))
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise HardwareError(f"Invalid catalogue record {path}: {error}") from error
            records[(*key, True) if location.parent.name == "drafts" else key] = record
    return records


def _artifact_references(pcb, records):
    """Find direct PCB artifacts by their explicit catalogue identity fields."""
    identities = {
        key
        for key, record in records.items()
        if record.get("record_type") == "artifact"
    }
    if not identities:
        return set()
    try:
        board = sexpdata.loads(pcb.read_text(encoding="utf-8-sig"))
    except Exception as error:
        raise HardwareError(f"Cannot read PCB artifact identities from {pcb}: {error}") from error

    def children(node, name):
        tag = sexpdata.Symbol(name)
        return [
            item for item in node[1:]
            if isinstance(item, list) and item and item[0] == tag
        ]

    references = set()
    for footprint in children(board, "footprint"):
        fields = {
            item[1]: item[2]
            for item in children(footprint, "property")
            if len(item) >= 3 and isinstance(item[1], str) and isinstance(item[2], str)
        }
        key = fields.get("Part ID"), fields.get("Part Revision")
        if footprint[1].startswith("HLUPV_DraftFootprints:"):
            key = (*key, True)
        if key in identities:
            if fields.get("Reference"):
                references.add(fields["Reference"])
    return references


def _exclude_artifact_positions(path, references, *, header=POSITION_HEADER, column="Ref"):
    if not references:
        return
    header = header.split(",")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != header:
            raise HardwareError(f"Unexpected columns in {path.name}; check the KiCad preset.")
        rows = [row for row in reader if row.get(column) not in references]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)


def _reconcile_positions(path, components):
    mounted = {item["reference"] for item in components if item["footprint"]}
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            ref = row["Ref"]
            if ref in seen or ref not in mounted:
                raise HardwareError(f"Duplicate or non-populated mounting position: {ref}")
            seen.add(ref)
    return sorted(mounted - seen)


def manual_placements(pcb):
    """Only explicit native position exclusions excuse missing placements at release."""
    data = sexpdata.loads(pcb.read_text(encoding="utf-8-sig"))
    return {
        prop[2]
        for footprint in _children(data, "footprint")
        if any(sexpdata.Symbol("exclude_from_pos_files") in attr for attr in _children(footprint, "attr"))
        for prop in _children(footprint, "property") if prop[1] == "Reference"
    }


def _normalized_requirement(name, raw, record, descriptor=None):
    if isinstance(descriptor, dict):
        requirement = {
            "raw": raw,
            "type": descriptor["type"],
            "comparison": descriptor.get("comparison", "exact"),
        }
        kind = descriptor["type"]
        if kind == "quantity":
            unit = descriptor["unit"]
            pattern = rf"(\d+(?:\.\d+)?|\.\d+)\s*([pnumkMG]?)\s*{re.escape(unit)}"
            match = re.fullmatch(pattern, raw.strip())
            if not match or len(match[1]) > 24 or Decimal(match[1]) <= 0:
                return {"raw": raw, "type": kind, "comparison": "unknown"}
            scale = {"": 0, "p": -12, "n": -9, "u": -6, "m": -3, "k": 3, "M": 6, "G": 9}
            number = Decimal(match[1]).scaleb(scale[match[2]])
            requirement.update(unit=unit, value=format(number.normalize(), "f"))
        elif kind == "bool":
            if raw.strip().casefold() not in {"true", "false"}:
                return {"raw": raw, "type": kind, "comparison": "unknown"}
            requirement["value"] = raw.strip().casefold() == "true"
        else:
            requirement["value"] = raw
        return requirement
    template = record.get("template_type") if record else None
    try:
        if name == "Value" and template in {"resistor", "capacitor"}:
            unit = "R" if template == "resistor" else "F"
            value = quantity(raw, unit)
            return {
                "raw": raw,
                "unit": "ohm" if template == "resistor" else "F",
                "value": format(value.normalize(), "f"),
                "comparison": "exact",
            }
        if name == "Tolerance" and template in {"resistor", "capacitor"}:
            value = Decimal(raw.removesuffix("%"))
            return {
                "raw": raw,
                "unit": "%",
                "value": format(value.normalize(), "f"),
                "comparison": "max",
            }
        if name in {"Voltage", "Power"} and template in {"resistor", "capacitor"}:
            value = quantity(raw, "V" if name == "Voltage" else "W")
            return {
                "raw": raw,
                "unit": "V" if name == "Voltage" else "W",
                "value": format(value.normalize(), "f"),
                "comparison": "min",
            }
    except (HardwareError, ArithmeticError, ValueError):
        return {"raw": raw, "comparison": "unknown"}
    return {"raw": raw, "comparison": "exact"}


def _requirements_bom(
    source,
    target,
    variant,
    fields,
    labels,
    *,
    design_id,
    board_commit,
    library_commit,
    records=None,
    provisional=(),
    identities=None,
    positions=None,
):
    _validate_csv(source, ",".join(labels))
    components = []
    seen = set()
    artifacts = set()
    with source.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            references = [part.strip() for part in row.get("Refs", "").split(",") if part.strip()]
            if len(references) != 1:
                raise HardwareError(
                    "KiCad grouped BOM rows despite per-reference export; refusing to lose requirements."
                )
            try:
                quantity = int(row.get("Qty", ""))
            except ValueError as error:
                raise HardwareError(f"Invalid KiCad BOM quantity for {references[0]}.") from error
            if quantity != 1:
                raise HardwareError(
                    f"Expected one physical instance for {references[0]}, got quantity {quantity}."
                )
            values = {
                name: row.get(label, "")
                for name, label in zip(fields, labels, strict=True)
            }
            part_key = (values["Part ID"], values["Part Revision"])
            ref = references[0]
            if ref in seen:
                raise HardwareError(f"Duplicate BOM reference: {ref}")
            seen.add(ref)
            identity = (identities or {}).get(ref)
            draft = (identity[2] if identity and identity[:2] == part_key
                     else values["Footprint"].startswith("HLUPV_DraftFootprints:"))
            record = (records or {}).get((*part_key, True) if draft else part_key)
            if record and record.get("record_type") == "artifact":
                artifacts.add(ref)
                continue
            descriptors = {
                descriptor["name"]: descriptor
                for descriptor in (record or {}).get("instance_fields", [])
                if isinstance(descriptor, dict)
            }
            requirements = {
                name: _normalized_requirement(name, value, record, descriptors.get(name))
                for name, value in values.items()
                if name not in {
                    "Reference", "Footprint", "Part ID", "Part Revision", "Description",
                    "Manufacturer", "MPN", "QUANTITY",
                }
                and value != ""
            }
            manufacturer_parts = record.get("manufacturer_parts", []) if record else []
            if not manufacturer_parts and values["Manufacturer"] and values["MPN"]:
                manufacturer_parts = [
                    {"manufacturer": values["Manufacturer"], "mpn": values["MPN"]}
                ]
            components.append(
                {
                    "reference": references[0],
                    "part_id": values["Part ID"] or None,
                    "revision": int(values["Part Revision"]) if values["Part Revision"].isdigit() else None,
                    "record_type": (
                        record.get("record_type", "part") if record is not None else None
                    ),
                    "footprint": values["Footprint"] or None,
                    "quantity": 1,
                    "populated": True,
                    "provisional": draft or part_key in provisional if record is not None else None,
                    "purchase_spec": record.get("purchase_spec") if record else None,
                    "requirements": requirements,
                    "manufacturer_parts": manufacturer_parts,
                }
            )
    components.sort(key=lambda item: item["reference"].casefold())
    _exclude_artifact_positions(source, artifacts, header=",".join(labels), column="Refs")
    missing = []
    if positions:
        _exclude_artifact_positions(positions, artifacts)
        missing = _reconcile_positions(positions, components)
    target.write_text(
        json.dumps(
            {
                "format_version": 1,
                "design_id": design_id,
                "board_commit": board_commit,
                "library_commit": library_commit,
                "variant": variant if variant is not None else "default",
                "status": "preview",
                "mounted_without_position": missing,
                "components": components,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def _validate_pdf(path, expected_pages=None):
    if path.is_symlink() or not path.is_file():
        raise HardwareError(f"KiCad did not create {path.name}.")
    data = path.read_bytes()
    if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
        raise HardwareError(f"Incomplete PDF: {path.name}.")
    # KiCad 10 writes uncompressed page dictionaries, even with compressed drawing streams.
    pages = len(re.findall(rb"/Type\s*/Page\b", data))
    if not pages or expected_pages and pages != expected_pages:
        raise HardwareError(f"Unexpected page count for {path.name}: {pages}.")
    return pages


def review_files(root: Path, *, variant: str | None = None, output: Path | None = None) -> dict:
    project, settings = board.project(root)
    if variant is not None and variant not in variant_names(settings):
        raise HardwareError(f"Unknown KiCad variant {variant!r}. Check the saved project.")
    resources = project.parent / "resources"
    theme = resources / "HLUPV-Print.json"
    if (
        resources.is_symlink()
        or resources.is_junction()
        or theme.is_symlink()
        or not theme.is_file()
    ):
        raise HardwareError("Restore design/resources/HLUPV-Print.json before exporting.")
    colors = json.loads(theme.read_bytes())
    if not isinstance(colors, dict) or not {"schematic", "board"} <= colors.keys():
        raise HardwareError("Expected schematic and board colors in HLUPV-Print.json.")
    for editor in ("schematic", "pcbnew"):
        sheet = settings.get(editor, {}).get("page_layout_descr_file", "")
        if sheet.startswith("${KIPRJMOD}/"):
            path = project.parent / sheet.removeprefix("${KIPRJMOD}/")
            if path.is_symlink() or not path.is_file():
                raise HardwareError(f"Missing project drawing sheet: {sheet}")

    cli, version = kicad()
    pcb = project.with_suffix(".kicad_pcb")
    layers = stackup.preview_layers(pcb.read_bytes()) + ["F.Silkscreen", "B.Silkscreen", "F.Fab", "B.Fab"]
    base = build = board.output_directory(root, output)
    if variant is not None:
        folder = board.output_directory(root, base / "variants")
        build = board.output_directory(root, folder / variant)
    with TemporaryDirectory(dir=build) as temp:
        config = Path(temp) / "config"
        themes = config / "10.0/colors"
        themes.mkdir(parents=True)
        (themes / theme.name).write_bytes(theme.read_bytes())
        schematic, layout = Path(temp) / "schematic.pdf", Path(temp) / "pcb.pdf"
        bom, positions = Path(temp) / "bom.csv", Path(temp) / "positions.csv"
        requirements_bom = Path(temp) / "requirements-bom.json"
        sch = project.with_suffix(".kicad_sch")
        identities = {}
        bom_fields = _schematic_bom_fields(project, identities)
        bom_labels = _bom_labels(bom_fields)
        for editor, kind, source, target, flags in (
            (
                "sch",
                "pdf",
                sch,
                schematic,
                ["--theme", theme.stem, "--exclude-pdf-property-popups"],
            ),
            (
                "pcb",
                "pdf",
                pcb,
                layout,
                [
                    "--theme",
                    theme.stem,
                    "--mode-multipage",
                    "--include-border-title",
                    "--check-zones",
                    "--layers",
                    ",".join(layers),
                    "--common-layers",
                    "Edge.Cuts",
                    "--sketch-pads-on-fab-layers",
                    "--crossout-DNP-footprints-on-fab-layers",
                    "--no-property-popups",
                ],
            ),
            (
                "sch",
                "bom",
                sch,
                bom,
                [
                    "--fields",
                    ",".join(bom_fields),
                    "--labels",
                    ",".join(bom_labels),
                    "--group-by",
                    ",".join(BOM_GROUP_BY),
                    "--exclude-dnp",
                ],
            ),
            (
                "pcb",
                "pos",
                pcb,
                positions,
                ["--format", "csv", "--units", "mm", "--side", "both", "--exclude-dnp"],
            ),
        ):
            run(
                cli,
                editor,
                "export",
                kind,
                *(["--variant", variant] if variant is not None else []),
                *flags,
                "-o",
                str(target),
                str(source),
                cwd=root,
                env={"KICAD_CONFIG_HOME": str(config)},
                timeout=300,
            )
        records = _catalogue_records(root)
        artifacts = _artifact_references(pcb, records)
        for ref, (part, revision, draft) in identities.items():
            key = (part, revision, True) if draft else (part, revision)
            if records.get(key, {}).get("record_type") == "artifact":
                artifacts.add(ref)
        _exclude_artifact_positions(positions, artifacts)
        pages = _validate_pdf(schematic)
        _validate_pdf(layout, len(layers))
        _validate_csv(bom, ",".join(bom_labels))
        _validate_csv(positions, POSITION_HEADER)
        _requirements_bom(
            bom,
            requirements_bom,
            variant,
            bom_fields,
            bom_labels,
            design_id=settings["text_variables"].get("DESIGN_ID"),
            board_commit=_commit_if_clean(root),
            library_commit=_commit_if_clean(project.parent / "ecad-library"),
            records=records,
            identities=identities,
            positions=positions,
        )
        files = [
            path.replace(build / path.name)
            for path in (schematic, layout, bom, requirements_bom, positions)
        ]
    return {
        "kicad": version,
        "variant": variant if variant is not None else "default",
        "files": [p.relative_to(base if output else root).as_posix() for p in files],
        "schematic_pages": pages,
        "pcb_pages": layers,
    }

"""Native KiCad review PDFs, BOM and placement files from the same saved variant."""

import csv
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from . import board, stackup
from .tools import HardwareError, kicad, run

BOM_FIELDS = (
    "Reference", "Value", "Footprint", "Part ID", "Part Revision", "Description",
    "Manufacturer", "MPN", "Tolerance", "Voltage", "Power", "Dielectric", "QUANTITY",
)
BOM_LABELS = (
    "Refs", "Value", "Footprint", "Part ID", "Part Revision", "Description",
    "Manufacturer", "MPN", "Tolerance", "Voltage", "Power", "Dielectric", "Qty",
)
BOM_GROUP_BY = (
    "Value", "Footprint", "Part ID", "Part Revision", "Manufacturer", "MPN",
    "Tolerance", "Voltage", "Power", "Dielectric",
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
    count, _, _ = stackup.inspect(pcb.read_bytes())
    layers = stackup.copper_names(count) + ["F.Silkscreen", "B.Silkscreen", "F.Fab", "B.Fab"]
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
        sch = project.with_suffix(".kicad_sch")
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
                    ",".join(BOM_FIELDS),
                    "--labels",
                    ",".join(BOM_LABELS),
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
        pages = _validate_pdf(schematic)
        _validate_pdf(layout, len(layers))
        _validate_csv(bom, BOM_HEADER)
        _validate_csv(positions, POSITION_HEADER)
        files = [path.replace(build / path.name) for path in (schematic, layout, bom, positions)]
    return {
        "kicad": version,
        "variant": variant if variant is not None else "default",
        "files": [p.relative_to(base if output else root).as_posix() for p in files],
        "schematic_pages": pages,
        "pcb_pages": layers,
    }

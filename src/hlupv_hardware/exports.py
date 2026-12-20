"""Default-variant review drawings from saved designs. Never modify editor preferences."""

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from . import board, stackup
from .tools import HardwareError, kicad, run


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


def review_pdfs(root: Path, *, output: Path | None = None) -> dict:
    project, settings = board.project(root)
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
    build = board.output_directory(root, output)
    with TemporaryDirectory(dir=build) as temp:
        config = Path(temp) / "config"
        themes = config / "10.0/colors"
        themes.mkdir(parents=True)
        (themes / theme.name).write_bytes(theme.read_bytes())
        schematic, layout = Path(temp) / "schematic.pdf", Path(temp) / "pcb.pdf"
        for editor, source, target, flags in (
            (
                "sch",
                project.with_suffix(".kicad_sch"),
                schematic,
                ["--exclude-pdf-property-popups"],
            ),
            (
                "pcb",
                pcb,
                layout,
                [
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
        ):
            run(
                cli,
                editor,
                "export",
                "pdf",
                "--theme",
                theme.stem,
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
        for path in (schematic, layout):
            path.replace(build / path.name)
    return {
        "kicad": version,
        "variant": "default",
        "files": [p.name if output else f"build/{p.name}" for p in (schematic, layout)],
        "schematic_pages": pages,
        "pcb_pages": layers,
    }

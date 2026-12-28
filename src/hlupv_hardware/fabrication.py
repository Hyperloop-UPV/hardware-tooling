"""Export the bare board using native KiCad Gerber and drill jobs."""

import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from . import board, exports, stackup
from .tools import HardwareError, kicad, run


def identity(project, settings, *, preview=False):
    variables = settings["text_variables"]
    design, revision = variables.get("DESIGN_ID"), variables.get("PCB_REV")
    if (
        not isinstance(design, str)
        or design != project.stem
        or not board.DESIGN_ID.fullmatch(design)
    ):
        raise HardwareError("Initialize the project and check its DESIGN_ID before packaging.")
    if preview and revision == "DRAFT":
        return design, revision
    if not isinstance(revision, str) or not re.fullmatch(r"[A-Z]{1,2}", revision):
        raise HardwareError("Set the KiCad PCB_REV variable to a PCB revision such as A or B.")
    return design, revision


def _validate(folder, design, revision, count):
    job = folder / f"{design}-job.gbrjob"
    data = json.loads(job.read_bytes())
    general = data["GeneralSpecs"]
    if (
        general["ProjectId"]["Name"] != design
        or general["ProjectId"]["Revision"] != revision
        or general["LayerNumber"] != count
    ):
        raise HardwareError(
            "Gerber Job identity is wrong. Set the PCB title block revision to ${PCB_REV}."
        )
    expected = {
        f"Copper,L{i},{'Top' if i == 1 else 'Bot' if i == count else 'Inr'}"
        for i in range(1, count + 1)
    } | {"Legend,Top", "Legend,Bot", "SolderMask,Top", "SolderMask,Bot", "Profile"}
    layers = {item["FileFunction"]: item["Path"] for item in data["FilesAttributes"]}
    if layers.keys() != expected or len(data["FilesAttributes"]) != len(expected):
        raise HardwareError("KiCad did not export the expected fabrication layers.")
    gerbers = {file.name for file in folder.glob("*.gbr")}
    if gerbers != set(layers.values()) or len(gerbers) != len(expected):
        raise HardwareError("Gerber Job references missing or unexpected plots.")
    outline = (folder / layers["Profile"]).read_bytes()
    if not re.search(rb"^[XY].*D01\*\r?$", outline, re.MULTILINE):
        raise HardwareError("The fabrication outline is empty. Draw it on Edge.Cuts in KiCad.")
    for name in gerbers:
        contents = (folder / name).read_bytes()
        if b"%MOMM*%" not in contents or not contents.rstrip().endswith(b"M02*"):
            raise HardwareError(f"Incomplete or unexpected Gerber: {name}")
    drills = {file.name for file in folder.glob("*.drl")}
    if not {f"{design}-PTH.drl", f"{design}-NPTH.drl"} <= drills:
        raise HardwareError("KiCad did not export the separate plated and non-plated drills.")
    for name in drills:
        contents = (folder / name).read_bytes()
        if not (
            contents.startswith(b"M48")
            and b"METRIC" in contents
            and contents.rstrip().endswith(b"M30")
        ):
            raise HardwareError(f"Incomplete or unexpected Excellon file: {name}")
    return sorted(gerbers | drills | {job.name})


def _fingerprint(folder, names):
    """Compare native output conservatively, ignoring only KiCad's export timestamps."""
    digests = {}
    timestamps = (
        b"%TF.CreationDate,",
        b"G04 Created by KiCad (PCBNEW ",
        b"; #@! TF.CreationDate,",
        b"; DRILL file KiCad ",
    )
    for name in names:
        data = (folder / name).read_bytes()
        if name.endswith(".gbrjob"):
            job = json.loads(data)
            job["Header"].pop("CreationDate", None)
            data = json.dumps(job, sort_keys=True).encode()
        else:
            data = b"\n".join(line for line in data.splitlines() if not line.startswith(timestamps))
        digests[name] = hashlib.sha256(data).hexdigest()
    return digests


def archive(root, target, *, preview=False):
    project, settings = board.project(root)
    design, revision = identity(project, settings, preview=preview)
    pcb = project.with_suffix(".kicad_pcb")
    count = (len(stackup.preview_layers(pcb.read_bytes())) if preview
             else stackup.inspect(pcb.read_bytes())[0])
    layers = stackup.copper_names(count) + [
        "F.Mask",
        "B.Mask",
        "F.Silkscreen",
        "B.Silkscreen",
        "Edge.Cuts",
    ]
    cli, _ = kicad()
    with TemporaryDirectory(dir=target.parent) as temp:
        folder = Path(temp) / "plots"
        folder.mkdir()
        # A trailing slash makes the CLI treat the path as a directory on both platforms.
        output = folder.as_posix() + "/"
        env = {"KICAD_CONFIG_HOME": str(Path(temp) / "config")}
        run(
            cli,
            "pcb",
            "export",
            "gerbers",
            "--check-zones",
            "--no-protel-ext",
            "--layers",
            ",".join(layers),
            "-o",
            output,
            str(pcb),
            cwd=root,
            env=env,
            timeout=300,
        )
        run(
            cli,
            "pcb",
            "export",
            "drill",
            "--format",
            "excellon",
            "--drill-origin",
            "absolute",
            "--excellon-units",
            "mm",
            "--excellon-separate-th",
            "-o",
            output,
            str(pcb),
            cwd=root,
            env=env,
            timeout=300,
        )
        names = _validate(folder, design, revision, count)
        path = Path(temp) / target.name
        with ZipFile(path, "w", ZIP_DEFLATED) as package:
            for name in names:
                package.write(folder / name, name)
        digests = _fingerprint(folder, names)
        path.replace(target)
    return digests


def preview_package(root):
    project, settings = board.project(root)
    design, revision = identity(project, settings, preview=True)
    build = board.output_directory(root)
    fab = board.output_directory(root, build / "fabrication")
    archive_path = fab / f"{design}-{revision}-preview.zip"
    base = exports.review_files(root)
    variants = [
        exports.review_files(root, variant=name) for name in exports.variant_names(settings)
    ]
    archive(root, archive_path, preview=True)
    return {
        "status": "Review preview only; not an approved manufacturing package.",
        "fabrication": archive_path.relative_to(root).as_posix(),
        "files": base["files"] + [name for variant in variants for name in variant["files"]],
    }

"""Offline cross-repository smoke test. Never contacts GitHub or publishes."""

import argparse
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import sexpdata

from ci.board_review import review
from ci.manufacturing_release import require_rules, stage, trusted_callers
from hlupv_hardware import board, exports, fabrication, manufacturing, profile_ops
from hlupv_hardware.tools import HardwareError, git


def commit(root):
    git(root, "add", "-A")
    git(root, "-c", "user.name=Smoke test", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-m", "Disposable test board")
    return git(root, "rev-parse", "HEAD")


def hierarchical_fixture(project):
    """Put the pair on a child sheet; split R1 into two native units."""
    root_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    sheet_id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    sch = project.with_suffix(".kicad_sch")
    text = sch.read_text().replace("/11111111-1111-4111-8111-111111111111",
                                   f"/{root_id}/{sheet_id}")
    diagram = sexpdata.loads(text)
    symbols = exports._children(diagram, "symbol")
    definition = exports._children(exports._children(diagram, "lib_symbols")[0], "symbol")[0]
    original = exports._children(definition, "symbol")[0]
    second_pin = original.pop()
    definition.append([sexpdata.Symbol("symbol"), "HLUPV-FIXTURE_R1_2_1", second_pin])
    unit_one = symbols[0]
    unit_two = sexpdata.loads(sexpdata.dumps(unit_one).replace("(unit 1)", "(unit 2)"))
    unit_one.remove(exports._children(unit_one, "pin")[1])
    unit_two.remove(exports._children(unit_two, "pin")[0])
    exports._children(unit_two, "uuid")[0][1] = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    exports._children(unit_two, "at")[0][2] = 90
    diagram.append(unit_two)
    sch.with_name("Child.kicad_sch").write_text(sexpdata.dumps(diagram))
    sch.write_text(f"""(kicad_sch (version 20250114) (generator eeschema)
        (uuid "{root_id}") (paper "A4") (lib_symbols)
        (sheet (at 40 40) (size 30 30) (uuid "{sheet_id}")
          (property "Sheetname" "Child" (at 40 40 0))
          (property "Sheetfile" "Child.kicad_sch" (at 40 70 0))
          (instances (project "TEST-01" (path "/{root_id}" (page "2")))))
        (sheet_instances (path "/" (page "1"))))""")


def smoke(template, ecad, scratch):
    root = scratch / "board"
    tools = Path(__file__).resolve().parents[1]
    sha = git(tools, "rev-parse", "HEAD")
    git(scratch, "clone", "--no-local", str(template), str(root))
    trusted_callers(root, sha)
    require_rules(json.loads((root / ".github/rulesets/main.json").read_bytes())["rules"])
    git(root, "clone", "--no-local", str(ecad), "design/ecad-library")
    library = root / "design/ecad-library"
    git(library, "switch", "--detach")
    # This local gitlink is test data. Attestation remains a separate online gate.
    commit(root)
    board.initialize(root, "TEST-01", "Offline smoke", "Fixture")
    project, settings = board.project(root)
    settings["schematic"]["variants"] = [{"name": "Lab"}]
    settings["text_variables"]["PCB_REV"] = "A"
    project.write_text(json.dumps(settings))
    pcb = project.with_suffix(".kicad_pcb")
    outline = '(gr_rect (start 70 40) (end 140 100) (stroke (width 0.05) (type default)) (fill no) (layer "Edge.Cuts"))'
    pcb.write_text(pcb.read_text().rstrip()[:-1] + outline + ")\n")
    profile_ops.init(root)
    result = profile_ops.evaluate(root, manufacturing.PROFILES / "example.json", action="apply",
                                  replace_settings=True)
    if not result["ok"]:
        raise HardwareError(str(result))
    head = commit(root)
    record = review(root, scratch / "review", "Example/Board", head, sha)
    if not record["ok"] or set(record["variants"]) != {"Lab"}:
        raise HardwareError(str(record))
    orphan = root / "design/drafts/symbols/HLUPV_Drafts.kicad_symdir/Orphan.kicad_sym"
    orphan.write_text("(kicad_symbol_lib)")
    try:
        review(root, scratch / "invalid", "Example/Board", head, sha)
    except HardwareError as error:
        if "draft assets" not in str(error):
            raise
    else:
        raise HardwareError("Strict review admitted orphan CAD")
    orphan.unlink()
    archive = scratch / "preview.zip"
    fabrication.archive(root, archive, preview=True)
    with ZipFile(archive) as package:
        if package.testzip():
            raise HardwareError("Invalid fabrication archive")
    try:
        stage(root, scratch / "candidate", "Example/Board", head, sha, "01",
              releases=[], evidence={})
    except HardwareError as error:
        if "qualified supplier" not in str(error):
            raise
    else:
        raise HardwareError("Synthetic profile reached release staging")

    # Use a paired native fixture for population and placement, without claiming
    # its test components belong to the production catalogue.
    block = next((library / "tests/fixtures/block").glob("*.kicad_block"))
    for suffix in (".kicad_sch", ".kicad_pcb"):
        source = block / (block.stem + suffix)
        destination = project.with_suffix(suffix)
        shutil.copyfile(source, destination)
        text = destination.read_text().replace('project "Sensor_Input_RC_R1"', 'project "TEST-01"')
        variant = '(variant (name "Lab") (dnp yes))'
        if suffix == ".kicad_sch":
            text = text.replace('(reference "C1") (unit 1)', f'(reference "C1") (unit 1) {variant}')
        else:
            text = text.replace('(property "Reference" "C1")', f'(property "Reference" "C1") {variant}')
        destination.write_text(text)
    hierarchical_fixture(project)
    for name, refs in ((None, ["C1", "R1"]), ("Lab", ["R1"])):
        files = exports.review_files(root, variant=name)
        data = json.loads((root / files["files"][3]).read_bytes())
        if [row["reference"] for row in data["components"]] != refs or data["mounted_without_position"]:
            raise HardwareError(f"Native variant {name}: {data}")
    print("Caller pins, profile, review, fabrication preview, synthetic gate, hierarchy, multi-unit and DNP passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path)
    parser.add_argument("ecad", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        smoke(args.template.resolve(), args.ecad.resolve(), Path(temp).resolve())

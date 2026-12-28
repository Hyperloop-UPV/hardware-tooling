"""Exercise review policy, reports and export failures without installing KiCad in unit CI."""

import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ci import board_review
from hlupv_hardware import checks, exports
from hlupv_hardware.tools import HardwareError


def pdf(pages):
    return b"%PDF-1.5\n" + b"<< /Type /Page >>\n" * pages + b"%%EOF\n"


class Drawings(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "review board"
        design = self.root / "design"
        resources = design / "resources"
        resources.mkdir(parents=True)
        (design / "drafts/parts").mkdir(parents=True)
        (design / "drafts/symbols/HLUPV_Drafts.kicad_symdir").mkdir(parents=True)
        (design / "drafts/footprints/HLUPV_DraftFootprints.pretty").mkdir(parents=True)
        self.theme = resources / "HLUPV-Print.json"
        self.theme.write_text('{"schematic": {}, "board": {}}')
        (design / "Demo.kicad_pro").write_text(
            json.dumps(
                {
                    "meta": {"filename": "Demo.kicad_pro"},
                    "schematic": {"top_level_sheets": [{"filename": "Demo.kicad_sch"}]},
                    "text_variables": {},
                }
            )
        )
        (design / "Demo.kicad_sch").write_text("(kicad_sch)")
        (design / "Demo.kicad_dru").touch()
        (design / "Demo.kicad_pcb").write_text(
            "(kicad_pcb (version 20260206) (general (thickness 1.6)) "
            '(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) '
            '(2 "B.Cu" signal)) (setup))'
        )
        self.enterContext(patch.object(exports, "kicad", return_value=("kicad-cli", "10.0.9")))

    def test_isolated_theme_and_ordered_layers(self):
        def fake(*args, cwd, env, timeout):
            self.assertEqual(cwd, self.root)
            theme = Path(env["KICAD_CONFIG_HOME"]) / "10.0/colors/HLUPV-Print.json"
            self.assertEqual(theme.read_bytes(), self.theme.read_bytes())
            target = Path(args[args.index("-o") + 1])
            if args[3] == "bom":
                fields = args[args.index("--fields") + 1]
                self.assertIn("Tolerance", fields)
                self.assertIn("Voltage", fields)
                self.assertIn("Power", fields)
                self.assertIn("Dielectric", fields)
                self.assertEqual(args[args.index("--group-by") + 1], "Reference")
                self.assertIn("--exclude-dnp", args)
                target.write_text(",".join(args[args.index("--labels") + 1].split(",")) + "\n")
            elif args[3] == "pos":
                self.assertEqual(args[args.index("--units") + 1], "mm")
                self.assertEqual(args[args.index("--side") + 1], "both")
                self.assertIn("--exclude-dnp", args)
                target.write_text(exports.POSITION_HEADER + "\n")
            elif args[1] == "pcb":
                self.assertIn("F.Cu,In1.Cu,In2.Cu,B.Cu,F.Silkscreen,B.Silkscreen,F.Fab,B.Fab", args)
                self.assertIn("Edge.Cuts", args)
                self.assertIn("--check-zones", args)
                target.write_bytes(pdf(8))
            else:
                target.write_bytes(pdf(3))

        with patch.object(exports, "run", fake):
            result = exports.review_files(self.root)
        self.assertEqual(result["schematic_pages"], 3)
        self.assertEqual(len(result["pcb_pages"]), 8)
        self.assertEqual(
            sorted(p.name for p in (self.root / "build").iterdir()),
            ["bom.csv", "pcb.pdf", "positions.csv", "requirements-bom.json", "schematic.pdf"],
        )
        self.assertEqual(
            json.loads((self.root / "build/requirements-bom.json").read_text())["components"],
            [],
        )

    def test_variant_is_passed_to_all_exports_and_kept_separate(self):
        project = self.root / "design/Demo.kicad_pro"
        data = json.loads(project.read_bytes())
        data["schematic"]["variants"] = [{"name": "Lab A"}]
        project.write_text(json.dumps(data))

        def fake(*args, **kwargs):
            self.assertEqual(args[args.index("--variant") + 1], "Lab A")
            target = Path(args[args.index("-o") + 1])
            if args[3] == "pdf":
                target.write_bytes(pdf(8 if args[1] == "pcb" else 1))
            elif args[3] == "bom":
                target.write_text(",".join(args[args.index("--labels") + 1].split(",")) + "\n")
            else:
                target.write_text(exports.POSITION_HEADER)

        with patch.object(exports, "run", fake):
            result = exports.review_files(self.root, variant="Lab A")
            self.assertEqual(len(result["files"]), 5)
            bom = self.root / result["files"][3]
            self.assertEqual(json.loads(bom.read_text())["variant"], "Lab A")
            for name in result["files"]:
                self.assertTrue(name.startswith("build/variants/Lab A/"))
                self.assertTrue((self.root / name).is_file())
            with self.assertRaisesRegex(HardwareError, "Unknown KiCad variant"):
                exports.review_files(self.root, variant="Lab B")

    def test_reject_unsafe_variant_paths_and_bad_csv(self):
        for names in (["../Lab"], ["CON"], ["lab", "Lab"], ["A/B"]):
            with self.assertRaises(HardwareError):
                exports.variant_names({"schematic": {"variants": [{"name": n} for n in names]}})
        csv = self.root / "bad.csv"
        csv.write_text("Wrong,Columns\n")
        with self.assertRaisesRegex(HardwareError, "Unexpected columns"):
            exports._validate_csv(csv, exports.BOM_HEADER)

    def test_positions_exclude_artifacts_by_identity_not_shared_package(self):
        pcb = self.root / "design/Board.kicad_pcb"
        pcb.write_text(
            '(kicad_pcb '
            '(footprint "MountingHole" (property "Reference" "MH1") '
            '(property "Part ID" "HLUPV-HOLE") (property "Part Revision" "1")) '
            '(footprint "MountingHole" (property "Reference" "J1") '
            '(property "Part ID" "HLUPV-CONNECTOR") (property "Part Revision" "1")))'
        )
        artifact = ("HLUPV-HOLE", "1")
        references = exports._artifact_references(
            pcb, {artifact: {"record_type": "artifact"}}
        )
        self.assertEqual(references, {"MH1"})
        positions = self.root / "positions.csv"
        with positions.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=exports.POSITION_HEADER.split(","))
            writer.writeheader()
            writer.writerows(
                [
                    dict(zip(exports.POSITION_HEADER.split(","), ["MH1", "MountingHole", "MountingHole", "0", "0", "0", "top"])),
                    dict(zip(exports.POSITION_HEADER.split(","), ["J1", "Conn", "MountingHole", "1", "2", "90", "top"])),
                ]
            )
        exports._exclude_artifact_positions(positions, references)
        with positions.open(newline="", encoding="utf-8") as stream:
            self.assertEqual([row["Ref"] for row in csv.DictReader(stream)], ["J1"])

    def test_typed_requirement_bom_normalizes_quantities_and_boolean_values(self):
        quantity = exports._normalized_requirement(
            "Current limit",
            "250mA",
            None,
            {
                "type": "quantity",
                "unit": "A",
                "comparison": "max",
            },
        )
        self.assertEqual(
            quantity,
            {
                "raw": "250mA",
                "type": "quantity",
                "comparison": "max",
                "unit": "A",
                "value": "0.25",
            },
        )
        boolean = exports._normalized_requirement(
            "Isolated",
            "true",
            None,
            {"type": "bool", "comparison": "exact"},
        )
        self.assertEqual(boolean["value"], True)

    def test_purchase_spec_artifacts_and_position_subset(self):
        source = self.root / "bom.csv"
        target = self.root / "requirements-bom.json"
        positions = self.root / "pos.csv"
        with source.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=exports.BOM_LABELS)
            writer.writeheader()
            for ref in ("J1", "TP1", "J2"):
                writer.writerow({"Refs": ref, "Part ID": "HLUPV-" + ref, "Part Revision": "1",
                                 "Qty": "1", "Footprint": "Shared"})
        positions.write_text(exports.POSITION_HEADER + "\nJ1,,Shared,1,1,0,top\nTP1,,Shared,2,1,0,top\n")
        exports._requirements_bom(
            source, target, None, exports.BOM_FIELDS, exports.BOM_LABELS,
            design_id="TEST-01", board_commit=None, library_commit=None, positions=positions,
            records={("HLUPV-J1", "1"): {"purchase_spec": "rated for 2 A"},
                     ("HLUPV-TP1", "1"): {"record_type": "artifact", "artifact_type": "electrical"}},
        )
        data = json.loads(target.read_text())
        self.assertEqual(data["components"][0]["purchase_spec"], "rated for 2 A")
        self.assertEqual(data["mounted_without_position"], ["J2"])
        self.assertNotIn("TP1", source.read_text() + positions.read_text() + target.read_text())
        for ref in ("J1", "DNP1"):
            rows = f"J1,,Shared,1,1,0,top\n{ref},,Shared,1,1,0,top\n"
            positions.write_text(exports.POSITION_HEADER + "\n" + rows)
            with self.assertRaisesRegex(HardwareError, "non-populated"):
                exports._reconcile_positions(positions, data["components"])

    def test_requirements_bom_keeps_per_reference_custom_requirements(self):
        project = self.root / "design/Demo.kicad_pro"
        schematic = project.with_suffix(".kicad_sch")
        schematic.write_text(
            '(kicad_sch (symbol (property "TempCo" "30ppm/K")))'
        )
        fields = exports._schematic_bom_fields(project)
        self.assertIn("TempCo", fields)
        labels = exports._bom_labels(fields)
        source = self.root / "rows.csv"
        rows = []
        for reference, tolerance, tempco in (
            ("R1", "1%", "30ppm/K"),
            ("R2", "5%", "30ppm/K"),
            ("R3", "1%", "100ppm/K"),
        ):
            values = dict.fromkeys(labels, "")
            values.update(
                {
                    "Refs": reference,
                    "Qty": "1",
                    "Value": "10k",
                    "Tolerance": tolerance,
                    "TempCo": tempco,
                    "Part ID": "HLUPV-RESISTOR",
                    "Part Revision": "1",
                    "Footprint": "R_0603",
                }
            )
            rows.append(values)
        with source.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=labels)
            writer.writeheader()
            writer.writerows(rows)

        target = self.root / "requirements-bom.json"
        exports._requirements_bom(
            source,
            target,
            None,
            fields,
            labels,
            design_id="TEST-01",
            board_commit=None,
            library_commit=None,
            records={
                ("HLUPV-RESISTOR", "1"): {
                    "record_type": "template",
                    "template_type": "resistor",
                    "instance_fields": [
                        {
                            "name": "TempCo",
                            "type": "text",
                            "required": True,
                        }
                    ],
                }
            },
            provisional={("HLUPV-RESISTOR", "1")},
        )
        result = json.loads(target.read_text())
        self.assertEqual(result["format_version"], 1)
        self.assertEqual(result["design_id"], "TEST-01")
        self.assertIsNone(result["board_commit"])
        self.assertIsNone(result["library_commit"])
        self.assertEqual([item["reference"] for item in result["components"]], ["R1", "R2", "R3"])
        self.assertEqual(
            [item["requirements"]["TempCo"] for item in result["components"]],
            [
                {"raw": "30ppm/K", "type": "text", "comparison": "exact", "value": "30ppm/K"},
                {"raw": "30ppm/K", "type": "text", "comparison": "exact", "value": "30ppm/K"},
                {"raw": "100ppm/K", "type": "text", "comparison": "exact", "value": "100ppm/K"},
            ],
        )
        self.assertTrue(all(item["record_type"] == "template" for item in result["components"]))
        self.assertTrue(all(item["provisional"] for item in result["components"]))
        self.assertEqual(
            [item["requirements"]["Tolerance"] for item in result["components"]],
            [
                {"raw": "1%", "unit": "%", "value": "1", "comparison": "max"},
                {"raw": "5%", "unit": "%", "value": "5", "comparison": "max"},
                {"raw": "1%", "unit": "%", "value": "1", "comparison": "max"},
            ],
        )
        self.assertEqual(
            result["components"][0]["requirements"]["Value"],
            {"raw": "10k", "unit": "ohm", "value": "10000", "comparison": "exact"},
        )
        self.assertEqual(
            result["components"][0]["requirements"]["TempCo"],
            {"raw": "30ppm/K", "type": "text", "comparison": "exact", "value": "30ppm/K"},
        )

    def test_custom_field_cannot_collide_with_bom_labels(self):
        with self.assertRaisesRegex(HardwareError, "collides with a BOM export label"):
            exports._bom_labels((*exports.BOM_FIELDS, "Qty"))

    def test_incomplete_export_never_reuses_previous_files(self):
        output = self.root / "build"
        output.mkdir()
        previous = output / "schematic.pdf"
        previous.write_bytes(pdf(1))
        with patch.object(exports, "run"), self.assertRaisesRegex(HardwareError, "did not create"):
            exports.review_files(self.root)
        self.assertEqual(previous.read_bytes(), pdf(1))
        for invalid in (b"", pdf(3)[:-8], pdf(0), pdf(1)):
            previous.write_bytes(invalid)
            with self.assertRaises(HardwareError):
                exports._validate_pdf(previous, 8)

    def test_missing_theme_fails_before_invoking_kicad(self):
        self.theme.unlink()
        with self.assertRaisesRegex(HardwareError, "HLUPV-Print"):
            exports.review_files(self.root)


class ReviewPolicy(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.report = self.root / "drc.json"
        self.finding = {
            "type": "invalid_outline",
            "severity": "error",
            "description": "Board has malformed outline (no edges found on Edge.Cuts layer)",
        }

    def test_exclusions_and_parity(self):
        self.report.write_text(
            json.dumps(
                {
                    "violations": [dict(self.finding, excluded=True), {"severity": "exclusion"}],
                    "unconnected_items": [{"severity": "warning", "description": "unfinished"}],
                    "schematic_parity": [{"severity": "error", "description": "missing part"}],
                }
            )
        )
        result = checks.summarize(self.report, "drc")
        self.assertEqual((result["excluded"], result["warning"], result["error"]), (2, 1, 1))
        self.assertIn("error: missing part", result["first_findings"])

    def test_upstream_exception_is_narrow(self):
        def accepted(repo="Hyperloop-UPV/board-template", identity="UNASSIGNED", errors=1):
            return board_review.expected_outline(
                repo,
                Path("Board.kicad_pro"),
                {"text_variables": {"DESIGN_ID": identity}},
                {"drc": {"error": errors}},
                self.report,
            )

        self.report.write_text(json.dumps({"violations": [self.finding]}))
        self.assertTrue(accepted())
        self.assertFalse(accepted(repo="other/board-template"))
        self.assertFalse(accepted(identity="TEST-01"))
        self.assertFalse(accepted(errors=2))
        self.report.write_text(
            json.dumps({"violations": [dict(self.finding, description="Broken edge")]})
        )
        self.assertFalse(accepted())

    def test_stale_commit_fails_before_fetch(self):
        with (
            patch.object(board_review, "git", return_value="wrong"),
            self.assertRaisesRegex(HardwareError, "event commit"),
        ):
            board_review.committed_pin(self.root, "expected")

    def test_failed_checks_still_create_review_record(self):
        output = self.root / "review"
        self.enterContext(patch.object(board_review, "committed_pin", return_value="pin"))
        self.enterContext(
            patch.object(
                board_review.library,
                "status",
                return_value={"state": "matched", "dirty": False, "staged_change": False},
            )
        )
        self.enterContext(
            patch.object(
                board_review.board,
                "project",
                return_value=(Path("Demo"), {"schematic": {"variants": [{"name": "Lab"}]}}),
            )
        )
        self.enterContext(patch.object(board_review, "git", return_value=""))
        self.enterContext(patch.object(checks, "check", return_value={"ok": False}))
        export = self.enterContext(
            patch.object(exports, "review_files", return_value={"files": ["bom.csv"]})
        )
        record = board_review.review(self.root, output, "test/board", "commit", "tooling")
        self.assertFalse(record["ok"])
        self.assertEqual(json.loads((output / "review.json").read_bytes()), record)
        self.assertIn("Lab", record["variants"])
        self.assertEqual(export.call_count, 2)
        export.assert_called_with(self.root, output=output, variant="Lab")
        with self.assertRaises(FileExistsError):
            board_review.review(self.root, output, "test/board", "commit", "tooling")

    def test_strict_review_rejects_drafts_and_wip_reports_them_as_provisional(self):
        dependency = {
            "state": "matched",
            "dirty": False,
            "staged_change": False,
            "drafts": ["HLUPV-DRAFT@1"],
        }
        with (
            patch.object(board_review, "committed_pin", return_value="pin"),
            patch.object(board_review.library, "status", return_value=dependency),
            patch.object(
                board_review.board,
                "project",
                return_value=(
                    Path("Demo"),
                    {"text_variables": {}, "schematic": {"variants": []}},
                ),
            ),
            patch.object(board_review, "git", return_value=""),
        ):
            with self.assertRaisesRegex(HardwareError, "Strict review"):
                board_review.review(
                    self.root, self.root / "strict", "test/board", "commit", "tooling"
                )
            with (
                patch.object(checks, "check", return_value={"ok": True}),
                patch.object(exports, "review_files", return_value={"files": []}),
            ):
                record = board_review.review(
                    self.root,
                    self.root / "wip",
                    "test/board",
                    "commit",
                    "tooling",
                    allow_drafts=True,
                )
        self.assertEqual(record["provisional_drafts"], ["HLUPV-DRAFT@1"])

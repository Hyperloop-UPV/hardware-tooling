"""Exercise review policy, reports and export failures without installing KiCad in unit CI."""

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
        (design / "Demo.kicad_sch").touch()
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
                self.assertIn("Tolerance", args[args.index("--group-by") + 1])
                self.assertIn("--exclude-dnp", args)
                target.write_text(exports.BOM_HEADER + "\n")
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
            ["bom.csv", "pcb.pdf", "positions.csv", "schematic.pdf"],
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
            else:
                target.write_text(
                    exports.BOM_HEADER if args[3] == "bom" else exports.POSITION_HEADER
                )

        with patch.object(exports, "run", fake):
            result = exports.review_files(self.root, variant="Lab A")
            self.assertEqual(len(result["files"]), 4)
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

    def test_stale_commit_or_drafts_fail_before_fetch(self):
        with (
            patch.object(board_review, "git", return_value="wrong"),
            self.assertRaisesRegex(HardwareError, "event commit"),
        ):
            board_review.committed_pin(self.root, "expected")
        with (
            patch.object(board_review, "git", side_effect=["expected", "design/drafts.json"]),
            self.assertRaisesRegex(HardwareError, "drafts"),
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

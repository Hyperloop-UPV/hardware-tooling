"""Synthetic, disposable repositories. No GitHub writes or live approvals."""

import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import nullcontext
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from test_core import new_repo

from hlupv_hardware import catalogue, cli, drafts, library, passives, review, tools, workspaces
from hlupv_hardware.tools import HardwareError, git, run


class Specifications(unittest.TestCase):
    def test_notation(self):
        for raw, unit, expected in (
            ("4k7", "R", "4700"),
            ("2R2", "R", "2.2"),
            ("10 kΩ", "R", "10000"),
            ("2mOhm", "R", ".002"),
            ("2M", "R", "2000000"),
            ("0R", "R", "0"),
            ("4u7", "F", ".0000047"),
            ("100nF", "F", ".0000001"),
            ("100mW", "W", ".1"),
        ):
            with self.subTest(raw=raw):
                result = passives.quantity(raw, unit)
                self.assertEqual(result, Decimal(expected))
                self.assertEqual(passives.quantity(passives.display(result, unit), unit), result)
        for raw in ("100W", "1R1", "-12V", "0", "nan", "10kV extra"):
            with self.assertRaises(HardwareError):
                passives.quantity(raw, "V")

    def test_direction_and_unknown_constraints(self):
        def part(tol, power="100mW", voltage="50V", fp="Test"):
            spec = passives.Passive.parse("resistor", "10k", "0603", tol, voltage, power)
            return {"purchase_spec": spec.specification(), "footprint": fp}

        req, better = part("10%"), part("1")
        self.assertEqual(passives.compare(req, better), "meets listed requirements")
        for weaker in [req, part("1", "63mW"), part("1", voltage="25V"), part("1", fp="Other")]:
            self.assertEqual(passives.compare(better, weaker), "incompatible")
        for custom in [
            dict(better, manufacturer_parts=[{"mpn": "TEST"}]),
            dict(better, purchase_spec=better["purchase_spec"] + "; pulse-rated"),
            {},
        ]:
            self.assertEqual(passives.compare(req, custom), "unknown")

    def test_ambiguous_revision_and_prefix(self):
        items = [{"part_id": "HLUPV-TESTA", "revision": n} for n in [1, 2]]
        items.append({"part_id": "HLUPV-TESTB", "revision": 1})
        for query in ("TEST", "TESTA", "TEST@1", "HLUPV-", "TES"):
            with self.assertRaises(HardwareError):
                catalogue.resolve(items, query)
        self.assertEqual(catalogue.resolve(items, "testa@2"), items[1])


class DraftWorkflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.board = root / "example board"
        self.author = root / "author"
        self.sub = self.board / library.LIBRARY
        self.remote = root / "local.git"
        new_repo(self.board)
        new_repo(self.author)
        source = os.environ.get("HW_TEST_ECAD")
        if source:
            git(self.author, "fetch", "--no-tags", str(Path(source).resolve()), review.VERIFIER)
            git(self.author, "merge", "--ff-only", "FETCH_HEAD")
        else:
            # Local offline tests can exercise Git and file handling without ECAD sources.
            schema = self.author / "schemas/part.schema.json"
            schema.parent.mkdir()
            schema.write_text("{}")
            git(self.author, "add", ".")
            git(self.author, "commit", "-m", "fixture baseline")
            self.enterContext(patch.object(review, "validate"))
        git(self.board, "clone", "--no-hardlinks", str(self.author), library.LIBRARY)
        git(self.sub, "remote", "set-url", "origin", library.REMOTE)
        git(self.sub, "switch", "--detach")
        self.pin = git(self.sub, "rev-parse", "HEAD")
        (self.board / ".gitmodules").write_text(
            f'[submodule "{library.LIBRARY}"]\n path = {library.LIBRARY}\n url = {library.REMOTE}\n'
        )
        git(self.board, "add", ".")
        git(self.board, "commit", "-m", "fixture board")
        for relative in (
            drafts.DRAFT_PARTS,
            drafts.DRAFT_SYMBOLS,
            drafts.DRAFT_FOOTPRINTS,
        ):
            (self.board / relative).mkdir(parents=True, exist_ok=True)
        self.enterContext(patch.dict(os.environ, {"HW_ECAD_LIBRARY": str(self.author)}))
        # CI has no KiCad installation. Use a tiny synthetic library with two
        # independently selectable symbols and a derived symbol.
        self.installed = root / "KiCad 10" / "share/kicad"
        for kind, (variable, _) in tools.ASSET_DIRS.items():
            path = self.installed / kind
            path.mkdir(parents=True)
            self.enterContext(patch.dict(os.environ, {variable: str(path)}))
        self.device = self.installed / "symbols/Device.kicad_sym"
        self.device.write_text(
            """(kicad_symbol_lib (version 20251024)
  (symbol "R"
    (in_bom no)
    (on_board yes)
    (property "Reference" "R" (at 0 0 0))
    (property "Value" "R" (at 0 0 0))
    (property "Description" "Example (test) symbol")
    (symbol "R_0_1" (rectangle (start -1 1) (end 1 -1)))
    (symbol "R_1_1"
      (pin passive line (at 0 2.54 270) (length 1.27) (name "~") (number "1"))
      (pin passive line (at 0 -2.54 90) (length 1.27) (name "~") (number "2"))))
  (symbol "C" (extends "R") (property "Reference" "C") (embedded_fonts no))
  (symbol "Derived" (extends "C") (property "Value" "FixtureDevice"))
)""",
            encoding="utf-8",
        )
        self.nominal = self.installed / "footprints/Resistor_SMD.pretty/R_0603_1608Metric.kicad_mod"
        self.nominal.parent.mkdir()
        self.nominal.write_bytes(
            b'(footprint "R_0603_1608Metric" (pad "1" smd rect) (pad "2" smd rect) (model "${KICAD10_3DMODEL_DIR}/Fixture.3dshapes/Test.step"))\n'
        )
        self.nominal.with_name("R_0603_1608Metric_HandSolder.kicad_mod").write_text(
            '(footprint "R_0603_1608Metric_HandSolder")'
        )
        model_folder = self.installed / "3dmodels/Fixture.3dshapes"
        model_folder.mkdir()
        (model_folder / "Test.step").write_bytes(b"synthetic installed STEP model")
        for folder, filename in (
            ("Resistor_SMD.3dshapes", "R_0603_1608Metric.step"),
            ("Capacitor_SMD.3dshapes", "C_0603_1608Metric.step"),
        ):
            target = self.installed / "3dmodels" / folder / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f"synthetic {filename}".encode())
        self.fp = self.author / catalogue.FOOTPRINTS / "Test.kicad_mod"
        self.fp.parent.mkdir(parents=True, exist_ok=True)
        self.fp.write_bytes(
            b'(footprint "Test" (pad "1" smd rect) (pad "2" smd rect) '
            b'(model "${KICAD10_3DMODEL_DIR}/Fixture.3dshapes/Test.step"))\n'
        )
        self.a = self.resistor("10")
        self.b = self.resistor("1")

    def hw(self, *args):
        return cli.execute(cli.parser().parse_args(["-C", str(self.board), *args]))

    def test_part_new_automatically_attempts_draft_pr(self):
        created = {"branch": "part/HLUPV-NEWTEST-r1", "pr": "https://example.invalid/pr/1"}
        with patch.object(review, "submit", return_value=created) as submit:
            result = self.hw(
                "part",
                "new",
                "--manufacturer",
                "Example",
                "--mpn",
                "NEW-TEST",
                "--datasheet",
                "https://example.invalid/new-test.pdf",
                "--symbol",
                "Device:R",
                "--footprint",
                "Test",
            )
        self.assertEqual(result["submission"], created)
        submit.assert_called_once()
        self.assertTrue(submit.call_args.kwargs["draft"])

        with patch.object(review, "submit", side_effect=HardwareError("incomplete CAD")):
            failed = self.hw(
                "part",
                "new",
                "--manufacturer",
                "Example",
                "--mpn",
                "NEW-TEST-2",
                "--datasheet",
                "https://example.invalid/new-test-2.pdf",
                "--symbol",
                "Device:R",
                "--footprint",
                "Test",
            )
        self.assertIn("incomplete CAD", failed["submission_error"])
        self.assertTrue((self.author / failed["record"]).is_file())

    def test_saved_authoring_clone_drives_preview_and_sync(self):
        git(self.author, "remote", "add", "origin", library.REMOTE)
        file = self.author.parent / "config/workspace"
        with (
            patch.dict(os.environ, {"HW_ECAD_LIBRARY": ""}),
            patch.object(workspaces, "settings_path", return_value=file),
            patch.object(review, "VERIFIER", self.pin),
        ):
            self.hw("setup", str(self.author))
            self.hw("library", "add", self.a)
            self.assertEqual(
                self.hw("library", "sync")["action"],
                "already at pin; board-local drafts retained",
            )
            with self.assertRaisesRegex(HardwareError, "separate"):
                self.hw("setup", str(self.sub))
            self.assertEqual(workspaces.saved(), self.author)

    def resistor(self, tolerance):
        return self.hw(
            "part",
            "new",
            "resistor",
            "--value",
            "10k",
            "--package",
            "0603",
            "--tolerance",
            tolerance,
            "--voltage",
            "50V",
            "--power",
            "100mW",
            "--footprint",
            "Test",
            "--source",
            "Synthetic",
            "--license",
            "Test only",
        )["part"]

    def schematic_only(self):
        return self.hw(
            "part",
            "new",
            "--no-footprint",
            "--symbol",
            "Device:Derived",
            "--description",
            "Synthetic off-board device",
            "--spec",
            "Fixture only",
        )

    def test_schematic_only_draft_uses_only_record_and_symbol(self):
        part = self.schematic_only()
        self.assertIsNone(part["footprint"])
        self.assertEqual(part["remaining"], [])
        record = json.loads((self.author / part["record"]).read_bytes())
        self.assertIsNone(record["footprint"])
        self.assertNotIn("footprint", record["provenance"])
        symbol = (self.author / part["symbol"]).read_text()
        self.assertIn('(property "Footprint" ""', symbol)
        self.assertIn("(in_bom yes)", symbol)
        self.assertIn("(on_board no)", symbol)
        self.assertNotIn("(on_board yes)", symbol)
        self.assertIn(part["part"], self.hw("part", "search", "schematic-only")["matches"])
        self.assertTrue(self.hw("part", "check", part["part"])["ok"])
        result = self.hw("library", "add", part["part"])
        self.assertEqual(result["files"], 2)
        self.assertTrue((self.board / drafts.DRAFT_SYMBOLS / Path(part["symbol"]).name).is_file())
        self.assertTrue((self.board / drafts.DRAFT_PARTS / part["part"].split("@")[0] / "1.json").is_file())

    def test_search_create_and_check(self):
        with self.assertRaisesRegex(HardwareError, "Existing specification"):
            self.resistor("1%")
        self.assertEqual(self.hw("part", "search", "10000Ω", "0603")["count"], 2)
        self.assertEqual(
            self.hw("part", "compare", self.a, self.b)["result"], "meets listed requirements"
        )
        c = self.hw(
            "part",
            "new",
            "capacitor",
            "--value",
            "4µ7",
            "--voltage",
            "25V",
            "--dielectric",
            "X7R",
            "--package",
            "0603",
            "--tolerance",
            "10",
            "--footprint",
            "Test",
            "--license",
            "Test only",
        )
        self.assertIn('property "Value" "4.7uF"', (self.author / c["symbol"]).read_text())
        self.assertTrue(self.hw("part", "check", c["part"])["ok"])
        self.assertFalse(git(self.author, "branch", "--list", "part/*"))
        args = (
            "part",
            "new",
            "--mpn",
            "TEST-123",
            "--manufacturer",
            "Example",
            "--datasheet",
            "https://example.invalid/fixture",
            "--footprint",
            "Test",
        )
        other = self.hw(*args)
        self.assertIn(other["part"], self.hw("part", "search", "test-123")["matches"])
        context = self.hw("part", "search", "test-123")["matches"][other["part"]]
        self.assertEqual(context["record_type"], "part")
        self.assertEqual(context["footprint"], "Test")
        self.assertEqual(context["manufacturer_parts"][0]["mpn"], "TEST-123")
        with self.assertRaisesRegex(HardwareError, "already listed"):
            self.hw(*args)
        self.assertFalse(self.hw("part", "check", "TEST-123")["ok"])

    def test_remote_status_is_a_separate_scoped_github_query(self):
        git(self.author, "remote", "add", "origin", library.REMOTE)
        response = json.dumps(
            [
                {
                    "number": 12,
                    "title": "Add part",
                    "url": "https://github.com/Hyperloop-UPV/ecad-library/pull/12",
                    "state": "OPEN",
                    "isDraft": True,
                    "headRefName": "part/" + self.a.replace("@", "-r"),
                    "headRefOid": "a" * 40,
                    "updatedAt": "2026-12-25T10:00:00Z",
                },
                {
                    "number": 13,
                    "title": "Other",
                    "url": "https://github.com/Hyperloop-UPV/ecad-library/pull/13",
                    "state": "OPEN",
                    "isDraft": False,
                    "headRefName": "part/OTHER-r1",
                    "headRefOid": "b" * 40,
                    "updatedAt": "2026-12-25T10:00:00Z",
                },
            ]
        )
        branch_name = "part/" + self.a.replace("@", "-r")

        def local(root, *args, **kwargs):
            if args[:2] == ("ls-remote", "--heads"):
                return "a" * 40 + "\trefs/heads/" + branch_name
            return git(root, *args, **kwargs)

        with (
            patch.object(review, "git", local),
            patch.object(review, "run", return_value=response) as remote,
        ):
            local = self.hw("part", "status")
            result = self.hw("part", "remote-status", self.a)
        self.assertIn("drafts", local)
        self.assertEqual(len(result["pull_requests"]), 1)
        self.assertEqual(result["pull_requests"][0]["number"], 12)
        self.assertEqual(result["remote_branches"][0]["branch"], branch_name)
        self.assertEqual(remote.call_count, 1)

    def test_retirement_advisory_is_read_only(self):
        record = catalogue.resolve(list(catalogue.records(self.author)), self.a)
        with patch.object(
            review,
            "git",
            side_effect=[
                library.REMOTE,
                "",
                "",
                "",
            ],
        ):
            result = review.retirement_advisory(self.author, record)
        self.assertFalse(result["published_on_main"])
        self.assertIn("advisory only", result["action"])
        self.assertTrue((self.author / catalogue.paths(
            record["part_id"], record["revision"], record["footprint"], record.get("models", [])
        )[0]).is_file())

    def test_passive_template_leaves_instance_requirements_blank(self):
        args = (
            "part", "new", "resistor", "--template", "--package", "0603",
            "--footprint", "Test", "--source", "Synthetic", "--license", "Test only",
        )
        result = self.hw(*args)
        record = json.loads((self.author / result["record"]).read_text())
        self.assertEqual(record["record_type"], "template")
        self.assertEqual(record["template_type"], "resistor")
        self.assertEqual(record["instance_fields"], ["Value", "Tolerance", "Voltage", "Power"])
        self.assertNotIn("purchase_spec", record)
        self.assertEqual(result["remaining"], [])

        symbol = (self.author / result["symbol"]).read_text()
        for field in ("Value", "Tolerance", "Voltage", "Power"):
            self.assertIn(f'(property "{field}" ""', symbol)
        self.assertIn(result["part"], self.hw("part", "search", "template")["matches"])
        self.assertTrue(self.hw("part", "check", result["part"])["ok"])
        self.assertEqual(
            self.hw("part", "compare", result["part"], self.a)["result"],
            "unknown",
        )
        with self.assertRaisesRegex(HardwareError, "Existing resistor template"):
            self.hw(*args)
        with self.assertRaisesRegex(HardwareError, "leaves Value"):
            self.hw(*args, "--value", "100R")

        capacitor = self.hw(
            "part",
            "new",
            "capacitor",
            "--template",
            "--package",
            "0603",
            "--footprint",
            "Test",
            "--source",
            "Synthetic",
            "--license",
            "Test only",
        )
        cap_record = json.loads((self.author / capacitor["record"]).read_text())
        self.assertEqual(
            cap_record["instance_fields"],
            ["Value", "Tolerance", "Voltage", "Dielectric"],
        )
        self.assertTrue(self.hw("part", "check", capacitor["part"])["ok"])

    def test_generic_template_accepts_custom_required_instance_fields(self):
        result = self.hw(
            "part",
            "new",
            "--template",
            "--symbol",
            "Device:R",
            "--footprint",
            "Test",
            "--source",
            "Synthetic",
            "--license",
            "Test only",
            "--instance-field",
            "Current limit",
            "--instance-field",
            "Voltage rating",
        )
        record = json.loads((self.author / result["record"]).read_text())
        self.assertEqual(record["template_type"], "component")
        self.assertEqual(record["instance_fields"], ["Current limit", "Voltage rating"])
        symbol = (self.author / result["symbol"]).read_text()
        self.assertIn('(property "Current limit" ""', symbol)
        self.assertIn('(property "Voltage rating" ""', symbol)
        self.assertTrue(self.hw("part", "check", result["part"])["ok"])
        unfinished = self.author / "parts/HLUPV-UNFINISHED/1.json"
        unfinished.parent.mkdir()
        unfinished.write_text("{")
        for footprint in ("Test", "Reserved"):
            new = self.hw("part", "new", "--template", "--symbol", "Device:R",
                          "--footprint", footprint, "--instance-field", "Resistance",
                          "--source", "Synthetic", "--license", "Test only", "--no-submit")
            if footprint == "Test":
                self.assertTrue(self.hw("part", "check", new["part"])["ok"])
            else:
                self.assertIn(new["footprint"], new["remaining"])

        with self.assertRaisesRegex(HardwareError, "at least one"):
            self.hw("part", "new", "--template", "--symbol", "Device:R", "--footprint", "Other")
        with self.assertRaisesRegex(HardwareError, "unique"):
            self.hw(
                "part",
                "new",
                "--template",
                "--symbol",
                "Device:R",
                "--footprint",
                "Other",
                "--instance-field",
                "Rating",
                "--instance-field",
                "Rating",
            )

    def test_import_provider_download_bundle_with_3d_model(self):
        archive = self.author.parent / "snapmagic-download.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("KiCad/Example.kicad_sym", self.device.read_bytes())
            bundle.writestr(
                "KiCad/Example.pretty/Example.kicad_mod", self.nominal.read_bytes()
            )
            bundle.writestr("KiCad/3D/Test.step", b"synthetic STEP data")

        result = self.hw(
            "part",
            "new",
            "other",
            "--manufacturer",
            "Example",
            "--mpn",
            "CAD-BUNDLE-1",
            "--datasheet",
            "https://example.invalid/cad-bundle-1.pdf",
            "--cad-download",
            str(archive),
            "--symbol-name",
            "R",
            "--footprint-name",
            "CAD_Bundle_0603",
            "--cad-provider",
            "snapmagic",
            "--license",
            "Example asset-specific license terms",
            "--no-submit",
        )
        record = json.loads((self.author / result["record"]).read_text())
        self.assertEqual(record["models"], ["Test.step"])
        self.assertIn("SnapMagic", record["provenance"]["symbol"]["source"])
        self.assertEqual(
            record["provenance"]["symbol"]["license"],
            "Example asset-specific license terms",
        )
        self.assertEqual(len(result["models"]), 1)
        footprint = (self.author / result["footprint"]).read_text()
        self.assertIn(
            "${KIPRJMOD}/ecad-library/footprints/HLUPV_Footprints.pretty/"
            "CAD_Bundle_0603.3dshapes/Test.step",
            footprint,
        )
        self.assertEqual(
            (self.author / result["models"][0]).read_bytes(), b"synthetic STEP data"
        )
        self.assertTrue(self.hw("part", "check", result["part"])["ok"])

    def test_cad_provider_requires_download_and_explicit_license(self):
        with self.assertRaisesRegex(HardwareError, "--cad-download"):
            self.hw("part", "new", "--cad-provider", "snapmagic")

    def test_discover_and_search(self):
        for kind in tools.ASSET_DIRS:
            self.assertEqual(tools.asset_dir(kind), self.installed / kind)
        with (
            patch.dict(os.environ, {v: "" for v, _ in tools.ASSET_DIRS.values()}),
            patch.object(
                tools,
                "kicad_path",
                return_value=str(self.installed.parents[1] / "bin/kicad-cli.exe"),
            ),
        ):
            self.assertEqual(tools.asset_dir("symbols"), self.device.parent)
        self.assertEqual(self.hw("symbol", "search", "device:r")["matches"], ["Device:R"])
        self.assertEqual(self.hw("footprint", "search", "0603")["count"], 2)
        with (
            patch.dict(os.environ, {"KICAD10_SYMBOL_DIR": str(self.installed / "missing")}),
            self.assertRaisesRegex(HardwareError, "KICAD10_SYMBOL_DIR"),
        ):
            self.hw("symbol", "search", "R")

    def test_nominal_import_and_reuse(self):
        args = (
            "part",
            "new",
            "resistor",
            "--value",
            "4k7",
            "--voltage",
            "25V",
            "--tolerance",
            "1",
            "--package",
            "0603",
            "--power",
            "100mW",
        )
        preview = self.hw(*args, "--dry-run")
        footprint_before = (
            self.author / preview["footprint"]
        ).read_bytes() if (self.author / preview["footprint"]).exists() else None
        first = self.hw(*args)
        self.assertFalse(first["remaining"])
        footprint = self.author / first["footprint"]
        if footprint_before is None:
            model_name = Path(first["models"][0]).name
            self.assertIn(
                f"{footprint.stem}.3dshapes/{model_name}".encode(),
                footprint.read_bytes(),
            )
            self.assertTrue((self.author / first["models"][0]).is_file())
        else:
            self.assertIn(
                b"R_0603_1608Metric.3dshapes/R_0603_1608Metric.step",
                footprint.read_bytes(),
            )
        self.assertIn("Resistor_SMD:R_0603_1608Metric", first["provenance"]["footprint"]["source"])
        self.assertIn("Device:R", first["provenance"]["symbol"]["source"])
        self.assertIn("CC-BY-SA", first["provenance"]["symbol"]["license"])
        symbol = (self.author / first["symbol"]).read_text()
        self.assertIn("(rectangle (start -1 1) (end 1 -1))", symbol)
        self.assertIn("(pin passive line (at 0 2.54 270)", symbol)
        self.assertNotIn("FixtureDevice", symbol)
        self.nominal.write_bytes(
            self.nominal.read_bytes().replace(
                b'(pad "1" smd rect)', b'(pad "1" smd circle)'
            )
        )
        with self.assertRaisesRegex(HardwareError, "Different land pattern"):
            self.hw(*args, "--footprint", "Resistor_SMD:R_0603_1608Metric")
        self.nominal.unlink()
        second = self.hw(*args, "--value", "2k2")
        self.assertEqual(second["footprint"], first["footprint"])
        self.assertEqual(second["provenance"]["footprint"], first["provenance"]["footprint"])
        shared = (self.sub / first["footprint"]).exists()
        self.assertEqual(self.hw("library", "add", first["part"], second["part"])["files"],
                         4 if shared else 8)
        if shared:
            self.assertTrue(all(r["footprint_library"] == "HLUPV_Footprints"
                                for r in drafts._local_records(self.board)))
            self.hw("library", "remove", first["part"])
            self.assertTrue((self.sub / first["footprint"]).is_file())

    def test_downloaded_files_and_inheritance(self):
        args = (
            "part",
            "new",
            "--symbol",
            str(self.device),
            "--footprint",
            str(self.nominal),
            "--footprint-name",
            "Downloaded_0603",
            "--mpn",
            "TEST-456",
            "--manufacturer",
            "Example",
            "--description",
            'Synthetic "part"',
            "--datasheet",
            "https://example.invalid/test",
        )
        with self.assertRaisesRegex(HardwareError, "--license"):
            self.hw(*args)
        args += ("--source", "Synthetic download", "--license", "Test only")
        with self.assertRaisesRegex(HardwareError, "--symbol-name"):
            self.hw(*args)
        final_args = list(args)
        final_args[final_args.index("--footprint-name") + 1] = "Renamed"
        result = self.hw(*final_args, "--symbol-name", "Derived")
        imported_footprint = (self.author / result["footprint"]).read_text()
        self.assertIn('(footprint "Renamed"', imported_footprint)
        self.assertIn(
            "Renamed.3dshapes/Test.step",
            imported_footprint,
        )
        symbol = (self.author / result["symbol"]).read_text()
        self.assertNotIn("(extends", symbol)
        self.assertIn('(property "Reference" "C"', symbol)
        self.assertIn('(property "Value" "FixtureDevice"', symbol)
        self.assertIn('(property "MPN" "TEST-456"', symbol)
        self.assertIn(
            hashlib.sha256(self.device.read_bytes()).hexdigest(),
            result["provenance"]["symbol"]["source"],
        )
        self.assertEqual(result["provenance"]["footprint"]["license"], "Test only")
        check = self.hw("part", "check", result["part"])
        self.assertTrue(check["ok"], check)

    def test_ambiguous_package_and_invalid_sources_leave_no_files(self):
        before = git(self.author, "status", "--short", "-uall")
        package = "0123"
        nominal = self.nominal.with_name(f"R_{package}_0000Metric.kicad_mod")
        nominal.touch()
        nominal.with_name(f"R_{package}_0001Metric.kicad_mod").touch()
        with self.assertRaisesRegex(HardwareError, "unique"):
            self.hw(
                "part",
                "new",
                "resistor",
                "--package",
                package,
                "--value",
                "220R",
                "--power",
                "100mW",
                "--tolerance",
                "1",
                "--voltage",
                "25V",
            )
        self.device.write_text(
            '(kicad_symbol_lib (version 20251024) (symbol "Bad" (extends "Bad")))'
        )
        for ref in ("Device:Bad", "Device:Absent", "../Device:R"):
            with self.assertRaises(HardwareError):
                self.hw(
                    "part", "new", "--symbol", ref, "--footprint", "Resistor_SMD:R_0603_1608Metric"
                )
        self.assertEqual(git(self.author, "status", "--short", "-uall"), before)

    def test_snapshot_with_noncanonical_temp_directory(self):
        # Exercise path normalization without requiring Windows symlink privileges.
        scratch = self.author.parent / "scratch"
        scratch.mkdir()
        alias = scratch / ".."
        with patch.object(review, "TemporaryDirectory", return_value=nullcontext(str(alias))):
            result = self.hw("part", "check", self.a)
        self.assertTrue(result["ok"], result)
        self.assertFalse((alias / "candidate").exists())

    def test_board_local_snapshots_add_remove_and_sync_independently(self):
        self.assertEqual(self.hw("library", "add", self.a, self.b)["files"], 8)
        first = drafts.dependencies(self.board)
        self.assertEqual({catalogue.label(row) for row in first}, {self.a, self.b})
        self.assertTrue(all(row["commit"] is None for row in first))
        shared_fp = self.board / drafts.DRAFT_FOOTPRINTS / f"{drafts._draft_footprint_name({'part_id': self.a.split('@')[0], 'revision': 1})}.kicad_mod"
        self.assertTrue(shared_fp.is_file())
        self.assertEqual(self.hw("library", "sync")["action"], "already at pin; board-local drafts retained")
        self.hw("library", "remove", self.a)
        self.assertEqual([catalogue.label(row) for row in drafts.dependencies(self.board)], [self.b])
        self.hw("library", "remove", self.b)
        self.assertEqual(drafts.dependencies(self.board), [])

    def test_remove_refuses_snapshot_still_used_by_design(self):
        self.hw("library", "add", self.a)
        design = self.board / "design/Board.kicad_sch"
        design.write_text(
            f'(kicad_sch (symbol (lib_id "HLUPV_Drafts:{self.a.split("@")[0]}_R1") '
            f'(property "Part ID" "{self.a.split("@")[0]}") '
            '(property "Part Revision" "1")))\n'
        )
        with self.assertRaisesRegex(HardwareError, "still placed"):
            self.hw("library", "remove", self.a)
        design.write_text(
            design.read_text().replace("HLUPV_Drafts:", "HLUPV_Parts:")
        )
        self.hw("library", "remove", self.a)
        self.assertEqual(drafts.dependencies(self.board), [])

    def test_native_footprints_and_variants_prevent_removal(self):
        self.hw("library", "add", self.a)
        record = drafts._local_records(self.board)[0]
        record["footprint"] = "Manual"
        path = self.board / drafts.DRAFT_PARTS / record["part_id"] / "1.json"
        path.write_text(json.dumps(record))
        for suffix, node in (
            ("pcb", '(footprint "HLUPV_DraftFootprints:Manual")'),
            ("sch", '(symbol (property "Footprint" "HLUPV_DraftFootprints:Manual"))'),
            ("sch", '(symbol (instances (project "Board" (path "/a" (variant (name "lab") '
                    '(field (name "Footprint") (value "HLUPV_DraftFootprints:Manual")))))))'),
        ):
            design = self.board / f"design/Board.kicad_{suffix}"
            design.write_text(f"(kicad_{suffix} {node})")
            for args in ([], ["--dry-run"]):
                with self.assertRaisesRegex(HardwareError, "still placed"):
                    self.hw("library", "remove", self.a, *args)
            design.unlink()

    def test_dry_run_checks_conflicts_and_refresh_removes_only_owned_models(self):
        self.hw("library", "add", self.a)
        record = drafts._local_records(self.board)[0]
        path = self.board / drafts.DRAFT_PARTS / record["part_id"] / "1.json"
        folder = self.board / drafts.DRAFT_MODELS / record["footprint"]
        record["models"].append("obsolete.step")
        path.write_text(json.dumps(record))
        (folder / "obsolete.step").touch()
        (folder / "unrelated.step").touch()
        with self.assertRaisesRegex(HardwareError, "already differs"):
            self.hw("library", "add", self.a, "--dry-run")
        self.hw("library", "refresh", self.a)
        self.assertFalse((folder / "obsolete.step").exists())
        self.assertTrue((folder / "unrelated.step").exists())

    def test_release_update_keeps_pending_board_local_draft_unchanged(self):
        self.hw("library", "add", self.a, self.b)
        git(self.board, "add", "design/drafts")
        git(self.board, "commit", "-m", "board-local draft snapshots")
        git(self.author, "add", "parts", "symbols", "footprints")
        git(self.author, "commit", "-m", "publish first draft")
        target = git(self.author, "rev-parse", "HEAD")
        git(self.author, "tag", "v1.0.0")
        assets = {
            path.relative_to(self.board): path.read_bytes()
            for path in (self.board / "design/drafts").rglob("*")
            if path.is_file()
        }

        def local(root, *args, **kwargs):
            if args[:2] == ("fetch", "--no-tags") and args[2] == library.REMOTE:
                return git(root, "fetch", "--no-tags", str(self.author), *args[3:], **kwargs)
            return git(root, *args, **kwargs)

        manifest = {"release_tag": "v1.0.0", "source_commit": target}
        with (
            patch.object(library, "published", return_value=manifest),
            patch.object(library, "git", local),
        ):
            result = self.hw("library", "update", "v1.0.0")
        self.assertEqual(set(result["drafts"]), {self.a, self.b})
        self.assertEqual(git(self.sub, "rev-parse", "HEAD"), target)
        self.assertIn(f"160000 {target} 0\t{library.LIBRARY}", git(self.board, "ls-files", "--stage", "--", library.LIBRARY))
        self.assertEqual(
            {
                path.relative_to(self.board): path.read_bytes()
                for path in (self.board / "design/drafts").rglob("*")
                if path.is_file()
            },
            assets,
        )
        self.assertIn("manually in KiCad", result["promotion"])
        git(self.board, "commit", "-m", "adopt pin before promotion")
        status = self.hw("library", "status")
        self.assertEqual(status["promotion_review"][self.a],
                         {"record_changes": [], "cad_changes": []})
        search = self.hw("part", "search", "--board", self.a)
        self.assertIn(self.a, search["library"]["matches"])
        self.assertIn(self.a, search["drafts"]["matches"])
        self.hw("library", "remove", self.a)
        self.assertEqual(self.hw("library", "status")["drafts"], [self.b])
        for path, data in assets.items():
            if self.b.split("@")[0] in path.as_posix():
                self.assertEqual((self.board / path).read_bytes(), data)

    def test_refresh_replaces_the_selected_board_local_snapshot(self):
        self.hw("library", "add", self.a)
        model = self.author / catalogue.FOOTPRINTS / "Test.3dshapes/Test.step"
        model.write_bytes(model.read_bytes() + b"\nrefreshed")
        with self.assertRaisesRegex(HardwareError, "already differs"):
            self.hw("library", "add", self.a)
        result = self.hw("library", "refresh", self.a)
        self.assertEqual(result["action"], "refreshed board-local draft snapshots")
        local_model = (
            self.board
            / drafts.DRAFT_MODELS
            / drafts._draft_footprint_name(
                {"part_id": self.a.split("@")[0], "revision": 1}
            )
            / "Test.step"
        )
        self.assertIn(b"refreshed", local_model.read_bytes())

    def test_submit_independent_branches_and_retry(self):
        git(self.author, "init", "--bare", str(self.remote))
        git(self.author, "remote", "add", "origin", str(self.remote))

        def local(root, *args, **kwargs):
            if args[:2] == ("remote", "get-url"):
                return library.REMOTE
            return git(root, *args, **kwargs)

        prs = {}

        def gh(*args, **kwargs):
            if args[0] != "gh":
                return run(*args, **kwargs)
            if args[1] == "auth":
                return ""
            head = args[args.index("--head") + 1]
            if args[2] == "list":
                return json.dumps([{"url": prs[head]}] if head in prs else [])
            self.assertIn("--draft", args)
            self.assertNotIn(head, prs)
            prs[head] = "https://example.invalid/" + head
            return prs[head]

        with patch.object(review, "git", local), patch.object(review, "run", gh):
            self.assertTrue(self.hw("part", "submit", self.a, self.b, "--draft")["ok"])
            self.assertEqual(len(prs), 2)
            first, second = list(prs)
            sha = git(self.remote, "rev-parse", second)
            record = self.author / "parts" / self.a.split("@")[0] / "1.json"
            record.write_bytes(record.read_bytes() + b"\n")
            self.assertTrue(self.hw("part", "submit", self.a, "-m", "Review fix")["ok"])
            self.assertEqual(git(self.remote, "log", "-1", "--format=%s", first), "Review fix")
            self.assertEqual(git(self.remote, "rev-parse", second), sha)
            retried = self.hw("part", "retry", self.b)
            self.assertTrue(retried["ok"])
            self.assertEqual(len(prs), 2)

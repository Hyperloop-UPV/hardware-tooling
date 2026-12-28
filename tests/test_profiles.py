"""Synthetic manufacturers and disposable KiCad 10 boards; no supplier or KiCad required."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator

from hlupv_hardware import cli, stackup
from hlupv_hardware import manufacturing as fab
from hlupv_hardware import profile_ops as ops
from hlupv_hardware.tools import HardwareError, git


def supplier(layers=2):
    profile = fab.read(fab.PROFILES / "example.json")
    build = profile["construction"]
    build["layers"] = layers
    stack = build["stackup"]
    stack["copper_mm"] = [0.035] + [0.018] * (layers - 2) + [0.035]
    core = stack["dielectrics"][0]
    core["thickness_mm"] = round(1.51 - 0.168 * (layers - 2), 3)
    prepreg = dict(core, type="prepreg", thickness_mm=0.15)
    sides = [prepreg] * (layers // 2 - 1)
    stack["dielectrics"] = [*sides, core, *sides]
    return profile


def pcb(layers=2):
    inner = "".join(f'({i * 2 + 2} "In{i}.Cu" signal)' for i in range(1, layers - 1))
    return f"""(kicad_pcb (version 20260206)
    (general (thickness 1.6))
    (layers (0 "F.Cu" signal) {inner} (2 "B.Cu" signal))
    (setup (pad_to_mask_clearance 0))
    (gr_text "(setup (stackup)) ; (thickness 1.6)")
    (segment (start 10 5) (end 15 5) (width 0.2) (layer "F.Cu")))
""".replace("\n", "\r\n").encode()


class InputTests(unittest.TestCase):
    def test_preview_layer_table_needs_no_profile_or_stackup(self):
        self.assertEqual(len(stackup.preview_layers(pcb(8).replace(b"20260206", b"20260207"))), 8)
        with self.assertRaisesRegex(HardwareError, "2, 4 or 6"):
            stackup.inspect(pcb(8))

    def test_unknown_limits_never_relax_board_minima(self):
        data = fab.initialize(2)
        for limits in ({}, {"min_track_width_mm": None}):
            hard, _ = fab.resolve(data, limits)
            self.assertEqual(hard["min_track_width_mm"], 0.2)
            self.assertEqual(hard["min_drill_mm"], 0.3)
        profile = supplier()
        profile["limits"]["min_drill_mm"] = None
        profile["not_applicable"] = {"min_drill_mm": " "}
        with self.assertRaises(HardwareError):
            fab.validate(profile, "manufacturer")
    def test_schema_and_packaged_inputs(self):
        Draft202012Validator.check_schema(fab.SCHEMA)
        for file in ("defaults.json", "example.json"):
            self.assertTrue(ops.validate(fab.PROFILES / file)["ok"])
        self.assertEqual(fab.read(fab.PROFILES / "example.json")["schema_version"], 3)
        self.assertIn("surface_finish", fab.read(fab.PROFILES / "example.json")["configuration"])
        for layers in (2, 4, 6):
            fab.validate(supplier(layers), "manufacturer")

    def test_invalid_source_dimensions_and_construction(self):
        for change in (
            lambda p: p.update(schema_version=9),
            lambda p: p.update(sources=[]),
            lambda p: p.pop("configuration"),
            lambda p: p["configuration"].update(unknown_physical_option="value"),
            lambda p: p["sources"][0].update(retrieved="2026-02-31"),
            lambda p: p["limits"].update(min_drill_mm=0),
            lambda p: p["limits"].update(min_drill_mils=20),
            lambda p: p["construction"].update(layers=4),
            lambda p: p["construction"].update(tolerance_mm=1.6),
            lambda p: p["construction"]["stackup"].update(mask_mm=0.4),
            lambda p: p["construction"]["stackup"]["dielectrics"][0].update(material='FR4" )'),
        ):
            profile = supplier()
            change(profile)
            with self.assertRaises(HardwareError):
                fab.validate(profile, "manufacturer")
        for data in ('{"x":0,"x":1}', "NaN", "1e999", "0.1234567"):
            with tempfile.TemporaryDirectory() as temp:
                file = Path(temp) / "bad.json"
                file.write_text(data)
                with self.assertRaises(HardwareError):
                    fab.read(file)

    def test_requirements_and_preferences(self):
        inputs = fab.initialize(4)
        inputs["recommended"].update(clearance_mm=0.8, via_drill_mm=0.5)
        candidate = supplier(4)
        candidate["limits"].update(min_track_width_mm=0.3, min_annular_ring_mm=0.15)
        hard, defaults = fab.resolve(inputs, candidate["limits"])
        self.assertEqual(hard["min_track_width_mm"], 0.3)
        self.assertEqual(
            defaults, {"clearance": 0.2, "track_width": 0.3, "via_drill": 0.5, "via_diameter": 0.8}
        )
        self.assertEqual(hard["min_via_diameter_mm"], 0.6)
        required = inputs["required"]
        required.update(min_thickness_mm=1.44, max_thickness_mm=1.76, min_inner_copper_mm=0.018)
        self.assertFalse(fab.conflicts(required, candidate["construction"], 4))
        required.update(max_thickness_mm=1.75, min_inner_copper_mm=0.035)
        self.assertEqual(len(fab.conflicts(required, candidate["construction"], 2)), 3)
        required.update(max_thickness_mm=1.3)
        with self.assertRaises(HardwareError):
            fab.validate(inputs, "board")

    def test_native_stackups_preserve_geometry_and_process_settings(self):
        for layers in (2, 4, 6):
            build = supplier(layers)["construction"]
            original = pcb(layers)
            count, old, updated = stackup.inspect(original, build)
            self.assertEqual(count, layers)
            self.assertIsNone(old["stackup"])
            self.assertEqual(
                updated.split(b"(pad_to_mask_clearance")[1],
                original.split(b"(pad_to_mask_clearance")[1],
            )
            self.assertNotIn(b"\n", updated.replace(b"\r\n", b""))
            self.assertEqual(stackup.inspect(updated, build)[2], updated)
            updated = updated.replace(
                b'(type "Top Solder Mask")', b'(type "Top Solder Mask") (color "Black")'
            )
            updated = updated.replace(b"(stackup\r\n", b'(stackup (copper_finish "ENIG")\r\n')
            build["stackup"]["mask_mm"] = 0.015
            switched = stackup.inspect(updated, build)[2]
            self.assertEqual(
                switched,
                updated.replace(b"(thickness 0.01)", b"(thickness 0.015)").replace(
                    b"(thickness 1.6)", b"(thickness 1.61)", 1
                ),
            )
            locked = updated.replace(b"(thickness 0.035)", b"(thickness 0.035 locked)")
            with self.assertRaisesRegex(HardwareError, "locked"):
                stackup.inspect(locked, build)
            with self.assertRaises(HardwareError):
                stackup.inspect(original[:-5], build)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        git(self.root, "init", "-b", "develop")
        design = self.root / "design"
        design.mkdir()
        self.local = self.root / "manufacturing/board.json"
        self.snapshot = self.local.with_name("manufacturer.json")
        self.file = self.root / "supplier.json"
        self.pro = design / "Test.kicad_pro"
        self.pcb = design / "Test.kicad_pcb"
        self.dru = design / "Test.kicad_dru"
        self.pcb.write_bytes(pcb())
        self.dru.write_bytes(
            b'(version 1)\r\n(rule "Keep me" (constraint track_width (min 0.2mm)))\r\n'
        )
        self.pro.with_suffix(".kicad_sch").touch()
        self.pro.write_text(
            json.dumps(
                {
                    "meta": {"filename": self.pro.name},
                    "schematic": {"top_level_sheets": [{"filename": "Test.kicad_sch"}]},
                    "text_variables": {},
                    "board": {
                        "design_settings": {
                            "rules": {
                                "min_track_width": 0.2,
                                "min_clearance": 0.2,
                                "min_hole_clearance": 0.25,
                                "min_copper_edge_clearance": 0.5,
                                "min_hole_to_hole": 0.25,
                                "min_through_hole_diameter": 0.3,
                                "min_via_diameter": 0.5,
                                "min_via_annular_width": 0.1,
                                "min_text_height": 0.8,
                            }
                        }
                    },
                    "net_settings": {
                        "classes": [
                            {"name": "Power", "track_width": 1.0},
                            {
                                "name": "Default",
                                "clearance": 0.2,
                                "track_width": 0.2,
                                "via_diameter": 0.6,
                                "via_drill": 0.3,
                                "diff_pair_gap": 0.3,
                            },
                        ]
                    },
                }
            )
        )
        self.file.write_text(json.dumps(supplier()))
        mock = patch.object(ops, "_preview_drc", return_value={"error": 0, "warning": 0})
        self.drc = mock.start()
        self.addCleanup(mock.stop)

    def invoke(self, *args, status=0):
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli.main(["--json", "-C", str(self.root), "profile", *args])
        self.assertEqual(code, status, output.getvalue())
        return json.loads(output.getvalue())

    def state(self):
        return {
            p: p.read_bytes() if p.exists() else None
            for p in (self.pro, self.pcb, self.dru, self.local, self.snapshot)
        }

    def test_init_materializes_overrides_once(self):
        overrides = self.root / "partial.json"
        overrides.write_text('{"required":{"min_track_width_mm":0.18}}')
        self.invoke("init", "--from", overrides.name, "--dry-run")
        self.assertFalse(self.local.parent.exists())
        self.invoke("init", "--from", overrides.name)
        self.invoke("init", status=2)
        data = fab.read(self.local)
        self.assertEqual(data["required"]["min_track_width_mm"], 0.18)
        self.assertEqual(data["recommended"]["track_width_mm"], 0.2)
        data["required"].pop("min_clearance_mm")
        self.local.write_text(json.dumps(data))
        self.invoke("apply", self.file.name, status=2)

    def test_partial_profile_adopts_known_rules_but_is_not_fabrication_authority(self):
        self.invoke("init")
        partial = supplier()
        partial["limits"].pop("min_track_width_mm")
        for field in ("min_drill_mm", "min_annular_ring_mm", "min_via_diameter_mm"):
            partial["limits"][field] = None
        partial["not_applicable"] = {"min_drill_mm": "no drilling offered"}
        partial["construction"]["stackup"] = None
        self.file.write_text(json.dumps(partial))
        compared = self.invoke(
            "compare", self.file.name, status=1
        )["candidates"][self.file.name]
        self.assertIn("min_track_width_mm", compared["unknown_fields"])
        self.assertIn("min_drill_mm", compared["not_applicable_fields"])
        self.assertIn("min_track_width_mm", compared["applicable_fields"])
        self.assertIn("construction.stackup", compared["unknown_fields"])
        self.assertIn("construction.stackup", compared["applicable_fields"])
        self.assertFalse(compared["ok"])
        self.assertIn("cannot mark N/A", compared["conflicts"][0])
        self.assertEqual(compared["limits_mm"]["min_track_width_mm"], 0.2)
        partial.pop("not_applicable")
        self.file.write_text(json.dumps(partial))
        applied = self.invoke("apply", self.file.name, status=1)
        self.assertIn("partial settings", applied["action"])
        self.assertFalse(ops.saved_status(self.root)["ok"])
        self.assertTrue(self.snapshot.is_file())

    def test_adopt_is_idempotent_and_deselect_does_not_change_kicad(self):
        preview = self.invoke("adopt", "--dry-run")
        self.assertEqual(preview["action"], "would adopt")
        self.assertIn("Default.diff_pair_gap", preview["unmapped"])
        self.assertFalse(self.local.exists())
        self.invoke("adopt")
        adopted = fab.read(self.local)
        self.assertEqual(adopted["required"]["min_track_width_mm"], 0.2)
        self.assertEqual(adopted["recommended"]["track_width_mm"], 0.2)
        self.assertEqual(self.invoke("adopt")["action"], "unchanged")
        self.invoke("apply", self.file.name)
        before_deselect = {path: path.read_bytes() for path in (self.pro, self.pcb, self.dru)}
        self.invoke("deselect", "--dry-run")
        self.invoke("deselect")
        self.assertFalse(self.snapshot.exists())
        self.assertNotIn("applied", fab.read(self.local))
        self.assertEqual(
            {path: path.read_bytes() for path in (self.pro, self.pcb, self.dru)},
            before_deselect,
        )
        self.assertEqual(
            ops.saved_status(self.root)["status"],
            "No supplier selected; manufacturing settings unchecked",
        )

    def test_stronger_native_rules_are_retained_without_replace_override(self):
        project = fab.read(self.pro)
        project["board"]["design_settings"]["rules"]["min_track_width"] = 0.4
        self.pro.write_text(json.dumps(project))
        self.invoke("init")
        result = self.invoke("apply", self.file.name)
        self.assertFalse(result["requires_replace_settings"])
        self.assertEqual(fab.read(self.pro)["board"]["design_settings"]["rules"]["min_track_width"], 0.4)

    def test_adoption_requires_explicit_replace_when_board_requirements_differ(self):
        self.invoke("adopt")
        data = fab.read(self.local)
        data["required"]["min_track_width_mm"] = 0.5
        self.local.write_text(json.dumps(data))
        blocked = self.invoke("adopt")
        self.assertTrue(blocked["requires_replace_settings"])
        self.invoke("adopt", "--replace-settings")
        self.assertEqual(fab.read(self.local)["required"]["min_track_width_mm"], 0.2)

    def test_bundled_profiles_and_independent_comparisons(self):
        # Also validate every profile shipped in the wheel.
        fab.catalogue()
        self.invoke("init")
        folder = self.root / "manufacturers"
        folder.mkdir()
        name = supplier()["id"]
        (folder / f"{name}.json").write_bytes(self.file.read_bytes())
        with patch.object(fab, "PROFILES", self.root):
            self.assertIn(name, self.invoke("list")["profiles"])
            results = self.invoke("compare", "missing.json", name, status=1)["candidates"]
            self.assertFalse(results["missing.json"]["ok"])
            self.assertTrue(results[name]["ok"])
            self.invoke("apply", name)
        self.invoke("check")

    def test_switch_and_reconstruct_offline(self):
        self.invoke("init")
        before = self.state()
        strict = supplier()
        strict["limits"]["min_track_width_mm"] = 0.35
        strict["sponsorship"] = "Check previous logo"
        other = self.root / "strict.json"
        other.write_text(json.dumps(strict))
        self.invoke("compare", other.name, self.file.name, "--drc")
        self.invoke("apply", other.name, "--dry-run")
        self.assertEqual(before, self.state())
        self.invoke("apply", other.name)
        self.assertEqual(fab.read(self.snapshot), strict)
        self.assertEqual(self.invoke("check")["limits_mm"]["min_track_width_mm"], 0.35)
        result = self.invoke("apply", self.file.name)
        self.assertIn("Check previous logo", str(result["review"]))
        self.assertEqual(result["limits_mm"]["min_track_width_mm"], 0.2)
        self.assertEqual(self.dru.read_bytes(), before[self.dru])
        pro = fab.read(self.pro)
        self.assertEqual(pro["net_settings"]["classes"][0]["track_width"], 1.0)
        self.assertEqual(pro["net_settings"]["classes"][1]["diff_pair_gap"], 0.3)
        self.file.unlink()
        other.unlink()
        saved = self.state()
        with patch.object(fab, "PROFILES", self.root / "missing"):
            self.invoke("check")
            self.assertEqual(self.invoke("apply")["action"], "unchanged")
        self.assertEqual(self.state(), saved)

    def test_drift_manual_edits_and_input_only_changes(self):
        self.invoke("init")
        self.invoke("apply", self.file.name)
        edited = fab.read(self.pro)
        edited["board"]["design_settings"]["rules"]["min_clearance"] = 0.4
        self.pro.write_text(json.dumps(edited))
        before = self.state()
        self.assertTrue(self.invoke("check")["settings_changed_outside_tool"])
        self.assertEqual(self.state(), before)
        inputs = fab.read(self.local)
        del inputs["applied"]
        self.local.write_text(json.dumps(inputs))
        self.invoke("check")
        edited["board"]["design_settings"]["rules"]["min_clearance"] = 0.01
        self.pro.write_text(json.dumps(edited))
        self.assertIn("rules.min_clearance", self.invoke("check", status=1)["unmet_rules"])
        self.invoke("apply")
        self.invoke("check")
        profile = fab.read(self.snapshot)
        profile["sponsorship"] = "Updated agreement"
        self.snapshot.write_text(json.dumps(profile))
        self.assertTrue(self.invoke("check")["inputs_changed"])
        self.invoke("apply")
        self.assertTrue(ops.saved_status(self.root)["ok"])
        self.snapshot.unlink()
        self.assertFalse(ops.saved_status(self.root)["ok"])

    def test_incomplete_and_incompatible_candidates(self):
        self.invoke("init")
        before = self.state()
        for candidate in (
            supplier(4),
        ):
            self.file.write_text(json.dumps(candidate))
            self.invoke(
                "apply", self.file.name, "--allow-drc-errors", "--replace-settings", status=1
            )
        self.assertEqual(before, self.state())
        self.drc.assert_not_called()

    def test_preflight_lock_and_rollback(self):
        self.invoke("init")
        before = self.state()
        self.drc.return_value = {"error": 1}
        self.invoke("apply", self.file.name, status=1)
        lock = self.pcb.with_suffix(".lck")
        lock.touch()
        self.invoke("apply", self.file.name, "--allow-drc-errors", status=2)
        lock.unlink()
        replace = ops._replace

        def fail(path, data):
            if path == self.snapshot:
                raise OSError("failure during save")
            replace(path, data)

        with patch.object(ops, "_replace", fail):
            self.assertIn(
                "failure during save",
                self.invoke("apply", self.file.name, "--allow-drc-errors", status=2)["error"],
            )
        self.assertEqual(before, self.state())

    def test_refuses_concurrent_edits(self):
        self.invoke("init")

        def edit(*args):
            self.dru.write_bytes(b"edited")
            return {"error": 0}

        self.drc.side_effect = edit
        self.assertIn(
            "changed during preview", self.invoke("apply", self.file.name, status=2)["error"]
        )
        self.assertEqual(self.dru.read_bytes(), b"edited")
        self.assertFalse(self.snapshot.exists())

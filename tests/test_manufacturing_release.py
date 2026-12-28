import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ci import manufacturing_release
from hlupv_hardware import fabrication
from hlupv_hardware.tools import HardwareError


class Fabrication(unittest.TestCase):
    def test_native_outline_with_windows_line_endings(self):
        functions = (
            "Copper,L1,Top",
            "Copper,L2,Bot",
            "Legend,Top",
            "Legend,Bot",
            "SolderMask,Top",
            "SolderMask,Bot",
            "Profile",
        )
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            job = {
                "GeneralSpecs": {
                    "ProjectId": {"Name": "TEST-01", "Revision": "A"},
                    "LayerNumber": 2,
                },
                "FilesAttributes": [],
            }
            for index, function in enumerate(functions):
                name = f"layer-{index}.gbr"
                job["FilesAttributes"].append({"Path": name, "FileFunction": function})
                (folder / name).write_bytes(b"%MOMM*%\r\nX20Y20D01*\r\nM02*\r\n")
            for plating in ("PTH", "NPTH"):
                (folder / f"TEST-01-{plating}.drl").write_bytes(b"M48\r\nMETRIC\r\nM30\r\n")
            (folder / "TEST-01-job.gbrjob").write_text(json.dumps(job))
            names = fabrication._validate(folder, "TEST-01", "A", 2)
            self.assertEqual(len(names), 10)
            (folder / "layer-6.gbr").write_bytes(b"%MOMM*%\r\nM02*\r\n")
            with self.assertRaisesRegex(HardwareError, "outline is empty"):
                fabrication._validate(folder, "TEST-01", "A", 2)

    def test_assembly_revision_reuses_only_matching_immutable_fabrication(self):
        tag = "TEST-01-A-01"
        repository = "Example/Board"
        downloaded = b"original fabrication archive"
        plots = {"TEST-01-F_Cu.gbr": "plot digest"}
        construction = {"layers": 2}
        with tempfile.TemporaryDirectory() as temp:
            package = Path(temp) / "TEST-01-A-fabrication.zip"
            previous = {
                "immutable": True,
                "assets": [
                    {"name": manufacturing_release.MANIFEST, "id": 1},
                    {"name": package.name, "id": 2},
                ],
            }
            manifest = {
                "release_id": tag,
                "repository": repository,
                "supplier_configuration": {"surface_finish": "ENIG"},
                "fabrication": {"first_release": tag, "plots": plots, "construction": construction},
                "assets": {package.name: hashlib.sha256(downloaded).hexdigest()},
            }
            with (
                patch.dict("os.environ", GITHUB_REPOSITORY=repository),
                patch.object(
                    manufacturing_release,
                    "github_repository",
                ) as request,
            ):
                download = [json.dumps(previous), json.dumps(manifest), downloaded]
                request.side_effect = download
                first = manufacturing_release.reuse_fabrication(
                    tag, package, plots, construction, {"surface_finish": "ENIG"}, "token"
                )
                self.assertEqual(first, tag)
                self.assertEqual(package.read_bytes(), downloaded)
                request.side_effect = download
                with self.assertRaisesRegex(HardwareError, "next PCB revision"):
                    manufacturing_release.reuse_fabrication(
                        tag, package, {}, construction, {"surface_finish": "ENIG"}, "token"
                    )
                request.side_effect = download
                with self.assertRaisesRegex(HardwareError, "supplier configuration changed"):
                    manufacturing_release.reuse_fabrication(
                        tag,
                        package,
                        plots,
                        construction,
                        {"surface_finish": "HASL"},
                        "token",
                    )
                request.side_effect = [*download[:2], b"different contents"]
                with self.assertRaisesRegex(HardwareError, "digest differs"):
                    manufacturing_release.reuse_fabrication(
                        tag, package, plots, construction, {"surface_finish": "ENIG"}, "token"
                    )
                request.side_effect = [json.dumps(previous | {"immutable": False})]
                with self.assertRaisesRegex(HardwareError, "Expected immutable"):
                    manufacturing_release.reuse_fabrication(
                        tag, package, plots, construction, {"surface_finish": "ENIG"}, "token"
                    )
                self.assertEqual(package.read_bytes(), downloaded)


class ReviewedMain(unittest.TestCase):
    def test_strict_release_sequence(self):
        releases = []
        def check(pcb, assembly):
            manufacturing_release.require_sequence("TEST-01", pcb, assembly, releases)
        with self.assertRaisesRegex(HardwareError, "A-01"):
            check("B", "01")
        for pcb, assembly in [("A", "01"), ("A", "02"), ("B", "01")]:
            check(pcb, assembly)
            releases.append({"tag_name": f"TEST-01-{pcb}-{assembly}", "immutable": True})
        for invalid in [("A", "03"), ("B", "01"), ("B", "03"), ("D", "01")]:
            with self.assertRaisesRegex(HardwareError, "without gaps"):
                check(*invalid)
        check("C", "01")
        releases[0]["immutable"] = False
        with self.assertRaisesRegex(HardwareError, "mutable"):
            check("C", "01")

    def test_requires_exact_workflow_identity_and_commit(self):
        sha = "0123456789abcdef0123456789abcdef01234567"
        with patch.object(manufacturing_release, "github_repository") as request:
            request.side_effect = [
                json.dumps({"protected": True, "commit": {"sha": sha}}),
                json.dumps({"id": 11}),
                json.dumps(
                    {
                        "workflow_runs": [
                            {
                                "workflow_id": 10,
                                "head_sha": sha,
                                "conclusion": "success",
                            },
                            {
                                "workflow_id": 11,
                                "head_sha": "f" * 40,
                                "conclusion": "success",
                            },
                            {
                                "workflow_id": 11,
                                "head_sha": sha,
                                "id": 101,
                                "conclusion": "success",
                            },
                        ]
                    }
                ),
                json.dumps({"id": 12}),
                json.dumps(
                    {
                        "workflow_runs": [
                            {
                                "workflow_id": 12,
                                "head_sha": sha,
                                "id": 102,
                                "conclusion": "success",
                            }
                        ]
                    }
                ),
            ]
            evidence = manufacturing_release.require_reviewed_main(sha, "token")
            self.assertEqual(evidence["verified-parts.yml"]["run_id"], 101)
        self.assertEqual(request.call_count, 5)

    def test_rejects_unprotected_main_or_missing_exact_workflow_run(self):
        sha = "0123456789abcdef0123456789abcdef01234567"
        with (
            patch.object(
                manufacturing_release,
                "github_repository",
                return_value=json.dumps({"protected": False}),
            ),
            self.assertRaisesRegex(HardwareError, "Protect main"),
        ):
            manufacturing_release.require_reviewed_main(sha, "token")

        with patch.object(manufacturing_release, "github_repository") as request:
            request.side_effect = [
                json.dumps({"protected": True, "commit": {"sha": sha}}),
                json.dumps({"id": 11}),
                json.dumps(
                    {
                        "workflow_runs": [
                            {
                                "workflow_id": 10,
                                "head_sha": sha,
                                "conclusion": "success",
                            }
                        ]
                    }
                ),
            ]
            with self.assertRaisesRegex(HardwareError, "verified-parts.yml"):
                manufacturing_release.require_reviewed_main(sha, "token")


class AtomicStage(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "board"
        self.root.mkdir()
        (self.root / "design").mkdir()
        (self.root / "manufacturing").mkdir()
        (self.root / "manufacturing/board.json").write_text("{}")
        (self.root / "manufacturing/manufacturer.json").write_text("{}")
        self.project = self.root / "design/TEST-01.kicad_pro"
        self.output = Path(scratch.name) / "candidate"
        self.record = {
            "ok": True,
            "template_missing_outline": False,
            "library_commit": "a" * 40,
            "checks": {"manufacturing": {"profile": "real-supplier", "ok": True,
                       "qualification_pending": False}, "kicad": "10.0.9"},
            "drawings": {"files": {"schematic.pdf": "b" * 64}},
            "variants": {"prototype": {"files": {"bom.csv": "c" * 64}}},
        }
        self.manufacturer = {
            "id": "real-supplier",
            "qualification": "qualified",
            "configuration": {"surface_finish": "ENIG"},
            "construction": {"layers": 2},
        }

    def _mocks(self, archive_git):
        def fake_review(root, work, repository, sha, tooling_sha):
            for name, folder in (("default", work), ("prototype", work / "variants/prototype")):
                folder.mkdir(parents=True)
                (folder / "requirements-bom.json").write_text(json.dumps({
                    "design_id": "TEST-01", "board_commit": sha, "variant": name,
                    "library_commit": self.record["library_commit"], "components": [],
                    "mounted_without_position": [], "status": "preview",
                }))
            return self.record

        def fake_git(root, *args, **kwargs):
            output = next((arg.removeprefix("--output=") for arg in args if str(arg).startswith("--output=")), None)
            if output:
                Path(output).parent.mkdir(parents=True, exist_ok=True)
                Path(output).write_bytes(b"source archive")
            return ""

        return (
            patch.object(manufacturing_release.board, "project", return_value=(self.project, {})),
            patch.object(manufacturing_release.fabrication, "identity", return_value=("TEST-01", "A")),
            patch.object(manufacturing_release, "review", side_effect=fake_review),
            patch.object(manufacturing_release.manufacturing, "load", return_value=self.manufacturer),
            patch.object(manufacturing_release.fabrication, "archive", side_effect=archive_git),
            patch.object(manufacturing_release, "git", side_effect=fake_git),
        )

    def test_unqualified_profile_fails_even_with_a_new_id(self):
        self.manufacturer["qualification"] = "synthetic"
        context = self._mocks(None)
        with context[0], context[1], context[2], context[3], context[4], context[5]:
            with self.assertRaisesRegex(HardwareError, "qualified supplier"):
                manufacturing_release.stage(
                    self.root, self.output, "Example/Board", "e" * 40, "f" * 40, "01",
                    releases=[], evidence={})
        self.assertFalse(self.output.exists())

    def test_candidate_is_atomic_and_retryable_after_late_failure(self):
        def make_package(root, path):
            path.write_bytes(b"fabrication bytes")
            return {"TEST-01-F_Cu.gbr": "d" * 64}

        context = self._mocks(make_package)
        with context[0], context[1], context[2], context[3], context[4], context[5]:
            manifest, record = manufacturing_release.stage(
                self.root, self.output, "Example/Board", "e" * 40, "f" * 40, "01", releases=[], evidence={}
            )
        self.assertTrue(self.output.is_dir())
        with manufacturing_release.ZipFile(self.output / "TEST-01-A-01-dossier.zip") as bundle:
            for name in ("requirements-bom.json", "variants/prototype/requirements-bom.json"):
                bom = json.loads(bundle.read(name))
                self.assertEqual(bom["status"], "staged")
                self.assertEqual(bom["release_id"], "TEST-01-A-01")
        self.assertEqual(manifest["supplier_configuration"], self.manufacturer["configuration"])
        self.assertEqual(manifest["variants"]["prototype"], self.record["variants"]["prototype"]["files"])
        self.assertTrue((self.output / manufacturing_release.MANIFEST).is_file())
        self.assertEqual(record, self.record)
        with self.assertRaisesRegex(HardwareError, "already exists"):
            with context[0], context[1], context[2], context[3], context[4], context[5]:
                manufacturing_release.stage(
                    self.root, self.output, "Example/Board", "e" * 40, "f" * 40, "01", releases=[], evidence={}
                )

    def test_failed_stage_leaves_no_candidate_and_same_path_can_retry(self):
        calls = 0

        def fail_once(root, path):
            nonlocal calls
            calls += 1
            path.write_bytes(b"partial candidate")
            if calls == 1:
                raise HardwareError("simulated export failure")
            return {"TEST-01-F_Cu.gbr": "d" * 64}

        context = self._mocks(fail_once)
        with context[0], context[1], context[2], context[3], context[4], context[5]:
            with self.assertRaisesRegex(HardwareError, "simulated export failure"):
                manufacturing_release.stage(
                    self.root, self.output, "Example/Board", "e" * 40, "f" * 40, "01", releases=[], evidence={}
                )
            self.assertFalse(self.output.exists())
            self.assertEqual(list(self.output.parent.glob(".manufacturing-stage-*")), [])
            manifest, _ = manufacturing_release.stage(
                self.root, self.output, "Example/Board", "e" * 40, "f" * 40, "01", releases=[], evidence={}
            )
        self.assertTrue((self.output / manufacturing_release.MANIFEST).is_file())
        self.assertEqual(manifest["release_id"], "TEST-01-A-01")

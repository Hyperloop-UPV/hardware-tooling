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
                    tag, package, plots, construction, "token"
                )
                self.assertEqual(first, tag)
                self.assertEqual(package.read_bytes(), downloaded)
                request.side_effect = download
                with self.assertRaisesRegex(HardwareError, "next PCB revision"):
                    manufacturing_release.reuse_fabrication(tag, package, {}, construction, "token")
                request.side_effect = [*download[:2], b"different contents"]
                with self.assertRaisesRegex(HardwareError, "digest differs"):
                    manufacturing_release.reuse_fabrication(
                        tag, package, plots, construction, "token"
                    )
                request.side_effect = [json.dumps(previous | {"immutable": False})]
                with self.assertRaisesRegex(HardwareError, "Expected immutable"):
                    manufacturing_release.reuse_fabrication(
                        tag, package, plots, construction, "token"
                    )
                self.assertEqual(package.read_bytes(), downloaded)


class ReviewedMain(unittest.TestCase):
    def test_requires_exact_workflow_identity_and_commit(self):
        sha = "0123456789abcdef0123456789abcdef01234567"
        with patch.object(manufacturing_release, "github_repository") as request:
            request.side_effect = [
                json.dumps({"protected": True}),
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
                                "conclusion": "success",
                            }
                        ]
                    }
                ),
            ]
            manufacturing_release.require_reviewed_main(sha, "token")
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
                json.dumps({"protected": True}),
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

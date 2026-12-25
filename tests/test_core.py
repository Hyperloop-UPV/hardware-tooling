"""Use real Git repositories, but never contact a remote or require KiCad."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hlupv_hardware import board, checks, cli, drafts, library, tools
from hlupv_hardware.tools import HardwareError, git


def new_repo(path: Path):
    path.mkdir(parents=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test Designer")
    git(path, "config", "user.email", "test@example.invalid")
    git(path, "config", "commit.gpgsign", "false")


class BoardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "test board"
        self.design = self.root / "design"
        self.lib = self.root / library.LIBRARY
        new_repo(self.root)
        new_repo(self.lib)
        git(self.lib, "remote", "add", "origin", library.REMOTE)
        git(self.lib, "commit", "--allow-empty", "-m", "library baseline")
        git(self.lib, "tag", "v0.1.0")
        self.pin = git(self.lib, "rev-parse", "HEAD")
        git(self.lib, "switch", "--detach")
        (self.root / ".gitmodules").write_text(
            f'[submodule "{library.LIBRARY}"]\n'
            f"  path = {library.LIBRARY}\n  url = {library.REMOTE}\n"
        )
        data = {
            "meta": {"filename": "Board.kicad_pro"},
            "schematic": {"top_level_sheets": [{"filename": "Board.kicad_sch", "uuid": "abc"}]},
            "text_variables": {"DESIGN_ID": "UNASSIGNED", "PCB_REV": "DRAFT"},
        }
        (self.design / "Board.kicad_pro").write_text(json.dumps(data))
        for kind in ("sch", "pcb", "dru"):
            (self.design / f"Board.kicad_{kind}").write_text(kind)
        for relative in (
            drafts.DRAFT_PARTS,
            drafts.DRAFT_SYMBOLS,
            drafts.DRAFT_FOOTPRINTS,
        ):
            (self.root / relative).mkdir(parents=True, exist_ok=True)
        git(self.root, "add", ".gitmodules", "design")
        git(self.root, "commit", "-m", "board template")
        git(self.root, "submodule", "init")

    def test_preview_and_apply(self):
        self.assertEqual(board.repository(self.design), self.root)
        head = git(self.root, "rev-parse", "HEAD")
        args = (self.root, "DEMO-01", "Test board", "Zoë")
        preview = board.initialize(*args, dry_run=True)
        self.assertEqual(preview["branch"], "develop")
        self.assertEqual(git(self.root, "branch", "--show-current"), "main")
        self.assertFalse(git(self.root, "status", "--porcelain"))
        board.initialize(*args)
        status = board.status(self.root)
        self.assertEqual(status["branch"], "develop")
        self.assertEqual(status["commit"], head)
        self.assertFalse(git(self.root, "diff", "--name-only"))
        self.assertTrue(git(self.root, "diff", "--cached", "--name-only"))
        self.assertEqual(status["designer"], "Zoë")
        path, data = board.project(self.root)
        self.assertEqual(path.name, "DEMO-01.kicad_pro")
        self.assertEqual(data["schematic"]["top_level_sheets"][0]["uuid"], "abc")
        self.assertEqual(status["pcb_revision"], "DRAFT")
        self.assertEqual(status["library"]["pin"], self.pin)
        with self.assertRaises(HardwareError):
            board.initialize(*args)

    def test_user_branch_and_custom_commit(self):
        git(self.root, "switch", "-c", "experiment")
        board.initialize(self.root, "CTRL-02", "Controller")
        git(self.root, "commit", "-m", "My own message")
        self.assertEqual(git(self.root, "branch", "--show-current"), "experiment")
        self.assertEqual(git(self.root, "log", "-1", "--format=%s"), "My own message")
        self.assertFalse(git(self.root, "status", "--porcelain"))

    def test_invalid_input_and_local_edits(self):
        for value in ("../X-01", "CTRL", "x-1", "TEST-01/evil"):
            with self.assertRaises(HardwareError):
                board.initialize(self.root, value, "Name", "Designer")
        file = self.design / "Board.kicad_pcb"
        file.write_text("work in progress")
        with self.assertRaisesRegex(HardwareError, "clean"):
            board.initialize(self.root, "DEMO-01", "Test", "Designer")
        self.assertEqual(file.read_text(), "work in progress")
        self.assertEqual(git(self.root, "branch", "--show-current"), "main")

    def test_staging_failure_restores_files(self):
        def fail_add(root, *args):
            if args[0] == "add":
                raise HardwareError("simulated index lock")
            return git(root, *args)

        with (
            patch.object(board, "git", fail_add),
            self.assertRaisesRegex(HardwareError, "index lock"),
        ):
            board.initialize(self.root, "DEMO-01", "Test", "Designer")
        self.assertFalse(git(self.root, "status", "--porcelain"))
        self.assertEqual(board.project(self.root)[0].stem, "Board")

    def test_sync_restores_pin_only(self):
        git(self.lib, "commit", "--allow-empty", "-m", "draft library")
        git(self.lib, "branch", "draft")
        draft = git(self.lib, "rev-parse", "HEAD")
        self.assertEqual(library.sync(self.root, dry_run=True)["checkout"], draft)
        self.assertEqual(git(self.lib, "rev-parse", "HEAD"), draft)
        self.assertEqual(library.sync(self.root)["checkout"], self.pin)
        self.assertEqual(git(self.lib, "rev-parse", "draft"), draft)
        self.assertEqual(
            library.sync(self.root)["action"],
            "already at pin; board-local drafts retained",
        )
        self.assertFalse(git(self.root, "status", "--porcelain"))

    def test_sync_protects_local_library_work(self):
        file = self.lib / "draft"
        file.write_text("unsaved")
        with self.assertRaisesRegex(HardwareError, "local edits"):
            library.sync(self.root)
        self.assertEqual(file.read_text(), "unsaved")
        file.unlink()
        git(self.lib, "commit", "--allow-empty", "-m", "unreferenced work")
        with self.assertRaisesRegex(HardwareError, "detached"):
            library.sync(self.root)
        git(self.lib, "switch", "-c", "experiment")
        with self.assertRaisesRegex(HardwareError, "working branch"):
            library.sync(self.root)
        git(self.root, "add", library.LIBRARY)
        with self.assertRaisesRegex(HardwareError, "pending"):
            library.sync(self.root)

    def test_reject_other_library(self):
        (self.root / ".gitmodules").write_text(
            (self.root / ".gitmodules")
            .read_text()
            .replace(library.REMOTE, "https://example.invalid")
        )
        with self.assertRaisesRegex(HardwareError, "Unexpected url"):
            library.sync(self.root)

    def test_refuse_ambiguous_submodule_mapping(self):
        git(self.root, "config", "--file", ".gitmodules", "submodule.other.path", library.LIBRARY)
        with self.assertRaisesRegex(HardwareError, "Ambiguous"):
            library.sync(self.root)

    def test_uninitialized_submodule_is_offline_in_preview(self):
        self.lib.rename(self.root.parent / "outside")
        self.assertEqual(library.sync(self.root, dry_run=True)["state"], "uninitialized")
        self.assertFalse(self.lib.exists())

    def test_cli_json_from_design_directory(self):
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli.main(["--json", "-C", str(self.design), "library", "status"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["checkout"], self.pin)


class ToolsTest(unittest.TestCase):
    def test_doctor_requires_kicad_10_but_allows_optional_tools(self):
        with (
            patch.dict(os.environ, {"HW_KICAD_CLI": "KiCad tools/kicad-cli"}),
            patch("shutil.which", side_effect=lambda tool: "git" if tool == "git" else None),
            patch.object(
                tools,
                "run",
                side_effect=["git version 2.45", "10.0.9", "git version 2.45", "9.0.1"],
            ),
        ):
            self.assertTrue(tools.doctor()["ok"])
            self.assertFalse(tools.doctor()["ok"])

    def test_counts_include_parity_and_unconnected_items(self):
        error = {"severity": "error", "description": "error"}
        warning = {"severity": "warning", "description": "warning"}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "report.json"
            path.write_text(
                json.dumps(
                    {
                        "violations": [warning],
                        "schematic_parity": [error],
                        "unconnected_items": [error],
                    }
                )
            )
            result = checks.summarize(path, "drc")
            self.assertEqual((result["error"], result["warning"]), (2, 1))
            path.write_text(
                json.dumps({"sheets": [{"violations": [error]}, {"violations": [warning]}]})
            )
            self.assertEqual(checks.summarize(path, "erc")["warning"], 1)
            path.write_text("{}")
            with self.assertRaises(HardwareError):
                checks.summarize(path, "erc")

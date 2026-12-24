import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hlupv_hardware import block, cli, library
from hlupv_hardware.tools import HardwareError, git


class BlockWorkbenchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.author = self.root / "author"
        self.remote = self.root / "ecad-library.git"
        self.root.mkdir(exist_ok=True)
        git(self.root, "init", "--bare", "--initial-branch=main", str(self.remote))
        git(self.root, "clone", str(self.remote), str(self.author))
        git(self.author, "config", "user.name", "Block Test")
        git(self.author, "config", "user.email", "block-test@example.invalid")
        blocks = self.author / block.BLOCKS
        blocks.mkdir(parents=True)
        (blocks / ".gitkeep").write_text("")
        git(self.author, "add", ".")
        git(self.author, "commit", "-m", "ECAD fixture")
        git(self.author, "push", "-u", "origin", "main")
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "GIT_AUTHOR_NAME": "Block Test",
                    "GIT_AUTHOR_EMAIL": "block-test@example.invalid",
                    "GIT_COMMITTER_NAME": "Block Test",
                    "GIT_COMMITTER_EMAIL": "block-test@example.invalid",
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": "protocol.file.allow",
                    "GIT_CONFIG_VALUE_0": "always",
                },
            )
        )
        self.enterContext(patch.object(block.workspaces, "select", return_value=self.author))
        self.enterContext(patch.object(library, "REMOTE", str(self.remote)))

    def test_init_creates_project_pinned_submodule_and_authoring_block_table(self):
        target = self.root / "workbench"
        result = block.initialize(self.root, target)
        self.assertEqual(result["action"], "initialized design-block workbench")
        self.assertTrue((target / "design/Board.kicad_pro").is_file())
        self.assertTrue((target / "design/ecad-library/.git").exists())
        self.assertEqual(library.status(target)["state"], "matched")
        table = (target / "design/design-block-lib-table").read_text()
        self.assertIn("${HLUPV_ECAD_AUTHORING}/blocks/HLUPV_Blocks.kicad_blocks", table)
        self.assertNotIn(str(self.author), table)
        self.assertEqual(git(target, "status", "--porcelain"), "")
        self.assertIn("Set KiCad environment variable HLUPV_ECAD_AUTHORING", result["next"])

    def test_dry_run_and_existing_destination(self):
        target = self.root / "workbench"
        preview = block.initialize(self.root, target, dry_run=True)
        self.assertIn("would initialize", preview["action"])
        self.assertFalse(target.exists())
        target.mkdir()
        with self.assertRaisesRegex(HardwareError, "already exists"):
            block.initialize(self.root, target)

    def test_cli_routes_block_init_without_board_repository(self):
        target = self.root / "workbench"
        args = cli.parser().parse_args(
            ["--workspace", str(self.author), "block", "init", str(target), "--dry-run"]
        )
        with patch.object(block, "initialize", return_value={"ok": True}) as initialize:
            self.assertTrue(cli.execute(args)["ok"])
        initialize.assert_called_once_with(
            args.directory, target, self.author, dry_run=True
        )

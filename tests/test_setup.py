"""First-run checks use local Git fixtures and a disposable user profile."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_core import new_repo

from hlupv_hardware import cli, review, workspaces
from hlupv_hardware.tools import HardwareError, git


class SetupTest(unittest.TestCase):
    def test_canonical_authoring_remote_accepts_https_and_ssh_forms(self):
        for remote in (
            "https://github.com/Hyperloop-UPV/ecad-library.git",
            "git@github.com:Hyperloop-UPV/ecad-library.git",
            "ssh://git@github.com/Hyperloop-UPV/ecad-library.git",
            "ssh://git@github.com:22/Hyperloop-UPV/ecad-library",
        ):
            with self.subTest(remote=remote):
                self.assertTrue(review.is_canonical_remote(remote))
        for remote in (
            "ssh://git@gitlab.com/Hyperloop-UPV/ecad-library.git",
            "git@github.com:someone-else/ecad-library.git",
            "ssh://git@github.com:99999/Hyperloop-UPV/ecad-library.git",
        ):
            with self.subTest(remote=remote):
                self.assertFalse(review.is_canonical_remote(remote))

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "User Zoë"
        self.home.mkdir()
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "XDG_CONFIG_HOME": str(self.home / ".config"),
                    "APPDATA": str(self.home / "AppData/Roaming"),
                    "HW_ECAD_LIBRARY": "",
                },
            )
        )
        self.file = workspaces.settings_path()
        self.assertTrue(self.file.is_relative_to(self.home))
        self.remote = self.home / "remote"
        new_repo(self.remote)
        schema = self.remote / "schemas/part.schema.json"
        schema.parent.mkdir()
        schema.write_text("{}")
        git(self.remote, "add", ".")
        git(self.remote, "commit", "-m", "synthetic validator")
        self.enterContext(patch.object(review, "VERIFIER", git(self.remote, "rev-parse", "HEAD")))
        self.default = self.home / "Hyperloop-UPV/ecad-library"
        self.enterContext(patch.object(workspaces, "git", side_effect=self.local_git))

    def local_git(self, root, *args, **kwargs):
        if args[0] == "clone":
            self.assertEqual(args[-2], workspaces.REMOTE)
            rewrite = f"url.{self.remote.as_uri()}.insteadOf={workspaces.REMOTE}"
            return git(
                root,
                "-c",
                rewrite,
                "-c",
                "protocol.allow=never",
                "-c",
                "protocol.file.allow=always",
                *args,
                **kwargs,
            )
        return git(root, *args, **kwargs)

    def hw(self, *args):
        return cli.execute(cli.parser().parse_args(["-C", str(self.home), *args]))

    def test_preview_setup_and_offline_reuse(self):
        with patch.object(workspaces, "git", side_effect=AssertionError):
            preview = self.hw("setup", "--dry-run")
        self.assertEqual(preview["workspace"], str(self.default))
        self.assertFalse(self.default.parent.exists())
        self.assertFalse(self.file.exists())
        result = self.hw("setup")
        self.assertEqual(result["action"], "cloned and remembered")
        self.assertEqual(self.file.read_text(encoding="utf-8").strip(), str(self.default))
        self.assertEqual(self.hw("part", "status")["workspace"], str(self.default))
        git(self.default, "switch", "-c", "unfinished")
        draft = self.default / "notes"
        draft.write_text("draft")
        git(self.default, "add", "notes")
        self.remote.rename(self.home / "disconnected")
        self.assertEqual(self.hw("setup")["action"], "remembered existing clone")
        self.assertEqual(git(self.default, "branch", "--show-current"), "unfinished")
        self.assertEqual(git(self.default, "diff", "--cached", "--name-only"), "notes")
        self.assertEqual(draft.read_text(), "draft")

    def test_switch_default_and_explicit_overrides(self):
        self.hw("setup")
        other = self.home / "second"
        self.hw("setup", str(other))
        self.assertEqual(workspaces.select(self.home), other)
        self.assertEqual(workspaces.select(self.default / "schemas"), self.default)
        with patch.dict(os.environ, {"HW_ECAD_LIBRARY": str(self.default)}):
            self.assertEqual(workspaces.select(self.home), self.default)
            self.assertEqual(workspaces.select(self.home, other), other)
            with self.assertRaisesRegex(HardwareError, "Unset"):
                self.hw("setup", str(other))
        other.rename(self.home / "moved")
        with self.assertRaisesRegex(HardwareError, "moved"):
            self.hw("part", "status")
        with self.assertRaisesRegex(HardwareError, "confirm cloning"):
            self.hw("setup")
        self.assertFalse(other.exists())

    def test_unrelated_or_shallow_repositories_never_replace_default(self):
        self.hw("setup")
        other = self.home / "shallow"
        git(self.home, "clone", "--depth=1", self.remote.as_uri(), str(other))
        git(other, "remote", "set-url", "origin", workspaces.REMOTE)
        with self.assertRaisesRegex(HardwareError, "unshallow"):
            self.hw("setup", str(other))
        for path in (self.home, self.remote, self.remote / "nested"):
            with self.assertRaises(HardwareError):
                self.hw("setup", str(path))
        self.assertEqual(workspaces.saved(), self.default)
        self.assertFalse((self.remote / "nested").exists())
        with (
            patch.object(review, "VERIFIER", "0" * 40),
            self.assertRaisesRegex(HardwareError, "validator"),
        ):
            self.hw("setup")

    def test_fails_without_saving_on_clone_error(self):
        with (
            patch.object(workspaces, "git", side_effect=HardwareError("offline")),
            self.assertRaisesRegex(HardwareError, "offline"),
        ):
            self.hw("setup")
        self.assertFalse(self.file.exists())
        self.assertFalse(self.default.exists())

    def test_diagnostics_and_submodule_fallback_are_optional(self):
        with patch.object(cli.tools, "doctor", return_value={"ok": True}):
            result = self.hw("doctor")
        self.assertTrue(result["ok"])
        self.assertIn("hw setup", result["workspace"])
        self.assertEqual(workspaces.select(self.home, fallback=self.remote), self.remote)
        with self.assertRaisesRegex(HardwareError, "hw setup"):
            self.hw("part", "status")

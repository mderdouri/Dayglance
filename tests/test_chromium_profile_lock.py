import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import recover_chromium_profile_lock as recovery


class ChromiumProfileLockTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.profile = self.root / "profile"
        self.profile.mkdir()
        self.proc = self.root / "proc"
        self.proc.mkdir()

    def tearDown(self):
        self.temp_dir.cleanup()

    def add_stale_links(self, target="old-host-1234"):
        for name in recovery.SINGLETON_LINK_NAMES:
            (self.profile / name).symlink_to(target)

    def add_chromium(self, pid, profile, *, relative=False):
        process = self.proc / str(pid)
        process.mkdir()
        (process / "comm").write_text("chromium\n", encoding="utf-8")
        if relative:
            (process / "cwd").symlink_to(self.root)
            profile_argument = os.path.relpath(profile, self.root)
        else:
            profile_argument = str(profile)
        arguments = ["chromium", f"--user-data-dir={profile_argument}"]
        (process / "cmdline").write_bytes(b"\0".join(os.fsencode(arg) for arg in arguments) + b"\0")

    def recover(self):
        return recovery.recover_stale_lock(
            self.profile,
            proc_root=self.proc,
            filesystem_type="ext4",
            current_uid=os.geteuid(),
        )

    def test_stale_symlinks_are_removed_without_touching_other_profile_files(self):
        self.add_stale_links()
        state = self.profile / "Preferences"
        state.write_text("preserve me", encoding="utf-8")

        self.assertTrue(self.recover())
        self.assertFalse(any(os.path.lexists(self.profile / name) for name in recovery.SINGLETON_LINK_NAMES))
        self.assertEqual(state.read_text(encoding="utf-8"), "preserve me")

    def test_matching_chromium_process_preserves_all_links(self):
        self.add_stale_links()
        self.add_chromium(2222, self.profile)

        with self.assertRaisesRegex(recovery.RecoveryRefused, "may still be using"):
            self.recover()
        self.assertTrue(all(os.path.islink(self.profile / name) for name in recovery.SINGLETON_LINK_NAMES))

    def test_relative_browser_profile_is_resolved_from_process_working_directory(self):
        self.add_stale_links()
        self.add_chromium(2222, self.profile, relative=True)

        with self.assertRaisesRegex(recovery.RecoveryRefused, "may still be using"):
            self.recover()

    def test_chromium_on_another_profile_does_not_block_cleanup(self):
        self.add_stale_links()
        self.add_chromium(2222, self.root / "other-profile")

        self.assertTrue(self.recover())

    def test_network_filesystem_refuses_cleanup(self):
        self.add_stale_links()

        with self.assertRaisesRegex(recovery.RecoveryRefused, "not on the trusted local-filesystem allowlist"):
            recovery.recover_stale_lock(
                self.profile,
                proc_root=self.proc,
                filesystem_type="nfs4",
                current_uid=os.geteuid(),
            )
        self.assertTrue(all(os.path.islink(self.profile / name) for name in recovery.SINGLETON_LINK_NAMES))

    def test_malformed_lock_and_non_symlink_are_preserved(self):
        (self.profile / "SingletonLock").symlink_to("malformed")
        with self.assertRaisesRegex(recovery.RecoveryRefused, "unrecognized owner"):
            self.recover()
        (self.profile / "SingletonLock").unlink()
        (self.profile / "SingletonLock").write_text("not a symlink", encoding="utf-8")
        with self.assertRaisesRegex(recovery.RecoveryRefused, "is not a symlink"):
            self.recover()
        self.assertEqual((self.profile / "SingletonLock").read_text(encoding="utf-8"), "not a symlink")

    def test_missing_lock_skips_filesystem_and_process_checks(self):
        with patch.object(recovery, "_filesystem_type", side_effect=AssertionError("unexpected filesystem probe")):
            self.assertFalse(recovery.recover_stale_lock(self.profile, proc_root=self.proc, current_uid=os.geteuid()))

    def test_missing_profile_is_safe_for_first_service_start(self):
        with patch.object(recovery, "_filesystem_type", side_effect=AssertionError("unexpected filesystem probe")):
            self.assertFalse(
                recovery.recover_stale_lock(self.root / "not-created-yet", proc_root=self.proc, current_uid=os.geteuid())
            )

    def test_service_default_uses_xdg_data_home(self):
        data_home = self.root / "xdg-data"
        expected = data_home / "dayglance" / "chromium-profile"
        with patch.dict(os.environ, {"HOME": str(self.root), "XDG_DATA_HOME": str(data_home)}):
            self.assertEqual(recovery._default_profile_path(), expected)

    def test_service_default_refuses_relative_xdg_data_home(self):
        with patch.dict(os.environ, {"HOME": str(self.root), "XDG_DATA_HOME": "relative"}):
            with self.assertRaisesRegex(recovery.RecoveryRefused, "XDG_DATA_HOME is not absolute"):
                recovery._default_profile_path()

    def test_service_prestart_succeeds_when_default_profile_is_not_created_yet(self):
        with patch.dict(os.environ, {"HOME": str(self.root)}, clear=True):
            self.assertEqual(recovery.main([]), 0)


if __name__ == "__main__":
    unittest.main()

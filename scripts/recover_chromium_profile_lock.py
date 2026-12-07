#!/usr/bin/env python3
"""Safely remove stale Chromium singleton symlinks before Dayglance launches."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path


LOCAL_FILESYSTEM_TYPES = frozenset(
    {"btrfs", "ext2", "ext3", "ext4", "f2fs", "jfs", "reiserfs", "tmpfs", "xfs", "zfs"}
)
CHROMIUM_PROCESS_NAMES = frozenset({"chromium", "chromium-browser", "chrome", "google-chrome", "google-chrome-stable"})
SINGLETON_LINK_NAMES = ("SingletonCookie", "SingletonSocket", "SingletonLock")
LOCK_OWNER_RE = re.compile(r".+-([1-9][0-9]*)\Z")


class RecoveryRefused(RuntimeError):
    """Raised when stale-lock removal cannot be proven safe."""


def _profile_path(value: str | os.PathLike[str]) -> Path:
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RecoveryRefused("cannot resolve the Chromium profile directory") from exc
    if not path.is_dir():
        raise RecoveryRefused("the Chromium profile path is not a directory")
    return path


def _default_profile_path() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME")
    if data_home:
        if not os.path.isabs(data_home):
            raise RecoveryRefused("XDG_DATA_HOME is not absolute; singleton links were left untouched")
    else:
        home = os.environ.get("HOME")
        if not home or not os.path.isabs(home):
            raise RecoveryRefused("cannot determine the home directory; singleton links were left untouched")
        data_home = os.path.join(home, ".local", "share")
    return Path(data_home) / "dayglance" / "chromium-profile"


def _filesystem_type(profile_dir: Path) -> str:
    findmnt = shutil.which("findmnt")
    if not findmnt:
        raise RecoveryRefused("findmnt is unavailable; refusing to inspect singleton links")
    try:
        result = subprocess.run(
            [findmnt, "--noheadings", "--output", "FSTYPE", "--target", str(profile_dir)],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RecoveryRefused("could not verify the profile filesystem; singleton links were left untouched") from exc
    filesystems = result.stdout.split()
    if result.returncode != 0 or len(filesystems) != 1:
        raise RecoveryRefused("could not identify the profile filesystem; singleton links were left untouched")
    filesystem = filesystems[0].lower()
    if filesystem not in LOCAL_FILESYSTEM_TYPES:
        raise RecoveryRefused(
            f"profile filesystem '{filesystem}' is not on the trusted local-filesystem allowlist; "
            "singleton links were left untouched"
        )
    return filesystem


def _read_text(path: Path, description: str) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise RecoveryRefused(f"cannot inspect a Chromium process {description}; singleton links were left untouched") from exc


def _process_environment(proc_dir: Path) -> dict[str, str]:
    try:
        raw = (proc_dir / "environ").read_bytes().split(b"\0")
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise RecoveryRefused(
            f"cannot inspect Chromium PID {proc_dir.name}'s profile environment; singleton links were left untouched"
        ) from exc
    environment: dict[str, str] = {}
    for entry in raw:
        key, separator, value = entry.partition(b"=")
        if separator and key in (b"HOME", b"XDG_CONFIG_HOME"):
            environment[key.decode("ascii")] = os.fsdecode(value)
    return environment


def _user_data_dir(arguments: list[str], process_name: str, proc_dir: Path) -> Path:
    explicit: list[str] = []
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == "--user-data-dir":
            if index + 1 >= len(arguments) or not arguments[index + 1] or arguments[index + 1].startswith("--"):
                raise RecoveryRefused(
                    f"Chromium PID {proc_dir.name} has an ambiguous profile argument; singleton links were left untouched"
                )
            explicit.append(arguments[index + 1])
            index += 2
            continue
        if argument.startswith("--user-data-dir="):
            value = argument.split("=", 1)[1]
            if not value:
                raise RecoveryRefused(
                    f"Chromium PID {proc_dir.name} has an empty profile argument; singleton links were left untouched"
                )
            explicit.append(value)
        index += 1

    if explicit:
        resolved_paths: set[str] = set()
        for value in explicit:
            if not os.path.isabs(value):
                try:
                    process_cwd = os.readlink(proc_dir / "cwd")
                except OSError as exc:
                    raise RecoveryRefused(
                        f"cannot resolve Chromium PID {proc_dir.name}'s relative profile path; singleton links were left untouched"
                    ) from exc
                value = os.path.join(process_cwd, value)
            resolved_paths.add(os.path.realpath(value, strict=False))
        resolved = resolved_paths
        if len(resolved) != 1:
            raise RecoveryRefused(
                f"Chromium PID {proc_dir.name} has conflicting profile arguments; singleton links were left untouched"
            )
        return Path(next(iter(resolved)))

    environment = _process_environment(proc_dir)
    home = environment.get("HOME")
    if not home or not os.path.isabs(home):
        raise RecoveryRefused(
            f"cannot determine Chromium PID {proc_dir.name}'s default profile; singleton links were left untouched"
        )
    config_home = environment.get("XDG_CONFIG_HOME")
    if config_home:
        if not os.path.isabs(config_home):
            raise RecoveryRefused(
                f"Chromium PID {proc_dir.name} has an invalid XDG_CONFIG_HOME; singleton links were left untouched"
            )
    else:
        config_home = os.path.join(home, ".config")
    if process_name in ("google-chrome", "google-chrome-stable"):
        product_dir = "google-chrome"
    elif process_name == "chrome":
        raise RecoveryRefused(
            f"Chromium PID {proc_dir.name} has an ambiguous browser identity; singleton links were left untouched"
        )
    else:
        product_dir = "chromium"
    return Path(os.path.realpath(os.path.join(config_home, product_dir)))


def _matching_chromium_pid(proc_root: Path, profile_dir: Path) -> int | None:
    try:
        entries = list(proc_root.iterdir())
    except OSError as exc:
        raise RecoveryRefused("cannot inspect running processes; singleton links were left untouched") from exc

    for proc_dir in entries:
        if not proc_dir.name.isdigit():
            continue
        try:
            process_name = _read_text(proc_dir / "comm", "name").lower()
        except FileNotFoundError:
            continue
        except RecoveryRefused:
            if proc_dir.exists():
                raise
            continue
        is_chromium = process_name in CHROMIUM_PROCESS_NAMES or process_name.startswith(("chromium-", "google-chrome"))
        if not is_chromium:
            continue
        try:
            command_line = (proc_dir / "cmdline").read_bytes()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RecoveryRefused(
                f"cannot inspect Chromium PID {proc_dir.name}; singleton links were left untouched"
            ) from exc
        if not command_line:
            raise RecoveryRefused(
                f"Chromium PID {proc_dir.name} has no readable command line; singleton links were left untouched"
            )
        arguments = [os.fsdecode(argument) for argument in command_line.split(b"\0") if argument]
        process_profile = _user_data_dir(arguments, process_name, proc_dir)
        if process_profile == profile_dir:
            return int(proc_dir.name)
    return None


def _link_snapshot(profile_dir: Path) -> dict[str, str | None]:
    snapshot: dict[str, str | None] = {}
    for name in SINGLETON_LINK_NAMES:
        path = profile_dir / name
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            snapshot[name] = None
            continue
        except OSError as exc:
            raise RecoveryRefused(f"cannot inspect {name}; singleton links were left untouched") from exc
        if not stat.S_ISLNK(mode):
            raise RecoveryRefused(f"{name} is not a symlink; singleton links were left untouched")
        try:
            snapshot[name] = os.readlink(path)
        except OSError as exc:
            raise RecoveryRefused(f"cannot read {name}; singleton links were left untouched") from exc
    return snapshot


def recover_stale_lock(
    profile_value: str | os.PathLike[str],
    *,
    proc_root: str | os.PathLike[str] = "/proc",
    filesystem_type: str | None = None,
    current_uid: int | None = None,
) -> bool:
    """Remove stale Chromium singleton symlinks. Return True if links were removed."""
    profile_candidate = Path(profile_value).expanduser()
    if not os.path.lexists(profile_candidate):
        return False
    profile_dir = _profile_path(profile_candidate)
    lock_path = profile_dir / "SingletonLock"
    if not os.path.lexists(lock_path):
        return False

    filesystem = filesystem_type or _filesystem_type(profile_dir)
    if filesystem.lower() not in LOCAL_FILESYSTEM_TYPES:
        raise RecoveryRefused(
            f"profile filesystem '{filesystem}' is not on the trusted local-filesystem allowlist; "
            "singleton links were left untouched"
        )

    owner_uid = os.geteuid() if current_uid is None else current_uid
    profile_stat = profile_dir.stat()
    if profile_stat.st_uid != owner_uid:
        raise RecoveryRefused("the Chromium profile is owned by another user; singleton links were left untouched")
    if profile_stat.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise RecoveryRefused("the Chromium profile is group- or world-writable; singleton links were left untouched")

    original_links = _link_snapshot(profile_dir)
    lock_target = original_links["SingletonLock"]
    if lock_target is None:
        return False
    owner_match = LOCK_OWNER_RE.fullmatch(lock_target)
    if not owner_match:
        raise RecoveryRefused("SingletonLock has an unrecognized owner; singleton links were left untouched")
    owner_pid = int(owner_match.group(1))

    proc_path = Path(proc_root)
    matching_pid = _matching_chromium_pid(proc_path, profile_dir)
    if matching_pid is not None:
        raise RecoveryRefused(
            f"Chromium PID {matching_pid} may still be using the profile; singleton links were left untouched"
        )

    # Recheck the process list and links immediately before unlinking to reduce races with another launcher.
    matching_pid = _matching_chromium_pid(proc_path, profile_dir)
    if matching_pid is not None:
        raise RecoveryRefused(
            f"Chromium PID {matching_pid} may still be using the profile; singleton links were left untouched"
        )
    if _link_snapshot(profile_dir) != original_links:
        raise RecoveryRefused("singleton links changed during recovery; no links were removed")

    removed: list[str] = []
    try:
        for name in ("SingletonCookie", "SingletonSocket", "SingletonLock"):
            if original_links[name] is not None:
                os.unlink(profile_dir / name)
                removed.append(name)
    except OSError as exc:
        raise RecoveryRefused(
            "could not remove the complete stale singleton-link set; Chromium was not launched"
        ) from exc

    print(f"Dayglance: cleared stale Chromium singleton symlinks for recorded PID {owner_pid}.", file=sys.stderr)
    return bool(removed)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) > 1:
        print("Usage: recover_chromium_profile_lock.py [PROFILE_DIR]", file=sys.stderr)
        return 2
    try:
        profile_dir = arguments[0] if arguments else _default_profile_path()
        recover_stale_lock(profile_dir)
    except RecoveryRefused as exc:
        print(f"Dayglance: refusing stale Chromium lock recovery: {exc}.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

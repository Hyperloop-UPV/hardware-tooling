"""Discover local tools without changing the environment or contacting GitHub."""

import os
import re
import shutil
import subprocess
from pathlib import Path


class HardwareError(Exception):
    """An actionable failure that can be presented directly to the user."""


def run(
    *args: str, cwd: Path | None = None, timeout: int = 30, env: dict[str, str] | None = None
) -> str:
    try:
        completed = subprocess.run(
            args,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env={**os.environ, **(env or {}), "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired as exc:
        raise HardwareError(f"{args[0]} timed out after {timeout}s") from exc
    except OSError as exc:
        raise HardwareError(f"Cannot run {args[0]}: {exc}") from exc
    if completed.returncode:
        reason = completed.stderr.strip() or completed.stdout.strip()
        raise HardwareError(f"{args[0]} exited {completed.returncode}: {reason}")
    return completed.stdout.rstrip("\r\n")


def git(root: Path, *args: str, timeout: int = 30) -> str:
    return run("git", *args, cwd=root, timeout=timeout)


def kicad_path() -> str:
    override = os.environ.get("HW_KICAD_CLI")
    if override:
        return str(Path(override).expanduser().resolve())
    found = shutil.which("kicad-cli")
    if found:
        return found
    if os.name == "nt":
        for key in ("ProgramW6432", "ProgramFiles"):
            if prefix := os.environ.get(key):
                candidate = Path(prefix) / "KiCad/10.0/bin/kicad-cli.exe"
                if candidate.is_file():
                    return str(candidate)
    raise HardwareError("Install KiCad 10 or set HW_KICAD_CLI to its kicad-cli executable.")


def kicad() -> tuple[str, str]:
    path = kicad_path()
    version = run(path, "version", timeout=15).strip()
    if not re.match(r"^10\.\d+\.\d+\b", version):
        raise HardwareError(f"Expected KiCad 10, found {version!r} at {path}. Set HW_KICAD_CLI.")
    return path, version


ASSET_DIRS = {
    "symbols": ("KICAD10_SYMBOL_DIR", "*.kicad_sym"),
    "footprints": ("KICAD10_FOOTPRINT_DIR", "*.pretty"),
    "3dmodels": ("KICAD10_3DMODEL_DIR", "*.3dshapes"),
}


def asset_dir(kind: str) -> Path:
    variable, pattern = ASSET_DIRS[kind]
    if override := os.environ.get(variable):
        candidates = [Path(override).expanduser()]
    else:
        candidates = []
        try:
            prefix = Path(kicad_path()).resolve().parent.parent
            candidates.append(prefix / "share/kicad" / kind)
        except HardwareError:
            pass
        if os.name != "nt":
            candidates.extend(
                Path(base) / kind for base in ("/usr/local/share/kicad", "/usr/share/kicad")
            )
    for path in candidates:
        if path.is_dir() and any(
            item.is_file() if kind == "symbols" else item.is_dir() for item in path.glob(pattern)
        ):
            return path.resolve()
    raise HardwareError(f"Install KiCad 10 {kind} or set {variable} to their directory.")


def doctor() -> dict:
    ok = True
    checks = {}
    for tool in ("git", "kicad-cli", "gh", "ngspice"):
        try:
            if tool == "kicad-cli":
                path, version = kicad()
            else:
                path = shutil.which(tool)
                if not path:
                    raise HardwareError(f"{tool} missing from PATH")
                lines = run(path, "--version", timeout=10).splitlines()
                version = next((s.strip("* ") for s in lines if tool in s.lower()), "")
                if not version:
                    raise HardwareError(f"Cannot identify version of {path}")
            checks[tool] = f"{version} ({path})"
        except HardwareError as exc:
            optional = tool in ("gh", "ngspice")
            if not optional:
                ok = False
            checks[tool] = f"{'optional' if optional else 'error'}: {exc}"
    for kind in ASSET_DIRS:
        try:
            checks[kind] = str(asset_dir(kind))
        except HardwareError as exc:
            checks[kind] = f"optional: {exc}"
    return {"ok": ok, **checks}

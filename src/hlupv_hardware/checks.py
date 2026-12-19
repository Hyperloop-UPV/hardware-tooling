"""Run KiCad on the saved working files, including uncommitted design changes."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import board, library
from .tools import HardwareError, kicad, run


def summarize(report: Path, kind: str) -> dict:
    try:
        data = json.loads(report.read_bytes())
        if kind == "erc":
            findings = [v for sheet in data["sheets"] for v in sheet["violations"]]
        else:
            findings = data["violations"] + data["unconnected_items"] + data["schematic_parity"]
        counts = {"error": 0, "warning": 0}
        descriptions = []
        for finding in findings:
            if not finding.get("excluded"):
                counts[finding["severity"]] += 1
                if len(descriptions) < 5:
                    descriptions.append(f"{finding['severity']}: {finding['description']}")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise HardwareError(f"Unexpected KiCad {kind.upper()} report: {exc}") from exc
    return {**counts, "first_findings": descriptions}


def check(root: Path) -> dict:
    project, _ = board.project(root)
    dependency = library.status(root)
    if dependency["state"] == "uninitialized":
        raise HardwareError("Run `hw library sync` before checking the board.")
    cli, version = kicad()
    build = root / "build"
    if build.is_symlink():
        raise HardwareError("Expected a local build/ directory.")
    build.mkdir(exist_ok=True)
    results = {}
    with TemporaryDirectory(dir=build) as temp:
        for editor, kind, suffix, options in (
            ("sch", "erc", ".kicad_sch", []),
            ("pcb", "drc", ".kicad_pcb", ["--refill-zones", "--schematic-parity"]),
        ):
            report = Path(temp) / f"{kind}.json"
            run(
                cli,
                editor,
                kind,
                *options,
                "--format",
                "json",
                "-o",
                str(report),
                str(project.with_suffix(suffix)),
                cwd=root,
                timeout=300,
            )
            results[kind] = {**summarize(report, kind), "report": f"build/{report.name}"}
        for report in Path(temp).glob("*.json"):
            report.replace(build / report.name)
    return {
        "ok": all(r["error"] == 0 for r in results.values()),
        "kicad": version,
        **results,
        "library": dependency,
        "parts": "Approval checked separately by GitHub Verified parts",
    }

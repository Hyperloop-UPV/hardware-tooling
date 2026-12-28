"""Run KiCad on the saved working files, including uncommitted design changes."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import board, library
from .tools import HardwareError, kicad, run


def summarize(report: Path, kind: str, *, locations=False) -> dict:
    try:
        data = json.loads(report.read_bytes())
        if kind == "erc":
            findings = [v for sheet in data["sheets"] for v in sheet["violations"]]
        else:
            findings = data["violations"] + data["unconnected_items"] + data["schematic_parity"]
        counts = {"error": 0, "warning": 0, "excluded": 0}
        descriptions = []
        for finding in findings:
            if finding.get("excluded") or finding["severity"] == "exclusion":
                counts["excluded"] += 1
            else:
                if finding["severity"] not in ("error", "warning"):
                    raise ValueError(f"Unknown severity: {finding['severity']}")
                counts[finding["severity"]] += 1
                if len(descriptions) < 5:
                    message = f"{finding['severity']}: {finding['description']}"
                    if locations:
                        for item in finding.get("items", []):
                            if pos := item.get("pos"):
                                message += f" ({pos['x']}, {pos['y']} {data['coordinate_units']})"
                    descriptions.append(message)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise HardwareError(f"Unexpected KiCad {kind.upper()} report: {exc}") from exc
    return {**counts, "first_findings": descriptions}


def check(root: Path, *, output: Path | None = None) -> dict:
    project, _ = board.project(root)
    dependency = library.status(root)
    if dependency["state"] == "uninitialized":
        raise HardwareError("Run `hw library sync` before checking the board.")
    cli, version = kicad()
    build = board.output_directory(root, output)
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
                "--severity-all",
                "--format",
                "json",
                "-o",
                str(report),
                str(project.with_suffix(suffix)),
                cwd=root,
                timeout=300,
            )
            results[kind] = {
                **summarize(report, kind),
                "report": report.name if output else f"build/{report.name}",
            }
        for name in ("erc.json", "drc.json"):
            (Path(temp) / name).replace(build / name)
    ok = all(r["error"] == 0 for r in results.values())
    if (root / "manufacturing").exists():
        from . import profile_ops

        profile = profile_ops.saved_status(root)
        if profile:
            results["manufacturing"] = profile
            ok = ok and profile.get("native_ok", profile["ok"])
    return {
        "ok": ok,
        "kicad": version,
        **results,
        "library": dependency,
        "parts": {
            "provisional_drafts": dependency["drafts"],
            "approval": "checked separately by GitHub Verified parts",
        },
    }

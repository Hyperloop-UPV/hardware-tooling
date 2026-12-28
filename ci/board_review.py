"""GitHub Actions adapter. The board checkout supplies design data only."""

import json
import os
import sys
from pathlib import Path

from hlupv_hardware import board, checks, exports, library
from hlupv_hardware.tools import HardwareError, git


def committed_pin(root, sha):
    if git(root, "rev-parse", "HEAD") != sha:
        raise HardwareError("The board checkout differs from the event commit.")
    board.project(root)
    return library.pin(root)


def expected_outline(repository, project, data, result, report):
    """Only the upstream unassigned template intentionally has no Edge.Cuts."""
    if not (
        repository.lower() == "hyperloop-upv/board-template"
        and project.stem == "Board"
        and data["text_variables"].get("DESIGN_ID") == "UNASSIGNED"
        and result["drc"]["error"] == 1
    ):
        return False
    violations = json.loads(report.read_bytes())["violations"]
    return any(
        v.get("type") == "invalid_outline"
        and v.get("severity") == "error"
        and not v.get("excluded")
        and "no edges found on Edge.Cuts" in v["description"]
        for v in violations
    )


def review(root, output, repository, sha, tooling_sha, *, allow_drafts=False):
    pin = committed_pin(root, sha)
    dependency = library.status(root)
    if dependency["state"] != "matched" or dependency["dirty"] or dependency["staged_change"]:
        raise HardwareError("Expected the clean shared library at the committed pin.")
    provisional = dependency.get("drafts", [])
    if provisional and not allow_drafts:
        raise HardwareError("Strict review cannot contain unresolved board-local drafts.")
    if not allow_drafts:
        for path in (root / "design/drafts").rglob("*"):
            if path.is_symlink() or (path.is_file() and (path.name != ".gitkeep" or path.read_bytes().strip())):
                raise HardwareError(f"Strict review cannot contain draft assets: {path}")
    project, data = board.project(root)
    # A new directory outside the PR checkout prevents old or checked-in files being published.
    output.mkdir()
    result = checks.check(root, output=output)
    template = expected_outline(repository, project, data, result, output / "drc.json")
    passed = result["ok"] or (
        template and not result["erc"]["error"] and result.get("manufacturing", {}).get("ok", True)
    )
    drawings = exports.review_files(root, output=output)
    variants = {
        name: exports.review_files(root, output=output, variant=name)
        for name in exports.variant_names(data)
    }
    if git(root, "status", "--porcelain", "--untracked-files=all"):
        raise HardwareError("The board checkout changed during review.")
    record = {
        "ok": passed,
        "board_commit": sha,
        "tooling_commit": tooling_sha,
        "library_commit": pin,
        "provisional_drafts": provisional if allow_drafts else [],
        "template_missing_outline": template,
        "checks": result,
        "drawings": drawings,
        "variants": variants,
    }
    (output / "review.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def summary(record):
    result = record["checks"]
    lines = [
        "## KiCad board review",
        "",
        f"Board `{record['board_commit']}` · KiCad `{result['kicad']}`",
        "",
        "| Check | Errors | Warnings | Excluded |",
        "|---|---:|---:|---:|",
    ]
    for kind, label in (("erc", "ERC"), ("drc", "DRC and schematic parity")):
        counts = result[kind]
        lines.append(
            f"| {label} | {counts['error']} | {counts['warning']} | {counts['excluded']} |"
        )
    lines.append("")
    if record["template_missing_outline"]:
        lines.append("The upstream template intentionally has no outline. This error is expected.")
    profile = result.get("manufacturing")
    if profile and not profile.get("native_ok", profile["ok"]):
        lines.append("Manufacturing settings failed verification. See `review.json`.")
    elif profile and profile.get("qualification_pending"):
        lines.append("Native constraints checked. Supplier qualification is pending; staging is blocked.")
    elif not profile or "profile" not in profile:
        lines.append("No manufacturer selected. Supplier compatibility is unchecked.")
    else:
        lines.append("Saved manufacturing settings match. Review supplier obligations manually.")
    lines.extend(
        [
            "",
            f"PDFs, BOM and positions: base design and {len(record['variants'])} named variants.",
            (
                "Provisional draft parts are included; this is a WIP review."
                if record["provisional_drafts"]
                else "No provisional draft parts."
            ),
            "Download the review artifact for exports and detailed JSON reports.",
        ]
    )
    return "\n".join(lines) + "\n"


def main(action):
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    root = workspace / "board"
    sha = os.environ["GITHUB_SHA"]
    if action == "pin":
        pin = committed_pin(root, sha)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as file:
            print(f"pin={pin}", file=file)
        return 0
    if action != "run" or git(Path.cwd(), "rev-parse", "HEAD") != os.environ["TOOLING_SHA"]:
        raise HardwareError("Expected the reusable workflow's exact tooling commit.")
    record = review(
        root,
        workspace / "review",
        os.environ["GITHUB_REPOSITORY"],
        sha,
        os.environ["TOOLING_SHA"],
        allow_drafts=os.environ.get("ALLOW_DRAFTS", "").casefold() == "true",
    )
    text = summary(record)
    print(text)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as file:
        file.write(text)
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1]))
    except (HardwareError, OSError, ValueError) as exc:
        sys.exit(f"Board review failed: {exc}")

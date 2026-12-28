"""Command-line adapter. All engineering operations live in the core modules."""

import argparse
import json
import sys
from importlib.metadata import distribution, version
from pathlib import Path

from . import block, board, catalogue, checks, drafts, kicad_assets, library, review, tools, workspaces


def source_commit():
    """Report the installed Git origin, never the designer's current directory."""
    data = distribution("hlupv-hardware").read_text("direct_url.json")
    origin = json.loads(data) if data else {}
    if origin.get("vcs_info", {}).get("vcs") == "git":
        return origin["vcs_info"]["commit_id"]
    root = Path(__file__).resolve().parents[2]
    if origin.get("dir_info", {}).get("editable") and (root / ".git").exists():
        return tools.git(root, "rev-parse", "HEAD") + (
            "+dirty" if tools.git(root, "status", "--porcelain") else ""
        )
    return "unavailable"


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="hw", description="Hyperloop UPV hardware tools")
    cli.add_argument("--version", action="version", version=version("hlupv-hardware"))
    cli.add_argument(
        "-C",
        dest="directory",
        type=Path,
        default=Path.cwd(),
        help="run in this checkout (default: current directory)",
    )
    cli.add_argument("--json", action="store_true", help="print machine-readable results")
    cli.add_argument("--workspace", type=Path, help="override HW_ECAD_LIBRARY or the saved clone")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="check installed tools without network access")
    setup = commands.add_parser("setup", help="clone or reuse ecad-library for component authoring")
    setup.add_argument("path", nargs="?", type=Path, help="new directory or full clone to remember")
    setup.add_argument("--dry-run", action="store_true", help="preview without cloning or saving")
    commands.add_parser("check", help="run ERC, DRC and schematic–PCB parity on saved files")
    blocks = commands.add_parser("block", help="develop reusable KiCad design blocks")
    block_actions = blocks.add_subparsers(dest="action", required=True)
    init_block = block_actions.add_parser(
        "init", help="create a disposable block workbench with draft-part support"
    )
    init_block.add_argument("path", type=Path, help="new workbench directory")
    block_pin = init_block.add_mutually_exclusive_group(required=True)
    block_pin.add_argument(
        "--library-tag", help="attested released ECAD pin, e.g. v1.2.3"
    )
    block_pin.add_argument(
        "--preview-commit", help="explicit full ECAD commit SHA; marks the workbench provisional"
    )
    init_block.add_argument("--dry-run", action="store_true")
    export = commands.add_parser("export", help="write KiCad PDFs, BOM and positions to build/")
    export.add_argument("--variant", help="named KiCad variant (default: base design)")
    commands.add_parser("package", help="preview bare-board Gerbers and all assembly variants")
    profiles = commands.add_parser("profile", help="manage PCB manufacturing settings")
    actions = profiles.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="show bundled manufacturer IDs")
    actions.add_parser("template", help="write a synthetic manufacturer example").add_argument(
        "file", type=Path
    )
    actions.add_parser("validate", help="validate a board or supplier input").add_argument(
        "file", type=Path
    )
    init = actions.add_parser("init", help="save board defaults for the current layer count")
    init.add_argument("--from", type=Path, dest="overrides", help="partial board JSON overrides")
    init.add_argument("--dry-run", action="store_true")
    adopt = actions.add_parser("adopt", help="copy supported native KiCad constraints into board.json")
    adopt.add_argument("--dry-run", action="store_true")
    adopt.add_argument("--replace-settings", action="store_true")
    compare = actions.add_parser("compare", help="compare proposed profiles to the saved design")
    compare.add_argument("files", nargs="+", type=Path, help="bundled IDs or JSON files")
    compare.add_argument("--drc", action="store_true", help="run KiCad on disposable copies")
    apply = actions.add_parser("apply", help="preview with KiCad and adopt a profile")
    apply.add_argument("file", type=Path, nargs="?", help="ID or JSON file; omit for saved profile")
    apply.add_argument("--dry-run", action="store_true")
    apply.add_argument(
        "--replace-settings", action="store_true", help="replace reviewed local edits"
    )
    apply.add_argument("--allow-drc-errors", action="store_true", help="allow unfinished layout")
    actions.add_parser("check", help="verify saved profile inputs and managed KiCad settings")
    deselect = actions.add_parser("deselect", help="remove supplier selection without changing KiCad")
    deselect.add_argument("--dry-run", action="store_true")
    for kind in ("symbol", "footprint"):
        assets = commands.add_parser(kind, help=f"find installed KiCad {kind}s")
        find = assets.add_subparsers(dest="action", required=True).add_parser("search")
        find.add_argument("query", nargs="+", help="library or asset name, up to 50 results")
    boards = commands.add_parser("board", help="inspect or initialize a board")
    actions = boards.add_subparsers(dest="action", required=True)
    actions.add_parser("status", help="show project, Git and library state")
    init = actions.add_parser("init", help="initialize a fresh template and stage the rename")
    init.add_argument("design_id", help="assigned design ID, e.g. LCU-02")
    init.add_argument("--name", required=True, help="full board name")
    init.add_argument("--designer", help="drawing credit (defaults to the Git author)")
    init.add_argument("--dry-run", action="store_true", help="preview without changing files")
    libs = commands.add_parser("library", help="inspect or restore the shared library")
    actions = libs.add_subparsers(dest="action", required=True)
    actions.add_parser("status", help="compare the local checkout with the committed pin")
    sync = actions.add_parser("sync", help="restore the exact library version in HEAD")
    sync.add_argument("--dry-run", action="store_true", help="preview without fetching")
    for action, help_text in (
        ("add", "import draft assets as board-local snapshots"),
        ("refresh", "replace snapshots from the authoring workspace"),
        ("remove", "remove board-local draft snapshots"),
    ):
        edit = actions.add_parser(action, help=help_text)
        edit.add_argument("parts", nargs="+")
        edit.add_argument("--dry-run", action="store_true")
    update = actions.add_parser("update", help="stage an attested ECAD release pin")
    update.add_argument("tag", help="explicit release tag, e.g. v1.2.3")
    update.add_argument("--dry-run", action="store_true")
    parts = commands.add_parser("part", help="create and review components in ecad-library")
    actions = parts.add_subparsers(dest="action", required=True)
    search = actions.add_parser("search", help="search catalogue and drafts")
    search.add_argument("query", nargs="+")
    search.add_argument("--board", action="store_true", help="search the board pin and its local drafts")
    actions.add_parser("status", help="show local authoring drafts and snapshots")
    actions.add_parser("remote-status", help="query remote draft pull requests separately").add_argument(
        "parts", nargs="*", help="optionally scope to IDs, prefixes or MPNs"
    )
    actions.add_parser("retire", help="show a non-destructive part retirement advisory").add_argument(
        "parts", nargs="+"
    )
    compare = actions.add_parser("compare", help="compare two passive specifications")
    compare.add_argument("requirement")
    compare.add_argument("candidate")
    new = actions.add_parser(
        "new", help="prepare a draft; complete missing fields and CAD before use"
    )
    new.add_argument("kind", choices=("resistor", "capacitor", "other"), nargs="?", default="other")
    for option in (
        "value",
        "package",
        "tolerance",
        "voltage",
        "power",
        "dielectric",
        "description",
        "spec",
        "manufacturer",
        "mpn",
        "datasheet",
        "source",
        "license",
    ):
        new.add_argument("--" + option)
    new.add_argument(
        "--cad-provider",
        choices=("snapmagic", "samacsys", "ultralibrarian", "digikey", "mouser"),
        help=(
            "source preset for --cad-download; the exact download license must still "
            "be supplied with --license"
        ),
    )
    placement = new.add_mutually_exclusive_group()
    placement.add_argument("--footprint", help="shared name, Library:Name or path to .kicad_mod")
    placement.add_argument(
        "--no-footprint", action="store_true", help="schematic-only physical part"
    )
    new.add_argument("--footprint-name", help="new shared name for an imported footprint")
    new.add_argument(
        "--symbol",
        help="Library:Name or path to .kicad_sym (default for passives: Device:R or Device:C)",
    )
    new.add_argument("--symbol-name", help="select a symbol in a downloaded .kicad_sym")
    new.add_argument(
        "--cad-download",
        type=Path,
        help="import one-symbol/one-footprint ZIP or extracted provider download",
    )
    new.add_argument("--dry-run", action="store_true")
    new.add_argument(
        "--no-submit",
        action="store_true",
        help="keep the new part local instead of immediately trying a draft PR",
    )
    new.add_argument(
        "--instance-field",
        action="append",
        default=[],
        metavar="NAME",
        help="required schematic instance field for a generic template (repeatable)",
    )
    new.add_argument(
        "--template",
        action="store_true",
        help="create a reusable template; set its requirements on each schematic instance",
    )
    for action, help_text in (
        ("check", "validate each selection independently"),
        ("share", "push snapshots without creating pull requests"),
        ("submit", "push and open or update one pull request per part"),
        ("retry", "retry pushing a saved snapshot and opening/updating its PR"),
    ):
        op = actions.add_parser(action, help=help_text)
        op.add_argument(
            "parts", nargs="+", help="ID, unique prefix, or MPN; append @revision if needed"
        )
        if action != "check":
            op.add_argument("--dry-run", action="store_true")
            op.add_argument("-m", "--message", help="custom snapshot commit message")
            if action in {"submit", "retry"}:
                op.add_argument(
                    "--draft",
                    action="store_true",
                    help="create a GitHub draft PR (existing PRs are left unchanged)",
                )
    return cli


def part_command(args):
    if args.action == "search" and args.board:
        board_root = board.repository(args.directory)
        dependency = library.status(board_root)
        if dependency["state"] != "matched" or dependency["dirty"]:
            raise tools.HardwareError("Restore the clean committed library pin first.")
        query = " ".join(args.query)
        return {
            "pin": dependency["pin"],
            "library": catalogue.search(board_root / library.LIBRARY, query, context="pin"),
            "drafts": catalogue.search(board_root / "design/drafts", query, context="board draft"),
        }
    root = workspaces.select(args.directory, args.workspace)
    if args.action == "new":
        result = catalogue.new(root, args)
        if not args.dry_run and not args.no_submit:
            record = catalogue.resolve(list(catalogue.records(root, incomplete={})), result["part"])
            try:
                result["submission"] = review.submit(root, record, draft=True)
            except (tools.HardwareError, OSError) as exc:
                result["submission_error"] = str(exc)
                result["next_step"] = (
                    f"Complete the local draft, then run `hw part check {result['part']}` "
                    f"and `hw part submit {result['part']} --draft`."
                )
        return result
    if args.action == "search":
        return catalogue.search(root, " ".join(args.query))
    if args.action == "compare":
        return catalogue.compatibility(root, args.requirement, args.candidate)
    if args.action == "status":
        return review.status(root)
    if args.action == "remote-status":
        return review.remote_status(root, args.parts)
    incomplete = {}
    items = list(catalogue.records(root, incomplete=incomplete))
    chosen = [catalogue.resolve(items, q) for q in args.parts]
    results = {}
    ok = True
    for record in chosen:
        try:
            if args.action == "check":
                result = review.snapshot(root, record, dry_run=True)
            elif args.action == "retire":
                result = review.retirement_advisory(root, record)
            else:
                result = review.submit(
                    root,
                    record,
                    dry_run=args.dry_run,
                    message=args.message,
                    share_only=args.action == "share",
                    draft=getattr(args, "draft", False),
                )
        except (tools.HardwareError, OSError) as exc:
            ok = False
            result = {"error": str(exc)}
        results[catalogue.label(record)] = result
    return {"ok": ok, "parts": results, "incomplete": incomplete}


def profile_command(args):
    from . import manufacturing, profile_ops

    def path(name):
        return args.directory / name if name else None

    def candidate(name):
        if name is None or name.suffix == ".json" or name.parent != Path("."):
            return path(name)
        if str(name) not in manufacturing.catalogue():
            raise tools.HardwareError(
                f"Unknown profile {name}. Use `hw profile list` or a .json file."
            )
        return manufacturing.PROFILES / "manufacturers" / f"{name}.json"

    if args.action == "list":
        return {
            "profiles": {
                key: f"{p['manufacturer']} / {p['service']} ({p['construction']['layers']} layers)"
                for key, p in manufacturing.catalogue().items()
            }
        }
    if args.action == "template":
        with path(args.file).open("xb") as file:
            file.write((manufacturing.PROFILES / "example.json").read_bytes())
        return {"example": str(path(args.file)), "warning": "Synthetic values: never order."}
    if args.action == "validate":
        return profile_ops.validate(path(args.file))
    root = board.repository(args.directory)
    if args.action == "init":
        return profile_ops.init(root, path(args.overrides), dry_run=args.dry_run)
    if args.action == "adopt":
        return profile_ops.adopt(
            root, dry_run=args.dry_run, replace_settings=args.replace_settings
        )
    if args.action == "compare":
        results = {}
        for file in args.files:
            try:
                results[str(file)] = profile_ops.evaluate(
                    root, candidate(file), action="compare", drc=args.drc
                )
            except (tools.HardwareError, OSError, ValueError) as exc:
                results[str(file)] = {"ok": False, "error": str(exc)}
        return {"ok": all(r["ok"] for r in results.values()), "candidates": results}
    if args.action == "apply":
        return profile_ops.evaluate(
            root,
            candidate(args.file),
            action="apply",
            dry_run=args.dry_run,
            replace_settings=args.replace_settings,
            allow_drc_errors=args.allow_drc_errors,
        )
    if args.action == "deselect":
        return profile_ops.deselect(root, dry_run=args.dry_run)
    return profile_ops.evaluate(root)


def execute(args: argparse.Namespace) -> dict:
    if args.command == "profile":
        return profile_command(args)
    if args.command == "doctor":
        result = {"hw": version("hlupv-hardware"), "source_commit": source_commit(),
                  "verifier_commit": review.VERIFIER, **tools.doctor()}
        try:
            result["workspace"] = str(workspaces.select(args.directory, args.workspace))
        except (tools.HardwareError, OSError) as exc:
            result["workspace"] = f"optional: {exc}"
        return result
    if args.command == "setup":
        if args.workspace and args.path:
            raise tools.HardwareError("Use either `hw setup PATH` or `hw --workspace PATH setup`.")
        return workspaces.setup(args.directory, args.path or args.workspace, dry_run=args.dry_run)
    if args.command == "block":
        return block.initialize(
            args.directory,
            args.path,
            args.workspace,
            library_tag=args.library_tag,
            preview_commit=args.preview_commit,
            dry_run=args.dry_run,
        )
    if args.command in ("symbol", "footprint"):
        return kicad_assets.search(args.command + "s", " ".join(args.query))
    if args.command == "part":
        return part_command(args)
    root = board.repository(args.directory)
    if args.command == "check":
        return checks.check(root)
    if args.command == "export":
        from . import exports

        return exports.review_files(root, variant=args.variant)
    if args.command == "package":
        from . import fabrication

        return fabrication.preview_package(root)
    if args.command == "library":
        if args.action == "status":
            status = library.status(root)
            if status["state"] == "matched" and not status["dirty"]:
                status["promotion_review"] = drafts.promotion_diff(root)
            return status
        options = {"workspace": args.workspace, "dry_run": args.dry_run}
        if args.action == "sync":
            return library.sync(root, **options)
        if args.action == "update":
            return library.update(root, args.tag, dry_run=args.dry_run)
        return library.edit(
            root,
            args.parts,
            remove=args.action == "remove",
            refresh=args.action == "refresh",
            **options,
        )
    if args.action == "status":
        return board.status(root)
    return board.initialize(root, args.design_id, args.name, args.designer, dry_run=args.dry_run)


def display(values: dict, indent: str = "") -> None:
    for key, value in values.items():
        label = f"{indent}{key.replace('_', ' ')}:"
        if isinstance(value, dict):
            print(label if value else f"{label} none")
            display(value, indent + "  ")
        elif isinstance(value, list):
            if len(value) > 1 and sum(map(len, value)) > 80:
                print(label)
                for line in value:
                    print(f"{indent}  - {line}")
            else:
                print(label, ", ".join(value) or "none")
        else:
            print(label, value if value is not None else "—")


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        result = execute(args)
    except (tools.HardwareError, OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"hw: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        display(result)
    return 0 if result.get("ok", True) else 1

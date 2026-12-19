"""Command-line adapter. All engineering operations live in the core modules."""

import argparse
import json
import sys
from importlib.metadata import version
from pathlib import Path

from . import board, checks, library, tools


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="hw", description="Hyperloop UPV hardware tools")
    cli.add_argument("--version", action="version", version=version("hlupv-hardware"))
    cli.add_argument(
        "-C",
        dest="directory",
        type=Path,
        default=Path.cwd(),
        help="run in this board checkout (default: current directory)",
    )
    cli.add_argument("--json", action="store_true", help="print machine-readable results")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="check installed tools without network access")
    commands.add_parser("check", help="run ERC, DRC and schematic–PCB parity on saved files")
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
    return cli


def execute(args: argparse.Namespace) -> dict:
    if args.command == "doctor":
        return tools.doctor()
    root = board.repository(args.directory)
    if args.command == "check":
        return checks.check(root)
    if args.command == "library":
        if args.action == "status":
            return library.status(root)
        return library.sync(root, dry_run=args.dry_run)
    if args.action == "status":
        return board.status(root)
    return board.initialize(root, args.design_id, args.name, args.designer, dry_run=args.dry_run)


def display(values: dict, indent: str = "") -> None:
    for key, value in values.items():
        label = f"{indent}{key.replace('_', ' ')}:"
        if isinstance(value, dict):
            print(label)
            display(value, indent + "  ")
        elif isinstance(value, list):
            print(label, ", ".join(value) or "none")
        else:
            print(label, value if value is not None else "—")


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        result = execute(args)
    except (tools.HardwareError, OSError) as exc:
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

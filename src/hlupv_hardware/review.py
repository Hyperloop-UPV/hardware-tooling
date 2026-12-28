"""Isolate a single component from a mixed, possibly unfinished authoring tree."""

import json
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import sexpdata

from . import catalogue, kicad_assets
from .passives import Passive
from .tools import HardwareError, git, run

REPOSITORY = "Hyperloop-UPV/ecad-library"
# Independently reviewed verifier. Never import code from a working tree or a draft.
VERIFIER = "52cc7d64a86984483b120d8c6592ed7acc997831"


def is_canonical_remote(url):
    """Accept the canonical GitHub repository over HTTPS or common SSH URL forms."""
    if url.startswith("git@"):
        host, separator, path = url[4:].partition(":")
        if not separator or host.casefold() != "github.com":
            return False
    else:
        try:
            parsed = urlsplit(url)
            if parsed.scheme == "https":
                if parsed.hostname != "github.com" or parsed.username or parsed.password:
                    return False
            elif parsed.scheme == "ssh":
                if (
                    parsed.hostname != "github.com"
                    or parsed.username != "git"
                    or parsed.port not in (None, 22)
                    or parsed.password
                ):
                    return False
            else:
                return False
            if parsed.query or parsed.fragment:
                return False
            path = parsed.path
        except ValueError:
            return False
    return path.strip("/").removesuffix(".git").casefold() == REPOSITORY.casefold()


def blob(root, commit, path):
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise HardwareError(f"Expected a full Git commit: {commit}")
    try:
        return subprocess.check_output(
            ["git", "--no-replace-objects", "cat-file", "blob", f"{commit}:{path.as_posix()}"],
            cwd=root,
            stderr=subprocess.PIPE,
            timeout=30,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise HardwareError(
            f"Cannot read {path} at {commit} in {root}. Fetch the corresponding branch."
        ) from exc


def verifier(root, code, *args):
    """Run the same pinned validator as ECAD CI, including its own schema."""
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        for path in ("tools/library.py", "tools/approval.py", "schemas/part.schema.json"):
            target = folder / path
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(blob(root, VERIFIER, Path(path)))
        (folder / "tools/__init__.py").touch()
        return run(
            sys.executable,
            "-I",
            "-c",
            "import sys; sys.path.insert(0,sys.argv[1]); from pathlib import Path\n" + code,
            temp,
            *args,
            cwd=folder,
            timeout=300,
        )


def validate(root, candidate):
    verifier(
        root,
        "from tools.library import collect_library, check_frozen_files\n"
        "root = Path(sys.argv[2])\ncollect_library(root)\ncheck_frozen_files(root, 'HEAD')",
        str(candidate),
    )


def branch(record):
    return f"part/{record['part_id']}-r{record['revision']}"


def status(root):
    head = git(root, "rev-parse", "HEAD")
    current_branch = git(root, "branch", "--show-current") or None
    dirty = bool(git(root, "status", "--porcelain", "--untracked-files=all"))
    baseline = set(
        git(root, "ls-tree", "-r", "--name-only", "refs/heads/main", "--", "parts").splitlines()
    )
    snapshots = dict(
        line.split()
        for line in git(
            root, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads/part/"
        ).splitlines()
    )
    drafts = {}
    incomplete = {}
    for record in catalogue.records(root, incomplete=incomplete):
        paths = catalogue.paths(
            record["part_id"],
            record["revision"],
            record["footprint"],
            record.get("models", []),
        )
        if paths[0].as_posix() in baseline:
            continue
        if record.get("record_type") == "artifact" and record.get("symbol") is None:
            paths = (paths[0], *paths[2:])
        missing = [str(p) for p in paths if not catalogue.safe_path(root, p).is_file()]
        drafts[catalogue.label(record)] = {
            "description": record.get("description"),
            "snapshot": snapshots.get(branch(record)),
            "missing": missing,
        }
    return {
        "workspace": str(root),
        "branch": current_branch,
        "commit": head,
        "dirty": dirty,
        "drafts": drafts,
        "incomplete": incomplete,
    }


def remote_status(root, queries=()):
    """Query remote draft branches and PRs without changing local status."""
    origin = git(root, "remote", "get-url", "origin")
    if not is_canonical_remote(origin):
        raise HardwareError(f"Expected {REPOSITORY} as origin.")
    records = list(catalogue.records(root, incomplete={}))
    selected = (
        {branch(catalogue.resolve(records, query)) for query in queries}
        if queries
        else None
    )
    try:
        refs = git(root, "ls-remote", "--heads", "origin", "refs/heads/part/*")
        branches = [
            {"branch": line.split("\t", 1)[1].removeprefix("refs/heads/"),
             "commit": line.split("\t", 1)[0]}
            for line in refs.splitlines()
            if "\t" in line
            and (selected is None or line.split("\t", 1)[1].removeprefix("refs/heads/") in selected)
        ]
        raw = run(
            "gh",
            "pr",
            "list",
            "--repo",
            REPOSITORY,
            "--state",
            "all",
            "--limit",
            "1000",
            "--json",
            "number,title,url,state,isDraft,headRefName,headRefOid,updatedAt",
            cwd=root,
        )
        prs = json.loads(raw)
    except (HardwareError, ValueError) as error:
        raise HardwareError(
            "Remote status could not be queried; local `hw part status` is unchanged. "
            f"Check GitHub CLI authentication/connectivity and retry: {error}"
        ) from error
    relevant = [
        {
            "number": pr["number"],
            "title": pr["title"],
            "url": pr["url"],
            "state": pr["state"],
            "draft": pr["isDraft"],
            "branch": pr["headRefName"],
            "commit": pr["headRefOid"],
            "updated": pr["updatedAt"],
        }
        for pr in prs
        if pr["headRefName"].startswith("part/")
        and (selected is None or pr["headRefName"] in selected)
    ]
    return {
        "workspace": str(root),
        "source": "GitHub pull requests; local branches are shown by `hw part status`",
        "remote_branches": branches,
        "pull_requests": relevant,
    }


def retirement_advisory(root, record):
    origin = git(root, "remote", "get-url", "origin")
    if not is_canonical_remote(origin):
        raise HardwareError(f"Expected {REPOSITORY} as origin.")
    rel = catalogue.paths(
        record["part_id"],
        record["revision"],
        record["footprint"],
        record.get("models", []),
    )[0].as_posix()
    published = bool(git(root, "ls-tree", "refs/heads/main", "--", rel))
    ref = "refs/heads/" + branch(record)
    local = git(root, "for-each-ref", "--format=%(objectname)", ref) or None
    remote = git(root, "ls-remote", "--heads", "origin", ref).split()
    registry = catalogue.safe_path(root, Path("advisories.json"))
    notes = json.loads(registry.read_bytes()) if registry.is_file() else {}
    return {
        "part": catalogue.label(record),
        "advisory": notes.get(catalogue.label(record)),
        "published_on_main": published,
        "local_snapshot": local,
        "remote_snapshot": remote[0] if remote else None,
        "action": "advisory only; no branches, records or assets were changed",
        "guidance": (
            "Published identities and assets are immutable. If obsolete, document the "
            "replacement and retirement rationale; do not delete the released identity."
            if published
            else "Check open reviews and downstream boards before withdrawing this draft. "
            "This command does not close PRs or delete branches."
        ),
    }


def assets(root, record):
    result = {}
    paths = catalogue.paths(
        record["part_id"],
        record["revision"],
        record["footprint"],
        record.get("models", []),
    )
    if record.get("record_type") == "artifact" and record.get("symbol") is None:
        paths = (paths[0], *paths[2:])
    for path in paths:
        src = catalogue.safe_path(root, path)
        if not src.is_file():
            raise HardwareError(f"Finish {src} before creating a snapshot.")
        result[path] = src.read_bytes()
    spec = Passive.from_record(record)
    if spec:
        try:
            library = sexpdata.loads(result[paths[1]].decode("utf-8-sig"))
            item = next(x for x in library if isinstance(x, list) and str(x[0]) == "symbol")
            values = [
                x[2]
                for x in item
                if isinstance(x, list) and str(x[0]) == "property" and x[1] == "Value"
            ]
        except Exception as exc:
            raise HardwareError("Invalid passive symbol.") from exc
        if values != [spec.label]:
            raise HardwareError("Symbol Value must match the passive specification.")
    return result


def snapshot(root: Path, record, *, dry_run=False, message=None):
    """Build from main + selected files; never use the author's index, HEAD or other drafts."""
    files = assets(root, record)
    ref = "refs/heads/" + branch(record)
    base = git(root, "rev-parse", "--verify", "refs/heads/main")
    if (
        git(root, "branch", "-r", "--list", "origin/main")
        and git(root, "rev-parse", "refs/remotes/origin/main") != base
    ):
        raise HardwareError(
            "Local main differs from origin/main. Reconcile the authoring baseline first."
        )
    previous = git(root, "for-each-ref", "--format=%(objectname)", ref)
    if previous:
        if f"branch {ref}" in git(root, "worktree", "list", "--porcelain").splitlines():
            raise HardwareError(f"{ref} is checked out. Switch away before snapshotting.")
        # A correction can select a different land pattern. Check the previous
        # branch against its own record, so the former footprint can be dropped.
        record_path = next(iter(files))
        old = catalogue.read_record(blob(root, previous, record_path), record_path)
        allowed = catalogue.paths(
            old["part_id"],
            old["revision"],
            old["footprint"],
            old.get("models", []),
        )
        changed = git(
            root, "diff", "--name-only", "--no-renames", f"{base}...{previous}"
        ).splitlines()
        if set(changed) - {p.as_posix() for p in allowed}:
            raise HardwareError(f"{ref} has unrelated changes. Inspect the part branch.")
    with TemporaryDirectory() as temp:
        # Windows TEMP can use an 8.3 alias. Resolve the parent once so safe_path
        # still rejects links inside the worktree without rejecting the root.
        candidate = Path(temp).resolve() / "candidate"
        git(root, "worktree", "add", "--detach", str(candidate), base, timeout=120)
        try:
            for path, data in files.items():
                dst = catalogue.safe_path(candidate, path)
                if dst.exists():
                    existing_data = dst.read_bytes()
                    model_path = (
                        path.parent.is_relative_to(catalogue.FOOTPRINTS)
                        and path.suffix in {".step", ".stp", ".wrl"}
                    )
                    matching_model = model_path and existing_data == data
                    matching_footprint = (
                        path.parent == catalogue.FOOTPRINTS
                        and path.suffix == ".kicad_mod"
                        and kicad_assets.same_footprint(existing_data, data)
                    )
                    if not (matching_model or matching_footprint):
                        raise HardwareError(
                            f"{path} already exists on main. Use a new revision or filename."
                        )
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
            validate(root, candidate)
            if dry_run:
                return {"branch": branch(record), "action": "validated; no snapshot written"}
            git(candidate, "add", "--", *(path.as_posix() for path in files))
            tree = git(candidate, "write-tree")
            parents = ["-p", previous or base]
            if previous:
                if git(root, "rev-parse", previous + "^{tree}") == tree:
                    return {"branch": branch(record), "commit": previous}
                if git(root, "merge-base", previous, base) != base:
                    parents += ["-p", base]
            commit = git(
                root,
                "commit-tree",
                tree,
                *parents,
                "-m",
                message or f"Prepare {catalogue.label(record)} for independent review",
            )
            git(root, "update-ref", ref, commit, previous or "0" * 40)
            return {"branch": branch(record), "commit": commit}
        finally:
            git(root, "worktree", "remove", "--force", str(candidate))


def submit(root, record, *, dry_run=False, message=None, share_only=False, draft=False):
    """No force pushes. Updating the same branch updates its existing pull request."""
    url = git(root, "remote", "get-url", "--push", "--all", "origin")
    if not is_canonical_remote(url):
        raise HardwareError(f"Expected the canonical {REPOSITORY} push remote.")
    if not share_only and not dry_run:
        run("gh", "auth", "status", "--hostname", "github.com", cwd=root)
    item = snapshot(root, record, dry_run=dry_run, message=message)
    head = item["branch"]
    if dry_run:
        return {**item, "would_push": head, "would_request_review": not share_only}
    git(root, "push", "origin", f"{item['commit']}:refs/heads/{head}", timeout=120)
    if share_only:
        return {**item, "action": "pushed"}
    args = ["--repo", REPOSITORY, "--head", head, "--base", "main"]
    try:
        prs = json.loads(
            run("gh", "pr", "list", *args, "--state", "open", "--json", "url", cwd=root)
        )
        if prs:
            return {**item, "pr": prs[0]["url"]}
        body = (
            f"Part: {catalogue.label(record)}\n\n{record['description']}\n\n"
            f"Footprint: {record['footprint'] or 'None (schematic-only)'}\n\n"
            f"{record.get('datasheet') or record.get('purchase_spec')}\n\n"
            "Check the symbol, any land pattern, purchasing choices and provenance."
        )
        create_args = [
            "gh",
            "pr",
            "create",
            *args,
            "--title",
            f"Add {catalogue.label(record)}",
            "--body",
            body,
        ]
        if draft:
            create_args.append("--draft")
        url = run(*create_args, cwd=root)
        return {**item, "pr": url}
    except (HardwareError, ValueError) as exc:
        raise HardwareError(
            f"Pushed {head}; PR request failed. Retry with `hw part retry "
            f"{catalogue.label(record)}`. {exc}"
        ) from exc

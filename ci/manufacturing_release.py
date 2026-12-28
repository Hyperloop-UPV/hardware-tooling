"""Stage an exact manufacturing candidate from a reviewed main commit."""

import hashlib
import json
import os
import re
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import ZIP_DEFLATED, ZipFile

from ci.board_review import review, summary
from hlupv_hardware import board, exports, fabrication, manufacturing
from hlupv_hardware.tools import HardwareError, git

MANIFEST = "release-manifest.json"
# Review callers independently of the board. Only the exact reusable workflow
# SHA is substituted to avoid a circular dependency on this commit's own hash.
CALLERS = {
    "verified-parts.yml": "f901303591472b11e319d39d773f4c43a1bcb7751382f94f88b04dd11be587b8",
    "board-review.yml": "866b70c38e92c63d0421f9ed05230a042159cba8d5ccdccec29b340719d9b3d6",
    "manufacturing-release.yml": "ed7a69eec39cbc3a6cbc37dce773b116b875e4b2741f31c6fe9fcfa4fbf7eaae",
}


def trusted_callers(root, tooling_sha):
    evidence = {}
    for name, digest in CALLERS.items():
        path = root / ".github/workflows" / name
        data = path.read_bytes().replace(b"\r\n", b"\n")
        normalized = data
        if name != "verified-parts.yml":
            pin = b"@" + tooling_sha.encode()
            if data.count(pin) != 1:
                raise HardwareError(f"{name}: expected the exact staging workflow pin.")
            normalized = data.replace(pin, b"@TOOLING_SHA")
        if hashlib.sha256(normalized).hexdigest() != digest:
            raise HardwareError(f"{name}: caller differs from the independently reviewed workflow.")
        evidence[name] = hashlib.sha256(data).hexdigest()
    return evidence


def require_rules(rules):
    types = {r["type"] for r in rules}
    checks = {"Verified parts", "Board review / KiCad checks"}
    reviewed = checked = False
    for rule in rules:
        params = rule.get("parameters", {})
        if rule["type"] == "pull_request":
            reviewed |= params.get("required_approving_review_count", 0) >= 1 and all(
                params.get(key) is True for key in ("require_code_owner_review",
                    "dismiss_stale_reviews_on_push", "require_last_push_approval")
            )
        if rule["type"] == "required_status_checks":
            contexts = {item["context"] for item in params["required_status_checks"]
                        if item.get("integration_id") == 15368}
            checked |= params.get("strict_required_status_checks_policy") is True and checks <= contexts
    if not (reviewed and checked and {"deletion", "non_fast_forward"} <= types):
        raise HardwareError("Restore the main review and GitHub Actions rules before staging.")
    return {"required_checks": sorted(checks), "rules_sha256": hashlib.sha256(
        json.dumps(rules, sort_keys=True).encode()).hexdigest()}


def release_history(token):
    page = 1
    while True:
        batch = json.loads(github_repository(f"releases?per_page=100&page={page}", token))
        yield from batch
        if len(batch) < 100:
            return
        page += 1


def require_sequence(design, revision, assembly, releases):
    """Only the current PCB may advance, or the next PCB may start at 01."""
    def number(letters):
        value = 0
        for letter in letters:
            value = value * 26 + ord(letter) - ord("A") + 1
        return value

    history = set()
    for release in releases:
        tag = release["tag_name"]
        match = re.fullmatch(re.escape(design) + r"-([A-Z]{1,2})-([0-9]{2})", tag)
        if not match:
            continue
        if (release.get("immutable") is not True or release.get("draft")
                or release.get("prerelease") or match[2] == "00"):
            raise HardwareError(f"Resolve incomplete or mutable release {tag} before staging.")
        history.add((number(match[1]), int(match[2])))
    pcb, last = 0, 0
    for item in [*sorted(history), (number(revision), int(assembly))]:
        if item != (pcb + 1, 1) and not (pcb and item == (pcb, last + 1)):
            raise HardwareError("Start at A-01; use the next assembly or next PCB at 01 without gaps.")
        pcb, last = item


def github_repository(path, token, *, accept="application/vnd.github+json"):
    repo = os.environ["GITHUB_REPOSITORY"]
    request = Request(f"{os.environ['GITHUB_API_URL']}/repos/{repo}/{path}")
    request.add_header("Accept", accept)
    # Do not forward the Actions token to redirected asset URLs.
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=60) as response:
        return response.read()


def require_reviewed_main(sha, token):
    branch = json.loads(github_repository("branches/main", token))
    if not branch["protected"] or branch["commit"]["sha"] != sha:
        raise HardwareError("Protect main before staging a manufacturing release.")
    evidence = {}
    for workflow in ("verified-parts.yml", "board-review.yml"):
        trusted = json.loads(github_repository(f"actions/workflows/{workflow}", token))
        runs = json.loads(
            github_repository(
                f"actions/workflows/{workflow}/runs?branch=main&event=push&head_sha={sha}&status=success",
                token,
            )
        )["workflow_runs"]
        match = next((run for run in runs if run["workflow_id"] == trusted["id"]
            and run["head_sha"] == sha
            and run["conclusion"] == "success"
        ), None)
        if not match:
            raise HardwareError(f"Wait for {workflow} to succeed on main at {sha}.")
        evidence[workflow] = {"workflow_id": trusted["id"], "run_id": match["id"]}
    return evidence


def _digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def reuse_fabrication(tag, package, plots, construction, supplier_configuration, token):
    """Keep the original bare-board archive when only the assembly revision advances."""
    try:
        previous = json.loads(github_repository(f"releases/tags/{tag}", token))
    except HTTPError as exc:
        if exc.code != 404:
            raise
        raise HardwareError(f"Publish the preceding assembly revision {tag} first.") from exc
    if previous.get("immutable") is not True or previous.get("draft"):
        raise HardwareError(f"Expected immutable fabrication inputs in {tag}.")
    assets = {asset["name"]: asset for asset in previous["assets"]}

    def download(name):
        if name not in assets:
            raise HardwareError(f"{tag} does not contain {name}.")
        return github_repository(
            f"releases/assets/{assets[name]['id']}", token, accept="application/octet-stream"
        )

    manifest = json.loads(download(MANIFEST))
    if manifest["release_id"] != tag or manifest["repository"] != os.environ["GITHUB_REPOSITORY"]:
        raise HardwareError(f"Unexpected manifest identity in {tag}.")
    if (
        plots != manifest["fabrication"]["plots"]
        or construction != manifest["fabrication"]["construction"]
        or supplier_configuration != manifest.get("supplier_configuration")
    ):
        raise HardwareError(
            "Fabrication plots, construction or supplier configuration changed. "
            "Set the next PCB revision and release 01."
        )
    original = download(package.name)
    if hashlib.sha256(original).hexdigest() != manifest["assets"][package.name]:
        raise HardwareError(f"Fabrication archive digest differs from the manifest in {tag}.")
    temporary = package.with_name(f".{package.name}.reuse")
    try:
        temporary.write_bytes(original)
        temporary.replace(package)
    finally:
        temporary.unlink(missing_ok=True)
    return manifest["fabrication"]["first_release"]


def stage(root, output, repository, sha, tooling_sha, assembly_revision, *,
          evidence, releases, token=None):
    if not re.fullmatch(r"[0-9]{2}", assembly_revision) or assembly_revision == "00":
        raise HardwareError("Use a two-digit assembly revision from 01 through 99.")
    project, settings = board.project(root)
    design, pcb_revision = fabrication.identity(project, settings)
    pcb_id = f"{design}-{pcb_revision}"
    release_id = f"{pcb_id}-{assembly_revision}"
    if output.exists():
        raise HardwareError(f"Release candidate already exists at {output}; use a fresh path.")
    require_sequence(design, pcb_revision, assembly_revision, releases)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".manufacturing-stage-", dir=output.parent) as temp:
        staging = Path(temp) / "candidate"
        work = Path(temp) / "review"
        record = review(root, work, repository, sha, tooling_sha)
        if not record["ok"] or record["template_missing_outline"]:
            raise HardwareError("Resolve board review errors before staging a release.")
        profile = record["checks"].get("manufacturing", {})
        if not profile.get("profile"):
            raise HardwareError("Adopt a validated manufacturing profile before staging a release.")
        manufacturer = manufacturing.load(root / "manufacturing/manufacturer.json", "manufacturer")
        if (manufacturer.get("qualification") != "qualified" or profile.get("ok") is not True
                or profile.get("qualification_pending") is not False):
            raise HardwareError("Staging requires a qualified supplier with no applicable gaps.")
        expected = {work / "requirements-bom.json": "default"}
        expected.update({work / "variants" / v / "requirements-bom.json": v for v in record["variants"]})
        if set(work.rglob("requirements-bom.json")) != expected.keys():
            raise HardwareError("Expected one requirements BOM for the base and every named variant.")
        for path, variant in expected.items():
            bom = json.loads(path.read_bytes())
            if (bom["board_commit"] != sha or bom["library_commit"] != record["library_commit"]
                    or bom["variant"] != variant or bom["design_id"] != design):
                raise HardwareError(f"{path}: BOM source mismatch.")
            if missing := set(bom["mounted_without_position"]):
                unexplained = missing - exports.manual_placements(project.with_suffix(".kicad_pcb"))
                if unexplained:
                    raise HardwareError(f"{path}: missing placement positions: {sorted(unexplained)}")
            for item in bom["components"]:
                if item["provisional"] is not False or any(
                    req["comparison"] == "unknown" for req in item["requirements"].values()
                ):
                    raise HardwareError(f"{path}: unresolved requirements for {item['reference']}.")
            bom.update(status="staged", release_id=release_id)
            path.write_text(json.dumps(bom, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        staging.mkdir()
        package = staging / f"{pcb_id}-fabrication.zip"
        plots = fabrication.archive(root, package)
        construction = manufacturer["construction"]
        first_release = release_id
        if assembly_revision != "01":
            previous = f"{pcb_id}-{int(assembly_revision) - 1:02d}"
            first_release = reuse_fabrication(
                previous,
                package,
                plots,
                construction,
                manufacturer["configuration"],
                token,
            )

        git(
            root,
            "archive",
            sha,
            "--format=zip",
            f"--output={work / 'board-source.zip'}",
            timeout=120,
        )
        library = root / "design/ecad-library"
        git(
            library,
            "archive",
            record["library_commit"],
            "--format=zip",
            f"--output={work / 'ecad-library-source.zip'}",
            timeout=120,
        )
        dossier = staging / f"{release_id}-dossier.zip"
        with ZipFile(dossier, "w", ZIP_DEFLATED) as bundle:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    bundle.write(path, path.relative_to(work).as_posix())
            for name in ("board.json", "manufacturer.json"):
                path = root / "manufacturing" / name
                bundle.write(path, path.relative_to(root).as_posix())
        manifest = {
            "schema_version": 1,
            "release_id": release_id,
            "review_evidence": evidence,
            "supplier_qualification": manufacturer["qualification"],
            "repository": repository,
            "design_id": design,
            "pcb_revision": pcb_revision,
            "assembly_revision": assembly_revision,
            "board_commit": sha,
            "tooling_commit": tooling_sha,
            "library_commit": record["library_commit"],
            "kicad_version": record["checks"]["kicad"],
            "manufacturer_profile": manufacturer["id"],
            "supplier_configuration": manufacturer["configuration"],
            "base": record["drawings"]["files"],
            "variants": {name: item["files"] for name, item in record["variants"].items()},
            "fabrication": {
                "first_release": first_release,
                "archive": package.name,
                "plots": plots,
                "construction": construction,
            },
            "assets": {path.name: _digest(path) for path in (package, dossier)},
        }
        (staging / MANIFEST).write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        if output.exists():
            raise HardwareError(f"Release candidate appeared at {output} during staging.")
        staging.replace(output)
    return manifest, record


def main():
    if (
        os.environ["GITHUB_EVENT_NAME"] != "workflow_dispatch"
        or os.environ["GITHUB_REF"] != "refs/heads/main"
    ):
        raise HardwareError("Dispatch manufacturing staging from main.")
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    repository, sha, tooling_sha = (
        os.environ[key] for key in ("GITHUB_REPOSITORY", "GITHUB_SHA", "TOOLING_SHA")
    )
    if git(Path.cwd(), "rev-parse", "HEAD") != tooling_sha:
        raise HardwareError("Expected the reusable workflow's pinned tooling commit.")
    token = os.environ.pop("GH_TOKEN")
    evidence = {
        "callers": trusted_callers(workspace / "board", tooling_sha),
        "runs": require_reviewed_main(sha, token),
        "policy": require_rules(json.loads(github_repository("rules/branches/main", token))),
        "stage_run_id": os.environ["GITHUB_RUN_ID"],
    }
    path = workspace / "release-candidate"
    manifest, record = stage(
        workspace / "board",
        path,
        repository,
        sha,
        tooling_sha,
        os.environ["ASSEMBLY_REVISION"],
        token=token,
        evidence=evidence,
        releases=release_history(token),
    )
    release_id = manifest["release_id"]
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as file:
        print(f"release_id={release_id}", file=file)
        print(f"manifest_sha={_digest(path / MANIFEST)}", file=file)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as file:
        file.write(f"## Manufacturing candidate: `{release_id}`\n\n")
        file.write(
            "Download the candidate from this run. Inspect the Gerbers, drills, "
            "manufacturer profile, assembly variants, warnings and exclusions before approval.\n\n"
        )
        file.write(summary(record))


if __name__ == "__main__":
    try:
        main()
    except (HardwareError, OSError, ValueError, KeyError, URLError) as exc:
        sys.exit(f"Manufacturing candidate failed: {exc}")

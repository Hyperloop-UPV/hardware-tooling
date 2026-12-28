"""Compare, adopt and verify manufacturing settings on a saved KiCad project."""

import hashlib
import json
import math
import re
from importlib.metadata import version
from itertools import zip_longest
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from . import board, checks, stackup
from . import manufacturing as fab
from .tools import HardwareError, kicad, run

RULE_KEYS = {
    "min_drill_mm": "min_through_hole_diameter",
    "min_annular_ring_mm": "min_via_annular_width",
}


def _encoded(obj, original=b""):
    text = json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False)
    if not original or original.endswith(b"\n"):
        text += "\n"
    if b"\r\n" in original:
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8")


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _paths(root):
    folder = root / "manufacturing"
    local, selected = folder / "board.json", folder / "manufacturer.json"
    for path in (folder, local, selected):
        if path.is_symlink() or path.is_junction():
            raise HardwareError(f"Expected local manufacturing files: {path}")
    return local, selected


def init(root, overrides=None, *, dry_run=False):
    local, selected = _paths(root)
    if local.exists() or selected.exists():
        raise HardwareError("Manufacturing files already exist. Edit manufacturing/board.json.")
    project, _ = board.project(root)
    count, _, _ = stackup.inspect(project.with_suffix(".kicad_pcb").read_bytes())
    inputs = fab.initialize(count, overrides)
    if not dry_run:
        local.parent.mkdir(exist_ok=True)
        with local.open("xb") as file:
            file.write(_encoded(inputs))
    return {"action": "would create" if dry_run else "created", "path": str(local), **inputs}


def adopt(root, *, dry_run=False, replace_settings=False):
    """Adopt only supported native constraints; never rewrite KiCad design files."""
    local, selected = _paths(root)
    if selected.exists():
        raise HardwareError("Deselect the manufacturer profile before adopting native settings.")
    project, _ = board.project(root)
    pro = json.loads(project.read_bytes(), object_pairs_hook=fab.unique_keys)
    pcb = project.with_suffix(".kicad_pcb")
    layers, physical, _ = stackup.inspect(pcb.read_bytes())
    try:
        rules = pro["board"]["design_settings"]["rules"]
        (default,) = (item for item in pro["net_settings"]["classes"] if item["name"] == "Default")
    except (KeyError, ValueError) as error:
        raise HardwareError(f"Cannot adopt unexpected KiCad rule settings: {error}") from error

    mappings = {
        "min_track_width_mm": ("rules", "min_track_width"),
        "min_clearance_mm": ("rules", "min_clearance"),
        "min_copper_edge_clearance_mm": ("rules", "min_copper_edge_clearance"),
        "min_hole_clearance_mm": ("rules", "min_hole_clearance"),
        "min_hole_to_hole_mm": ("rules", "min_hole_to_hole"),
        "min_drill_mm": ("rules", "min_through_hole_diameter"),
        "min_annular_ring_mm": ("rules", "min_via_annular_width"),
        "min_via_diameter_mm": ("rules", "min_via_diameter"),
    }
    defaults = {
        "track_width_mm": "track_width",
        "clearance_mm": "clearance",
        "via_drill_mm": "via_drill",
        "via_diameter_mm": "via_diameter",
    }
    data = fab.load(local, "board") if local.exists() else fab.initialize(layers)
    candidate = json.loads(json.dumps(data))
    candidate["required"]["layers"] = layers
    mapped = {}
    for field, (section, native) in mappings.items():
        source = rules if section == "rules" else default
        if type(source.get(native)) not in (int, float) or not math.isfinite(source[native]):
            raise HardwareError(f"Cannot adopt non-numeric KiCad field {section}.{native}.")
        candidate["required"][field] = float(source[native])
        mapped[f"required.{field}"] = float(source[native])
    for field, native in defaults.items():
        if type(default.get(native)) not in (int, float) or not math.isfinite(default[native]):
            raise HardwareError(f"Cannot adopt non-numeric KiCad field Default.{native}.")
        candidate["recommended"][field] = float(default[native])
        mapped[f"recommended.{field}"] = float(default[native])
    candidate.pop("applied", None)
    changes = list(_differences(data, candidate))
    needs_write = not local.exists() or bool(changes)
    unmapped = [
        f"rules.{key}"
        for key in sorted(set(rules) - {native for _, native in mappings.values()})
    ]
    unmapped.extend(
        f"Default.{key}" for key in sorted(set(default) - set(defaults.values()))
    )
    if physical["stackup"] is not None:
        unmapped.append("physical stackup: inspect and record board requirements manually")
    result = {
        "action": (
            "unchanged"
            if not needs_write
            else "would adopt"
            if dry_run
            else "adopted"
        ),
        "mapped": mapped,
        "unmapped": unmapped,
        "changes": changes,
        "kicad_files_changed": [],
    }
    if not needs_write:
        return result
    if local.exists() and not replace_settings:
        return {
            **result,
            "action": "blocked",
            "requires_replace_settings": True,
            "guidance": "Review the proposed board.json changes and rerun with --replace-settings.",
        }
    if dry_run:
        return result
    local.parent.mkdir(exist_ok=True)
    original = {local: local.read_bytes() if local.exists() else None}
    _write(original, {local: _encoded(candidate, original[local] or b"")})
    return result


def deselect(root, *, dry_run=False):
    """Remove supplier selection and profile ownership, preserving native settings."""
    local, selected = _paths(root)
    if not selected.exists():
        return {"action": "unchanged", "selected": None}
    if not local.exists():
        raise HardwareError("Missing manufacturing/board.json beside the selected profile.")
    data = fab.load(local, "board")
    data.pop("applied", None)
    original = {local: local.read_bytes(), selected: selected.read_bytes()}
    updated = _encoded(data, original[local])
    if dry_run:
        return {
            "action": "would deselect",
            "files": ["manufacturing/board.json", "manufacturing/manufacturer.json"],
            "kicad_files_changed": [],
        }
    _write({local: original[local]}, {local: updated})
    try:
        if selected.read_bytes() != original[selected]:
            raise HardwareError(f"{selected} changed during deselection. Retry.")
        selected.unlink()
    except (HardwareError, OSError):
        _replace(local, original[local])
        raise
    return {
        "action": "deselected; native KiCad settings unchanged",
        "files": ["manufacturing/board.json", "manufacturing/manufacturer.json"],
        "kicad_files_changed": [],
    }


def validate(path):
    data = fab.read(path)
    kind = "board" if isinstance(data, dict) and "required" in data else "manufacturer"
    fab.validate(data, kind)
    gaps = fab.unknowns(data) if kind == "manufacturer" else []
    return {"ok": not gaps, "type": kind, "file": str(path), "unknowns": gaps}


def saved_status(root):
    """Keep ERC and DRC usable before the designer selects a manufacturer."""
    try:
        local, selected = _paths(root)
        if selected.exists():
            return evaluate(root)
        if local.exists():
            if fab.load(local, "board").get("applied"):
                return {"ok": False, "error": "Missing saved manufacturing/manufacturer.json"}
            return {"ok": True, "status": "No supplier selected; manufacturing settings unchecked"}
    except (HardwareError, OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}


def _project_settings(project, hard, routing):
    """Return original values and update only global rules and the Default net class."""
    try:
        rules = project["board"]["design_settings"]["rules"]
        (default,) = (c for c in project["net_settings"]["classes"] if c["name"] == "Default")
        previous, target = {}, {}
        mapped = {RULE_KEYS.get(k, k.removesuffix("_mm")): v for k, v in hard.items()}
        for label, obj, changes in (("rules", rules, mapped), ("Default", default, routing)):
            for key, value in changes.items():
                if type(obj[key]) not in (int, float) or not math.isfinite(obj[key]):
                    raise ValueError(f"Invalid {label}.{key}")
                previous[f"{label}.{key}"] = float(obj[key])
                effective = max(float(obj[key]), float(value))
                target[f"{label}.{key}"] = effective
                if obj[key] != effective:
                    obj[key] = effective
        return previous, target
    except (TypeError, KeyError, ValueError) as exc:
        raise HardwareError(
            f"Expected KiCad 10 global rules and one Default net class: {exc}"
        ) from exc


def _differences(before, after, prefix=""):
    if before is None and isinstance(after, dict):
        before = {}
    if after is None and isinstance(before, dict):
        after = {}
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            yield from _differences(before.get(key), after.get(key), f"{prefix}{key}.")
    elif isinstance(before, list) and isinstance(after, list):
        for i, (left, right) in enumerate(zip_longest(before, after), 1):
            yield from _differences(left, right, f"{prefix[:-1]}[{i}].")
    elif before != after:
        yield f"{prefix[:-1]}: {before} -> {after}"


def _preview_drc(project, pro, pcb, dru):
    """Run on a disposable working copy. Never save a refill to the designer's PCB."""
    cli, _ = kicad()
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        copy = folder / project.name
        copy.write_bytes(pro)
        copy.with_suffix(".kicad_pcb").write_bytes(pcb)
        copy.with_suffix(".kicad_dru").write_bytes(dru)
        table = project.parent / "fp-lib-table"
        if table.is_file() and not table.is_symlink():
            text = table.read_text(encoding="utf-8-sig")
            directory = project.parent.as_posix().replace('"', '\\"')
            (folder / table.name).write_text(
                text.replace("${KIPRJMOD}", directory), encoding="utf-8"
            )
        report = folder / "drc.json"
        run(
            cli,
            "pcb",
            "drc",
            "--refill-zones",
            "--format",
            "json",
            "-o",
            str(report),
            str(copy.with_suffix(".kicad_pcb")),
            cwd=folder,
            timeout=300,
        )
        return checks.summarize(report, "drc", locations=True)


def _replace(path, content):
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temp = Path(file.name)
            file.write(content)
        if path.exists():
            temp.chmod(path.stat().st_mode)
        temp.replace(path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def _write(original, updates):
    for path, content in original.items():
        if path.is_symlink() or (path.read_bytes() if path.exists() else None) != content:
            raise HardwareError(f"{path} changed during preview. Retry with KiCad closed.")
    written = []
    try:
        for path, data in updates.items():
            _replace(path, data)
            written.append(path)
    except OSError:
        for path in reversed(written):
            if original[path] is None:
                path.unlink()
            else:
                _replace(path, original[path])
        raise


def _review_project(pro, dru, issues):
    review = []
    if re.search(rb"\(rule\s", dru):
        review.append("Check custom rule syntax, conditions and precedence in KiCad.")
    if len(pro["net_settings"]["classes"]) > 1:
        review.append("Review routing dimensions in other net classes.")
    settings = pro["board"]["design_settings"]
    if settings.get("drc_exclusions"):
        review.append("Review saved DRC exclusions against the selected service.")
    severities = settings.get("rule_severities", {})
    if not isinstance(severities, dict):
        raise HardwareError("Expected KiCad design rule severities.")
    for key in (
        "track_width",
        "clearance",
        "copper_edge_clearance",
        "hole_clearance",
        "hole_to_hole",
        "drill_out_of_range",
        "annular_width",
        "via_diameter",
    ):
        if severities.get(key) == "ignore":
            issues.append(f"KiCad ignores {key}. Enable this DRC check before adoption.")
    return review


def evaluate(
    root,
    candidate=None,
    *,
    action="check",
    dry_run=False,
    drc=False,
    replace_settings=False,
    allow_drc_errors=False,
):
    """Resolve inputs against an in-memory copy, then optionally commit the reviewed edits."""
    if action not in ("check", "compare", "apply"):
        raise HardwareError(f"Unknown profile operation: {action}")
    local, selected = _paths(root)
    if not local.exists():
        raise HardwareError("Run `hw profile init` before comparing or applying profiles.")
    if candidate is None and not selected.exists():
        raise HardwareError("Select a manufacturer with `hw profile apply FILE` first.")
    project, _ = board.project(root)
    pcb, dru = project.with_suffix(".kicad_pcb"), project.with_suffix(".kicad_dru")
    original = {
        p: p.read_bytes() if p.exists() else None for p in (project, pcb, dru, local, selected)
    }
    data = fab.load(local, "board")
    previous = fab.load(selected, "manufacturer") if selected.exists() else None
    profile = fab.load(candidate, "manufacturer") if candidate else previous
    build = profile["construction"]
    hard, routing = fab.resolve(data, profile["limits"])
    pro = json.loads(original[project], object_pairs_hook=fab.unique_keys)
    old, new = _project_settings(pro, hard, routing)
    count, physical, next_pcb = stackup.inspect(original[pcb], build)
    proposed = stackup.inspect(next_pcb)[1] if next_pcb != original[pcb] else physical
    gaps = fab.unknowns(profile)
    issues = fab.conflicts(data["required"], build, count)
    for key, rationale in profile.get("not_applicable", {}).items():
        # A service exception is meaningful only on a board that omits the process.
        has_vias = re.search(rb"\(via\s", original[pcb])
        has_holes = has_vias or re.search(rb"\(drill\s", original[pcb])
        used = has_vias if key in {"min_via_diameter_mm", "min_annular_ring_mm"} else has_holes
        if data["required"].get(key) is not None or used:
            issues.append(f"{key} applies to this board; cannot mark N/A ({rationale}).")
    saved = data.pop("applied", None)
    drift = bool(saved and saved["settings_sha256"] != _digest([old, physical]))
    inputs_hash = _digest([data, profile])
    changed = not saved or saved["inputs_sha256"] != inputs_hash
    changes = list(_differences(old, new)) + list(_differences(physical, proposed, "PCB."))
    review = _review_project(pro, original[dru], issues)
    if physical != proposed:
        review.append("Review return paths, impedance, isolation, thermal and mechanical limits.")
    if previous and previous.get("sponsorship") != profile.get("sponsorship"):
        review.append(f"Previous sponsorship: {previous.get('sponsorship') or 'none'}")
    existing_stackup = physical["stackup"] is not None and physical != proposed
    protect = existing_stackup and (not saved or drift)
    if protect:
        review.append(
            "Managed settings differ. Reconcile in board.json or review --replace-settings."
        )
    fields = fab.field_status(profile)
    result = {
        "ok": not (issues or gaps),
        "profile": profile["id"],
        "qualification": profile["qualification"],
        "qualification_pending": bool(gaps or profile["qualification"] != "qualified"),
        "service": f"{profile['manufacturer']} / {profile['service']}",
        "sponsorship": profile.get("sponsorship") or "none",
        "notes": profile.get("notes") or "none",
        "conflicts": issues,
        "unknowns": gaps,
        "known_fields": fields["known"],
        "unknown_fields": fields["unknown"],
        "not_applicable_fields": fields["not_applicable"],
        "applicable_fields": fields["applicable"],
        "review": review,
        "limits_mm": hard,
        "default_net_class_mm": routing,
        "advisory_clearance_mm": max(
            hard.get("min_clearance_mm", 0), data["recommended"]["clearance_mm"]
        ),
        "settings_changed_outside_tool": drift,
        "requires_replace_settings": protect,
        "inputs_changed": changed,
        "changes": changes,
    }
    if previous and previous != profile:
        result["profile_changes"] = list(_differences(previous, profile))
    if action == "check":
        # Only a weaker hard rule or mismatched construction is unsafe. Application
        # hashes and routing preferences are provenance/advice, never authorization.
        hard_keys = {f"rules.{RULE_KEYS.get(k, k.removesuffix('_mm'))}" for k in hard}
        unmet = sorted(k for k in hard_keys if old[k] < new[k])
        result["unmet_rules"] = unmet
        result["native_ok"] = not (issues or unmet or physical != proposed)
        result["ok"] = result["native_ok"] and not gaps
        return result
    if issues:
        return {**result, "action": "blocked"}
    next_pro = _encoded(pro, original[project]) if old != new else original[project]
    if drc or action == "apply":
        findings = _preview_drc(project, next_pro, next_pcb, original[dru])
        result["candidate_drc"] = findings
        if findings["error"] and not (action == "apply" and allow_drc_errors):
            result["ok"] = False
            review.append(
                "Resolve DRC errors or apply with --allow-drc-errors for work in progress."
            )
    if action == "compare":
        return result
    if protect and not replace_settings:
        result["ok"] = False
    if changed or changes or drift:
        data["applied"] = {
            "hw_version": version("hlupv-hardware"),
            "inputs_sha256": inputs_hash,
            "settings_sha256": _digest([new, proposed]),
        }
        next_local = _encoded(data, original[local])
    else:
        next_local = original[local]
    updates = {
        project: next_pro,
        pcb: next_pcb,
        local: next_local,
        selected: original[selected]
        if _digest(previous) == _digest(profile)
        else _encoded(profile),
    }
    updates = {p: b for p, b in updates.items() if b != original[p]}
    result["files"] = [p.relative_to(root).as_posix() for p in updates]
    if issues or (protect and not replace_settings) or (
        action == "apply"
        and "candidate_drc" in result
        and result["candidate_drc"]["error"]
        and not allow_drc_errors
    ):
        return {**result, "action": "blocked"}
    if not updates:
        return {**result, "action": "unchanged"}
    if dry_run:
        return {**result, "action": "would apply"}
    if any(project.parent.glob("*.lck")):
        raise HardwareError("Close KiCad before applying a profile.")
    _paths(root)
    _write(original, updates)
    action_result = (
        "applied partial settings; missing supplier data still blocks fabrication"
        if gaps
        else "applied; review git diff and run hw check"
    )
    return {**result, "action": action_result}

"""Offline manufacturing inputs. Never consult current defaults for an existing board."""

import json
import math
from decimal import Decimal
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from .tools import HardwareError

PROFILES = Path(__file__).with_name("profiles")
SCHEMA = json.loads((PROFILES / "schema.json").read_bytes())


def unique_keys(items):
    obj = {}
    for key, value in items:
        if key in obj:
            raise HardwareError(f"Duplicate JSON key: {key}")
        obj[key] = value
    return obj


def _number(text):
    value = float(text)
    if not math.isfinite(value) or Decimal(text) != Decimal(str(round(value, 6))):
        raise HardwareError(f"Use finite values with at most six decimal places: {text}")
    return value


def read(path):
    if path.is_symlink() or not path.is_file():
        raise HardwareError(f"Expected a regular file: {path}")
    try:
        return json.loads(
            path.read_text(encoding="utf-8-sig"),
            object_pairs_hook=unique_keys,
            parse_constant=_number,
            parse_float=_number,
        )
    except (ValueError, HardwareError) as exc:
        raise HardwareError(f"{path}: {exc}") from exc


def validate(value, kind):
    schema = {"$defs": SCHEMA["$defs"], "$ref": f"#/$defs/{kind}"}
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    if error := next(validator.iter_errors(value), None):
        while error.context:
            error = error.context[-1]
        raise HardwareError(f"{kind} {error.json_path}: {error.message}")
    if kind == "board":
        required = value["required"]
        if required.get("min_thickness_mm", 0) > required.get("max_thickness_mm", 100):
            raise HardwareError("Board minimum thickness exceeds maximum.")
        if required["layers"] == 2 and "min_inner_copper_mm" in required:
            raise HardwareError("Two-layer boards have no inner copper.")
        return
    not_applicable = set(value.get("not_applicable", []))
    known = {
        key for key, limit in value["limits"].items()
        if limit is not None
    }
    if conflict := known & not_applicable:
        raise HardwareError(
            "Manufacturer fields cannot be both known and not applicable: "
            + ", ".join(sorted(conflict))
        )
    build = value["construction"]
    if value["qualification"] == "qualified":
        required = {"base_material", "surface_finish", "outer_copper", "solder_mask",
                    "silkscreen", "panelization", "impedance_control"}
        if build["layers"] > 2:
            required.add("inner_copper")
        if missing := required - value["configuration"].keys():
            raise HardwareError(f"Incomplete qualified configuration: {sorted(missing)}")
    if build["tolerance_mm"] >= build["thickness_mm"]:
        raise HardwareError("Thickness tolerance must be smaller than nominal thickness.")
    if stack := build["stackup"]:
        count = build["layers"]
        if len(stack["copper_mm"]) != count or len(stack["dielectrics"]) != count - 1:
            raise HardwareError(f"Expected {count} copper layers and {count - 1} dielectrics.")
        total = 2 * stack["mask_mm"] + sum(stack["copper_mm"])
        total += sum(d["thickness_mm"] for d in stack["dielectrics"])
        if round(abs(total - build["thickness_mm"]), 6) > build["tolerance_mm"]:
            raise HardwareError(f"Stackup total {total:.6f} mm outside thickness tolerance.")


def load(path, kind):
    value = read(path)
    validate(value, kind)
    return value


def catalogue():
    """Only explicit selections see the profiles bundled with this installation."""
    profiles = {}
    for path in sorted((PROFILES / "manufacturers").glob("*.json")):
        profile = load(path, "manufacturer")
        if path.stem != profile["id"] or unknowns(profile):
            raise HardwareError(f"Check bundled profile ID and unresolved fields: {path.name}")
        profiles[path.stem] = profile
    return profiles


def initialize(layers, overrides=None):
    data = read(PROFILES / "defaults.json")
    data["required"]["layers"] = layers
    if overrides:
        partial = read(overrides)
        if not isinstance(partial, dict) or set(partial) - set(data):
            raise HardwareError("Expected board overrides: required and/or recommended.")
        for key, values in partial.items():
            if key == "schema_version":
                data[key] = values
            elif isinstance(values, dict):
                data[key].update(values)
            else:
                raise HardwareError(f"Expected an object for {key}.")
    validate(data, "board")
    if data["required"]["layers"] != layers:
        raise HardwareError(f"Board requirements must match the PCB's {layers} copper layers.")
    return data


def unknowns(profile):
    gaps = list(profile.get("unknowns", []))
    not_applicable = set(profile.get("not_applicable", []))
    for key in sorted(set(SCHEMA["$defs"]["limits"]["properties"]) - not_applicable):
        if profile["limits"].get(key) is None:
            gaps.append(f"Manufacturer limit unavailable: {key}")
    if profile["construction"]["stackup"] is None:
        gaps.append("Physical stackup unavailable")
    return gaps


def field_status(profile):
    not_applicable = set(profile.get("not_applicable", []))
    known = sorted(
        key for key, value in profile["limits"].items()
        if value is not None and key not in not_applicable
    )
    unknown = sorted(
        key
        for key in SCHEMA["$defs"]["limits"]["properties"]
        if key not in not_applicable and profile["limits"].get(key) is None
    )
    stackup = profile["construction"]["stackup"]
    if stackup is None:
        unknown.append("construction.stackup")
    else:
        known.append("construction.stackup")
    return {
        "known": sorted(known),
        "unknown": sorted(unknown),
        "not_applicable": sorted(not_applicable),
        "applicable": sorted(
            (set(SCHEMA["$defs"]["limits"]["properties"]) - not_applicable)
            | {"construction.stackup"}
        ),
    }


def conflicts(required, build, layers):
    issues = []
    if build["layers"] != required["layers"] or layers != required["layers"]:
        issues.append(
            f"Copper layers: PCB {layers}, board requires {required['layers']}, "
            f"service supplies {build['layers']}. Set layers in KiCad first."
        )
    lo = round(build["thickness_mm"] - build["tolerance_mm"], 6)
    hi = round(build["thickness_mm"] + build["tolerance_mm"], 6)
    if lo < required.get("min_thickness_mm", 0) or hi > required.get("max_thickness_mm", math.inf):
        issues.append(f"Service thickness range {lo}–{hi} mm exceeds board limits.")
    if stack := build["stackup"]:
        copper = stack["copper_mm"]
        for side, values in (("outer", [copper[0], copper[-1]]), ("inner", copper[1:-1])):
            minimum = required.get(f"min_{side}_copper_mm", 0)
            if values and min(values) < minimum:
                issues.append(f"{side} copper {min(values)} mm below required {minimum} mm.")
    return issues


def resolve(board, limits):
    """Keep supplier limits independent of current KiCad settings and previous suppliers."""
    prefs = board["recommended"]
    hard = {}
    for key in SCHEMA["$defs"]["limits"]["properties"]:
        values = [board["required"].get(key), limits.get(key)]
        if any(value is not None for value in values):
            hard[key] = max(value for value in values if value is not None)
    ring = hard.get("min_annular_ring_mm")
    drill_limit = hard.get("min_drill_mm")
    drill = max(drill_limit or 0, prefs["via_drill_mm"])
    if "min_via_diameter_mm" in hard and ring is not None and drill_limit is not None:
        hard["min_via_diameter_mm"] = max(
            hard["min_via_diameter_mm"], round(drill_limit + 2 * ring, 6)
        )
    via_diameter = max(
        hard.get("min_via_diameter_mm", 0),
        prefs["via_diameter_mm"],
        round(drill + 2 * (ring or 0), 6),
    )
    routing = {
        "track_width": max(hard.get("min_track_width_mm", 0), prefs["track_width_mm"]),
        "via_drill": drill,
        "via_diameter": via_diameter,
        # Preserve the board's preference when the supplier has no known clearance.
        "clearance": max(
            hard.get("min_clearance_mm", 0),
            board["required"].get("min_clearance_mm") or 0,
        ),
    }
    return hard, routing

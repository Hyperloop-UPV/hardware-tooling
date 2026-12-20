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
    build = value["construction"]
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
    if profile["construction"]["stackup"] is None:
        gaps.append("Physical stackup unavailable")
    return gaps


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
    hard = {key: max(value, board["required"][key]) for key, value in limits.items()}
    ring = hard["min_annular_ring_mm"]
    drill = max(hard["min_drill_mm"], prefs["via_drill_mm"])
    hard["min_via_diameter_mm"] = max(
        hard["min_via_diameter_mm"], round(hard["min_drill_mm"] + 2 * ring, 6)
    )
    routing = {
        "track_width": max(hard["min_track_width_mm"], prefs["track_width_mm"]),
        "via_drill": drill,
        "via_diameter": max(
            hard["min_via_diameter_mm"], prefs["via_diameter_mm"], round(drill + 2 * ring, 6)
        ),
        # KiCad enforces net-class clearance. Never turn a preference into a hard limit.
        "clearance": hard["min_clearance_mm"],
    }
    return hard, routing

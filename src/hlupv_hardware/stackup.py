"""Patch only the KiCad 10 board thickness and supported physical stackup fields."""

import re

import sexpdata as sexp

from .kicad_assets import child_spans
from .tools import HardwareError


def _sections(text, names):
    result = {}
    for start, end in child_spans(text):
        tag = re.match(r"\(([^\s()]+)", text[start : start + 32])
        if tag and tag[1] in names:
            if tag[1] in result:
                raise HardwareError(f"Duplicate PCB section: {tag[1]}")
            result[tag[1]] = (start, end)
    return result


def _patch(text, edits):
    for (start, end), value in sorted(edits.items(), reverse=True):
        text = text[:start] + value + text[end:]
    return text


def copper_names(count):
    if count < 2 or count > 32 or count % 2:
        raise HardwareError("Expected 2–32 even copper layers.")
    return ["F.Cu", *(f"In{i}.Cu" for i in range(1, count - 1)), "B.Cu"]


def preview_layers(data):
    """Drawing export needs only the layer table, never a writable physical stack."""
    text = data.decode("utf-8-sig")
    try:
        span = _sections(text, {"layers"})["layers"]
        rows = sexp.loads(text[slice(*span)])[1:]
        layers = [row[1] for row in rows if row[1].endswith(".Cu")]
    except (KeyError, ValueError, IndexError, AttributeError) as error:
        raise HardwareError(f"Invalid KiCad layers: {error}") from error
    if layers != copper_names(len(layers)):
        raise HardwareError("Unexpected KiCad copper layer order.")
    return layers


def _physical_layers(stackup):
    """Keep process options, silkscreen, paste and layer colors outside our ownership."""
    for side, label in (("F", "Top"), ("B", "Bottom")):
        yield f"{side}.Mask", {"type": f"{label} Solder Mask", "thickness": stackup["mask_mm"]}
    copper = stackup["copper_mm"]
    for i, name in enumerate(copper_names(len(copper))):
        if i:
            d = stackup["dielectrics"][i - 1]
            yield (
                f"dielectric {i}",
                {
                    "type": d["type"],
                    "thickness": d["thickness_mm"],
                    "material": d["material"],
                    "epsilon_r": d["epsilon_r"],
                    "loss_tangent": d["loss_tangent"],
                },
            )
        yield name, {"type": "copper", "thickness": copper[i]}


def _form(key, value):
    number = isinstance(value, (float, int))
    encoded = f"{value:.6f}".rstrip("0").rstrip(".") if number else sexp.dumps(value)
    return f"({key} {encoded})"


def _new_stackup(fields, newline):
    outer = {
        "F.SilkS": "Top Silk Screen",
        "F.Paste": "Top Solder Paste",
        "B.Paste": "Bottom Solder Paste",
        "B.SilkS": "Bottom Silk Screen",
    }
    order = [
        "F.SilkS",
        "F.Paste",
        "F.Mask",
        *(k for k in fields if not k.endswith(".Mask")),
        "B.Mask",
        "B.Paste",
        "B.SilkS",
    ]
    rows = []
    for name in order:
        props = fields[name] if name in fields else {"type": outer[name]}
        body = " ".join(_form(k, v) for k, v in props.items())
        rows.append(f'\t\t\t(layer "{name}" {body})')
    return newline.join(["(stackup", *rows, "\t\t)"])


def _update_stackup(text, fields):
    edits, seen = {}, []
    for pos in child_spans(text):
        layer = text[slice(*pos)]
        if not re.match(r"\(layer\s", layer):
            continue
        node = sexp.loads(layer)
        name = node[1]
        if name in ("F.SilkS", "F.Paste", "B.SilkS", "B.Paste"):
            continue
        if name not in fields or name in seen:
            raise HardwareError(f"Unexpected stackup layer {name}. Review it in KiCad.")
        seen.append(name)
        props = fields[name]
        changes = {}
        spans = _sections(layer, props)
        for item in node[2:]:
            if (
                not isinstance(item, list)
                or len(item) != 2
                or str(item[0]) not in (*props, "color")
            ):
                raise HardwareError(
                    f"Unsupported or locked stackup data on {name}. Review in KiCad."
                )
            key = str(item[0])
            if key in props and item[1] != props[key]:
                changes[spans[key]] = _form(key, props[key])
        missing = [k for k in props if k not in spans]
        if missing:
            changes[len(layer) - 1, len(layer) - 1] = "".join(
                " " + _form(k, props[k]) for k in missing
            )
        if changes:
            edits[pos] = _patch(layer, changes)
    if seen != ["F.Mask", *(k for k in fields if not k.endswith(".Mask")), "B.Mask"]:
        raise HardwareError("Existing stackup has missing or reordered layers. Review in KiCad.")
    return _patch(text, edits)


def inspect(data, construction=None):
    """Return layer count, current physical settings and proposed PCB bytes."""
    text = data.decode("utf-8-sig")
    if not text.lstrip().startswith("(kicad_pcb"):
        raise HardwareError("Expected a native KiCad PCB.")
    parts = _sections(text, {"layers", "setup", "general", "version"})
    try:

        def part(name):
            return text[slice(*parts[name])]

        if not 20260206 <= sexp.loads(part("version"))[1] < 20270000:
            raise HardwareError("Use a supported KiCad 10 board format for manufacturing profiles.")
        layers = [row[1] for row in sexp.loads(part("layers"))[1:] if row[1].endswith(".Cu")]
        if layers != copper_names(len(layers)):
            raise HardwareError("Unexpected KiCad copper layer order.")
        if len(layers) not in (2, 4, 6):
            raise HardwareError("Manufacturing profiles support 2, 4 or 6 copper layers.")
        general, setup = part("general"), part("setup")
        thickness = _sections(general, {"thickness"})["thickness"]
        current = {"thickness_mm": float(sexp.loads(general[slice(*thickness)])[1])}
        span = _sections(setup, {"stackup"}).get("stackup")
        stack = setup[slice(*span)] if span else ""
        current["stackup"] = None
        if stack:
            current["stackup"] = {
                row[1]: {
                    str(p[0]): p[1] for p in row[2:] if isinstance(p, list) and str(p[0]) != "color"
                }
                for row in sexp.loads(stack)[1:]
                if str(row[0]) == "layer"
                and row[1] not in ("F.SilkS", "F.Paste", "B.SilkS", "B.Paste")
            }
        edits = {}
        if construction and construction["layers"] == len(layers) and construction["stackup"]:
            fields = dict(_physical_layers(construction["stackup"]))
            if span:
                new = _update_stackup(stack, fields)
                if new != stack:
                    edits[parts["setup"]] = _patch(setup, {span: new})
            else:
                nl = "\r\n" if "\r\n" in text else "\n"
                insert = nl + "\t\t" + _new_stackup(fields, nl)
                edits[parts["setup"]] = setup.replace("(setup", "(setup" + insert, 1)
            total = round(sum(f["thickness"] for f in fields.values()), 6)
            if total != current["thickness_mm"]:
                edits[parts["general"]] = _patch(general, {thickness: _form("thickness", total)})
    except HardwareError:
        raise
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        sexp.ExpectClosingBracket,
        sexp.ExpectNothing,
        sexp.ExpectSExp,
    ) as exc:
        raise HardwareError(f"Invalid KiCad layers or stackup: {exc}") from exc
    encoding = "utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8"
    return len(layers), current, _patch(text, edits).encode(encoding)

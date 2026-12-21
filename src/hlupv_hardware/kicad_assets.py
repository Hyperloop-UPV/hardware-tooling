"""Select native KiCad assets offline. Keep the upstream drawing and pin data intact."""

import hashlib
import re
from pathlib import Path

import sexpdata

from .tools import HardwareError, asset_dir

KICAD_LICENSE = (
    "CC-BY-SA-4.0 with KiCad library exception (https://www.kicad.org/libraries/license/)"
)
QUOTED = r'"(?:[^"\\]++|\\.)*"'
TOKENS = re.compile(QUOTED + r"|;[^\n]*|[()]")
SYMBOL = re.compile(r"\(symbol\s+(" + QUOTED + ")")
FIELD = re.compile(r"\(property\s+(" + QUOTED + r")\s+(" + QUOTED + ")")


def child_spans(text):
    """Split one S-expression at direct children, ignoring parentheses in strings."""
    depth = 0
    for token in TOKENS.finditer(text):
        if token[0] == "(":
            if depth == 1:
                start = token.start()
            depth += 1
        elif token[0] == ")":
            depth -= 1
            if depth == 1:
                yield start, token.end()
            if depth < 0 or (depth == 0 and text[token.end() :].strip()):
                raise HardwareError("Expected one native KiCad file.")
    if depth:
        raise HardwareError("Unbalanced KiCad file.")


def _children(text):
    for start, end in child_spans(text):
        yield text[start:end]


def _symbols(text):
    if not re.match(r"\(kicad_symbol_lib\s", text):
        raise HardwareError("Expected a native .kicad_sym library.")
    version = None
    entries = {}
    for form in _children(text):
        if re.fullmatch(r"\(version\s+[0-9]+\s*\)", form):
            version = form
        elif match := SYMBOL.match(form):
            name = sexpdata.loads(match[1])
            if name in entries:
                raise HardwareError(f"Duplicate symbol: {name}")
            entries[name] = form
    if not version or not entries:
        raise HardwareError("Missing KiCad library version or symbols.")
    return version, entries


def search(kind, query):
    folder = asset_dir(kind)
    words = query.casefold().split()
    matches = []
    if kind == "footprints":
        names = (f"{p.parent.stem}:{p.stem}" for p in folder.glob("*.pretty/*.kicad_mod"))
    else:
        names = _installed_symbols(folder)
    for name in names:
        if all(word in name.casefold() for word in words):
            matches.append(name)
    return {"count": len(matches), "matches": sorted(matches)[:50]}


def _installed_symbols(folder):
    # Installed libraries have one indentation level for top-level symbol headers.
    # Only scan headers here; import always parses the actual library structure.
    header = re.compile(rb'\(symbol[ \t]+"([^"\r\n]+)"')

    def indent(data, match):
        return data[data.rfind(b"\n", 0, match.start()) + 1 : match.start()]

    for path in folder.glob("*.kicad_sym"):
        data = path.read_bytes()
        first = header.search(data)
        if first and indent(data, first).isspace():
            prefix = indent(data, first)
            names = (m[1].decode() for m in header.finditer(data) if indent(data, m) == prefix)
        else:
            _, names = _symbols(data.decode("utf-8-sig").strip())
        for name in names:
            yield f"{path.stem}:{name}"


def _read(kind, ref, source, license_text):
    is_symbol = kind == "symbols"
    suffix = ".kicad_sym" if is_symbol else ".kicad_mod"
    if ref.lower().endswith(suffix):
        path = Path(ref).expanduser()
        if not (source and source.strip() and license_text and license_text.strip()):
            raise HardwareError(
                "Downloaded files require --source and --license for redistribution."
            )
        name = None
        attribution = f"{source}; {path.name}"
    else:
        lib, _, name = ref.partition(":")
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+(),~-]*", lib)
            or not name
            or any(c in name for c in "/\\:\0")
        ):
            raise HardwareError(f"Expected Library:Name or a {suffix} file: {ref}")
        folder = asset_dir(kind)
        path = (
            folder / (lib + suffix) if is_symbol else folder / (lib + ".pretty") / (name + suffix)
        )
        attribution = (
            f"KiCad library contributors; {ref}; https://gitlab.com/kicad/libraries/kicad-{kind}"
        )
        license_text = KICAD_LICENSE
    if not path.is_file():
        raise HardwareError(f"Missing {kind} source: {path}")
    data = path.read_bytes()
    origin = {
        "source": f"{attribution}; SHA256:{hashlib.sha256(data).hexdigest()}",
        "license": license_text,
    }
    return name, data, origin


def _flatten(entries, name):
    lineage = []
    while name:
        if name not in entries or name in lineage:
            raise HardwareError(f"Missing or cyclic parent symbol: {name}")
        lineage.append(name)
        parents = [f for f in _children(entries[name]) if re.match(r"\(extends\s", f)]
        if not parents:
            break
        if len(parents) != 1 or not re.fullmatch(r"\(extends\s+" + QUOTED + r"\s*\)", parents[0]):
            raise HardwareError("Invalid extends declaration.")
        name = sexpdata.loads(parents[0])[1]
        if not name:
            raise HardwareError("Empty parent symbol.")
    drawing, fields = [], {}
    for entry in reversed(lineage):
        seen = set()
        for form in _children(entries[entry]):
            if match := FIELD.match(form):
                key = sexpdata.loads(match[1])
                if key in seen:
                    raise HardwareError(f"Duplicate property {key} in {entry}")
                seen.add(key)
                fields[key] = form
            elif re.match(r"\(property\s", form):
                raise HardwareError(f"Malformed property in {entry}")
            elif re.match(r"\(extends\s", form):
                continue
            elif entry != lineage[-1]:
                if re.fullmatch(r"\(embedded_fonts\s+no\s*\)", form):
                    continue
                raise HardwareError(
                    f"Unsupported inherited geometry in {entry}; export a standalone symbol."
                )
            else:
                drawing.append(form)
    return drawing, fields


def symbol(ref, args, record, spec):
    name, data, origin = _read("symbols", ref, args.source, args.license)
    version, entries = _symbols(data.decode("utf-8-sig").strip())
    if args.symbol_name:
        if name:
            raise HardwareError("--symbol-name applies only to a downloaded library file.")
        name = args.symbol_name
    if not name:
        if len(entries) != 1:
            raise HardwareError("Select --symbol-name from: " + ", ".join(list(entries)[:20]))
        name = next(iter(entries))
    if name not in entries:
        raise HardwareError(f"Symbol {name} not found in {ref}.")
    geometry, fields = _flatten(entries, name)
    footprint = record["footprint"]
    if footprint is None:
        geometry = [form for form in geometry if not re.match(r"\((in_bom|on_board)\s", form)]
        geometry.extend(["(in_bom yes)", "(on_board no)"])
    identifier = record["part_id"]
    new_name = identifier + "_R1"
    origin["source"] += f"; symbol {name} adapted for {new_name} (identity and fields)"
    updated = {
        "Part ID": identifier,
        "Part Revision": "1",
        "Footprint": f"HLUPV_Footprints:{footprint}" if footprint is not None else "",
    }
    if record.get("record_type") == "template":
        updated["Value"] = ""
        for field in record["instance_fields"]:
            if field != "Value":
                updated[field] = ""
    if record["description"]:
        updated["Description"] = record["description"]
    elif "Description" in fields:
        record["description"] = sexpdata.loads(FIELD.match(fields["Description"])[2])
    if spec:
        updated["Value"] = spec.label
    if "manufacturer_parts" in record:
        choice = record["manufacturer_parts"][0]
        updated.update(
            Manufacturer=choice["manufacturer"], MPN=choice["mpn"], Datasheet=record["datasheet"]
        )
    else:
        for key in ("Manufacturer", "MPN"):
            fields.pop(key, None)
    for key, value in updated.items():
        encoded = sexpdata.dumps(value)
        if key in fields:
            form = fields[key]
            match = FIELD.match(form)
            fields[key] = form[: match.start(2)] + encoded + form[match.end(2) :]
        else:
            fields[key] = (
                f'(property "{key}" {encoded} (at 0 0 0) '
                "(effects (font (size 1.27 1.27)) (hide yes)))"
            )
    body, units = [], []
    for form in geometry:
        if match := SYMBOL.match(form):
            suffix = re.search(r"_\d+_\d+$", sexpdata.loads(match[1]))
            if not suffix:
                raise HardwareError("Expected KiCad unit and body style numbers.")
            units.append(f'(symbol "{new_name}{suffix[0]}"' + form[match.end() :])
        else:
            body.append(form)
    if not units or not {"Value", "Reference"} <= fields.keys():
        raise HardwareError("Symbol needs units, Value and Reference fields.")
    contents = "\n    ".join([*body, *fields.values(), *units])
    output = (
        f'(kicad_symbol_lib\n  {version}\n  (generator "hlupv_hardware")\n'
        f'  (symbol "{new_name}"\n    {contents}\n  )\n)\n'
    )
    return output.replace("\r\n", "\n").encode(), origin


def footprint(ref, args):
    name, data, origin = _read("footprints", ref, args.source, args.license)
    try:
        node = sexpdata.loads(data.decode("utf-8-sig"), nil=None, true=None, false=None)
    except Exception as exc:
        raise HardwareError(f"Invalid KiCad footprint {ref}: {exc}") from exc
    if (
        not isinstance(node, list)
        or len(node) < 2
        or node[0] != sexpdata.Symbol("footprint")
        or not isinstance(node[1], str)
    ):
        raise HardwareError("Expected a native .kicad_mod footprint.")
    if name and node[1] != name:
        raise HardwareError(f"Footprint name differs from {ref}.")
    target = args.footprint_name or node[1]
    if target != node[1]:
        text = data.decode("utf-8-sig")
        header = re.match(r"\s*\(footprint\s+(" + QUOTED + r")", text)
        if not header:
            raise HardwareError("Cannot rename an unrecognized footprint header.")
        data = (text[: header.start(1)] + sexpdata.dumps(target) + text[header.end(1) :]).encode()
        origin["source"] += f"; renamed {node[1]} to {target}"
    return target, data.replace(b"\r\n", b"\n"), origin


def standard_footprint(spec, shared):
    prefix, lib = ("R", "Resistor_SMD") if spec.kind == "resistor" else ("C", "Capacitor_SMD")
    pattern = re.compile(rf"{prefix}_{re.escape(spec.package)}_[0-9]+Metric")
    existing = [name for name in shared if pattern.fullmatch(name)]
    if len(existing) == 1:
        return existing[0]
    candidates = [
        p.stem
        for p in (asset_dir("footprints") / (lib + ".pretty")).glob("*.kicad_mod")
        if pattern.fullmatch(p.stem)
    ]
    if existing or len(candidates) != 1:
        raise HardwareError("No unique nominal land pattern; select --footprint explicitly.")
    return f"{lib}:{candidates[0]}"

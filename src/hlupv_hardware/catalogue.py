"""One authoring checkout; one stable ID per component."""

import json
import os
import re
import secrets
from pathlib import Path

from . import kicad_assets
from .passives import Passive, compare, quantity
from .tools import HardwareError, git

SYMBOLS = Path("symbols/HLUPV_Parts.kicad_symdir")
FOOTPRINTS = Path("footprints/HLUPV_Footprints.pretty")
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
PART = re.compile(r"HLUPV-[A-Z0-9]+(?:-[A-Z0-9]+)*")


def workspace(directory: Path, explicit=None) -> Path:
    selected = explicit or os.environ.get("HW_ECAD_LIBRARY") or directory
    root = Path(git(Path(selected).expanduser(), "rev-parse", "--show-toplevel")).resolve()
    if not (root / "schemas/part.schema.json").is_file() or git(
        root, "rev-parse", "--show-superproject-working-tree"
    ):
        raise HardwareError("Set HW_ECAD_LIBRARY to a separate ecad-library authoring clone.")
    return root


def paths(part_id, revision, footprint):
    if (
        not PART.fullmatch(part_id)
        or len(part_id) > 64
        or type(revision) is not int
        or revision < 1
    ):
        raise HardwareError("Invalid part ID or revision.")
    if not isinstance(footprint, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_+.-]{0,119}", footprint
    ):
        raise HardwareError(f"Invalid footprint name: {footprint!r}")
    return (
        Path("parts") / part_id / f"{revision}.json",
        SYMBOLS / f"{part_id}_R{revision}.kicad_sym",
        FOOTPRINTS / f"{footprint}.kicad_mod",
    )


def safe_path(root, relative):
    path = root / relative
    if path.resolve() != path or not path.is_relative_to(root) or ".." in relative.parts:
        raise HardwareError(f"Expected a direct library path: {relative}")
    return path


def read_record(data, relative):
    try:
        record = json.loads(data)
        expected = paths(record["part_id"], record["revision"], record["footprint"])[0]
        if expected != relative:
            raise HardwareError(f"Incorrect part path: {relative}")
        return record
    except (ValueError, KeyError, TypeError) as exc:
        raise HardwareError(f"Invalid record {relative}: {exc}") from exc


def records(root, *, incomplete=None):
    for path in sorted((root / "parts").glob("*/*.json")):
        relative = path.relative_to(root)
        data = safe_path(root, relative).read_bytes()
        try:
            record = read_record(data, relative)
            choices = record.get("manufacturer_parts", [])
            if not isinstance(choices, list) or not all(
                isinstance(m, dict)
                and isinstance(m.get("manufacturer"), str)
                and isinstance(m.get("mpn"), str)
                for m in choices
            ):
                raise HardwareError(f"Incomplete manufacturer choices in {relative}")
            yield record
        except HardwareError as exc:
            if incomplete is None:
                raise
            incomplete[relative.as_posix()] = str(exc)


def label(record):
    return f"{record['part_id']}@{record['revision']}"


def resolve(items, query):
    key, _, revision = query.upper().partition("@")
    prefix = key.removeprefix("HLUPV-")
    candidates = [p for p in items if not revision or str(p["revision"]) == revision]
    exact = [p for p in candidates if p["part_id"] == key]
    matches = exact or [
        p
        for p in candidates
        if (len(prefix) >= 4 and p["part_id"].removeprefix("HLUPV-").startswith(prefix))
        or any(m["mpn"].upper() == key for m in p.get("manufacturer_parts", []))
    ]
    if len(matches) != 1:
        choices = ", ".join(label(p) for p in matches) or "no match"
        raise HardwareError(f"{query}: {choices}. Specify a unique ID or ID@revision.")
    return matches[0]


def search(root, query):
    results = {}
    incomplete = {}
    for record in records(root, incomplete=incomplete):
        spec = Passive.from_record(record)
        text = " ".join(
            dict.fromkeys(
                [
                    record.get("description", ""),
                    record["footprint"],
                    record.get("purchase_spec", ""),
                    *(
                        f"{m['manufacturer']} {m['mpn']}"
                        for m in record.get("manufacturer_parts", [])
                    ),
                ]
            )
        )
        searchable = f"{label(record)} {text}"
        for token in query.split():
            if (
                spec
                and re.match(r"^[0-9.]+[pnumkKMGRµμΩ]", token)
                and token.upper() != spec.package
            ):
                try:
                    if quantity(token, "R" if spec.kind == "resistor" else "F") == spec.value:
                        continue
                    break
                except HardwareError:
                    pass
            if token.casefold() not in searchable.casefold():
                break
        else:
            results[label(record)] = text
    return {"matches": results, "count": len(results), "incomplete": incomplete}


def new(root, args):
    items = list(records(root))
    while True:
        identifier = "HLUPV-" + "".join(secrets.choice(ALPHABET) for _ in range(8))
        if not (root / "parts" / identifier).exists():
            break
    passive = args.kind != "other"
    spec = None
    if passive:
        if args.mpn or args.manufacturer or args.spec or args.datasheet or args.description:
            raise HardwareError(
                "Use 'other' for exact manufacturer parts or custom specifications."
            )
        spec = Passive.parse(
            args.kind,
            args.value,
            args.package,
            args.tolerance,
            args.voltage,
            args.power,
            args.dielectric,
        )
    elif any((args.value, args.package, args.tolerance, args.voltage, args.power, args.dielectric)):
        raise HardwareError("Use --spec or an exact manufacturer and MPN for 'other'.")
    symbol_ref = args.symbol
    fp_ref = args.footprint
    if spec:
        symbol_ref = symbol_ref or ("Device:R" if spec.kind == "resistor" else "Device:C")
        fp_ref = fp_ref or kicad_assets.standard_footprint(spec, {p["footprint"] for p in items})
    if args.symbol_name and not args.symbol:
        raise HardwareError("--symbol-name requires --symbol FILE.kicad_sym.")
    if not fp_ref:
        raise HardwareError(
            "Choose --footprint NAME; package alone does not determine pad geometry."
        )
    manual = {"source": args.source or "", "license": args.license or ""}
    fp_name, fp_data, fp_origin = fp_ref, None, manual
    if ":" in fp_ref or fp_ref.lower().endswith(".kicad_mod"):
        fp_name, fp_data, fp_origin = kicad_assets.footprint(fp_ref, args)
    elif args.footprint_name:
        raise HardwareError("--footprint-name requires an imported footprint.")
    record_path, symbol_path, fp_path = paths(identifier, 1, fp_name)
    existing = [p for p in items if p["footprint"] == fp_name]
    target = safe_path(root, fp_path)
    if target.exists() and fp_data is not None:
        if target.read_bytes().replace(b"\r\n", b"\n") != fp_data:
            raise HardwareError(
                f"Different land pattern already exists: {fp_name}. Review it before reuse."
            )
        fp_data = None
    if existing:
        fp_origin = existing[0]["provenance"]["footprint"]
        if not target.is_file():
            raise HardwareError(f"Restore the missing shared footprint first: {fp_path}")
    record = {
        "schema_version": 1,
        "part_id": identifier,
        "revision": 1,
        "description": spec.specification() if spec else args.description or "",
        "footprint": fp_name,
        "provenance": {
            "symbol": manual,
            "footprint": fp_origin,
        },
    }
    if args.manufacturer or args.mpn or args.datasheet:
        if not (args.manufacturer and args.mpn and args.datasheet):
            raise HardwareError("Supply --manufacturer, --mpn and --datasheet together.")
        record["manufacturer_parts"] = [{"manufacturer": args.manufacturer, "mpn": args.mpn}]
        record["datasheet"] = args.datasheet
        for item in items:
            for choice in item.get("manufacturer_parts", []):
                if all(
                    choice[k].casefold() == v.casefold()
                    for k, v in record["manufacturer_parts"][0].items()
                ):
                    raise HardwareError(f"Manufacturer and MPN already listed in {label(item)}.")
    if spec or args.spec or "manufacturer_parts" not in record:
        record["purchase_spec"] = spec.specification() if spec else args.spec or ""
    if spec:
        for item in existing:
            if spec == Passive.from_record(item):
                raise HardwareError(f"Existing specification: {label(item)}.")
    files = {}
    if symbol_ref:
        files[symbol_path], record["provenance"]["symbol"] = kicad_assets.symbol(
            symbol_ref, args, record, spec
        )
    if fp_data is not None:
        files[fp_path] = fp_data
    files[record_path] = (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode()
    for path in files:
        if safe_path(root, path).exists():
            raise HardwareError(f"Already exists: {path}")
    missing = [
        str(p)
        for p in (symbol_path, fp_path)
        if p not in files and not safe_path(root, p).is_file()
    ]
    if not record["description"] or any(
        not origin.get(key)
        for origin in record["provenance"].values()
        for key in ("source", "license")
    ):
        missing.append("complete description and CAD provenance in the record")
    if not record.get("manufacturer_parts") and not record.get("purchase_spec"):
        missing.append("complete purchase_spec in the record")
    if not args.dry_run:
        created = []
        try:
            for path, content in files.items():
                destination = root / path
                destination.parent.mkdir(exist_ok=True, parents=True)
                with destination.open("xb") as out:
                    created.append(destination)
                    out.write(content)
        except OSError:
            for destination in reversed(created):
                destination.unlink(missing_ok=True)
            raise
    return {
        "action": "preview" if args.dry_run else "created draft",
        "part": label(record),
        "record": str(record_path),
        "symbol": str(symbol_path),
        "footprint": str(fp_path),
        "provenance": record["provenance"],
        "remaining": missing,
    }


def compatibility(root, requirement, candidate):
    items = list(records(root))
    a, b = resolve(items, requirement), resolve(items, candidate)
    return {"requirement": label(a), "candidate": label(b), "result": compare(a, b)}

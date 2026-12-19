"""Basic passive requirements. Unknown specifications never imply interchangeability."""

import re
from dataclasses import dataclass
from decimal import Decimal

from .tools import HardwareError

SCALES = {"p": -12, "n": -9, "u": -6, "m": -3, "": 0, "k": 3, "M": 6, "G": 9}
UNITS = {"R": ("ohms", "ohm", "Ω", "R"), "F": ("F",), "W": ("W",), "V": ("V",)}


def quantity(raw: str, unit: str) -> Decimal:
    text = raw.strip().replace("µ", "u").replace("μ", "u")
    for suffix in UNITS[unit]:
        if text.lower().endswith(suffix.lower()):
            text = text[: -len(suffix)].rstrip()
            break
    text = re.sub(r"(?<=\d)\s+(?=[pnumkKMG]$)", "", text).replace("K", "k")
    # 4k7, 2R2 and 4u7 are decimal notation, not ordinary suffixes.
    if match := re.fullmatch(r"([0-9]+)([pnumkMGR])([0-9]+)", text):
        prefix = match[2]
        if prefix == "R" and unit == "R":
            prefix = ""
        text = f"{match[1]}.{match[3]}{prefix}"
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?|\.[0-9]+)([pnumkMG]?)", text)
    if not match or len(match[1]) > 24:
        raise HardwareError(f"Invalid {unit} quantity: {raw!r}")
    value = Decimal(match[1]).scaleb(SCALES[match[2]])
    if not value and unit != "R":
        raise HardwareError(f"Expected a positive {unit} quantity.")
    return value


def display(value: Decimal, unit: str) -> str:
    for prefix, scale in reversed(SCALES.items()):
        number = value.scaleb(-scale)
        if number >= 1 or scale == -12 or (not value and not prefix):
            suffix = (prefix or "R") if unit == "R" else prefix + unit
            return f"{number.normalize():f}{suffix}"


@dataclass(frozen=True)
class Passive:
    kind: str
    value: Decimal
    package: str
    tolerance: Decimal
    voltage: Decimal
    power: Decimal | None
    dielectric: str | None

    @classmethod
    def parse(cls, kind, value, package, tolerance, voltage, power=None, dielectric=None):
        if not package or not re.fullmatch(r"[A-Za-z0-9_-]+", package):
            raise HardwareError("Specify --package, e.g. 0603 (imperial).")
        if not value or not voltage or not tolerance:
            raise HardwareError("Specify --value, --voltage and --tolerance (percent).")
        percent = tolerance.removesuffix("%")
        if (
            len(percent) > 24
            or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", percent)
            or not 0 < Decimal(percent) <= 100
        ):
            raise HardwareError("Expected a positive tolerance up to 100%.")
        if kind == "resistor":
            if not power or dielectric:
                raise HardwareError("Resistors require --power and no dielectric.")
        elif kind != "capacitor" or power or not re.fullmatch("[A-Za-z0-9]+", dielectric or ""):
            raise HardwareError("Ceramic capacitors require --dielectric and no power rating.")
        return cls(
            kind,
            quantity(value, "R" if kind == "resistor" else "F"),
            package.upper(),
            Decimal(percent),
            quantity(voltage, "V"),
            quantity(power, "W") if power else None,
            dielectric.upper() if dielectric else None,
        )

    @property
    def label(self):
        return display(self.value, "R" if self.kind == "resistor" else "F")

    def specification(self):
        extra = (
            f"power>={display(self.power, 'W')}" if self.power else f"dielectric={self.dielectric}"
        )
        return (
            f"{self.kind} {self.label} {self.package} tolerance<={self.tolerance.normalize():f}% "
            f"voltage>={display(self.voltage, 'V')} {extra}"
        )

    @classmethod
    def from_record(cls, record):
        # Parse only the complete controlled form. Never drop extra restrictions.
        if not isinstance(record.get("purchase_spec"), str) or record.get("manufacturer_parts"):
            return None
        match = re.fullmatch(
            r"(resistor|capacitor) (\S+) (\S+) tolerance<=(\S+)% voltage>=(\S+) "
            r"(?:power>=(\S+)|dielectric=(\S+))",
            record.get("purchase_spec", ""),
        )
        if match:
            try:
                return cls.parse(*match.groups())
            except HardwareError:
                return None
        return None

    def satisfies(self, required):
        return (
            self.kind == required.kind
            and self.value == required.value
            and self.package == required.package
            and self.dielectric == required.dielectric
            and self.tolerance <= required.tolerance
            and self.voltage >= required.voltage
            and (required.power is None or self.power >= required.power)
        )


def compare(required, candidate):
    a, b = Passive.from_record(required), Passive.from_record(candidate)
    if not a or not b:
        return "unknown"
    if required["footprint"] != candidate["footprint"] or not b.satisfies(a):
        return "incompatible"
    return "meets listed requirements"


def symbol(record, spec):
    """Generate an independent KiCad symbol using the two shared geometry definitions."""
    identifier = record["part_id"]
    name = identifier + "_R1"
    stroke = "(stroke (width 0.254) (type default)) (fill (type none))"
    if spec.kind == "resistor":
        reference = "R"
        geometry = f"(rectangle (start -1.27 0.635) (end 1.27 -0.635) {stroke})"
        length = "2.54"
    else:
        reference = "C"
        geometry = "\n".join(
            f"(polyline (pts (xy {x} -1.27) (xy {x} 1.27)) {stroke})" for x in ("-0.508", "0.508")
        )
        length = "3.302"
    fields = [
        ("Reference", reference),
        ("Value", spec.label),
        ("Footprint", "HLUPV_Footprints:" + record["footprint"]),
        ("Part ID", identifier),
        ("Part Revision", "1"),
        ("Description", spec.specification()),
    ]
    props = []
    for key, value in fields:
        y = {"Reference": "2.54", "Value": "-2.54"}.get(key, "0")
        hidden = " (hide yes)" if y == "0" else ""
        props.append(
            f'(property "{key}" "{value}" (at 0 {y} 0) (effects (font (size 1.27 1.27)){hidden}))'
        )
    return f"""(kicad_symbol_lib
  (version 20241209) (generator "hlupv_hardware")
  (symbol "{name}" (pin_numbers hide) (pin_names (offset 0) hide)
    (exclude_from_sim no) (in_bom yes) (on_board yes)
    {"\n    ".join(props)}
    (symbol "{name}_0_1" {geometry})
    (symbol "{name}_1_1"
      (pin passive line (at -3.81 0 0) (length {length})
        (name "~" (effects (font (size 1.27 1.27))))
        (number "1" (effects (font (size 1.27 1.27)))))
      (pin passive line (at 3.81 0 180) (length {length})
        (name "~" (effects (font (size 1.27 1.27))))
        (number "2" (effects (font (size 1.27 1.27)))))
    )
  )
)
"""

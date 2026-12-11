"""
Units of measure: which units a product can be sold in, given its base unit.

* The list is closed (UnitOfMeasureChoices): users pick a unit, they can't add one.
* The base unit is the SMALLEST unit the product is counted and sold in (stock is
  whole base units), so every other unit holds one or more of it (multiplier >= 1).
* Units come in kinds. A product measured in litres can't be sold by the kilogram:
  a conversion must be to a unit of the SAME kind (ml -> l), or to PACKAGING or a
  LOCAL market measure (box, crate, bag, mudu...), which can hold anything (a
  carton of 12 one-litre bottles, a bag of 40 mudu of rice).
* Fixed facts are filled in, never typed: 1 l = 1,000 ml, 1 kg = 1,000 g,
  1 dozen = 12 pieces, 1 ft = 12 in. Packaging sizes vary, so their multiplier is required.
* "Other" is retired: products that already use it still load, but it isn't offered
  and can't be chosen again (RETIRED_UNITS).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from django.core.exceptions import ValidationError

from core.helper.enums import UnitOfMeasureChoices as U


class UnitKind(StrEnum):
    COUNT = "count"
    WEIGHT = "weight"
    VOLUME = "volume"
    LENGTH = "length"
    AREA = "area"
    TIME = "time"
    PACKAGING = "packaging"
    LOCAL = "local"
    OTHER = "other"


_KIND_MEMBERS: dict[UnitKind, tuple[str, ...]] = {
    UnitKind.COUNT: (U.PIECE, U.PAIR, U.SET, U.DOZEN),
    UnitKind.WEIGHT: (U.MILLIGRAM, U.GRAM, U.KILOGRAM, U.TONNE, U.OUNCE, U.POUND),
    UnitKind.VOLUME: (U.MILLILITRE, U.CENTILITRE, U.LITRE, U.GALLON, U.CUBIC_METRE),
    UnitKind.LENGTH: (U.MILLIMETRE, U.CENTIMETRE, U.METRE, U.INCH, U.FOOT, U.YARD),
    UnitKind.AREA: (U.SQUARE_METRE, U.SQUARE_FOOT),
    UnitKind.TIME: (U.HOUR, U.DAY, U.WEEK, U.MONTH, U.SESSION),
    UnitKind.PACKAGING: (
        U.BOX, U.PACK, U.CARTON, U.CASE, U.CRATE, U.BAG, U.SACK, U.BOTTLE, U.CAN, U.TIN, U.JAR,
        U.SACHET, U.TUBE, U.ROLL, U.SHEET, U.BUNDLE, U.BALE, U.TRAY, U.BUCKET, U.JERRYCAN,
        U.DRUM, U.KEG, U.PALLET, U.PLATE,
    ),
    UnitKind.LOCAL: (U.MUDU, U.DERICA, U.PAINT, U.CONGO, U.TRIP),
    UnitKind.OTHER: (U.OTHER,),
}

UNIT_KINDS: dict[str, UnitKind] = {unit: kind for kind, units in _KIND_MEMBERS.items() for unit in units}

# Still valid in the database (older products), never offered or accepted again.
RETIRED_UNITS: frozenset[str] = frozenset({U.OTHER})

# (base unit, larger unit) -> how many base units ONE larger unit always holds.
# Only exact, universal facts; anything else (gallons, pounds to grams) is typed in.
FIXED_FACTORS: dict[tuple[str, str], Decimal] = {
    (U.PIECE, U.PAIR): Decimal("2"),
    (U.PIECE, U.DOZEN): Decimal("12"),
    (U.MILLIGRAM, U.GRAM): Decimal("1000"),
    (U.MILLIGRAM, U.KILOGRAM): Decimal("1000000"),
    (U.GRAM, U.KILOGRAM): Decimal("1000"),
    (U.GRAM, U.TONNE): Decimal("1000000"),
    (U.KILOGRAM, U.TONNE): Decimal("1000"),
    (U.OUNCE, U.POUND): Decimal("16"),
    (U.MILLILITRE, U.CENTILITRE): Decimal("10"),
    (U.MILLILITRE, U.LITRE): Decimal("1000"),
    (U.MILLILITRE, U.CUBIC_METRE): Decimal("1000000"),
    (U.CENTILITRE, U.LITRE): Decimal("100"),
    (U.CENTILITRE, U.CUBIC_METRE): Decimal("100000"),
    (U.LITRE, U.CUBIC_METRE): Decimal("1000"),
    (U.MILLIMETRE, U.CENTIMETRE): Decimal("10"),
    (U.MILLIMETRE, U.METRE): Decimal("1000"),
    (U.CENTIMETRE, U.METRE): Decimal("100"),
    (U.INCH, U.FOOT): Decimal("12"),
    (U.INCH, U.YARD): Decimal("36"),
    (U.FOOT, U.YARD): Decimal("3"),
    (U.HOUR, U.DAY): Decimal("24"),
    (U.HOUR, U.WEEK): Decimal("168"),
    (U.DAY, U.WEEK): Decimal("7"),
}

# ProductUnitConversion.multiplier is DECIMAL(10, 3).
MAX_MULTIPLIER = Decimal("9999999.999")

_FLEXIBLE = {UnitKind.PACKAGING, UnitKind.LOCAL, UnitKind.OTHER}


def _label(unit: str) -> str:
    try:
        return U(unit).label
    except ValueError:
        return str(unit)


def is_retired(unit: str | None) -> bool:
    return unit in RETIRED_UNITS


def check_unit_choice(unit: str | None, current: str | None = None) -> None:
    """Refuse a retired unit, unless it's the value already saved (an older product left as it was)."""
    if is_retired(unit) and unit != current:
        raise ValidationError(
            f"'{_label(unit)}' is no longer offered. Pick the unit that fits from the list (GET /api/units/)."
        )


def _smaller_than_base(base: str, unit: str) -> bool:
    return (unit, base) in FIXED_FACTORS


def is_compatible(base: str, unit: str) -> bool:
    """Whether `unit` may be a conversion of a product counted in `base`."""
    if unit == base or _smaller_than_base(base, unit):
        return False
    base_kind, unit_kind = UNIT_KINDS.get(base, UnitKind.OTHER), UNIT_KINDS.get(unit, UnitKind.OTHER)
    return unit_kind in _FLEXIBLE or base_kind is UnitKind.OTHER or unit_kind is base_kind


def unit_catalog() -> list[dict[str, Any]]:
    """Every offered unit with its kind and what it can convert to (for the frontend's unit pickers)."""
    offered = [(value, label) for value, label in U.choices if value not in RETIRED_UNITS]
    catalog = []
    for value, label in offered:
        catalog.append({
            "value": value,
            "label": str(label),
            "kind": UNIT_KINDS.get(value, UnitKind.OTHER).value,
            "converts_to": [
                {
                    "unit": other,
                    "label": str(other_label),
                    "fixed_multiplier": (
                        str(FIXED_FACTORS[(value, other)]) if (value, other) in FIXED_FACTORS else None
                    ),
                }
                for other, other_label in offered
                if is_compatible(value, other)
            ],
        })
    return catalog


def check_conversion(base: str, unit: str, multiplier: Any) -> Decimal:
    """
    The multiplier to store for selling a `base`-unit product in `unit`, or a
    ValidationError saying what's wrong in plain words. Fills fixed factors in.
    """
    base_label, unit_label = _label(base), _label(unit)
    check_unit_choice(unit)
    if unit == base:
        raise ValidationError(f"{unit_label} is already the base unit.")
    if _smaller_than_base(base, unit):
        raise ValidationError(
            f"{unit_label} is smaller than the base unit ({base_label}). Make {unit_label} the base unit "
            f"instead: the base unit is the smallest unit you sell."
        )
    if not is_compatible(base, unit):
        raise ValidationError(
            f"A product counted in {base_label} can't be sold by {unit_label}: they measure different things."
        )

    fixed = FIXED_FACTORS.get((base, unit))
    try:
        value = None if multiplier in (None, "") else Decimal(str(multiplier))
    except InvalidOperation:
        raise ValidationError("The multiplier must be a number.") from None
    if fixed is not None:
        if value is not None and value != fixed:
            raise ValidationError(f"1 {unit_label} is always {fixed:,} {base_label}.")
        return fixed
    if value is None:
        raise ValidationError(f"How many {base_label} are in one {unit_label}? Enter the multiplier.")
    if value < 1:
        raise ValidationError(
            f"One {unit_label} must hold at least 1 {base_label}. If it's smaller, make it the base unit."
        )
    if value > MAX_MULTIPLIER:
        raise ValidationError(
            f"One {unit_label} can hold at most {MAX_MULTIPLIER:,} {base_label}. Pick a larger base unit."
        )
    return value


def validate_conversions(base: str, conversions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Check (and fill in) a product's conversions; errors are keyed by position for the form."""
    errors: dict[str, Any] = {}
    cleaned = []
    for index, data in enumerate(conversions):
        try:
            cleaned.append({**data, "multiplier": check_conversion(base, data.get("unit_name"), data.get("multiplier"))})
        except ValidationError as exc:
            errors[str(index)] = exc.messages
    if errors:
        raise ValidationError({"unit_conversions": [errors]})
    return cleaned

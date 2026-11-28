"""
Units of measure: which units a product can be sold in, given its base unit.

* The base unit is the SMALLEST unit the product is counted and sold in (stock is
  whole base units), so every other unit holds one or more of it (multiplier >= 1).
* Units come in kinds. A product measured in litres can't be sold by the kilogram:
  a conversion must be to a unit of the SAME kind (ml -> l), or to PACKAGING (box,
  pack, carton), which can hold anything (a carton of 12 one-litre bottles).
  "Other" is the escape hatch and converts both ways.
* Fixed facts are filled in, never typed: 1 l = 1,000 ml, 1 kg = 1,000 g,
  1 dozen = 12 pieces. Packaging sizes vary, so their multiplier is required.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any

from django.core.exceptions import ValidationError

from core.helper.enums import UnitOfMeasureChoices as U


class UnitKind(StrEnum):
    COUNT = "count"
    WEIGHT = "weight"
    VOLUME = "volume"
    LENGTH = "length"
    PACKAGING = "packaging"
    OTHER = "other"


UNIT_KINDS: dict[str, UnitKind] = {
    U.PIECE: UnitKind.COUNT,
    U.DOZEN: UnitKind.COUNT,
    U.GRAM: UnitKind.WEIGHT,
    U.KILOGRAM: UnitKind.WEIGHT,
    U.MILLILITRE: UnitKind.VOLUME,
    U.LITRE: UnitKind.VOLUME,
    U.METRE: UnitKind.LENGTH,
    U.BOX: UnitKind.PACKAGING,
    U.PACK: UnitKind.PACKAGING,
    U.CARTON: UnitKind.PACKAGING,
    U.OTHER: UnitKind.OTHER,
}

# (base unit, larger unit) -> how many base units ONE larger unit always holds.
FIXED_FACTORS: dict[tuple[str, str], Decimal] = {
    (U.MILLILITRE, U.LITRE): Decimal("1000"),
    (U.GRAM, U.KILOGRAM): Decimal("1000"),
    (U.PIECE, U.DOZEN): Decimal("12"),
}

_FLEXIBLE = {UnitKind.PACKAGING, UnitKind.OTHER}


def _label(unit: str) -> str:
    try:
        return U(unit).label
    except ValueError:
        return str(unit)


def _smaller_than_base(base: str, unit: str) -> bool:
    return (unit, base) in FIXED_FACTORS


def is_compatible(base: str, unit: str) -> bool:
    """Whether `unit` may be a conversion of a product counted in `base`."""
    if unit == base or _smaller_than_base(base, unit):
        return False
    base_kind, unit_kind = UNIT_KINDS.get(base, UnitKind.OTHER), UNIT_KINDS.get(unit, UnitKind.OTHER)
    return unit_kind in _FLEXIBLE or base_kind is UnitKind.OTHER or unit_kind is base_kind


def unit_catalog() -> list[dict[str, Any]]:
    """Every unit with its kind and what it can convert to (for the frontend's unit pickers)."""
    catalog = []
    for value, label in U.choices:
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
                for other, other_label in U.choices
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
    value = None if multiplier in (None, "") else Decimal(str(multiplier))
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

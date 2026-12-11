"""
Bulk discounts: the one rule for how a product's bulk discount rules price a line.

A rule says "buy `min_quantity` or more of `unit_name` (empty = the base unit) and get
`discount_amount` off", where the amount is:

* per_unit   - NGN off each unit on the line      (4 cartons, NGN 100 off each -> NGN 400)
* line_total - NGN off the line once              (4 cartons -> NGN 500 off the line)
* percent    - a percentage of the line value     (4 cartons at NGN 6,000, 5% -> NGN 1,200)

Only rules for the line's own unit count: buying 48 pieces doesn't trigger a carton rule.
When several rules qualify, the line gets the biggest discount. It never exceeds the line value.

Used by sales/carts (sales.services.sales._build_lines) and standalone invoices
(through the invoice ports), so every document prices a line the same way.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError

from core.applications.products.units import check_unit_choice
from core.helper.enums import BulkDiscountTypeChoices as T

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def _rules(product: Any) -> list[Any]:
    # .all() uses a prefetch_related("bulk_discounts") when the caller did one (carts do),
    # so pricing a whole cart costs one query, not one per line.
    return list(product.bulk_discounts.all())


def rule_amount(rule: Any, quantity: int, unit_price: Decimal) -> Decimal:
    """What one rule takes off a line of `quantity` x `unit_price` (before the line-value cap)."""
    amount = Decimal(str(rule.discount_amount))
    if rule.discount_type == T.LINE_TOTAL:
        return amount.quantize(CENT, rounding=ROUND_HALF_UP)
    if rule.discount_type == T.PERCENT:
        return (unit_price * quantity * amount / 100).quantize(CENT, rounding=ROUND_HALF_UP)
    return (amount * quantity).quantize(CENT, rounding=ROUND_HALF_UP)


def best_bulk_discount(product: Any, unit_name: str | None, quantity: int, unit_price: Decimal) -> Decimal:
    """The biggest discount any of the product's rules gives this line; 0 when none qualifies."""
    if not quantity or unit_price is None:
        return ZERO
    unit = unit_name or product.unit_of_measurement
    gross = (Decimal(str(unit_price)) * quantity).quantize(CENT, rounding=ROUND_HALF_UP)
    best = ZERO
    for rule in _rules(product):
        if (rule.unit_name or product.unit_of_measurement) != unit or quantity < rule.min_quantity:
            continue
        best = max(best, rule_amount(rule, quantity, Decimal(str(unit_price))))
    return min(best, gross)


def validate_rules(product: Any, rules: list[dict[str, Any]], conversion_units: set[str]) -> None:
    """
    Check rules before they're saved: the unit must be one the product sells in (its base
    unit or one of its unit conversions), and a percentage can't pass 100.
    """
    sellable = {product.unit_of_measurement, *conversion_units}
    errors: dict[str, list[str]] = {}
    for index, rule in enumerate(rules):
        problems = []
        unit = rule.get("unit_name") or None
        if unit:
            try:
                check_unit_choice(unit)
            except ValidationError as exc:
                problems.extend(exc.messages)
            if unit not in sellable:
                problems.append(
                    f"This product isn't sold by '{unit}'. Use its base unit or one of its other units."
                )
        if rule.get("discount_type") == T.PERCENT and Decimal(str(rule.get("discount_amount") or 0)) > 100:
            problems.append("A percentage discount can't be more than 100.")
        if problems:
            errors[str(index)] = problems
    if errors:
        raise ValidationError({"bulk_discounts": [errors]})

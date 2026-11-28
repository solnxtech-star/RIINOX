"""
Variant attributes: an organization defines attributes (Size, Colour) with fixed
options (S/M/L, Red/Blue); a variant picks at most one option per attribute.

Rules, enforced for every way a variant is saved (its own endpoint, or nested in
the product form):
* options must belong to the organization;
* one option per attribute (a variant can't be both "S" and "L");
* two variants of the same product can't have the same combination;
* a variant with options and no name is named from them, in attribute order
  ("Red / L"), so the same variant is spelled the same everywhere.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from django.core.exceptions import ValidationError

from core.applications.products.models import AttributeOption

if TYPE_CHECKING:
    from core.applications.products.models import ProductVariant


def resolve_options(organization: Any, option_ids: Iterable[Any]) -> list[AttributeOption]:
    """The options for `option_ids`, checked: this organization's, and one per attribute."""
    ids = list(dict.fromkeys(str(i) for i in option_ids))
    if not ids:
        return []
    options = list(
        AttributeOption.objects.select_related("attribute")
        .filter(pk__in=ids, attribute__organization=organization)
    )
    if len(options) != len(ids):
        raise ValidationError({"option_ids": "Some options don't exist in this organization."})
    seen: dict[Any, str] = {}
    for option in options:
        if option.attribute_id in seen:
            raise ValidationError({
                "option_ids": f"Pick one {option.attribute.name} only ({seen[option.attribute_id]} or {option.value})."
            })
        seen[option.attribute_id] = option.value
    return sorted(options, key=lambda o: (o.attribute.sort_order, o.attribute.name))


def name_from_options(options: list[AttributeOption]) -> str:
    return " / ".join(option.value for option in options)


def apply_options(variant: ProductVariant, options: list[AttributeOption] | None) -> None:
    """Attach `options` (None = leave as is) and refuse a combination the product already has."""
    if options is None:
        return
    variant.options.set(options)
    wanted = {option.pk for option in options}
    if not wanted:
        return
    siblings = variant.product.variants.exclude(pk=variant.pk).prefetch_related("options")
    for sibling in siblings:
        if {option.pk for option in sibling.options.all()} == wanted:
            raise ValidationError({
                "option_ids": f"This product already has a variant {sibling.name!r} with these options."
            })

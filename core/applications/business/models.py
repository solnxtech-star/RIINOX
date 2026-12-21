"""
Business settings that change how the server behaves, and shared tax categories.

The organisation profile (name, address, tax rate, prices-include-tax, logo, header and
footer text) stays on Organization. These are the workflow defaults and policies:
each one is applied by the server where the matching action happens (see services).
"""

from __future__ import annotations

from decimal import Decimal

import auto_prefetch
from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.helper.enums import TaxConfigChoices
from core.helper.models import TimeBasedModel


class BusinessSettings(TimeBasedModel):
    organization = models.OneToOneField(
        "users.Organization", on_delete=models.CASCADE, related_name="business_settings",
    )

    # Sales and purchasing
    default_payment_terms_days = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(365)],
        help_text=_("Payment terms given to new customers (days). 0 = due on the day."),
    )
    max_discount_percent = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
        help_text=_("Most a cashier can take off a sale alone, as % of its value. Empty = no cap."),
    )
    receipt_message = models.CharField(
        max_length=500, blank=True, default="",
        help_text=_("Printed at the bottom of receipts, e.g. a returns policy."),
    )
    receiving_requires_expiry = models.BooleanField(
        default=False, help_text=_("Receiving batch-tracked goods needs an expiry date."),
    )

    # Products and inventory
    auto_generate_sku = models.BooleanField(
        default=True, help_text=_("Give new products a SKU when none is typed."),
    )
    sku_prefix = models.CharField(
        max_length=10, blank=True, default="",
        help_text=_("Generated SKUs start with this (e.g. 'ADA'). Empty = initials of the product name."),
    )
    default_minimum_stock_level = models.PositiveIntegerField(
        default=0, help_text=_("Low-stock level given to new products when none is set."),
    )

    # Payments: {role id: [payment method, ...]}. A role not listed may take every method.
    # Owner and Administrator may always take every method.
    payment_methods_by_role = models.JSONField(default=dict, blank=True)

    updated_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )

    class Meta(auto_prefetch.Model.Meta):
        verbose_name = _("Business settings")
        verbose_name_plural = _("Business settings")

    def __str__(self) -> str:
        return f"Settings for {self.organization_id}"


class TaxCategory(TimeBasedModel):
    """A named tax scheme products share, e.g. 'VAT 7.5%' or 'Exempt (basic food)'."""

    organization = auto_prefetch.ForeignKey(
        "users.Organization", on_delete=models.CASCADE, related_name="tax_categories",
    )
    name = models.CharField(max_length=60)
    tax_config = models.CharField(max_length=20, choices=TaxConfigChoices, default=TaxConfigChoices.TAXABLE)
    rate = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
        help_text=_("Percentage. Empty = the business's default rate."),
    )
    description = models.CharField(max_length=255, blank=True, default="")
    is_active = models.BooleanField(default=True, help_text=_("Inactive categories are hidden from pickers."))

    class Meta(auto_prefetch.Model.Meta):
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="tax_category_unique_name"),
        ]

    def __str__(self) -> str:
        return self.name

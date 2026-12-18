from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from core.applications.business.models import TaxCategory
from core.helper.enums import TaxConfigChoices


class RolePaymentMethodsSerializer(serializers.Serializer):
    role_id = serializers.CharField()
    role_name = serializers.CharField()
    methods = serializers.ListField(child=serializers.CharField())


class ChoiceSerializer(serializers.Serializer):
    value = serializers.CharField()
    label = serializers.CharField()


class NumberingSerializer(serializers.Serializer):
    document_type = serializers.CharField()
    prefix = serializers.CharField()
    padding = serializers.IntegerField()
    next_number = serializers.IntegerField()
    next_preview = serializers.CharField(help_text="What the next document will be numbered, e.g. INV-000124.")


class BusinessSettingsSerializer(serializers.Serializer):
    """GET business-settings/ (built in the view from the settings row and related sources)."""

    # Sales and purchasing
    default_payment_terms_days = serializers.IntegerField()
    max_discount_percent = serializers.DecimalField(max_digits=5, decimal_places=2, allow_null=True)
    receipt_message = serializers.CharField(allow_blank=True)
    receiving_requires_expiry = serializers.BooleanField()
    document_numbering = NumberingSerializer(many=True)
    can_customize_numbering = serializers.BooleanField(help_text="false on plans without custom numbering.")
    # Products and inventory
    auto_generate_sku = serializers.BooleanField()
    sku_prefix = serializers.CharField(allow_blank=True)
    default_minimum_stock_level = serializers.IntegerField()
    expiry_warning_days = serializers.IntegerField()
    # Payments
    payment_methods_by_role = RolePaymentMethodsSerializer(
        many=True, help_text="Only roles with a restriction are listed; any other role may take every method.",
    )
    available_payment_methods = ChoiceSerializer(many=True)
    updated_at = serializers.DateTimeField(allow_null=True)


class TillSettingsSerializer(serializers.Serializer):
    payment_methods = serializers.ListField(
        child=serializers.CharField(), help_text="Methods this member may take. Show only these at checkout.",
    )
    payment_methods_restricted = serializers.BooleanField(help_text="true when the member's role is limited.")
    can_apply_discount = serializers.BooleanField(
        help_text="false: any discount needs a manager's approval (discount_approval_id).",
    )
    max_discount_percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, allow_null=True,
        help_text="Most this member can take off a sale alone (%). null = no cap.",
    )
    receipt_message = serializers.CharField(allow_blank=True, help_text="Print at the foot of receipts.")


class BusinessSettingsUpdateSerializer(serializers.Serializer):
    """PATCH business-settings/: send only what changes."""

    default_payment_terms_days = serializers.IntegerField(
        required=False, min_value=0, max_value=365, help_text="Given to new customers. 0 = due on the day.",
    )
    max_discount_percent = serializers.DecimalField(
        required=False, allow_null=True, max_digits=5, decimal_places=2,
        min_value=Decimal("0"), max_value=Decimal("100"),
        help_text="Most a cashier can take off a sale alone (%). null = no cap. Members holding "
                  "APPROVE_REQUESTS aren't capped; above the cap others need an approval.",
    )
    receipt_message = serializers.CharField(required=False, allow_blank=True, max_length=500)
    receiving_requires_expiry = serializers.BooleanField(required=False)
    auto_generate_sku = serializers.BooleanField(required=False)
    sku_prefix = serializers.CharField(required=False, allow_blank=True, max_length=10)
    default_minimum_stock_level = serializers.IntegerField(required=False, min_value=0)
    expiry_warning_days = serializers.IntegerField(
        required=False, min_value=1, max_value=365,
        help_text="Days before expiry that batches show as expiring (alerts, dashboard, reports).",
    )
    payment_methods_by_role = serializers.DictField(
        required=False, child=serializers.ListField(child=serializers.CharField(), allow_null=True),
        help_text="{role id: [methods]} for the roles to restrict; null for a role removes its restriction. "
                  "Replaces the whole map. Owner and Administrator can't be restricted.",
    )


class NumberingUpdateSerializer(serializers.Serializer):
    prefix = serializers.CharField(required=False, allow_blank=True, max_length=20)
    padding = serializers.IntegerField(required=False)
    next_number = serializers.IntegerField(required=False, min_value=1,
                                           help_text="Can move forward only.")


class TaxCategorySerializer(serializers.ModelSerializer):
    effective_rate = serializers.SerializerMethodField(
        help_text="The rate products in this category are charged: 0 when exempt or non-taxable, "
                  "the business's default rate when `rate` is empty.",
    )
    product_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = TaxCategory
        fields = ["id", "name", "tax_config", "rate", "effective_rate", "description", "is_active",
                  "product_count", "created_at", "updated_at"]
        read_only_fields = ["id", "effective_rate", "product_count", "created_at", "updated_at"]

    def get_effective_rate(self, obj) -> str:
        if obj.tax_config != TaxConfigChoices.TAXABLE:
            return "0.00"
        rate = obj.rate if obj.rate is not None else obj.organization.default_tax_rate
        return f"{Decimal(str(rate or 0)):.2f}"


class TaxCategoryWriteSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=60)
    tax_config = serializers.ChoiceField(choices=TaxConfigChoices.choices, default=TaxConfigChoices.TAXABLE)
    rate = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, allow_null=True,
                                    min_value=Decimal("0"), max_value=Decimal("100"))
    description = serializers.CharField(required=False, allow_blank=True, max_length=255)
    is_active = serializers.BooleanField(required=False)

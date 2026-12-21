from __future__ import annotations

from decimal import Decimal

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from core.applications.payment.models import InvoicePayment
from core.helper.serializer_fields import PaymentMethodField

MONEY = {"max_digits": 12, "decimal_places": 2}
MAX_REFERENCE_LENGTH = 100
MAX_NOTE_LENGTH = 500


class _PaymentPartySerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)


class _PaymentUserSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.SerializerMethodField()

    def get_name(self, user) -> str:
        return getattr(user, "name", "") or user.email


class _InvoiceRefSerializer(serializers.Serializer):
    """The invoice as it is now (not as it was when this payment was made)."""

    id = serializers.CharField(read_only=True)
    invoice_number = serializers.CharField(read_only=True)
    status = serializers.CharField(read_only=True)
    total = serializers.DecimalField(read_only=True, **MONEY)
    amount_paid = serializers.DecimalField(read_only=True, **MONEY)
    credited_amount = serializers.DecimalField(read_only=True, **MONEY)
    balance_due = serializers.SerializerMethodField()
    due_date = serializers.DateField(read_only=True)

    @extend_schema_field(serializers.DecimalField(**MONEY))
    def get_balance_due(self, invoice) -> str:
        balance = max(invoice.balance_due, Decimal("0.00"))
        return serializers.DecimalField(**MONEY).to_representation(balance)


class _SplitPartSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    receipt_number = serializers.CharField(read_only=True)
    method = serializers.CharField(source="payment.method", read_only=True)
    amount = serializers.DecimalField(read_only=True, **MONEY)
    reference = serializers.CharField(source="payment.reference", read_only=True)
    is_voided = serializers.BooleanField(read_only=True)


class PaymentSerializer(serializers.ModelSerializer):
    """A customer payment. It is also the receipt (`receipt_number`)."""

    method = serializers.CharField(source="payment.method", read_only=True)
    reference = serializers.CharField(source="payment.reference", read_only=True)
    currency = serializers.CharField(source="payment.currency", read_only=True)
    note = serializers.CharField(source="payment.description", read_only=True)
    invoice = _InvoiceRefSerializer(read_only=True)
    customer = _PaymentPartySerializer(source="invoice.customer", read_only=True)
    location = _PaymentPartySerializer(source="invoice.warehouse", read_only=True)
    received_by = _PaymentUserSerializer(source="sales_rep", read_only=True, allow_null=True)
    voided_by = _PaymentUserSerializer(read_only=True, allow_null=True)
    split_parts = serializers.SerializerMethodField(
        help_text="For a split payment (`tender_group` set): every part paid together, this one included, "
                  "for printing them on one receipt. Empty otherwise.",
    )

    class Meta:
        model = InvoicePayment
        fields = [
            "id", "receipt_number", "amount", "currency", "method", "reference", "note",
            "balance_after", "invoice", "customer", "location", "received_by",
            "received_on", "is_voided", "voided_at", "voided_by", "void_reason",
            "tender_group", "split_parts",
        ]
        read_only_fields = fields

    @extend_schema_field(_SplitPartSerializer(many=True))
    def get_split_parts(self, receipt) -> list:
        if not receipt.tender_group:
            return []
        rows = (
            InvoicePayment.objects.filter(tender_group=receipt.tender_group, invoice_id=receipt.invoice_id)
            .select_related("payment").order_by("received_on", "receipt_number")
        )
        return _SplitPartSerializer(rows, many=True).data


class RecordedPaymentSerializer(PaymentSerializer):
    """Response of `POST /payments/`: the payment plus the cash change to hand back."""

    change_due = serializers.DecimalField(read_only=True, **MONEY)
    replayed = serializers.BooleanField(read_only=True)

    class Meta(PaymentSerializer.Meta):
        fields = [*PaymentSerializer.Meta.fields, "change_due", "replayed"]
        read_only_fields = fields


class PaymentPartSerializer(serializers.Serializer):
    """One part of a split payment."""

    method = PaymentMethodField()
    amount = serializers.DecimalField(min_value=Decimal("0.01"), **MONEY)
    reference = serializers.CharField(required=False, allow_blank=True, default="", max_length=MAX_REFERENCE_LENGTH)


class PaymentCreateSerializer(serializers.Serializer):
    invoice_id = serializers.UUIDField(help_text="The invoice being paid (from GET /invoices/).")
    method = PaymentMethodField(required=False)
    payments = PaymentPartSerializer(
        many=True,
        required=False,
        help_text=(
            "Split payment: 2 to 5 parts with different methods, e.g. part cash and part transfer. Send "
            "instead of `method`/`amount`/`reference`. Each part becomes its own receipt line; they share "
            "`tender_group`. Only cash can go above the balance (the extra is `change_due`)."
        ),
    )
    amount = serializers.DecimalField(
        required=False,
        allow_null=True,
        min_value=Decimal("0.01"),
        **MONEY,
        help_text=(
            "Amount received. Leave out to pay the whole balance. Cash above the balance is "
            "allowed (the extra comes back as `change_due`); any other method above the balance is refused."
        ),
    )
    reference = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=MAX_REFERENCE_LENGTH,
        help_text=(
            "Bank/POS/transfer reference. It identifies the payment: resending the same reference for the "
            "same invoice returns the original instead of paying twice. Generated when left out."
        ),
    )
    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=MAX_NOTE_LENGTH)

    def validate(self, attrs):
        unknown = sorted(set(self.initial_data) - set(self.fields))
        if unknown:
            raise serializers.ValidationError({key: ["Unknown field."] for key in unknown})
        parts = attrs.get("payments")
        if parts:
            clashing = [key for key in ("method", "amount") if attrs.get(key) not in (None, "")]
            if attrs.get("reference"):
                clashing.append("reference")
            if clashing:
                raise serializers.ValidationError(
                    {key: ["Send this on each part of `payments` instead."] for key in clashing})
            attrs["payments"] = tuple(dict(part) for part in parts)
        elif not attrs.get("method"):
            raise serializers.ValidationError({"method": ["This field is required."]})
        else:
            attrs.pop("payments", None)
        return attrs


class PaymentReverseSerializer(serializers.Serializer):
    """Body of a payment reversal (customer or supplier) and of a supplier invoice void."""

    reason = serializers.CharField(
        max_length=MAX_NOTE_LENGTH,
        help_text="Why (e.g. 'Transfer bounced'). Required; kept in the audit log.",
    )

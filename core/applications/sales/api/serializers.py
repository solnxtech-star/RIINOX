from decimal import Decimal
from rest_framework import serializers
from drf_spectacular.utils import extend_schema_field
from core.applications.invoice.api.serializers.invoice_serializers import CreditNoteRefSerializer
from core.applications.invoice.models import CreditNote
from core.applications.sales.models import Sale, SaleItem, SaleReturn, SaleReturnItem
from core.helper.serializer_fields import PaymentMethodField


def _nonzero(value) -> bool:
    if value in (None, ""):
        return False
    try:
        return Decimal(str(value)) != 0
    except Exception:  # noqa: BLE001 - any non-numeric value is "sent"
        return True


def _client_tax_fields(data) -> list[str]:
    """Names of tax fields the client sent with a non-zero value."""
    sent = []
    if hasattr(data, "get"):
        if _nonzero(data.get("tax_amount")):
            sent.append("tax_amount")
        items = data.get("items") or []
        for index, item in enumerate(items if isinstance(items, list) else []):
            for field in ("tax", "tax_rate"):
                if hasattr(item, "get") and _nonzero(item.get(field)):
                    sent.append(f"items[{index}].{field}")
    return sent

class SaleItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaleItem
        fields = [
            'id', 'sale', 'product', 'variant', 'product_name', 'product_sku',
            'quantity', 'returned_quantity', 'unit_name', 'unit_display_name', 'unit_multiplier',
            'unit_price', 'discount', 'bulk_discount', 'discount_type', 'tax', 'tax_rate', 'total'
        ]
        read_only_fields = ['total', 'returned_quantity', 'unit_multiplier', 'bulk_discount', 'unit_display_name']
        extra_kwargs = {  # noqa: RUF012
            'unit_display_name': {
                'help_text': "The product's own name for the unit when sold (e.g. \"Display tray (12 sachets)\"). "
                             "Show it instead of the unit label when not empty.",
            },
            'bulk_discount': {
                'help_text': "The part of `discount` from the product's bulk discount rules (applied "
                             "automatically). 0 when no rule applied.",
            },
        }

class SaleItemCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaleItem
        # No tax fields: tax is calculated by the server (PRD §39), see SaleCreateSerializer.
        fields = [
            'product', 'variant', 'quantity',
            'unit_name', 'unit_price', 'discount', 'discount_type',
        ]
        extra_kwargs = {
            'variant': {'required': False, 'allow_null': True},
            'unit_name': {'required': False},
            'unit_price': {'required': False},
            'discount': {'required': False},
            'discount_type': {'required': False},
        }

class SaleInvoiceLinkSerializer(serializers.Serializer):
    """Schema only: the sale's current invoice."""

    id = serializers.CharField()
    invoice_number = serializers.CharField()
    status = serializers.CharField()


class SalePaymentLineSerializer(serializers.Serializer):
    """One payment line (receipt) on the sale's invoice."""

    id = serializers.CharField(read_only=True)
    receipt_number = serializers.CharField(read_only=True)
    method = serializers.CharField(source="payment.method", read_only=True)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    reference = serializers.CharField(source="payment.reference", read_only=True)
    tender_group = serializers.UUIDField(read_only=True, allow_null=True)
    received_on = serializers.DateTimeField(read_only=True)
    is_voided = serializers.BooleanField(read_only=True)


VOIDED_INVOICE_STATUS = "cancelled"


def current_invoice(sale):
    """
    The sale's live invoice: the newest one that is not voided. A sale can have
    several when an invoice was voided and corrected; if every one was voided,
    the newest. None when the sale was never invoiced. Uses the prefetched
    `invoices` when present (Sale.objects.with_details()).
    """
    invoices = sorted(sale.invoices.all(), key=lambda inv: inv.created_at, reverse=True)
    live = [inv for inv in invoices if inv.status != VOIDED_INVOICE_STATUS]
    return (live or invoices or [None])[0]


class SaleSerializer(serializers.ModelSerializer):
    items = SaleItemSerializer(many=True, read_only=True)
    change_due = serializers.SerializerMethodField()
    invoice_id = serializers.SerializerMethodField(
        help_text="The sale's current invoice (the newest not voided). null when not invoiced.",
    )
    invoice = serializers.SerializerMethodField(
        help_text="Same invoice with its number and status, for links. null when not invoiced.",
    )
    payments = serializers.SerializerMethodField(
        help_text="Money received on the current invoice, oldest first: one line per method. Lines paid "
                  "together (a split payment) share `tender_group`. Reversed lines stay, with `is_voided`.",
    )

    class Meta:
        model = Sale
        fields = [
            'id', 'sale_id', 'organization', 'customer', 'warehouse', 'location',
            'sales_rep', 'payment_status', 'fulfillment_status', 'currency',
            'reference_number', 'due_date', 'billing_address', 'shipping_address',
            'subtotal', 'discount_amount', 'tax_amount', 'prices_include_tax', 'total', 'change_due', 'notes',
            'cancelled_at', 'cancelled_by', 'cancel_reason',
            'invoice_id', 'invoice', 'payments',
            'items', 'created_at'
        ]
        read_only_fields = [
            'sale_id', 'total', 'change_due', 'created_at',
            'cancelled_at', 'cancelled_by', 'cancel_reason'
        ]

    @extend_schema_field(serializers.CharField())
    def get_change_due(self, obj) -> str:
        val = getattr(obj, "change_due", Decimal("0.00"))
        return f"{Decimal(str(val)):.2f}"

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_invoice_id(self, obj):
        invoice = current_invoice(obj)
        return str(invoice.pk) if invoice else None

    @extend_schema_field(SaleInvoiceLinkSerializer(allow_null=True))
    def get_invoice(self, obj):
        invoice = current_invoice(obj)
        if invoice is None:
            return None
        return {"id": str(invoice.pk), "invoice_number": invoice.invoice_number, "status": invoice.status}

    @extend_schema_field(SalePaymentLineSerializer(many=True))
    def get_payments(self, obj):
        invoice = current_invoice(obj)
        if invoice is None:
            return []
        rows = sorted(invoice.payments.all(), key=lambda row: row.received_on)
        return SalePaymentLineSerializer(rows, many=True).data


class SaleCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class SalePaymentTenderSerializer(serializers.Serializer):
    amount = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, allow_null=True
    )
    method = PaymentMethodField()
    reference = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")


class SaleCreateSerializer(serializers.ModelSerializer):
    items = SaleItemCreateSerializer(many=True)
    payment = SalePaymentTenderSerializer(required=False, allow_null=True)
    payments = SalePaymentTenderSerializer(
        many=True, required=False,
        help_text="Split payment: 2 to 5 parts with different methods, e.g. part cash and part transfer. "
                  "Every part needs an amount. Use instead of `payment`, not with it.",
    )
    credit_approval_id = serializers.UUIDField(
        required=False, allow_null=True, write_only=True,
        help_text="Approved request (POST approvals/, action invoice.credit_override) that lets this sale "
                  "go past the customer's credit limit. Only for the person who asked; used once.",
    )
    discount_approval_id = serializers.UUIDField(
        required=False, allow_null=True, write_only=True,
        help_text="Approved request (POST approvals/, action invoice.discount) for a discount above the "
                  "business's cap, or by someone without APPLY_DISCOUNT. Only for the person who asked; used once.",
    )

    class Meta:
        model = Sale
        fields = [
            'organization', 'customer', 'warehouse', 'location',
            'sales_rep', 'currency',
            'reference_number', 'due_date', 'billing_address', 'shipping_address',
            'discount_amount', 'notes', 'items', 'payment', 'payments', 'credit_approval_id', 'discount_approval_id'
        ]
        extra_kwargs = {
            'organization': {'required': False},
            'customer': {
                'required': False,
                'allow_null': True,
                'help_text': "Leave out for an anonymous counter sale: the organization's Walk-in Customer is "
                             "used, and the sale must then be paid in full.",
            },
            'sales_rep': {'required': False},
            'warehouse': {'required': False, 'allow_null': True},
            'location': {'required': False, 'allow_null': True},
            # No default: the sale takes the organization's currency (a hard-coded NGN default made
            # every sale of a non-naira shop fail when its invoice was issued).
            'currency': {'required': False},
        }

    def to_internal_value(self, data):
        # Tax is calculated by the server from the products' and organization's tax
        # settings (PRD §39). DRF would silently drop these fields, hiding a client
        # bug, so a non-zero value is refused explicitly. 0 / null / absent are fine.
        sent = _client_tax_fields(data)
        if sent:
            raise serializers.ValidationError(
                {
                    field: [
                        "Tax is calculated by the server; don't send it. Configure tax on the "
                        "product (tax_config, tax_rate) or the organization (default_tax_rate)."
                    ]
                    for field in sent
                }
            )
        return super().to_internal_value(data)


    def validate(self, attrs):
        attrs = super().validate(attrs)
        request = self.context.get("request")
        view = self.context.get("view")
        user = getattr(request, "user", None)
        url_org = getattr(view, "organization", None) if view else None

        if url_org and attrs.get("organization") and attrs["organization"].id != url_org.id:
            raise serializers.ValidationError({"organization": "Organization does not match URL path."})

        org = attrs.get("organization") or url_org or (self.instance.organization if self.instance else None)
        if org and not attrs.get("organization"):
            attrs["organization"] = org

        if org:
            customer = attrs.get("customer")
            if customer and customer.organization_id != org.id:
                raise serializers.ValidationError({"customer": "Customer does not belong to this organization."})

            warehouse = attrs.get("warehouse")
            if warehouse and warehouse.organization_id != org.id:
                raise serializers.ValidationError({"warehouse": "Warehouse does not belong to this organization."})

            location = attrs.get("location")
            if location and hasattr(location, "warehouse") and location.warehouse.organization_id != org.id:
                raise serializers.ValidationError({"location": "Location does not belong to this organization."})

            items = attrs.get("items", [])
            for item in items:
                prod = item.get("product")
                if prod and prod.organization_id != org.id:
                    raise serializers.ValidationError({"items": f"Product '{prod.name}' does not belong to this organization."})

        if org and user and user.is_authenticated:
            from core.applications.users.services import has_org_permission
            from core.helper.enums import PermissionCode

            has_discount = False
            discount_amount = attrs.get("discount_amount")
            if discount_amount and discount_amount > 0:
                has_discount = True

            items = attrs.get("items", [])
            for item in items:
                item_discount = item.get("discount")
                if item_discount and item_discount > 0:
                    has_discount = True
                    break

            # With an approval the service checks it (business.services.check_discount).
            if has_discount and not attrs.get("discount_approval_id"):
                if not has_org_permission(user, org, PermissionCode.APPLY_DISCOUNT):
                    raise serializers.ValidationError(
                        {"discount_amount": "You do not have permission to apply discounts in this organization."}
                    )
        return attrs

class SaleReturnItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaleReturnItem
        fields = ['id', 'sale_return', 'sale_item', 'quantity', 'refund_amount', 'condition', 'restock_action']

class SaleReturnItemCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = SaleReturnItem
        fields = ['sale_item', 'quantity', 'condition', 'restock_action']

class SaleReturnSerializer(serializers.ModelSerializer):
    items = SaleReturnItemSerializer(many=True, read_only=True)
    requested_by_name = serializers.SerializerMethodField()
    reviewed_by_name = serializers.SerializerMethodField()
    credit_note = serializers.SerializerMethodField(
        help_text="The credit note issued when the return was completed. null while pending, "
                  "rejected or cancelled, and for returns completed before credit notes existed.",
    )

    class Meta:
        model = SaleReturn
        fields = [
            'id', 'original_sale', 'organization', 'return_reason', 'refund_amount', 'refund_method', 'status',
            'items', 'requested_by', 'requested_by_name', 'reviewed_by', 'reviewed_by_name', 'reviewed_at',
            'rejection_reason', 'completed_at', 'credit_note', 'created_at',
        ]
        read_only_fields = fields

    @extend_schema_field(CreditNoteRefSerializer(allow_null=True))
    def get_credit_note(self, obj):
        note = CreditNote.objects.filter(sale_return=obj).select_related("invoice").first()
        return CreditNoteRefSerializer(note).data if note else None

    @staticmethod
    def _name(user):
        return (getattr(user, "name", "") or getattr(user, "email", "")) if user else None

    def get_requested_by_name(self, obj) -> str | None:
        return self._name(obj.requested_by)

    def get_reviewed_by_name(self, obj) -> str | None:
        return self._name(obj.reviewed_by)


class SaleReturnRejectSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000, trim_whitespace=True)


class SaleReturnCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000, trim_whitespace=True, required=False, allow_blank=True)

class SaleReturnCreateSerializer(serializers.ModelSerializer):
    items = SaleReturnItemCreateSerializer(many=True)

    class Meta:
        model = SaleReturn
        fields = ['original_sale', 'organization', 'return_reason', 'refund_method', 'items']
        extra_kwargs = {
            'organization': {'required': False},
        }

    def validate(self, attrs):
        attrs = super().validate(attrs)
        view = self.context.get("view")
        url_org = getattr(view, "organization", None) if view else None

        if url_org and attrs.get("organization") and attrs["organization"].id != url_org.id:
            raise serializers.ValidationError({"organization": "Organization does not match URL path."})

        org = attrs.get("organization") or url_org or (self.instance.organization if self.instance else None)
        if org and not attrs.get("organization"):
            attrs["organization"] = org

        original_sale = attrs.get("original_sale")

        if org and original_sale:
            if original_sale.organization_id != org.id:
                raise serializers.ValidationError({"original_sale": "Original sale does not belong to this organization."})

        items = attrs.get("items", [])
        if original_sale:
            valid_sale_item_ids = set(original_sale.items.values_list("id", flat=True))
            for item in items:
                sale_item = item.get("sale_item")
                if sale_item and sale_item.id not in valid_sale_item_ids:
                    raise serializers.ValidationError({"items": "Sale item does not belong to the original sale."})

        return attrs

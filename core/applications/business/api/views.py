from __future__ import annotations

from django.db import transaction
from django.db.models import Count
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.applications.business import services
from core.applications.business.api.permissions import SettingsPermission, TaxCategoryPermission
from core.applications.business.api.serializers import (
    BusinessSettingsSerializer,
    BusinessSettingsUpdateSerializer,
    NumberingSerializer,
    NumberingUpdateSerializer,
    TaxCategorySerializer,
    TaxCategoryWriteSerializer,
    TillSettingsSerializer,
)
from core.applications.business.models import TaxCategory
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.context import AuditContext
from core.applications.notification.audit.services import record as audit_record
from core.applications.users.permissions import OrganizationScopedMixin
from core.helper.enums import PaymentMethod

TAG = ["Business settings"]


class _OrgMixin(OrganizationScopedMixin):
    def _org(self):
        organization = self.organization
        if organization is None:
            raise NotFound("Organization not found.")
        return organization


def _numbering(organization) -> list[dict]:
    from core.applications.invoice.models import DocumentSequence
    from core.applications.invoice.services.documents import (
        TEMPLATE_TYPES,
        format_document_number,
        seed_document_sequences,
    )

    rows = list(DocumentSequence.objects.filter(organization=organization).order_by("document_type"))
    if len(rows) < len(TEMPLATE_TYPES.values):  # older businesses: create the missing rows once
        seed_document_sequences(organization)
        rows = list(DocumentSequence.objects.filter(organization=organization).order_by("document_type"))
    return [
        {"document_type": seq.document_type, "prefix": seq.prefix, "padding": seq.padding,
         "next_number": seq.next_number,
         "next_preview": format_document_number(seq.prefix, seq.next_number, seq.padding)}
        for seq in rows
    ]


def _settings_payload(organization) -> dict:
    from core.applications.invoice.services.documents import can_customize_numbering
    from core.applications.users.models import Role

    row = services.get_settings(organization)
    roles = {str(role.pk).replace("-", ""): role.name for role in Role.objects.filter(organization=organization)}
    return {
        "default_payment_terms_days": row.default_payment_terms_days,
        "max_discount_percent": row.max_discount_percent,
        "receipt_message": row.receipt_message,
        "receiving_requires_expiry": row.receiving_requires_expiry,
        "document_numbering": _numbering(organization),
        "can_customize_numbering": can_customize_numbering(organization),
        "auto_generate_sku": row.auto_generate_sku,
        "sku_prefix": row.sku_prefix,
        "default_minimum_stock_level": row.default_minimum_stock_level,
        "expiry_warning_days": services.expiry_warning_days(organization),
        "payment_methods_by_role": [
            {"role_id": role_id, "role_name": roles.get(role_id.replace("-", ""), ""), "methods": methods}
            for role_id, methods in sorted(row.payment_methods_by_role.items())
        ],
        "available_payment_methods": [{"value": value, "label": str(label)} for value, label in PaymentMethod.choices],
        "updated_at": row.updated_at,
    }


class BusinessSettingsView(_OrgMixin, APIView):
    permission_classes = [IsAuthenticated, SettingsPermission]

    @extend_schema(
        tags=TAG, summary="Business settings",
        description=(
            "Sales, purchasing, product, inventory and payment defaults the server applies:\n\n"
            "* `default_payment_terms_days`: given to new customers.\n"
            "* `max_discount_percent`: most a cashier can take off a sale alone; above it they need an approval "
            "(`discount_approval_id`). Members holding `APPROVE_REQUESTS` aren't capped.\n"
            "* `receipt_message`: printed on receipts.\n"
            "* `receiving_requires_expiry`: receiving batch-tracked goods needs an expiry date.\n"
            "* `document_numbering`: prefixes and counters (change with PATCH .../numbering/{document_type}/).\n"
            "* `auto_generate_sku`, `sku_prefix`, `default_minimum_stock_level`: used when creating products.\n"
            "* `expiry_warning_days`: the Batch/Expiry alert, dashboard and reports.\n"
            "* `payment_methods_by_role`: methods each restricted role may take, at checkout and when recording "
            "payments.\n\n**Permission:** `VIEW_SETTINGS`."
        ),
        responses={200: BusinessSettingsSerializer},
    )
    def get(self, request, *args, **kwargs):
        return Response(BusinessSettingsSerializer(_settings_payload(self._org())).data)

    @extend_schema(
        tags=TAG, summary="Change business settings",
        description="Send only what changes. Audited. **Permission:** `EDIT_SETTINGS`.",
        request=BusinessSettingsUpdateSerializer,
        responses={200: BusinessSettingsSerializer},
    )
    def patch(self, request, *args, **kwargs):
        organization = self._org()
        body = BusinessSettingsUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        services.update_settings(
            organization, actor=request.user, changes=dict(body.validated_data),
            audit_context=AuditContext.from_request(request),
        )
        return Response(BusinessSettingsSerializer(_settings_payload(organization)).data)


class TillSettingsView(_OrgMixin, APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAG, summary="My till settings",
        description=(
            "The settings the signed-in member's till needs: the payment methods they may take, whether and how "
            "much they may discount alone, and the receipt message. Any member of the business may call it "
            "(no settings permission needed)."
        ),
        responses={200: TillSettingsSerializer},
    )
    def get(self, request, *args, **kwargs):
        return Response(TillSettingsSerializer(services.till_settings(request.user, self._org())).data)


class NumberingView(_OrgMixin, APIView):
    permission_classes = [IsAuthenticated, SettingsPermission]

    @extend_schema(
        tags=TAG, summary="Change a document number series",
        description=(
            "`document_type`: invoice, receipt, quote or credit_note. `prefix` (A-Z, 0-9, '-', '/'), `padding` "
            "(digits) and `next_number` (forward only, so no number is issued twice). Applies to new documents "
            "only. `403 FEATURE_NOT_AVAILABLE` on plans without custom numbering. Audited.\n\n"
            "**Permission:** `EDIT_SETTINGS`."
        ),
        request=NumberingUpdateSerializer,
        responses={200: NumberingSerializer},
    )
    @transaction.atomic
    def patch(self, request, document_type=None, *args, **kwargs):
        from core.applications.invoice.services.documents import format_document_number, update_sequence_settings

        organization = self._org()
        body = NumberingUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        before = next((row for row in _numbering(organization) if row["document_type"] == document_type), None)
        sequence = update_sequence_settings(organization, document_type, **body.validated_data)
        after = {"document_type": sequence.document_type, "prefix": sequence.prefix, "padding": sequence.padding,
                 "next_number": sequence.next_number,
                 "next_preview": format_document_number(sequence.prefix, sequence.next_number, sequence.padding)}
        audit_record(
            action=AuditAction.DOCUMENT_NUMBERING_UPDATED, organization=organization, actor=request.user,
            resource=organization, previous_values=before, new_values=after,
            context=AuditContext.from_request(request),
        )
        return Response(NumberingSerializer(after).data)


@extend_schema(tags=TAG)
class TaxCategoryViewSet(_OrgMixin, viewsets.ModelViewSet):
    """Shared tax schemes. Read: `VIEW_PRODUCTS`. Create, change, delete: `EDIT_SETTINGS`."""

    permission_classes = [IsAuthenticated, TaxCategoryPermission]
    serializer_class = TaxCategorySerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    queryset = TaxCategory.objects.none()

    def get_queryset(self):
        if self.organization is None:
            return TaxCategory.objects.none()
        queryset = (
            TaxCategory.objects.filter(organization=self.organization).select_related("organization")
            .annotate(product_count=Count("products"))
        )
        if self.request.query_params.get("active") in ("1", "true"):
            queryset = queryset.filter(is_active=True)
        return queryset.order_by("name")

    def _read(self, category, code=status.HTTP_200_OK):
        return Response(TaxCategorySerializer(self.get_queryset().get(pk=category.pk)).data, status=code)

    @extend_schema(
        summary="Add a tax category",
        description="e.g. `{\"name\": \"VAT 7.5%\", \"tax_config\": \"taxable\", \"rate\": \"7.50\"}` or "
                    "`{\"name\": \"Exempt (basic food)\", \"tax_config\": \"exempt\"}`. An empty `rate` follows the "
                    "business's default rate. Products pick one with `tax_category_id`; the category's scheme then "
                    "wins over the product's own tax settings.",
        request=TaxCategoryWriteSerializer, responses={201: TaxCategorySerializer},
    )
    def create(self, request, *args, **kwargs):
        organization = self._org()
        body = TaxCategoryWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        category = services.create_tax_category(organization, actor=request.user, data=dict(body.validated_data),
                                                audit_context=AuditContext.from_request(request))
        return self._read(category, status.HTTP_201_CREATED)

    @extend_schema(
        summary="Change a tax category",
        description="Every product in the category follows the new rate from the next sale. Past sales and "
                    "invoices keep the tax they were charged.",
        request=TaxCategoryWriteSerializer, responses={200: TaxCategorySerializer},
    )
    def partial_update(self, request, *args, **kwargs):
        category = self.get_object()
        body = TaxCategoryWriteSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        category = services.update_tax_category(category, actor=request.user, changes=dict(body.validated_data),
                                                audit_context=AuditContext.from_request(request))
        return self._read(category)

    @extend_schema(
        summary="Delete a tax category",
        description="Only when no product uses it (`409 TAX_CATEGORY_IN_USE`); otherwise set `is_active: false`.",
    )
    def destroy(self, request, *args, **kwargs):
        category = self.get_object()
        services.delete_tax_category(category, actor=request.user, audit_context=AuditContext.from_request(request))
        return Response(status=status.HTTP_204_NO_CONTENT)

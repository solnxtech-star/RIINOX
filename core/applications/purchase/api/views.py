import csv

from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import HttpResponse
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema

from core.applications.approvals import services as approvals

from core.applications.inventory.services import get_purchase_stock_activity
from core.applications.invoice.models import PurchaseInvoice
from core.applications.invoice.services.purchase_invoices import void_purchase_invoice
from core.applications.notification.audit.context import AuditContext
from core.applications.payment.api.serializers import PaymentReverseSerializer
from core.applications.payment.models import PurchasePayment
from core.applications.payment.services.reversals import reverse_purchase_payment
from core.applications.products.models import ProductBatch
from core.applications.purchase.api.permissions import PurchasePermission
from core.applications.purchase.api.schemas import purchase_schema
from core.applications.purchase.api.serializers import (
    PurchaseCancelSerializer,
    PurchaseCreateSerializer,
    PurchaseSendSerializer,
    PurchaseSubmitSerializer,
    SupplierResponseSerializer,
    PurchaseInvoiceCreateSerializer,
    PurchaseInvoiceSerializer,
    PurchasePaymentCreateSerializer,
    PurchasePaymentSerializer,
    PurchaseReceiveSerializer,
    PurchaseReturnCreateSerializer,
    PurchaseReturnSerializer,
    PurchaseSerializer,
    PurchaseStockActivitySerializer,
    PurchaseSummarySerializer,
    PurchaseUpdateSerializer,
)
from core.applications.purchase.dispatch import record_supplier_response, send_purchase_order
from core.applications.purchase.filters import PurchaseFilterSet
from core.applications.purchase.pdf import build_purchase_pdf, purchase_pdf_filename
from core.applications.purchase.models import Purchase, PurchaseReturn
from core.applications.purchase.services import (
    PurchaseInvoiceInput,
    PurchasePaymentInput,
    cancel_purchase_order,
    create_purchase_order,
    create_purchase_return,
    delete_purchase_order,
    get_purchase_summary,
    receive_purchase_order,
    record_purchase_invoice,
    record_supplier_payment,
    update_purchase_order,
)
from core.applications.users.permissions import OrganizationScopedMixin
from core.helper.custom_exceptions import BusinessRuleError


@purchase_schema
class PurchaseViewSet(OrganizationScopedMixin, viewsets.ModelViewSet):
    queryset = Purchase.objects.none()
    permission_classes = [IsAuthenticated, PurchasePermission]
    filter_backends = [
        DjangoFilterBackend,
        filters.SearchFilter,
        filters.OrderingFilter,
    ]
    filterset_class = PurchaseFilterSet
    search_fields = [
        "purchase_number",
        "vendor__company_name",
        "vendor_invoice_number",
        "notes",
    ]
    ordering_fields = [
        "created_at",
        "order_date",
        "delivery_date",
        "purchase_number",
        "status",
        "payment_status",
        "amount_paid",
    ]
    ordering = ["-created_at"]

    def get_queryset(self):
        user = self.request.user
        org = self.organization
        if not org:
            return Purchase.objects.none()
        queryset = Purchase.objects.for_organization(org).for_user(user).with_details()
        # Every action (receive, invoice, payments, returns) goes through get_object(),
        # so this one line also scopes them to the caller's locations.
        return self.scope_to_locations(queryset, field="warehouse")

    def get_serializer_class(self):
        is_post = self.request.method == "POST"
        serializer_map = {
            "create": PurchaseCreateSerializer,
            "update": PurchaseUpdateSerializer,
            "partial_update": PurchaseUpdateSerializer,
            "summary": PurchaseSummarySerializer,
            "cancel": PurchaseCancelSerializer,
            "receive": PurchaseReceiveSerializer,
            "purchase_invoice": PurchaseInvoiceCreateSerializer if is_post else PurchaseInvoiceSerializer,
            "payments": PurchasePaymentCreateSerializer if is_post else PurchasePaymentSerializer,
            "returns": PurchaseReturnCreateSerializer if is_post else PurchaseReturnSerializer,
            "stock_activity": PurchaseStockActivitySerializer,
        }
        return serializer_map.get(self.action, PurchaseSerializer)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated_data = dict(serializer.validated_data)
        items_data = validated_data.pop("items", [])
        validated_data.pop("organization", None)
        ordered_by = validated_data.pop("ordered_by", None) or request.user
        vendor = validated_data.pop("vendor")
        warehouse = validated_data.pop("warehouse")
        self.location_scope.require(warehouse)  # goods are received into this location

        purchase = create_purchase_order(
            organization=self.organization,
            ordered_by=ordered_by,
            vendor=vendor,
            warehouse=warehouse,
            items_data=items_data,
            audit_context=AuditContext.from_request(request),
            **validated_data,
        )
        output = PurchaseSerializer(purchase, context=self.get_serializer_context())
        return Response(output.data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        validated_data = dict(serializer.validated_data)
        items_data = validated_data.pop("items", None)
        validated_data.pop("organization", None)
        if validated_data.get("warehouse") is not None:
            self.location_scope.require(validated_data["warehouse"])  # moving it needs the new location too

        purchase = update_purchase_order(
            purchase=instance,
            actor=request.user,
            items_data=items_data,
            audit_context=AuditContext.from_request(request),
            **validated_data,
        )
        output = PurchaseSerializer(purchase, context=self.get_serializer_context())
        return Response(output.data, status=status.HTTP_200_OK)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        delete_purchase_order(
            purchase=instance,
            actor=request.user,
            audit_context=AuditContext.from_request(request),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["get"], url_path="summary")
    def summary(self, request, *args, **kwargs):
        # Same scope as the list beside it: the caller's locations (and ?location=).
        data = get_purchase_summary(
            self.organization,
            queryset=self.scope_to_locations(Purchase.objects.all(), field="warehouse"),
        )
        serializer = PurchaseSummarySerializer(data)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=False, methods=["get"], url_path="export")
    def export(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="purchase_orders.csv"'
        writer = csv.writer(response)
        writer.writerow(
            [
                "Purchase Number",
                "Supplier",
                "Warehouse",
                "Order Date",
                "Delivery Date",
                "Status",
                "Payment Status",
                "Ordered Value",
                "Total Received Value",
                "Amount Paid",
                "Balance Due",
                "Vendor Invoice Number",
                "Created At",
            ]
        )
        # Chunks of 500 (prefetches run per chunk): memory stays flat however many orders there are.
        for po in queryset.iterator(chunk_size=500):
            writer.writerow(
                [
                    po.purchase_number,
                    po.vendor.company_name if po.vendor else "",
                    po.warehouse.name if po.warehouse else "",
                    po.order_date or "",
                    po.delivery_date or "",
                    po.status,
                    po.payment_status,
                    f"{po.ordered_value:.2f}",
                    f"{po.total_value:.2f}",
                    f"{po.amount_paid:.2f}",
                    f"{po.balance_due:.2f}",
                    po.vendor_invoice_number or "",
                    po.created_at.isoformat() if po.created_at else "",
                ]
            )
        return response

    @action(detail=True, methods=["post"], url_path="cancel")
    def cancel(self, request, *args, **kwargs):
        purchase = self.get_object()
        serializer = PurchaseCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cancelled = cancel_purchase_order(
            purchase=purchase,
            actor=request.user,
            reason=serializer.validated_data.get("reason", ""),
            audit_context=AuditContext.from_request(request),
        )
        output = PurchaseSerializer(cancelled, context=self.get_serializer_context())
        return Response(output.data, status=status.HTTP_200_OK)

    # ------------------------------------------------------------------ #
    # Approval and dispatch (separate steps)
    # ------------------------------------------------------------------ #
    def _fresh(self, purchase):
        fresh = Purchase.objects.with_details().get(pk=purchase.pk)
        return Response(PurchaseSerializer(fresh, context=self.get_serializer_context()).data)

    @extend_schema(
        tags=["Purchases"],
        summary="Send a purchase order for approval",
        description=(
            "For a draft whose total is at or above the business's approval threshold "
            "(GET approval-rules/). Creates a pending request (GET approvals/?purchase=<id>); the PO's "
            "`approval_status` becomes `pending`. Deciders approve or reject it with POST approvals/{id}/approve/ "
            "or .../reject/. Editing the order's total withdraws a pending request.\n\n"
            "Errors: `400 APPROVAL_NOT_REQUIRED` (under the threshold, already approved, or not a draft), "
            "`409 APPROVAL_ALREADY_PENDING`.\n\n**Permission:** `CREATE_PURCHASE`, and the PO's branch."
        ),
        request=PurchaseSubmitSerializer,
        responses={200: PurchaseSerializer},
    )
    @action(detail=True, methods=["post"], url_path="submit-for-approval")
    def submit_for_approval(self, request, *args, **kwargs):
        purchase = self.get_object()
        body = PurchaseSubmitSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        approvals.submit_purchase(
            purchase, actor=request.user, note=body.validated_data.get("note", ""),
            audit_context=AuditContext.from_request(request),
        )
        return self._fresh(purchase)

    @extend_schema(
        tags=["Purchases"],
        summary="Send the purchase order to the supplier",
        description=(
            "Separate from approval: if this fails, the approval stands and the PO stays unsent.\n\n"
            "* `via: email`: emails the PO as a PDF to the supplier's email (or `to`). Replies go to the business. "
            "`400 NO_RECIPIENT_EMAIL` if there is no address; `502 EMAIL_NOT_SENT` if it didn't go; "
            "`429` after 10 sends of one PO in a day.\n"
            "* `via: whatsapp | phone | in_person | other`: staff sent it themselves; this records when and how.\n\n"
            "A draft becomes `ordered` (order date today if empty). An ordered PO can be sent again (clears the "
            "previous supplier answer). Sets `sent_at`, `sent_via`, `sent_to`, `sent_by_name`.\n\n"
            "`409 PURCHASE_APPROVAL_REQUIRED` if the PO needs approval and isn't approved for its current total.\n\n"
            "**Permission:** `CREATE_PURCHASE`, and the PO's branch."
        ),
        request=PurchaseSendSerializer,
        responses={200: PurchaseSerializer},
    )
    @action(detail=True, methods=["post"], url_path="send")
    def send(self, request, *args, **kwargs):
        purchase = self.get_object()
        body = PurchaseSendSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        send_purchase_order(
            purchase, actor=request.user, via=data["via"], to=data.get("to") or None,
            message=data.get("message", ""), audit_context=AuditContext.from_request(request),
        )
        return self._fresh(purchase)

    @extend_schema(
        tags=["Purchases"],
        summary="Record the supplier's answer",
        description=(
            "After the PO was sent: `accepted`, `declined` or `changes_requested` (with a `note` saying what). "
            "Recorded by staff; a declined order isn't cancelled automatically. Audited.\n\n"
            "**Permission:** `CREATE_PURCHASE`, and the PO's branch."
        ),
        request=SupplierResponseSerializer,
        responses={200: PurchaseSerializer},
    )
    @action(detail=True, methods=["post"], url_path="supplier-response")
    def supplier_response(self, request, *args, **kwargs):
        purchase = self.get_object()
        body = SupplierResponseSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        record_supplier_response(
            purchase, actor=request.user, response=body.validated_data["response"],
            note=body.validated_data.get("note", ""), audit_context=AuditContext.from_request(request),
        )
        return self._fresh(purchase)

    @extend_schema(
        tags=["Purchases"],
        summary="Purchase order PDF",
        description="The PO as the supplier sees it. `?download=1` to download instead of opening inline.\n\n"
                    "**Permission:** `VIEW_PURCHASES`, and the PO's branch.",
        parameters=[OpenApiParameter("download", OpenApiTypes.BOOL)],
        responses={(200, "application/pdf"): OpenApiTypes.BINARY},
    )
    @action(detail=True, methods=["get"], url_path="pdf")
    def pdf(self, request, *args, **kwargs):
        purchase = self.get_object()
        content = build_purchase_pdf(purchase)
        disposition = "attachment" if request.query_params.get("download") in ("1", "true") else "inline"
        response = HttpResponse(content, content_type="application/pdf")
        response["Content-Disposition"] = f'{disposition}; filename="{purchase_pdf_filename(purchase)}"'
        return response

    @action(detail=True, methods=["post"], url_path="receive")
    def receive(self, request, *args, **kwargs):
        purchase = self.get_object()
        serializer = PurchaseReceiveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            updated_purchase = receive_purchase_order(
                purchase=purchase,
                items_received=serializer.validated_data["items_received"],
                user=request.user,
                audit_context=AuditContext.from_request(request),
            )
            data = {
                "status": "received",
                "purchase_status": updated_purchase.status,
                "items_received_count": len(serializer.validated_data["items_received"]),
            }
            return Response(data, status=status.HTTP_200_OK)
        except BusinessRuleError:
            raise
        except Exception as exc:
            return Response(
                {"code": "RECEIVE_ERROR", "detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

    @action(detail=True, methods=["get", "post"], url_path="purchase-invoice")
    def purchase_invoice(self, request, *args, **kwargs):
        purchase = self.get_object()
        if request.method == "GET":
            invoices = (
                PurchaseInvoice.objects.for_organization(self.organization)
                .filter(purchase=purchase)
                .with_details()
            )
            serializer = PurchaseInvoiceSerializer(invoices, many=True, context=self.get_serializer_context())
            return Response(serializer.data, status=status.HTTP_200_OK)

        serializer = PurchaseInvoiceCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = dict(serializer.validated_data)
        items_list = validated.pop("items", None)
        inv = record_purchase_invoice(
            purchase=purchase,
            actor=request.user,
            payload=PurchaseInvoiceInput(lines=items_list, **validated),
            audit_context=AuditContext.from_request(request),
        )
        output = PurchaseInvoiceSerializer(inv, context=self.get_serializer_context())
        return Response(output.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get", "post"], url_path="payments")
    def payments(self, request, *args, **kwargs):
        purchase = self.get_object()
        if request.method == "GET":
            payments_qs = (
                PurchasePayment.objects.filter(purchase=purchase)
                .select_related("payment", "recorded_by")
                .order_by("-created_at")
            )
            serializer = PurchasePaymentSerializer(
                payments_qs,
                many=True,
                context=self.get_serializer_context(),
            )
            return Response(serializer.data, status=status.HTTP_200_OK)

        serializer = PurchasePaymentCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        purchase_payment = record_supplier_payment(
            purchase=purchase,
            actor=request.user,
            payload=PurchasePaymentInput(**serializer.validated_data),
            audit_context=AuditContext.from_request(request),
        )
        output = PurchasePaymentSerializer(purchase_payment, context=self.get_serializer_context())
        return Response(output.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path=r"payments/(?P<payment_id>[0-9a-fA-F-]{32,36})/reverse")
    def reverse_payment(self, request, *args, **kwargs):
        """Undo a supplier payment recorded by mistake. Body: {"reason": "..."} (required)."""
        purchase = self.get_object()
        serializer = PaymentReverseSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row = reverse_purchase_payment(
            purchase=purchase,
            payment_id=kwargs["payment_id"],
            actor=request.user,
            reason=serializer.validated_data["reason"],
            audit_context=AuditContext.from_request(request),
        )
        row = PurchasePayment.objects.select_related("payment", "recorded_by", "voided_by").get(pk=row.pk)
        return Response(PurchasePaymentSerializer(row, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"],
            url_path=r"purchase-invoice/(?P<invoice_id>[0-9a-fA-F-]{32,36})/void")
    def void_purchase_invoice(self, request, *args, **kwargs):
        """Void a supplier invoice recorded by mistake. Body: {"reason": "..."} (required)."""
        purchase = self.get_object()
        serializer = PaymentReverseSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            invoice = void_purchase_invoice(
                purchase,
                kwargs["invoice_id"],
                actor=request.user,
                reason=serializer.validated_data["reason"],
                audit_context=AuditContext.from_request(request),
            )
        except DjangoValidationError as exc:
            raise ValidationError(exc.message_dict if hasattr(exc, "message_dict") else exc.messages) from exc
        invoice = PurchaseInvoice.objects.with_details().get(pk=invoice.pk)
        return Response(PurchaseInvoiceSerializer(invoice, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["get", "post"], url_path="returns")
    def returns(self, request, *args, **kwargs):
        purchase = self.get_object()
        if request.method == "GET":
            returns_qs = (
                PurchaseReturn.objects.for_organization(self.organization)
                .filter(purchase=purchase)
                .with_details()
            )
            serializer = PurchaseReturnSerializer(
                returns_qs,
                many=True,
                context=self.get_serializer_context(),
            )
            return Response(serializer.data, status=status.HTTP_200_OK)

        serializer = PurchaseReturnCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        raw_items = serializer.validated_data["items"]
        resolved_items = []
        for row in raw_items:
            batch_obj = None
            if row.get("batch"):
                # Only this organization's batches (any other id is treated as "no batch").
                batch_obj = ProductBatch.objects.filter(
                    pk=row["batch"], product__organization=self.organization
                ).first()
            resolved_items.append(
                {
                    "purchase_item": row["purchase_item"],
                    "quantity": row["quantity"],
                    "batch": batch_obj,
                    "reason": row.get("reason", ""),
                }
            )
        purchase_return = create_purchase_return(
            purchase=purchase,
            actor=request.user,
            items=resolved_items,
            reason=serializer.validated_data.get("reason", ""),
            return_date=serializer.validated_data.get("return_date"),
            audit_context=AuditContext.from_request(request),
        )
        output = PurchaseReturnSerializer(purchase_return, context=self.get_serializer_context())
        return Response(output.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"], url_path="stock-activity")
    def stock_activity(self, request, *args, **kwargs):
        purchase = self.get_object()
        entries = get_purchase_stock_activity(purchase)
        serializer = PurchaseStockActivitySerializer(
            entries,
            many=True,
            context=self.get_serializer_context(),
        )
        return Response(serializer.data, status=status.HTTP_200_OK)

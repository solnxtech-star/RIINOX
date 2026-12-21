"""
Reversing a recorded payment: the receipt was a mistake (wrong invoice, wrong amount, a
transfer that bounced). Nothing is deleted. The payment is marked void with who, when and
why; the money goes back on the invoice (or purchase order); the ledger gets the mirror
entries; the audit log gets the event. No real money moves: it only corrects the records.

Who: REVERSE_PAYMENT (Owner and Administrator by default). A reason is required.
Reversing a payment that is already reversed returns it unchanged (a safe retry).
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from core.applications.invoice.services.balance import recalculate_customer_balance
from core.applications.invoice.services.purchase_invoices import apply_payment_to_purchase_invoice
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.services import record as audit_record
from core.applications.payment.exceptions import (
    PaymentNotFoundError,
    PaymentNotReversibleError,
    PaymentValidationError,
)
from core.applications.payment.models import InvoicePayment, Payment, PurchasePayment, Refund
from core.applications.payment.services.receipts import sync_sale_payment_status
from core.applications.transactions.services import (
    TransactionData,
    create_transaction,
    record_payment_reversal_financial_entries,
)
from core.applications.users.services import has_org_permission
from core.helper.enums import (
    InvoiceStatusChoices,
    PaymentStatus,
    PermissionCode,
    PurchasePaymentStatusChoices,
    TransactionStatusChoices,
    TransactionTypeChoices,
)
from core.helper.org_time import organization_today

ZERO = Decimal("0.00")
MAX_REASON = 500


def _require(actor: Any, organization: Any, reason: str) -> str:
    if not has_org_permission(actor, organization, PermissionCode.REVERSE_PAYMENT):
        raise PermissionDenied("You do not have permission to reverse payments.")
    reason = (reason or "").strip()
    if not reason:
        raise PaymentValidationError("Give a reason for reversing this payment.", detail={"reason": ""})
    return reason[:MAX_REASON]


def _void(row: Any, payment: Payment, actor: Any, reason: str) -> None:
    now = timezone.now()
    row.is_voided = True
    row.voided_by = actor
    row.voided_at = now
    row.void_reason = reason
    row.save(update_fields=["is_voided", "voided_by", "voided_at", "void_reason", "updated_at"])
    payment.status = PaymentStatus.CANCELLED
    payment.save(update_fields=["status", "updated_at"])


def _ledger(payment: Payment, *, organization: Any, location: Any, actor: Any, reason: str, supplier: bool) -> None:
    trx = create_transaction(TransactionData(
        transaction_id=f"REV-{str(payment.id)[:8]}-{uuid.uuid4().hex[:12]}".upper(),
        organization=organization,
        location=location,
        transaction_type=TransactionTypeChoices.PAYMENT_REVERSED,
        status=TransactionStatusChoices.COMPLETED,
        content_type=ContentType.objects.get_for_model(payment),
        object_id=payment.id,
        created_by=actor,
        notes=f"Reversed: {reason}"[:255],
        counts_toward_plan=False,
    ))
    record_payment_reversal_financial_entries(payment, trx, supplier=supplier)


# --------------------------------------------------------------------------- #
# Customer payments (receipts against an invoice)
# --------------------------------------------------------------------------- #
@transaction.atomic
def reverse_invoice_payment(
    *,
    organization: Any,
    receipt_id: Any,
    actor: Any,
    reason: str,
    location_scope: Any = None,
    audit_context: Any = None,
) -> InvoicePayment:
    """
    Undo one customer payment. Its amount goes back on the invoice (Paid -> Partially Paid
    or Confirmed/Overdue), the sale's payment status and the customer's balance follow, and
    an archived invoice comes back to the default list because it is owed again.

    Refused (409 PAYMENT_NOT_REVERSIBLE) when part of the payment was already refunded to
    the customer: that money really left the till.
    """
    reason = _require(actor, organization, reason)

    receipts = InvoicePayment.objects.filter(invoice__organization=organization)
    if location_scope is not None:
        receipts = location_scope.apply(receipts, "invoice__warehouse")
    receipt = receipts.select_related("payment").filter(pk=receipt_id).first()
    if receipt is None:
        raise PaymentNotFoundError(detail={"payment_id": str(receipt_id)})

    invoice = receipt.invoice.__class__.objects.select_for_update().get(pk=receipt.invoice_id)
    receipt = InvoicePayment.objects.select_for_update().select_related("payment").get(pk=receipt.pk)
    if receipt.is_voided:
        return receipt
    if invoice.status == InvoiceStatusChoices.CANCELLED:
        raise PaymentNotReversibleError("The invoice is void.", detail={"invoice_id": str(invoice.pk)})
    refunded = Refund.objects.filter(payment=receipt.payment, status=PaymentStatus.SUCCESS).aggregate(
        total=Sum("amount"))["total"] or ZERO
    if refunded > ZERO:
        raise PaymentNotReversibleError(
            "Part of this payment was already refunded to the customer, so it can't be reversed.",
            detail={"payment_id": str(receipt.pk), "refunded": str(refunded)},
        )

    customer = invoice.customer.__class__.objects.select_for_update().get(pk=invoice.customer_id)
    before = {"amount_paid": str(invoice.amount_paid), "status": invoice.status}

    _void(receipt, receipt.payment, actor, reason)
    invoice.amount_paid = max(ZERO, invoice.amount_paid - receipt.amount)
    if invoice.amount_paid > ZERO:
        invoice.status = InvoiceStatusChoices.PARTIALLY_PAID
    elif invoice.due_date < organization_today(organization):
        invoice.status = InvoiceStatusChoices.OVERDUE
    else:
        invoice.status = InvoiceStatusChoices.CONFIRMED
    if invoice.balance_due <= ZERO:  # credit notes still cover the rest
        invoice.status = InvoiceStatusChoices.PAID
    unarchived = invoice.archived_at is not None and invoice.balance_due > ZERO
    if unarchived:
        invoice.archived_at = None
        invoice.archived_by = None
    invoice.save(update_fields=["amount_paid", "status", "archived_at", "archived_by", "updated_at"])

    _ledger(receipt.payment, organization=organization, location=invoice.warehouse_id, actor=actor,
            reason=reason, supplier=False)
    sync_sale_payment_status(invoice)
    recalculate_customer_balance(customer)

    audit_record(
        action=AuditAction.INVOICE_PAYMENT_REVERSED,
        organization=organization,
        actor=actor,
        resource=receipt,
        previous_values=before,
        new_values={"amount_paid": str(invoice.amount_paid), "status": invoice.status},
        reason=reason,
        metadata={
            "invoice_number": invoice.invoice_number,
            "receipt_number": receipt.receipt_number,
            "amount": str(receipt.amount),
            "method": receipt.payment.method,
            "unarchived": unarchived,
        },
        context=audit_context,
    )
    from core.applications.notification import triggers

    triggers.payment_reversed(receipt, invoice, actor=actor, reason=reason)
    return receipt


# --------------------------------------------------------------------------- #
# Supplier payments (against a purchase order)
# --------------------------------------------------------------------------- #
@transaction.atomic
def reverse_purchase_payment(
    *,
    purchase: Any,
    payment_id: Any,
    actor: Any,
    reason: str,
    audit_context: Any = None,
) -> PurchasePayment:
    """
    Undo one supplier payment: the purchase order (and its supplier invoice) owes it again.
    """
    organization = purchase.organization
    reason = _require(actor, organization, reason)

    purchase = purchase.__class__.objects.select_for_update().get(pk=purchase.pk)
    row = (
        PurchasePayment.objects.select_for_update().select_related("payment")
        .filter(purchase=purchase, pk=payment_id).first()
    )
    if row is None:
        raise PaymentNotFoundError(detail={"payment_id": str(payment_id)})
    if row.is_voided:
        return row

    before = {"amount_paid": str(purchase.amount_paid), "payment_status": purchase.payment_status}
    _void(row, row.payment, actor, reason)
    new_paid = max(ZERO, Decimal(str(purchase.amount_paid or 0)) - row.amount)
    purchase.amount_paid = new_paid
    purchase.payment_status = (
        PurchasePaymentStatusChoices.PARTIALLY_PAID if new_paid > ZERO else PurchasePaymentStatusChoices.UNPAID
    )
    purchase.save(update_fields=["amount_paid", "payment_status", "updated_at"])
    apply_payment_to_purchase_invoice(purchase, new_amount_paid=new_paid)

    _ledger(row.payment, organization=organization, location=purchase.warehouse_id, actor=actor,
            reason=reason, supplier=True)

    audit_record(
        action=AuditAction.PURCHASE_PAYMENT_REVERSED,
        organization=organization,
        actor=actor,
        resource=purchase,
        previous_values=before,
        new_values={"amount_paid": str(purchase.amount_paid), "payment_status": purchase.payment_status},
        reason=reason,
        metadata={
            "purchase_number": purchase.purchase_number,
            "receipt_number": row.receipt_number,
            "amount": str(row.amount),
            "method": row.payment.method,
        },
        context=audit_context,
    )
    return row

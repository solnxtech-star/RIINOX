"""
Credit notes for returned goods.

When a sale return is completed, a numbered credit note (CN-000001) is issued against the
sale's invoice for the return's value:

1. It first takes the amount off what the customer still owes on that invoice
   (Invoice.credited_amount). A customer who bought on credit and returns goods owes less.
2. Whatever is left over (they had already paid for those goods) is refunded, as before.

Example: invoice of NGN 10,000, NGN 4,000 paid, NGN 6,000 owed. A NGN 7,000 return gives a
credit note of NGN 7,000: NGN 6,000 off the balance (now 0, the invoice is settled) and
NGN 1,000 refunded.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from django.contrib.contenttypes.models import ContentType

from core.applications.invoice.models import CreditNote, Invoice
from core.applications.invoice.queryset import OUTSTANDING_STATUSES
from core.applications.invoice.services.balance import recalculate_customer_balance
from core.applications.invoice.services.documents import allocate_document_number
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.services import record as audit_record
from core.applications.payment.services.receipts import sync_sale_payment_status
from core.applications.payment.services.refunds import record_refund_for_return
from core.applications.transactions.services import (
    TransactionData,
    create_transaction,
    record_refund_paid_out_financial_entries,
)
from core.helper.enums import TEMPLATE_TYPES, InvoiceStatusChoices, TransactionStatusChoices, TransactionTypeChoices
from core.helper.org_time import organization_today

ZERO = Decimal("0.00")


def issue_credit_note_for_return(sale_return: Any, *, actor: Any) -> CreditNote | None:
    """
    Call inside the transaction that completes the return, after stock and ledger.
    Returns None for a zero-value return, or a sale with no live invoice (then the
    old behaviour applies: a plain refund).
    """
    amount = Decimal(str(sale_return.refund_amount or 0))
    if amount <= ZERO:
        return None

    organization = sale_return.organization
    invoice = (
        Invoice.objects.select_for_update()
        .filter(sale_id=sale_return.original_sale_id)
        .exclude(status=InvoiceStatusChoices.CANCELLED)
        .order_by("-created_at")
        .first()
    )
    if invoice is None:
        record_refund_for_return(sale_return)
        return None

    applied = min(amount, invoice.balance_due) if invoice.status in OUTSTANDING_STATUSES else ZERO
    applied = max(applied, ZERO)
    refunded = amount - applied

    customer = invoice.customer.__class__.objects.select_for_update().get(pk=invoice.customer_id)
    before = {"credited_amount": str(invoice.credited_amount), "status": invoice.status}
    if applied > ZERO:
        invoice.credited_amount += applied
        if invoice.balance_due <= ZERO:
            invoice.status = InvoiceStatusChoices.PAID  # settled: nothing more is owed
        invoice.save(update_fields=["credited_amount", "status", "updated_at"])

    if refunded > ZERO:
        record_refund_for_return(sale_return, amount=refunded)
        trx = create_transaction(TransactionData(
            transaction_id=f"RFD-{str(sale_return.pk)[:8]}-{uuid.uuid4().hex[:12]}".upper(),
            organization=organization,
            location=invoice.warehouse_id,
            transaction_type=TransactionTypeChoices.REFUND,
            status=TransactionStatusChoices.COMPLETED,
            content_type=ContentType.objects.get_for_model(sale_return),
            object_id=sale_return.pk,
            created_by=actor,
            notes=f"Refund for return on {invoice.invoice_number}"[:255],
            counts_toward_plan=False,  # part of the return, already counted
        ))
        record_refund_paid_out_financial_entries(refunded, trx)

    number = allocate_document_number(organization, TEMPLATE_TYPES.CREDIT_NOTE)
    credit_note = CreditNote.objects.create(
        organization=organization,
        invoice=invoice,
        customer=customer,
        sale_return=sale_return,
        credit_note_number=number.formatted,
        issue_date=organization_today(organization),
        currency=invoice.currency or "",
        amount=amount,
        applied_amount=applied,
        refunded_amount=refunded,
        reason=sale_return.return_reason or "",
        created_by=actor,
    )

    sync_sale_payment_status(invoice)
    recalculate_customer_balance(customer)

    audit_record(
        action=AuditAction.INVOICE_CREDIT_NOTE_ISSUED,
        organization=organization,
        actor=actor,
        resource=invoice,
        previous_values=before,
        new_values={"credited_amount": str(invoice.credited_amount), "status": invoice.status},
        reason=credit_note.reason,
        metadata={
            "credit_note_number": credit_note.credit_note_number,
            "amount": str(amount),
            "applied_amount": str(applied),
            "refunded_amount": str(refunded),
            "invoice_number": invoice.invoice_number,
        },
    )
    return credit_note

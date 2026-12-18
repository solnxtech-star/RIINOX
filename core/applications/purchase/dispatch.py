"""
Sending a purchase order to the supplier, and recording how the supplier answered.

Approval and dispatch are separate steps. A PO that needs approval is approved first
(approvals app). Sending is a separate call, so if the email fails (502 EMAIL_NOT_SENT)
the approval stands and the PO stays unsent: the screen can show which step worked.

- By email: the PO PDF goes to the supplier's email (or an address typed in). Replies go
  to the business. At most MAX_EMAILS_PER_DAY sends per PO per day.
- By WhatsApp, phone, in person or other: staff send it themselves; this records when and how.

Sending a draft makes it `ordered` (order date today if empty). Re-sending an ordered PO
is allowed (e.g. a corrected copy) and clears the previous supplier answer.
The supplier's answer (accepted / declined / changes requested) is recorded by staff;
a declined order isn't cancelled automatically.
"""

from __future__ import annotations

import logging
from email.utils import formataddr, parseaddr
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from core.applications.approvals import services as approvals
from core.applications.invoice.exceptions import EmailNotSentError, NoRecipientEmailError, TooManyEmailsError
from core.applications.invoice.pdf import money
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.services import record as audit_record
from core.applications.purchase.exceptions import PurchaseValidationError
from core.applications.purchase.models import Purchase, PurchaseSendChannel, SupplierResponse
from core.applications.purchase.pdf import build_purchase_pdf, purchase_pdf_filename
from core.helper.enums import PurchaseStatusChoices
from core.helper.org_time import organization_today

logger = logging.getLogger(__name__)

MAX_EMAILS_PER_DAY = 10
MAX_MESSAGE_LENGTH = 1000
TEMPLATE = "purchase/email/order"
_SENDABLE = (PurchaseStatusChoices.DRAFT, PurchaseStatusChoices.ORDERED)


def _recipient(purchase: Purchase, to: str | None) -> str:
    address = (to or "").strip() or (purchase.vendor.email or "").strip()
    if not address:
        raise NoRecipientEmailError(
            "This supplier has no email address. Type one in, or send it another way and mark it sent.",
            detail={"vendor_id": str(purchase.vendor_id)},
        )
    try:
        validate_email(address)
    except DjangoValidationError as exc:
        raise NoRecipientEmailError("That email address is not valid.", detail={"to": address}) from exc
    return address


def _check_daily_limit(purchase: Purchase) -> str:
    key = f"po-email:{purchase.pk}:{timezone.now():%Y%m%d}"
    cache.add(key, 0, timeout=26 * 60 * 60)
    try:
        sent = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=26 * 60 * 60)
        sent = 1
    if sent > MAX_EMAILS_PER_DAY:
        raise TooManyEmailsError(detail={"purchase_id": str(purchase.pk), "limit": MAX_EMAILS_PER_DAY})
    return key


def _email(purchase: Purchase, *, to: str, message: str) -> None:
    organization = purchase.organization
    context = {
        "organization_name": organization.name,
        "organization_email": organization.email,
        "organization_phone": organization.phone,
        "supplier_name": purchase.vendor.contact_person or purchase.vendor.company_name,
        "purchase_number": purchase.purchase_number,
        "total": money(purchase.ordered_value, organization.currency or ""),
        "delivery_date": purchase.delivery_date,
        "branch_name": purchase.warehouse.name,
        "message": (message or "").strip()[:MAX_MESSAGE_LENGTH],
        "footer_text": organization.footer_text or "",
    }
    sender = parseaddr(settings.DEFAULT_FROM_EMAIL)[1] or settings.DEFAULT_FROM_EMAIL
    email = EmailMultiAlternatives(
        subject=" ".join(render_to_string(f"{TEMPLATE}_subject.txt", context).split()),
        body=render_to_string(f"{TEMPLATE}.txt", context),
        from_email=formataddr((" ".join(organization.name.split())[:70], sender)),
        to=[to],
        reply_to=[organization.email] if organization.email else None,
    )
    email.attach_alternative(render_to_string(f"{TEMPLATE}.html", context), "text/html")
    email.attach(purchase_pdf_filename(purchase), build_purchase_pdf(purchase), "application/pdf")
    email.send(fail_silently=False)


@transaction.atomic
def send_purchase_order(
    purchase: Purchase,
    *,
    actor: Any,
    via: str,
    to: str | None = None,
    message: str = "",
    audit_context: Any = None,
) -> Purchase:
    purchase = (
        Purchase.objects.select_for_update()
        .select_related("organization", "vendor", "warehouse")
        .get(pk=purchase.pk)
    )
    if via not in PurchaseSendChannel.values:
        raise ValidationError({"via": f"One of: {', '.join(PurchaseSendChannel.values)}."})
    if purchase.status not in _SENDABLE:
        raise PurchaseValidationError(
            f"A purchase order that is '{purchase.status}' can't be sent.", detail={"status": purchase.status},
        )
    approvals.require_purchase_approval(purchase, doing="sent")

    address = ""
    if via == PurchaseSendChannel.EMAIL:
        address = _recipient(purchase, to)
        limit_key = _check_daily_limit(purchase)
        try:
            _email(purchase, to=address, message=message)
        except Exception as exc:
            try:
                cache.decr(limit_key)
            except ValueError:
                pass
            logger.exception("purchase.email_failed", extra={"purchase_id": str(purchase.pk)})
            raise EmailNotSentError(
                "The email didn't go. The order is still approved; try again or send it another way.",
                detail={"purchase_id": str(purchase.pk)},
            ) from exc

    old_status = purchase.status
    purchase.sent_at = timezone.now()
    purchase.sent_by = actor
    purchase.sent_via = via
    purchase.sent_to = address
    purchase.supplier_response = ""
    purchase.supplier_responded_at = None
    purchase.supplier_response_note = ""
    purchase.status = PurchaseStatusChoices.ORDERED
    if purchase.order_date is None:
        purchase.order_date = organization_today(purchase.organization)
    purchase.save(update_fields=[
        "sent_at", "sent_by", "sent_via", "sent_to", "supplier_response", "supplier_responded_at",
        "supplier_response_note", "status", "order_date", "updated_at",
    ])
    audit_record(
        action=AuditAction.PURCHASE_ORDER_SENT, organization=purchase.organization, actor=actor, resource=purchase,
        previous_values={"status": old_status}, new_values={"status": purchase.status, "sent_via": via},
        metadata={"purchase_number": purchase.purchase_number, "to": address or None},
        context=audit_context,
    )
    return purchase


@transaction.atomic
def record_supplier_response(
    purchase: Purchase, *, actor: Any, response: str, note: str = "", audit_context: Any = None,
) -> Purchase:
    purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)
    if response not in SupplierResponse.values:
        raise ValidationError({"response": f"One of: {', '.join(SupplierResponse.values)}."})
    if purchase.sent_at is None:
        raise PurchaseValidationError("Send the order to the supplier first.", detail={"purchase_id": str(purchase.pk)})
    if purchase.status == PurchaseStatusChoices.CANCELLED:
        raise PurchaseValidationError("This purchase order is cancelled.", detail={"status": purchase.status})
    note = (note or "").strip()
    if response == SupplierResponse.CHANGES_REQUESTED and not note:
        raise ValidationError({"note": "Say what the supplier wants changed."})

    before = {"supplier_response": purchase.supplier_response or None}
    purchase.supplier_response = response
    purchase.supplier_responded_at = timezone.now()
    purchase.supplier_response_note = note
    purchase.save(update_fields=["supplier_response", "supplier_responded_at", "supplier_response_note", "updated_at"])
    audit_record(
        action=AuditAction.PURCHASE_ORDER_SUPPLIER_RESPONDED, organization=purchase.organization, actor=actor,
        resource=purchase, previous_values=before, new_values={"supplier_response": response},
        reason=note, metadata={"purchase_number": purchase.purchase_number}, context=audit_context,
    )
    return purchase

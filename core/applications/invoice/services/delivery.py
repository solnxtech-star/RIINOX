"""
Sending invoices to customers by email: the invoice itself, and payment reminders.

- `email_invoice`: the PDF attached, to the customer's email (or an address typed in).
- `send_payment_reminder`: a short "you still owe X" email with the PDF attached, for an
  invoice that is still outstanding.
- `send_automatic_reminders`: the scheduled run for organisations that switched automatic
  reminders on (Organization.invoice_reminders_enabled). First reminder N days after the
  due date, then every N days while unpaid, at most 3 automatic ones per invoice.

Manual sends go out in the request, so the user sees at once if the email failed
(502 EMAIL_NOT_SENT, nothing recorded). Replies go to the business (Reply-To), not to RIINOX.
Each invoice can be emailed at most MAX_EMAILS_PER_DAY times a day, so a stuck button or
a script can't flood a customer.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from email.utils import formataddr, parseaddr
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.db.models import F
from django.template.loader import render_to_string
from django.utils import timezone

from core.applications.invoice.exceptions import (
    EmailNotSentError,
    InvoiceNotSendableError,
    NoRecipientEmailError,
    TooManyEmailsError,
)
from core.applications.invoice.models import Invoice
from core.applications.invoice.pdf import build_invoice_pdf, money, pdf_filename
from core.applications.invoice.queryset import OUTSTANDING_STATUSES
from core.applications.invoice.services.invoices import get_invoice
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.services import record as audit_record
from core.helper.enums import InvoiceStatusChoices
from core.helper.org_time import organization_today

logger = logging.getLogger(__name__)

MAX_EMAILS_PER_DAY = 10
MAX_AUTO_REMINDERS = 3
MAX_MESSAGE_LENGTH = 1000
INVOICE_TEMPLATE = "invoice/email/invoice"
REMINDER_TEMPLATE = "invoice/email/reminder"

# Drafts aren't issued yet and voided invoices aren't owed: neither goes to a customer.
_NOT_SENDABLE = (InvoiceStatusChoices.DRAFT, InvoiceStatusChoices.CANCELLED)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _recipient(invoice: Invoice, to: str | None) -> str:
    address = (to or "").strip() or (invoice.customer_email or "").strip() or (
        getattr(invoice.customer, "email", "") or "").strip()
    if not address:
        raise NoRecipientEmailError(detail={"invoice_id": str(invoice.pk)})
    try:
        validate_email(address)
    except ValidationError as exc:
        raise NoRecipientEmailError("That email address is not valid.", detail={"to": address}) from exc
    return address


def _check_daily_limit(invoice: Invoice) -> str:
    key = f"invoice-email:{invoice.pk}:{timezone.now():%Y%m%d}"
    cache.add(key, 0, timeout=26 * 60 * 60)
    try:
        sent = cache.incr(key)
    except ValueError:  # evicted between add and incr
        cache.set(key, 1, timeout=26 * 60 * 60)
        sent = 1
    if sent > MAX_EMAILS_PER_DAY:
        raise TooManyEmailsError(detail={"invoice_id": str(invoice.pk), "limit": MAX_EMAILS_PER_DAY})
    return key


def _context(invoice: Invoice, message: str = "") -> dict[str, Any]:
    organization = invoice.organization
    currency = invoice.currency or organization.currency or ""
    today = organization_today(organization)
    days_overdue = (today - invoice.due_date).days
    return {
        "organization_name": organization.name,
        "organization_email": organization.email,
        "organization_phone": organization.phone,
        "customer_name": invoice.customer_name or "Customer",
        "invoice_number": invoice.invoice_number,
        "total": money(invoice.total, currency),
        "balance_due": money(max(invoice.balance_due, 0), currency),
        "due_date": invoice.due_date,
        "days_overdue": max(days_overdue, 0),
        "message": (message or "").strip()[:MAX_MESSAGE_LENGTH],
        "footer_text": organization.footer_text or "",
    }


def _send(invoice: Invoice, *, to: str, template: str, context: dict[str, Any]) -> None:
    organization = invoice.organization
    sender_address = parseaddr(settings.DEFAULT_FROM_EMAIL)[1] or settings.DEFAULT_FROM_EMAIL
    # Customers see the business's name; replies go to the business.
    from_email = formataddr((" ".join(organization.name.split())[:70], sender_address))
    subject = " ".join(render_to_string(f"{template}_subject.txt", context).split())
    email = EmailMultiAlternatives(
        subject=subject,
        body=render_to_string(f"{template}.txt", context),
        from_email=from_email,
        to=[to],
        reply_to=[organization.email] if organization.email else None,
    )
    email.attach_alternative(render_to_string(f"{template}.html", context), "text/html")
    email.attach(pdf_filename(invoice), build_invoice_pdf(invoice), "application/pdf")
    email.send(fail_silently=False)


def _deliver(invoice: Invoice, *, to: str, template: str, context: dict[str, Any], limit_key: str) -> None:
    try:
        _send(invoice, to=to, template=template, context=context)
    except Exception as exc:
        try:
            cache.decr(limit_key)  # a failed send doesn't use up the day's allowance
        except ValueError:
            pass
        logger.exception("invoice.email_failed", extra={"invoice_id": str(invoice.pk), "template": template})
        raise EmailNotSentError(detail={"invoice_id": str(invoice.pk)}) from exc


# --------------------------------------------------------------------------- #
# Manual: email the invoice, send a reminder
# --------------------------------------------------------------------------- #
def email_invoice(
    organization: Any,
    invoice_id: Any,
    *,
    actor: Any,
    to: str | None = None,
    message: str = "",
    audit_context: Any = None,
) -> Invoice:
    """Email the invoice PDF to the customer. Needs VIEW_INVOICES and the invoice's location."""
    invoice = get_invoice(organization, invoice_id, actor=actor)
    if invoice.status in _NOT_SENDABLE:
        state = "a draft" if invoice.status == InvoiceStatusChoices.DRAFT else "void"
        raise InvoiceNotSendableError(f"This invoice is {state}, so it can't be sent.",
                                      detail={"status": invoice.status})
    address = _recipient(invoice, to)
    limit_key = _check_daily_limit(invoice)
    _deliver(invoice, to=address, template=INVOICE_TEMPLATE, context=_context(invoice, message), limit_key=limit_key)

    now = timezone.now()
    Invoice.objects.filter(pk=invoice.pk).update(last_emailed_at=now, updated_at=now)
    invoice.last_emailed_at = now
    audit_record(
        action=AuditAction.INVOICE_EMAILED, organization=organization, actor=actor, resource=invoice,
        metadata={"invoice_number": invoice.invoice_number, "to": address}, context=audit_context,
    )
    return invoice


def send_payment_reminder(
    organization: Any,
    invoice_id: Any,
    *,
    actor: Any,
    to: str | None = None,
    message: str = "",
    audit_context: Any = None,
) -> Invoice:
    """Remind the customer what they still owe on an outstanding invoice."""
    invoice = get_invoice(organization, invoice_id, actor=actor)
    _require_outstanding(invoice)
    address = _recipient(invoice, to)
    limit_key = _check_daily_limit(invoice)
    _deliver(invoice, to=address, template=REMINDER_TEMPLATE, context=_context(invoice, message), limit_key=limit_key)
    _mark_reminded(invoice, automatic=False)
    audit_record(
        action=AuditAction.INVOICE_REMINDER_SENT, organization=organization, actor=actor, resource=invoice,
        metadata={"invoice_number": invoice.invoice_number, "to": address, "automatic": False,
                  "balance_due": str(invoice.balance_due)},
        context=audit_context,
    )
    return invoice


def _require_outstanding(invoice: Invoice) -> None:
    if invoice.status not in OUTSTANDING_STATUSES or invoice.balance_due <= 0:
        raise InvoiceNotSendableError(
            "Nothing is owed on this invoice, so there is nothing to remind the customer about.",
            detail={"status": invoice.status, "balance_due": str(invoice.balance_due)},
        )


def _mark_reminded(invoice: Invoice, *, automatic: bool) -> None:
    now = timezone.now()
    changes = {"reminder_count": F("reminder_count") + 1, "last_reminded_at": now, "updated_at": now}
    if automatic:
        changes["auto_reminder_count"] = F("auto_reminder_count") + 1
    Invoice.objects.filter(pk=invoice.pk).update(**changes)
    invoice.refresh_from_db(fields=["reminder_count", "auto_reminder_count", "last_reminded_at"])


# --------------------------------------------------------------------------- #
# Automatic reminders (scheduled)
# --------------------------------------------------------------------------- #
def due_for_automatic_reminder(organization: Any):
    """
    The organisation's overdue invoices that should get an automatic reminder now:
    outstanding with a balance, at least N days past due, fewer than 3 automatic
    reminders, and no reminder (manual or automatic) in the last N days.
    """
    from core.applications.invoice.queryset import balance_expression

    interval = organization.invoice_reminder_interval_days or 7
    today = organization_today(organization)
    quiet_since = timezone.now() - timedelta(days=interval)
    return (
        Invoice.objects.filter(
            organization=organization,
            status__in=OUTSTANDING_STATUSES,
            due_date__lte=today - timedelta(days=interval),
            auto_reminder_count__lt=MAX_AUTO_REMINDERS,
        )
        .exclude(last_reminded_at__gt=quiet_since)
        .annotate(open_balance=balance_expression())
        .filter(open_balance__gt=0)
        .select_related("organization", "customer", "warehouse")
        .prefetch_related("items__product")
        .order_by("due_date")
    )


def send_automatic_reminders(organization: Any, *, limit: int = 200) -> dict[str, int]:
    """One organisation's automatic reminders. Invoices without a customer email are skipped."""
    sent = skipped = failed = 0
    for invoice in due_for_automatic_reminder(organization)[:limit]:
        address = (invoice.customer_email or getattr(invoice.customer, "email", "") or "").strip()
        if not address:
            skipped += 1
            continue
        try:
            _send(invoice, to=address, template=REMINDER_TEMPLATE, context=_context(invoice))
        except Exception:  # noqa: BLE001 - try the next invoice; this one is retried next run
            failed += 1
            logger.exception("invoice.auto_reminder_failed", extra={"invoice_id": str(invoice.pk)})
            continue
        _mark_reminded(invoice, automatic=True)
        audit_record(
            action=AuditAction.INVOICE_REMINDER_SENT, organization=organization, actor=None, resource=invoice,
            metadata={"invoice_number": invoice.invoice_number, "to": address, "automatic": True,
                      "balance_due": str(invoice.balance_due)},
        )
        sent += 1
    return {"sent": sent, "skipped_no_email": skipped, "failed": failed}

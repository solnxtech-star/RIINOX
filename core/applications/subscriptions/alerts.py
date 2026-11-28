"""
Billing anomalies reach a human: money moved but the books don't add up (a payment for
the wrong amount, or a payment on a checkout we had already closed). Each needs a
person to check Paystack and usually refund.

Sent to BILLING_ALERT_EMAILS, or the site ADMINS when that is empty. Also logged at
CRITICAL so log-based alerting (Sentry, etc.) picks it up.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import mail_admins
from django.core.mail import send_mail

logger = logging.getLogger("billing")

_GUIDANCE = {
    "amount_mismatch": "The provider charged a different amount or currency than we asked for. No plan was "
    "granted. Check the transaction in the Paystack dashboard and refund or correct it.",
    "paid_after_close": "The customer paid a checkout link we had already closed (replaced by a newer "
    "checkout, or failed). No plan was granted for this payment. Refund it in the Paystack dashboard.",
}


def on_billing_anomaly(sender, *, kind: str, reference: str, detail: str, **kwargs) -> None:
    logger.critical("billing.anomaly kind=%s reference=%s %s", kind, reference, detail)
    subject = f"[RIINOX billing] Action needed: {kind} ({reference})"
    body = (
        f"Kind: {kind}\nPayment reference: {reference}\nDetail: {detail}\n\n"
        f"{_GUIDANCE.get(kind, 'Check this payment in the Paystack dashboard.')}\n"
    )
    recipients = list(getattr(settings, "BILLING_ALERT_EMAILS", []) or [])
    try:
        if recipients:
            send_mail(subject, body, None, recipients, fail_silently=False)
        else:
            mail_admins(subject, body, fail_silently=False)
    except Exception:  # alerting must never break settlement; the CRITICAL log line remains
        logger.exception("billing.anomaly_alert_failed reference=%s", reference)

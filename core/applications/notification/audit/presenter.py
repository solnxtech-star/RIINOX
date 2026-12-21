"""
How audit events read on screen: module, action label, badge kind, a one-line message,
the "what changed" rows, and a short device name. Used by the audit log page and the
dashboard's recent activity, so both describe an event the same way.

Nothing here touches the database except `actor_name`, which reads an already-loaded actor.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from decimal import InvalidOperation
from typing import Any

# Action prefix -> (module code, module label). The prefix is the part before the dot.
MODULES: dict[str, tuple[str, str]] = {
    "sales_order": ("sales", "Sales"),
    "sales_return": ("sales", "Sales"),
    "invoice": ("invoices", "Invoices"),
    "product": ("products", "Products"),
    "inventory": ("inventory", "Inventory"),
    "purchase_order": ("purchases", "Purchases"),
    "purchase_return": ("purchases", "Purchases"),
    "purchase_invoice": ("purchases", "Purchases"),
    "customer": ("customers", "Customers"),
    "expense": ("expenses", "Expenses"),
    "invitation": ("team", "Team and roles"),
    "membership": ("team", "Team and roles"),
    "role": ("team", "Team and roles"),
    "organization": ("settings", "Settings"),
    "location": ("settings", "Settings"),
    "notification_settings": ("settings", "Settings"),
    "auth": ("security", "Sign-ins and security"),
    "audit_log": ("system", "System"),
    "approval": ("approvals", "Approvals"),
    "approval_rule": ("settings", "Settings"),
    "tax_category": ("settings", "Settings"),
}
OTHER_MODULE = ("other", "Other")


def module_choices() -> list[dict[str, str]]:
    """Distinct modules, in display order, for the filter dropdown."""
    seen: dict[str, str] = {}
    for code, label in MODULES.values():
        seen.setdefault(code, label)
    return [{"value": code, "label": label} for code, label in seen.items()]


def prefixes_for_module(module: str) -> list[str]:
    return [prefix for prefix, (code, _label) in MODULES.items() if code == module]


def module_of(action: str) -> tuple[str, str]:
    return MODULES.get(action.split(".", 1)[0], OTHER_MODULE)


# Nouns for action labels ("invoice.confirmed" -> "Invoice confirmed").
_NOUNS = {
    "sales_order": "Sale", "sales_return": "Sale return", "purchase_order": "Purchase order",
    "purchase_return": "Purchase return", "purchase_invoice": "Supplier invoice",
    "notification_settings": "Notification settings", "audit_log": "Audit log",
    "approval": "Approval", "approval_rule": "Approval rule", "tax_category": "Tax category",
}
_ACTION_LABELS = {
    "auth.login": "Signed in",
    "auth.login_failed": "Failed sign-in",
    "auth.logout": "Signed out",
    "auth.google_signup": "Signed up with Google",
    "auth.google_linked": "Google account linked",
    "audit_log.retention_purged": "Old audit records removed",
    "audit_log.exported": "Audit log exported",
    "inventory.opening_stock_set": "Opening stock set",
    "inventory.adjustment_rejected": "Stock adjustment rejected",
}


def action_label(action: str) -> str:
    if action in _ACTION_LABELS:
        return _ACTION_LABELS[action]
    prefix, _, verb = action.partition(".")
    noun = _NOUNS.get(prefix, prefix.replace("_", " ").capitalize())
    return f"{noun} {verb.replace('_', ' ')}".strip()


# Badge colour group, from the verb.
_KIND_WORDS = {
    "create": ("created", "recorded", "imported", "accepted", "set", "signup", "linked", "requested"),
    "approve": ("approved", "confirmed", "fulfilled", "received", "restored", "reactivated", "unarchived"),
    "delete": ("deleted", "voided", "cancelled", "archived", "deactivated", "revoked", "rejected", "purged"),
}


def kind_of(action: str) -> str:
    """`create`, `update`, `approve`, `delete` or `security` (sign-ins): for the badge colour."""
    if action.startswith("auth."):
        return "security"
    verb = action.partition(".")[2]
    last = verb.rsplit("_", 1)[-1]
    for kind, words in _KIND_WORDS.items():
        if verb in words or last in words:
            return kind
    return "update"


# --------------------------------------------------------------------------- #
# One-line message ("Ada confirmed INV-0042")
# --------------------------------------------------------------------------- #
_VERBS = {
    "sales_order.created": "recorded", "sales_order.fulfilled": "completed",
    "sales_order.cancelled": "cancelled", "sales_return.created": "processed a return for",
    "sales_return.requested": "requested a return for", "sales_return.approved": "approved the return",
    "sales_return.rejected": "rejected the return", "sales_return.cancelled": "withdrew the return",
    "invoice.created": "created", "invoice.confirmed": "confirmed", "invoice.voided": "voided",
    "invoice.updated": "updated", "invoice.archived": "archived", "invoice.unarchived": "restored",
    "invoice.payment_recorded": "recorded a payment on",
    "product.created": "added product", "product.updated": "updated product",
    "product.archived": "archived product", "product.restored": "restored product",
    "product.imported": "imported products from",
    "inventory.adjusted": "adjusted stock of", "inventory.adjustment_rejected": "rejected a stock adjustment for",
    "inventory.opening_stock_set": "added opening stock for",
    "purchase_order.created": "created", "purchase_order.approved": "approved",
    "purchase_order.updated": "updated", "purchase_order.received": "received goods for",
    "purchase_order.cancelled": "cancelled", "purchase_order.deleted": "deleted",
    "purchase_order.payment_recorded": "recorded a supplier payment for",
    "purchase_return.created": "returned goods to the supplier for",
    "purchase_invoice.recorded": "recorded a supplier invoice for", "purchase_invoice.voided": "voided supplier invoice",
    "customer.created": "added customer", "customer.updated": "updated customer",
    "customer.deactivated": "deactivated customer", "customer.deleted": "deleted customer",
    "customer.credit_adjusted": "changed the credit limit of",
    "expense.recorded": "recorded expense", "expense.updated": "updated expense", "expense.voided": "voided expense",
    "location.created": "added location", "location.default_changed": "set the default location to",
    "invitation.created": "invited", "invitation.resent": "resent the invitation to",
    "invitation.revoked": "revoked the invitation to", "invitation.accepted": "accepted an invitation to",
    "membership.role_changed": "changed the role of", "membership.locations_changed": "changed the locations of",
    "membership.deactivated": "deactivated", "membership.reactivated": "reactivated",
    "role.created": "created role", "role.updated": "updated role", "role.deleted": "deleted role",
    "role.permissions_changed": "changed the permissions of",
    "organization.created": "created the business", "organization.updated": "updated the business settings",
    "notification_settings.updated": "updated the notification settings",
    "auth.login": "signed in", "auth.logout": "signed out",
    "auth.google_signup": "signed up with Google", "auth.google_linked": "linked a Google account",
    "audit_log.exported": "exported the audit log",
    "approval.requested": "asked for approval:", "approval.approved": "approved", "approval.rejected": "rejected",
    "approval.cancelled": "withdrew", "approval_rule.updated": "changed the approval rule",
    "organization.business_settings_updated": "changed the business settings",
    "organization.numbering_updated": "changed the document numbering",
    "tax_category.created": "added tax category", "tax_category.updated": "updated tax category",
    "tax_category.deleted": "deleted tax category",
    "purchase_order.sent": "sent to the supplier", "purchase_order.supplier_responded": "recorded the supplier's answer to",
}
_NO_SUBJECT = {
    "organization.updated", "notification_settings.updated", "auth.login", "auth.logout",
    "auth.google_signup", "auth.google_linked", "audit_log.exported",
    "organization.business_settings_updated", "organization.numbering_updated",
}


def actor_name(log: Any) -> str:
    actor = getattr(log, "actor", None)
    if actor is not None and getattr(actor, "name", ""):
        return actor.name
    if log.actor_email:
        return log.actor_email.split("@")[0]
    return "System"


def money_text(amount: Decimal, currency: str) -> str:
    symbol = {"NGN": "₦", "USD": "$", "GBP": "£", "EUR": "€"}.get(currency, f"{currency} ")
    return f"{symbol}{amount:,.2f}"


def message(log: Any, currency: str = "NGN") -> str:
    actor = actor_name(log)
    if log.action == "auth.login_failed":
        return f"Failed sign-in attempt for {log.actor_email or 'an account'}"
    verb = _VERBS.get(log.action, action_label(log.action).lower())
    subject = log.resource_repr
    new = log.new_values or {}
    meta = log.metadata or {}
    if log.action.startswith("expense.") and new.get("title"):
        subject = new["title"]
        if new.get("amount"):
            try:
                subject += f" ({money_text(Decimal(str(new['amount'])), currency)})"
            except (InvalidOperation, ValueError):
                pass
    elif log.action == "inventory.adjusted" and "quantity_change" in meta:
        return f"{actor} adjusted stock of {subject} by {int(meta['quantity_change']):+d}"
    elif log.action == "inventory.opening_stock_set" and "quantity" in meta:
        subject = f"{meta['quantity']} units of {subject}"
    if log.action in _NO_SUBJECT:
        return f"{actor} {verb}"
    return f"{actor} {verb} {subject}".strip()


# --------------------------------------------------------------------------- #
# "What changed" rows
# --------------------------------------------------------------------------- #
def _label(field: str) -> str:
    return field.replace("_", " ").strip().capitalize()


def _text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def changes(log: Any) -> list[dict[str, Any]]:
    """
    Field-by-field rows: {field, label, before, after}. Fields present on only one
    side show null on the other (a creation has no "before"). Unchanged fields are left out.
    """
    before = log.previous_values if isinstance(log.previous_values, dict) else {}
    after = log.new_values if isinstance(log.new_values, dict) else {}
    rows = []
    for field in list(dict.fromkeys([*before, *after])):
        old, new = _text(before.get(field)), _text(after.get(field))
        if old == new:
            continue
        rows.append({"field": field, "label": _label(field), "before": old, "after": new})
    return rows


# --------------------------------------------------------------------------- #
# Device ("Chrome on Windows")
# --------------------------------------------------------------------------- #
_BROWSERS = (("Edg/", "Edge"), ("OPR/", "Opera"), ("Chrome/", "Chrome"), ("Firefox/", "Firefox"),
             ("Safari/", "Safari"))
_SYSTEMS = (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "Windows"),
            ("Mac OS X", "Mac"), ("Linux", "Linux"))


def device(user_agent: str) -> str:
    """A short, human device name from a user agent; "" when unknown."""
    ua = user_agent or ""
    if not ua:
        return ""
    if re.search(r"okhttp|Dart/|CFNetwork", ua):
        return "Mobile app"
    if ua.startswith(("PostmanRuntime", "curl", "python-requests", "insomnia")):
        return "API client"
    browser = next((name for token, name in _BROWSERS if token in ua), "")
    system = next((name for token, name in _SYSTEMS if token in ua), "")
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or "Other"

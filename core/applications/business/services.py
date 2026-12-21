"""
Reading and changing business settings, and the policies other apps call.

Where each setting is applied
- default_payment_terms_days: customers.services.create_customer (new customers only).
- max_discount_percent: `check_discount`, called by sales (create_sale, so carts too) and
  invoices (DefaultInvoicePorts.validate_discount).
- receipt_message: returned with the settings; receipts print it.
- receiving_requires_expiry: purchase.services.receive_purchase_order.
- auto_generate_sku / sku_prefix: products.services.generate_sku / create_product.
- default_minimum_stock_level: products.services.create_product.
- expiry_warning_days: stored on the Batch/Expiry notification setting (one source for the
  alert, the dashboard and reports); `expiry_warning_days` reads it.
- payment_methods_by_role: `check_payment_methods`, called by create_sale and payments.receipts.
- Document numbering: invoice.services.documents (plan-gated), exposed here.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from django.db import transaction
from rest_framework.exceptions import ValidationError

from core.applications.business.errors import DiscountNeedsApproval, PaymentMethodNotAllowed, TaxCategoryInUse
from core.applications.business.models import BusinessSettings, TaxCategory
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.services import record as audit_record
from core.helper.enums import PaymentMethod, PermissionCode
from core.helper.request_memo import clear as clear_request_memo
from core.helper.request_memo import memoised

# Owner and Administrator may always take every payment method.
UNRESTRICTED_ROLE_SLUGS = frozenset({"owner", "administrator"})
DEFAULT_EXPIRY_WARNING_DAYS = 30
SETTINGS_FIELDS = (
    "default_payment_terms_days", "max_discount_percent", "receipt_message", "receiving_requires_expiry",
    "auto_generate_sku", "sku_prefix", "default_minimum_stock_level",
)


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #
def get_settings(organization: Any) -> BusinessSettings:
    """The organisation's settings (created with defaults on first use). Once per request."""
    def load() -> BusinessSettings:
        found = BusinessSettings.objects.filter(organization=organization).first()
        return found or BusinessSettings.objects.get_or_create(organization=organization)[0]

    return memoised(("business_settings", str(organization.pk)), load)


def expiry_warning_days(organization: Any) -> int:
    from core.applications.notification.events import BATCH_EXPIRY
    from core.applications.notification.preferences import setting_for

    def load() -> int:
        options = setting_for(organization, BATCH_EXPIRY).options or {}
        return int(options.get("days_before_expiry", DEFAULT_EXPIRY_WARNING_DAYS))

    return memoised(("expiry_warning_days", str(organization.pk)), load)


def _snapshot(row: BusinessSettings) -> dict[str, Any]:
    values = {field: getattr(row, field) for field in SETTINGS_FIELDS}
    values["max_discount_percent"] = (
        str(row.max_discount_percent) if row.max_discount_percent is not None else None
    )
    values["payment_methods_by_role"] = row.payment_methods_by_role
    return values


# --------------------------------------------------------------------------- #
# Changing
# --------------------------------------------------------------------------- #
def _clean_payment_methods(organization: Any, raw: Any) -> dict[str, list[str]]:
    from core.applications.users.models import Role

    if not isinstance(raw, dict):
        raise ValidationError({"payment_methods_by_role": "Send an object: {role id: [methods]}."})
    roles = {uuid.UUID(str(role.pk)): role for role in Role.objects.filter(organization=organization)}
    cleaned: dict[str, list[str]] = {}
    for raw_id, methods in raw.items():
        try:
            role = roles.get(uuid.UUID(str(raw_id)))
        except ValueError:
            role = None
        if role is None:
            raise ValidationError({"payment_methods_by_role": f"Unknown role: {raw_id}."})
        if role.is_system and role.slug in UNRESTRICTED_ROLE_SLUGS:
            raise ValidationError({"payment_methods_by_role": f"{role.name} can always take every method."})
        if methods is None:  # null = no restriction for this role
            continue
        if not isinstance(methods, list) or not methods:
            raise ValidationError({"payment_methods_by_role": f"{role.name}: list at least one method, or null."})
        unknown = [m for m in methods if m not in PaymentMethod.values]
        if unknown:
            raise ValidationError({"payment_methods_by_role": f"Unknown payment method: {unknown[0]}."})
        cleaned[str(uuid.UUID(str(role.pk)))] = sorted(set(methods))
    return cleaned


@transaction.atomic
def update_settings(organization: Any, *, actor: Any, changes: dict[str, Any], audit_context: Any = None):
    row = get_settings(organization)
    row = BusinessSettings.objects.select_for_update().get(pk=row.pk)
    before = _snapshot(row)

    for field in SETTINGS_FIELDS:
        if field in changes:
            setattr(row, field, changes[field])
    if "sku_prefix" in changes:
        prefix = (changes["sku_prefix"] or "").strip().upper()
        if prefix and not prefix.replace("-", "").isalnum():
            raise ValidationError({"sku_prefix": "Letters, numbers and '-' only."})
        row.sku_prefix = prefix
    if "receipt_message" in changes:
        row.receipt_message = (changes["receipt_message"] or "").strip()
    if "payment_methods_by_role" in changes:
        row.payment_methods_by_role = _clean_payment_methods(organization, changes["payment_methods_by_role"])
    row.updated_by = actor
    row.full_clean(exclude=["organization", "updated_by"])
    row.save()

    previous_days = expiry_warning_days(organization)
    if "expiry_warning_days" in changes and changes["expiry_warning_days"] != previous_days:
        from core.applications.notification.events import BATCH_EXPIRY
        from core.applications.notification.preferences import update_settings as update_notification_settings

        update_notification_settings(
            organization, actor=actor, audit_context=audit_context,
            changes=[{"event": BATCH_EXPIRY, "options": {"days_before_expiry": changes["expiry_warning_days"]}}],
        )

    clear_request_memo()  # later reads in this request see the new values
    after = _snapshot(row)
    changed = {key: value for key, value in after.items() if before.get(key) != value}
    if changed:
        audit_record(
            action=AuditAction.BUSINESS_SETTINGS_UPDATED, organization=organization, actor=actor,
            resource=organization, previous_values={key: before.get(key) for key in changed},
            new_values=changed, context=audit_context,
        )
    return row


# --------------------------------------------------------------------------- #
# Policies
# --------------------------------------------------------------------------- #
def _membership_role(actor: Any, organization: Any):
    from core.applications.users.models import Membership

    def load():
        membership = (
            Membership.objects.effective().for_user(actor).for_organization(organization)
            .select_related("role").first()
        )
        return membership.role if membership else None

    return memoised(("membership_role", getattr(actor, "pk", None), str(organization.pk)), load)


def allowed_payment_methods(actor: Any, organization: Any) -> list[str] | None:
    """The methods `actor` may take, or None for every method."""
    if getattr(actor, "is_superuser", False):
        return None
    role = _membership_role(actor, organization)
    if role is None or (role.is_system and role.slug in UNRESTRICTED_ROLE_SLUGS):
        return None
    allowed = get_settings(organization).payment_methods_by_role.get(str(uuid.UUID(str(role.pk))))
    return list(allowed) if allowed else None


def check_payment_methods(actor: Any, organization: Any, methods) -> None:
    """403 PAYMENT_METHOD_NOT_ALLOWED if the caller's role may not take one of `methods`."""
    allowed = allowed_payment_methods(actor, organization)
    if allowed is None:
        return
    for method in methods:
        if method and str(method) not in allowed:
            raise PaymentMethodNotAllowed(
                f"Your role can't take {PaymentMethod(method).label if method in PaymentMethod.values else method} "
                "payments. Ask a manager, or use another method.",
                detail={"method": str(method), "allowed_methods": allowed},
            )


def till_settings(actor: Any, organization: Any) -> dict[str, Any]:
    """What the caller's till needs: their payment methods, their discount limit and the receipt message."""
    from core.applications.users.services import has_org_permission

    row = get_settings(organization)
    allowed = allowed_payment_methods(actor, organization)
    uncapped = has_org_permission(actor, organization, PermissionCode.APPROVE_REQUESTS)
    return {
        "payment_methods": allowed if allowed is not None else list(PaymentMethod.values),
        "payment_methods_restricted": allowed is not None,
        "can_apply_discount": uncapped or has_org_permission(actor, organization, PermissionCode.APPLY_DISCOUNT),
        "max_discount_percent": None if uncapped else row.max_discount_percent,
        "receipt_message": row.receipt_message,
    }


def check_discount(
    organization: Any, actor: Any, *, discount: Decimal, subtotal: Decimal, approval_id: Any = None,
) -> None:
    """
    A discount given by hand (not automatic bulk discounts):
    - members holding APPROVE_REQUESTS may give any discount;
    - others need APPLY_DISCOUNT and must stay within max_discount_percent of `subtotal`;
    - otherwise an approved `invoice.discount` request (approval_id) covering the amount, or
      403 DISCOUNT_NEEDS_APPROVAL (403 without APPLY_DISCOUNT and no approval).
    """
    from core.applications.users.services import has_org_permission

    discount = Decimal(discount or 0)
    if discount <= 0:
        return
    if has_org_permission(actor, organization, PermissionCode.APPROVE_REQUESTS):
        return
    cap = get_settings(organization).max_discount_percent
    subtotal = Decimal(subtotal or 0)
    percent = (discount * 100 / subtotal).quantize(Decimal("0.01")) if subtotal > 0 else Decimal("100")
    over_cap = cap is not None and percent > cap
    may_discount = has_org_permission(actor, organization, PermissionCode.APPLY_DISCOUNT)
    if may_discount and not over_cap:
        return
    if approval_id:
        from core.applications.approvals.models import ApprovalAction
        from core.applications.approvals.services import use_approval

        use_approval(organization, approval_id, action=ApprovalAction.DISCOUNT, actor=actor, amount=discount)
        return
    if not may_discount:
        message = "Your role can't give discounts. Ask a manager to approve it (discount_approval_id)."
    else:
        message = (f"The most you can take off alone is {cap}%; this is {percent}%. "
                   "Ask a manager to approve it (discount_approval_id).")
    raise DiscountNeedsApproval(
        message,
        detail={"discount": str(discount), "percent": str(percent),
                "max_discount_percent": str(cap) if cap is not None else None},
    )


# --------------------------------------------------------------------------- #
# Tax categories
# --------------------------------------------------------------------------- #
def _tax_snapshot(category: TaxCategory) -> dict[str, Any]:
    return {"name": category.name, "tax_config": category.tax_config,
            "rate": str(category.rate) if category.rate is not None else None, "is_active": category.is_active}


def _assert_name_free(organization: Any, name: str, exclude_pk: Any = None) -> None:
    taken = TaxCategory.objects.filter(organization=organization, name__iexact=name)
    if exclude_pk is not None:
        taken = taken.exclude(pk=exclude_pk)
    if taken.exists():
        raise ValidationError({"name": f"There is already a tax category called '{name}'."})


@transaction.atomic
def create_tax_category(organization: Any, *, actor: Any, data: dict[str, Any], audit_context: Any = None):
    name = (data.get("name") or "").strip()
    if not name:
        raise ValidationError({"name": "Give the category a name."})
    _assert_name_free(organization, name)
    category = TaxCategory(organization=organization, **{**data, "name": name})
    category.full_clean(exclude=["organization"])
    category.save()
    audit_record(action=AuditAction.TAX_CATEGORY_CREATED, organization=organization, actor=actor,
                 resource=category, new_values=_tax_snapshot(category), context=audit_context)
    return category


@transaction.atomic
def update_tax_category(category: TaxCategory, *, actor: Any, changes: dict[str, Any], audit_context: Any = None):
    category = TaxCategory.objects.select_for_update().get(pk=category.pk)
    before = _tax_snapshot(category)
    if "name" in changes:
        changes["name"] = (changes["name"] or "").strip()
        if not changes["name"]:
            raise ValidationError({"name": "Give the category a name."})
        _assert_name_free(category.organization, changes["name"], exclude_pk=category.pk)
    for field, value in changes.items():
        setattr(category, field, value)
    category.full_clean(exclude=["organization"])
    category.save()
    audit_record(action=AuditAction.TAX_CATEGORY_UPDATED, organization=category.organization, actor=actor,
                 resource=category, previous_values=before, new_values=_tax_snapshot(category),
                 context=audit_context)
    return category


@transaction.atomic
def delete_tax_category(category: TaxCategory, *, actor: Any, audit_context: Any = None) -> None:
    in_use = category.products.count()
    if in_use:
        raise TaxCategoryInUse(detail={"products": in_use})
    audit_record(action=AuditAction.TAX_CATEGORY_DELETED, organization=category.organization, actor=actor,
                 resource=category, previous_values=_tax_snapshot(category), context=audit_context)
    category.delete()

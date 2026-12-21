"""
The approval engine: rules, requests, decisions, and using an approval.

Purchase orders
    `submit_purchase` → pending → `approve` / `reject` (or the requester `cancel`s).
    `require_purchase_approval` is called before a PO is sent, marked ordered or received.
    `purchase_changed` is called after a PO is edited: a pending request is withdrawn if
    the total changed, and an approval stops covering the order if the total went up.

Ask first, then complete (till)
    `ask` → pending → `approve` / `reject`. The cashier then completes the sale/invoice with
    `approval_id`; `use_approval` (called through the invoice ports) checks it and marks it
    used, in the same transaction as the sale, so a failed sale leaves it unused.

Who decides
    The Owner always may. Purchase orders: the rule's roles, or anyone holding
    APPROVE_REQUESTS when the rule names none. Ask-first requests: APPROVE_REQUESTS.
    Deciders must work at the request's branch. Nobody decides their own request
    except the Owner.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from core.applications.approvals.errors import (
    ApprovalAlreadyPending,
    ApprovalNotFound,
    ApprovalNotPending,
    ApprovalNotRequired,
    CannotDecideOwnRequest,
    NotAnApprover,
    PurchaseApprovalRequired,
)
from core.applications.approvals.models import (
    ASK_FIRST_ACTIONS,
    RULE_ACTIONS,
    ApprovalAction,
    ApprovalRequest,
    ApprovalRule,
    ApprovalStatus,
)
from core.applications.notification import triggers
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.services import record as audit_record
from core.applications.users import services as user_services
from core.applications.users.models import Membership, Role
from core.applications.warehouse.access import LocationScope
from core.helper.enums import PermissionCode, PurchaseStatusChoices
from core.helper.request_memo import memoised

ASK_FIRST_VALID_FOR = timedelta(hours=24)
OWNER_SLUG = "owner"
_CENT = Decimal("0.01")


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(_CENT)


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #
def get_rule(organization: Any, action: str) -> ApprovalRule | None:
    """The active rule for `action`, or None (nothing needs approval). Once per request (list pages)."""
    return memoised(
        ("approval_rule", str(organization.pk), action),
        lambda: ApprovalRule.objects.filter(organization=organization, action=action, is_active=True).first(),
    )


def list_rules(organization: Any) -> list[ApprovalRule]:
    """One entry per configurable action; an unsaved, inactive one when the business has none yet."""
    saved = {
        rule.action: rule
        for rule in ApprovalRule.objects.filter(organization=organization).prefetch_related("approver_roles")
    }
    return [
        saved.get(action) or ApprovalRule(organization=organization, action=action, is_active=False)
        for action in RULE_ACTIONS
    ]


def _rule_snapshot(rule: ApprovalRule) -> dict[str, Any]:
    return {
        "is_active": rule.is_active,
        "threshold": str(rule.threshold),
        "approver_role_ids": sorted(str(pk) for pk in rule.approver_roles.values_list("pk", flat=True)),
    }


@transaction.atomic
def save_rule(
    organization: Any,
    action: str,
    *,
    is_active: bool,
    threshold: Decimal,
    approver_roles: list[Role],
    actor: Any,
    audit_context: Any = None,
) -> ApprovalRule:
    if action not in RULE_ACTIONS:
        raise ValidationError({"action": f"'{action}' can't have an approval rule."})
    if threshold < 0:
        raise ValidationError({"threshold": "Can't be negative."})
    for role in approver_roles:
        if role.organization_id != organization.pk:
            raise ValidationError({"approver_role_ids": "Role not found."})

    rule, created = ApprovalRule.objects.select_for_update().get_or_create(
        organization=organization, action=action,
        defaults={"is_active": is_active, "threshold": _money(threshold), "updated_by": actor},
    )
    before = None if created else _rule_snapshot(rule)
    rule.is_active = is_active
    rule.threshold = _money(threshold)
    rule.updated_by = actor
    rule.save()
    rule.approver_roles.set(approver_roles)
    audit_record(
        action=AuditAction.APPROVAL_RULE_UPDATED, organization=organization, actor=actor, resource=rule,
        previous_values=before, new_values=_rule_snapshot(rule), metadata={"action": action},
        context=audit_context,
    )
    return rule


# --------------------------------------------------------------------------- #
# Who may decide
# --------------------------------------------------------------------------- #
def is_owner(user: Any, organization: Any) -> bool:
    return user_services.has_org_role(user, organization, OWNER_SLUG)


def _po_approver_role_ids(organization: Any) -> frozenset:
    def compute() -> frozenset:
        rule = ApprovalRule.objects.filter(organization=organization, action=ApprovalAction.PURCHASE_ORDER).first()
        return frozenset(rule.approver_roles.values_list("pk", flat=True)) if rule else frozenset()

    return memoised(("po_approver_roles", str(organization.pk)), compute)


def _holds_role(user: Any, organization: Any, role_ids: frozenset) -> bool:
    return memoised(
        ("holds_role", user.pk, str(organization.pk), tuple(sorted(str(pk) for pk in role_ids))),
        lambda: Membership.objects.effective().for_user(user).for_organization(organization)
        .filter(role_id__in=role_ids).exists(),
    )


def may_decide(user: Any, organization: Any, action: str) -> bool:
    """Whether `user` may decide requests of this kind (ignoring branch and who asked)."""
    if is_owner(user, organization):
        return True
    if action == ApprovalAction.PURCHASE_ORDER:
        role_ids = _po_approver_role_ids(organization)
        if role_ids:
            return _holds_role(user, organization, role_ids)
    return user_services.has_org_permission(user, organization, PermissionCode.APPROVE_REQUESTS)


def can_decide(user: Any, request: ApprovalRequest, *, scope: LocationScope | None = None) -> bool:
    organization = request.organization
    scope = scope or LocationScope.for_user(user, organization)
    if request.warehouse_id and not scope.allows(request.warehouse_id):
        return False
    return may_decide(user, organization, request.action)


def deciders(request: ApprovalRequest) -> list[Any]:
    """Users who may decide `request` (same rules as may_decide), before branch access and
    the requester are taken out; the notification dispatcher applies both."""
    from django.db.models import Q

    organization = request.organization
    members = Membership.objects.effective().filter(organization=organization, user__is_active=True)
    owner = Q(role__slug=OWNER_SLUG, role__is_system=True)
    role_ids = _po_approver_role_ids(organization) if request.action == ApprovalAction.PURCHASE_ORDER else frozenset()
    if role_ids:
        members = members.filter(owner | Q(role_id__in=role_ids))
    else:
        members = members.granting(PermissionCode.APPROVE_REQUESTS)
    return [membership.user for membership in members.select_related("user")]


def allowed_actions(user: Any, request: ApprovalRequest, *, scope: LocationScope | None = None) -> list[str]:
    if request.status != ApprovalStatus.PENDING:
        return []
    actions = []
    own = request.requested_by_id == user.pk
    if can_decide(user, request, scope=scope) and (not own or is_owner(user, request.organization)):
        actions += ["approve", "reject"]
    if own:
        actions.append("cancel")
    return actions


def sees_all_requests(user: Any, organization: Any) -> bool:
    """Deciders and approval viewers see every request in their branches; others only their own."""
    return (
        user_services.has_org_permission(user, organization, PermissionCode.VIEW_APPROVALS)
        or any(may_decide(user, organization, action) for action in ApprovalAction.values)
    )


# --------------------------------------------------------------------------- #
# Purchase orders
# --------------------------------------------------------------------------- #
def purchase_rule(purchase: Any) -> ApprovalRule | None:
    """The rule that applies to this PO at its current total, or None."""
    rule = get_rule(purchase.organization, ApprovalAction.PURCHASE_ORDER)
    if rule is not None and _money(purchase.ordered_value) >= rule.threshold:
        return rule
    return None


def purchase_approval_satisfied(purchase: Any) -> bool:
    from core.applications.purchase.models import PurchaseApprovalStatus

    if purchase_rule(purchase) is None:
        return True
    return (
        purchase.approval_status == PurchaseApprovalStatus.APPROVED
        and purchase.approved_amount is not None
        and _money(purchase.ordered_value) <= purchase.approved_amount
    )


def require_purchase_approval(purchase: Any, *, doing: str) -> None:
    """Raise 409 PURCHASE_APPROVAL_REQUIRED unless the PO needs no approval or is approved for its total."""
    if purchase_approval_satisfied(purchase):
        return
    rule = purchase_rule(purchase)
    raise PurchaseApprovalRequired(
        f"This purchase order needs approval before it can be {doing}.",
        detail={
            "purchase_id": str(purchase.pk),
            "ordered_value": str(_money(purchase.ordered_value)),
            "threshold": str(rule.threshold) if rule else None,
            "approval_status": purchase.approval_status,
        },
    )


@transaction.atomic
def submit_purchase(purchase: Any, *, actor: Any, note: str = "", audit_context: Any = None) -> ApprovalRequest:
    from core.applications.purchase.models import Purchase, PurchaseApprovalStatus

    purchase = Purchase.objects.select_for_update().select_related("vendor", "warehouse").get(pk=purchase.pk)
    if purchase.status != PurchaseStatusChoices.DRAFT:
        raise ApprovalNotRequired(
            "Only a draft purchase order goes for approval.", detail={"status": purchase.status},
        )
    if purchase.approval_status == PurchaseApprovalStatus.PENDING:
        raise ApprovalAlreadyPending(detail={"purchase_id": str(purchase.pk)})
    rule = purchase_rule(purchase)
    if rule is None:
        raise ApprovalNotRequired(
            "This purchase order is under the approval threshold. Send it directly.",
            detail={"ordered_value": str(_money(purchase.ordered_value))},
        )
    if purchase_approval_satisfied(purchase):
        raise ApprovalNotRequired("This purchase order is already approved.", detail={"purchase_id": str(purchase.pk)})

    amount = _money(purchase.ordered_value)
    request = ApprovalRequest.objects.create(
        organization=purchase.organization,
        action=ApprovalAction.PURCHASE_ORDER,
        amount=amount,
        warehouse=purchase.warehouse,
        purchase=purchase,
        note=(note or "").strip(),
        details={
            "purchase_number": purchase.purchase_number,
            "supplier": purchase.vendor.company_name,
            "lines": purchase.items.count(),
            "threshold": str(rule.threshold),
        },
        requested_by=actor,
    )
    purchase.approval_status = PurchaseApprovalStatus.PENDING
    purchase.approved_amount = None
    purchase.save(update_fields=["approval_status", "approved_amount", "updated_at"])
    _audit(AuditAction.APPROVAL_REQUESTED, request, actor, audit_context)
    triggers.approval_requested(request)
    return request


def purchase_changed(purchase: Any, *, actor: Any) -> None:
    """After an edit: withdraw a pending request whose total no longer matches; drop an approval the total outgrew."""
    from core.applications.purchase.models import PurchaseApprovalStatus

    total = _money(purchase.ordered_value)
    if purchase.approval_status == PurchaseApprovalStatus.PENDING:
        open_requests = ApprovalRequest.objects.select_for_update().filter(
            purchase=purchase, status=ApprovalStatus.PENDING,
        )
        if all(request.amount == total for request in open_requests):
            return
        for request in open_requests:
            _withdraw(request, actor=actor, reason="The order total changed after it was sent for approval.")
    elif purchase.approval_status == PurchaseApprovalStatus.APPROVED:
        if purchase.approved_amount is not None and total <= purchase.approved_amount:
            return
    else:
        return
    purchase.approval_status = PurchaseApprovalStatus.NONE
    purchase.approved_amount = None
    purchase.save(update_fields=["approval_status", "approved_amount", "updated_at"])


def purchase_cancelled(purchase: Any, *, actor: Any) -> None:
    """A cancelled PO's open request is withdrawn."""
    for request in ApprovalRequest.objects.select_for_update().filter(purchase=purchase, status=ApprovalStatus.PENDING):
        _withdraw(request, actor=actor, reason="The purchase order was cancelled.")


# --------------------------------------------------------------------------- #
# Ask first, then complete
# --------------------------------------------------------------------------- #
@transaction.atomic
def ask(
    organization: Any,
    *,
    actor: Any,
    action: str,
    amount: Decimal,
    warehouse: Any,
    customer: Any = None,
    note: str = "",
    audit_context: Any = None,
) -> ApprovalRequest:
    if action not in ASK_FIRST_ACTIONS:
        raise ValidationError({"action": "Purchase orders are sent for approval from the purchase order."})
    amount = _money(amount)
    if amount <= 0:
        raise ValidationError({"amount": "Must be more than 0."})
    if warehouse.organization_id != organization.pk:
        raise ValidationError({"warehouse_id": "Branch not found."})
    details: dict[str, Any] = {}
    if customer is not None:
        if customer.organization_id != organization.pk:
            raise ValidationError({"customer_id": "Customer not found."})
        details.update(customer_name=customer.name)
    if action == ApprovalAction.CREDIT_OVERRIDE:
        if customer is None:
            raise ValidationError({"customer_id": "Say which customer the sale is for."})
        if getattr(customer, "is_walk_in", False):
            raise ValidationError({"customer_id": "A walk-in sale can't go on credit."})
        details.update(credit_limit=str(customer.credit_limit), balance=str(customer.balance))

    request = ApprovalRequest.objects.create(
        organization=organization, action=action, amount=amount, warehouse=warehouse, customer=customer,
        note=(note or "").strip(), details=details, requested_by=actor,
    )
    _audit(AuditAction.APPROVAL_REQUESTED, request, actor, audit_context)
    triggers.approval_requested(request)
    return request


def use_approval(
    organization: Any, approval_id: Any, *, action: str, actor: Any, amount: Decimal, customer: Any = None,
) -> ApprovalRequest:
    """
    Check and use up an ask-first approval. Call inside the transaction that does the action.
    Raises ApprovalRequiredError (the invoice ports' error) when it can't be used.
    """
    from core.applications.invoice.exceptions import ApprovalRequiredError

    def refuse(message: str, **detail: Any) -> ApprovalRequiredError:
        return ApprovalRequiredError(message, detail={"approval_id": str(approval_id), "action": action, **detail})

    try:
        pk = uuid.UUID(str(approval_id))
    except ValueError:
        raise refuse("That approval id isn't valid.") from None
    request = (
        ApprovalRequest.objects.select_for_update()
        .filter(organization=organization, pk=pk, action=action)
        .first()
    )
    if request is None:
        raise refuse("No approval with that id for this action.")
    if request.status != ApprovalStatus.APPROVED:
        raise refuse(f"This approval is {request.get_status_display().lower()}, so it can't be used.",
                     status=request.status)
    if request.expires_at and request.expires_at <= timezone.now():
        raise refuse("This approval has expired. Ask again.", expired_at=request.expires_at.isoformat())
    if request.requested_by_id != getattr(actor, "pk", None):
        raise refuse("Only the person who asked can use this approval.")
    if _money(amount) > request.amount:
        raise refuse(f"The approval covers up to {request.amount}; this is {_money(amount)}.",
                     approved_amount=str(request.amount), amount=str(_money(amount)))
    if request.customer_id and customer is not None and request.customer_id != customer.pk:
        raise refuse("This approval is for a different customer.")

    request.status = ApprovalStatus.USED
    request.used_at = timezone.now()
    request.save(update_fields=["status", "used_at", "updated_at"])
    return request


# --------------------------------------------------------------------------- #
# Decisions
# --------------------------------------------------------------------------- #
def _lock(organization: Any, request_id: Any) -> ApprovalRequest:
    try:
        pk = uuid.UUID(str(request_id))
    except ValueError:
        raise ApprovalNotFound() from None
    request = (
        ApprovalRequest.objects.select_for_update()
        .filter(organization=organization, pk=pk)
        .first()
    )
    if request is None:
        raise ApprovalNotFound()
    return request


def _check_decider(actor: Any, request: ApprovalRequest) -> None:
    if request.status != ApprovalStatus.PENDING:
        raise ApprovalNotPending(detail={"status": request.status})
    if request.requested_by_id == actor.pk and not is_owner(actor, request.organization):
        raise CannotDecideOwnRequest()
    if not can_decide(actor, request):
        raise NotAnApprover()


def _audit(action: str, request: ApprovalRequest, actor: Any, audit_context: Any, **extra: Any) -> None:
    audit_record(
        action=action, organization=request.organization, actor=actor, resource=request,
        new_values={"status": request.status}, reason=extra.pop("reason", ""),
        metadata={
            "approval_action": request.action, "amount": str(request.amount),
            "purchase_id": str(request.purchase_id) if request.purchase_id else None,
            "customer_id": str(request.customer_id) if request.customer_id else None,
            "warehouse_id": str(request.warehouse_id) if request.warehouse_id else None,
            **extra,
        },
        context=audit_context,
    )


def _set_purchase_status(request: ApprovalRequest, status: str, approved_amount: Decimal | None) -> None:
    from core.applications.purchase.models import Purchase

    if not request.purchase_id:
        return
    Purchase.objects.filter(pk=request.purchase_id).update(
        approval_status=status, approved_amount=approved_amount, updated_at=timezone.now(),
    )


@transaction.atomic
def approve(organization: Any, request_id: Any, *, actor: Any, note: str = "", audit_context: Any = None):
    from core.applications.purchase.models import PurchaseApprovalStatus

    request = _lock(organization, request_id)
    _check_decider(actor, request)
    now = timezone.now()
    request.status = ApprovalStatus.APPROVED
    request.decided_by = actor
    request.decided_at = now
    request.decision_note = (note or "").strip()
    if request.action in ASK_FIRST_ACTIONS:
        request.expires_at = now + ASK_FIRST_VALID_FOR
    request.save()
    _set_purchase_status(request, PurchaseApprovalStatus.APPROVED, request.amount)
    _audit(AuditAction.APPROVAL_APPROVED, request, actor, audit_context)
    triggers.approval_decided(request, actor=actor, approved=True)
    return request


@transaction.atomic
def reject(organization: Any, request_id: Any, *, actor: Any, reason: str, audit_context: Any = None):
    from core.applications.purchase.models import PurchaseApprovalStatus

    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "Say why, so the requester knows what to change."})
    request = _lock(organization, request_id)
    _check_decider(actor, request)
    request.status = ApprovalStatus.REJECTED
    request.decided_by = actor
    request.decided_at = timezone.now()
    request.rejection_reason = reason
    request.save()
    _set_purchase_status(request, PurchaseApprovalStatus.REJECTED, None)
    _audit(AuditAction.APPROVAL_REJECTED, request, actor, audit_context, reason=reason)
    triggers.approval_decided(request, actor=actor, approved=False)
    return request


def _withdraw(request: ApprovalRequest, *, actor: Any, reason: str, audit_context: Any = None) -> None:
    request.status = ApprovalStatus.CANCELLED
    request.cancelled_at = timezone.now()
    request.cancel_reason = reason[:255]
    request.save(update_fields=["status", "cancelled_at", "cancel_reason", "updated_at"])
    _audit(AuditAction.APPROVAL_CANCELLED, request, actor, audit_context, reason=reason)
    triggers.approval_withdrawn(request, actor=actor, reason=reason)


@transaction.atomic
def cancel(organization: Any, request_id: Any, *, actor: Any, reason: str = "", audit_context: Any = None):
    from core.applications.purchase.models import PurchaseApprovalStatus

    request = _lock(organization, request_id)
    if request.status != ApprovalStatus.PENDING:
        raise ApprovalNotPending(detail={"status": request.status})
    if request.requested_by_id != actor.pk:
        raise NotAnApprover("Only the person who asked can withdraw this request.")
    _withdraw(request, actor=actor, reason=(reason or "").strip() or "Withdrawn by the requester.",
              audit_context=audit_context)
    _set_purchase_status(request, PurchaseApprovalStatus.NONE, None)
    return request

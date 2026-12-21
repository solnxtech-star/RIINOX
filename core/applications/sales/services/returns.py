from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from core.applications.inventory.services import process_return_inventory_and_ledger
from core.applications.notification import triggers as notification_triggers
from core.applications.sales.services.credit_notes import issue_credit_note_for_return
from core.applications.sales.models import Sale, SaleItem, SaleReturn, SaleReturnItem
from core.applications.notification.audit.action import AuditAction
from core.applications.sales.services.audit import record_sale_return_audit_event
from core.applications.sales.services.audit import record_sale_return_decision_event
from core.applications.sales.services.exceptions import SaleNotFoundError
from core.applications.sales.services.exceptions import SaleValidationError
from core.applications.subscriptions.services.entitlements import (
    ensure_subscription_active,
)
from core.applications.users.services import has_org_permission
from core.helper.enums import PermissionCode
from core.helper.enums import SaleFulfillmentStatusChoices
from core.helper.enums import SaleReturnStatusChoices
from core.helper.money import CENT, quantize_money

logger = logging.getLogger(__name__)


def _money(value: Any, *, field: str = "amount") -> Decimal:
    """Safely parse and quantize a money value to whole cents."""
    try:
        return quantize_money(value, field=field)
    except ValueError as exc:
        raise SaleValidationError(f"Invalid {field}.", detail={field: str(value)}) from exc


def _returnable_amount(item: SaleItem, quantity: int) -> Decimal:
    """The most that can be refunded for `quantity` of this line."""
    return (item.total * quantity / item.quantity).quantize(CENT)


def _same_id(a: Any, b: Any) -> bool:
    """UUIDs compare equal whatever their text form (with or without dashes)."""
    return str(a).replace("-", "").lower() == str(b).replace("-", "").lower()


def can_approve_returns(user: Any, organization: Any) -> bool:
    """Members holding APPROVE_REQUESTS (managers, owners, admins) approve returns, and theirs apply at once."""
    if user is None or organization is None:
        return False
    return has_org_permission(user, organization, PermissionCode.APPROVE_REQUESTS)


def _pending_quantities(sale_item_ids) -> dict[Any, int]:
    """Quantities already asked for in returns still waiting for approval; they are held back."""
    rows = (
        SaleReturnItem.objects.filter(
            sale_item_id__in=sale_item_ids, sale_return__status=SaleReturnStatusChoices.PENDING
        )
        .values("sale_item_id")
        .annotate(total=Sum("quantity"))
    )
    return {row["sale_item_id"]: row["total"] for row in rows}


@transaction.atomic
def create_sale_return(data: dict[str, Any], *, actor: Any = None) -> SaleReturn:
    """
    Record a return (PRD §23). Someone who can approve (APPROVE_REQUESTS) completes it
    at once; anyone else's return waits as PENDING, and nothing moves until a manager
    approves it (`approve_sale_return`) or rejects it (`reject_sale_return`).

    Protections:
    - Active subscription; tenant check; no returns on a cancelled sale.
    - Sale item rows are locked (`select_for_update`), and quantities already held by
      pending returns count as taken, so two requests can't return the same unit twice.
    - Refunds can't exceed the value of the returned quantity; the declared total must match.
    - On completion: returned quantities, fulfillment status, restock and ledger, refund,
      audit and notification, all in one transaction.
    """
    data = dict(data)
    organization = data.get("organization")
    if organization is not None:
        ensure_subscription_active(organization)

    # Lock the sale: a return racing a cancellation must see the cancellation (and vice versa).
    original_sale: Sale = data["original_sale"]
    list(Sale.objects.select_for_update().filter(pk=original_sale.pk).values_list("pk", flat=True))
    original_sale.refresh_from_db()
    if organization is not None and not _same_id(original_sale.organization_id, organization.pk):
        msg = "The sale belongs to another organization."
        raise SaleValidationError(msg, detail={"sale_id": str(original_sale.pk)})

    if original_sale.cancelled_at is not None:
        msg = "Cannot return items for a cancelled sale."
        raise SaleValidationError(msg, detail={"sale_id": str(original_sale.pk)})

    items_data = list(data.pop("items", []))
    if not items_data:
        msg = "A return needs at least one item."
        raise SaleValidationError(msg, detail={"items": []})

    sale_items = {
        item.pk: item for item in SaleItem.objects.select_for_update().filter(sale=original_sale)
    }
    held = _pending_quantities(list(sale_items))
    requested: dict[Any, int] = {}
    refund_total = Decimal("0.00")

    for item_data in items_data:
        sale_item = sale_items.get(item_data["sale_item"].pk)
        if sale_item is None:
            msg = "A returned item is not part of the original sale."
            raise SaleValidationError(msg, detail={"sale_item_id": str(item_data["sale_item"].pk)})

        quantity = item_data["quantity"]
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            msg = "A returned quantity must be a whole number of at least 1."
            raise SaleValidationError(msg, detail={"sale_item_id": str(sale_item.pk)})

        requested[sale_item.pk] = requested.get(sale_item.pk, 0) + quantity
        available_returnable = sale_item.quantity - sale_item.returned_quantity - held.get(sale_item.pk, 0)
        if requested[sale_item.pk] > available_returnable:
            msg = "More is being returned than the sale still has returnable."
            raise SaleValidationError(
                msg,
                detail={
                    "sale_item_id": str(sale_item.pk),
                    "returnable": available_returnable,
                },
            )

        max_allowed = _returnable_amount(sale_item, quantity)
        if item_data.get("refund_amount") is None:
            refund = max_allowed
        else:
            refund = _money(item_data["refund_amount"], field="refund amount")
            if not Decimal(0) <= refund <= max_allowed:
                msg = "A refund exceeds the value of the returned quantity."
                raise SaleValidationError(
                    msg,
                    detail={"sale_item_id": str(sale_item.pk), "max_allowed": str(max_allowed)},
                )
        item_data["refund_amount"] = refund
        refund_total += refund

    declared = data.get("refund_amount")
    if declared is not None and _money(declared, field="refund amount") != refund_total:
        msg = "The refund total does not match its items."
        raise SaleValidationError(
            msg, detail={"declared": str(declared), "computed": str(refund_total)}
        )
    data["refund_amount"] = refund_total

    sale_return = SaleReturn.objects.create(
        **data, requested_by=actor, status=SaleReturnStatusChoices.PENDING
    )
    for item_data in items_data:
        SaleReturnItem.objects.create(sale_return=sale_return, **item_data)

    if can_approve_returns(actor, organization or original_sale.organization):
        _complete_return(sale_return, sale_items, reviewer=actor)
    else:
        record_sale_return_decision_event(
            sale_return, action=AuditAction.SALES_RETURN_REQUESTED, actor=actor
        )
        notification_triggers.return_requested(sale_return)
        logger.info(
            "sale_return.requested",
            extra={
                "organization_id": str(sale_return.organization_id),
                "sale_return_id": str(sale_return.pk),
                "refund_amount": str(refund_total),
            },
        )
    return sale_return


def _complete_return(sale_return: SaleReturn, sale_items: dict[Any, SaleItem], *, reviewer: Any) -> None:
    """Apply a return: returned quantities, sale status, restock and ledger, refund, audit. Rows are locked."""
    original_sale = sale_return.original_sale
    for return_item in sale_return.items.all():
        sale_item = sale_items[return_item.sale_item_id]
        sale_item.returned_quantity += return_item.quantity
        sale_item.save(update_fields=["returned_quantity"])

    if all(item.returned_quantity >= item.quantity for item in sale_items.values()):
        original_sale.fulfillment_status = SaleFulfillmentStatusChoices.RETURNED
        original_sale.save(update_fields=["fulfillment_status"])

    now = timezone.now()
    sale_return.status = SaleReturnStatusChoices.COMPLETED
    sale_return.reviewed_by = reviewer
    sale_return.reviewed_at = now
    sale_return.completed_at = now
    sale_return.save(update_fields=["status", "reviewed_by", "reviewed_at", "completed_at", "updated_at"])

    process_return_inventory_and_ledger(sale_return)
    # Credit note: takes the return off what is still owed on the invoice, refunds the rest.
    issue_credit_note_for_return(sale_return, actor=reviewer)
    record_sale_return_audit_event(sale_return, actor=reviewer)
    notification_triggers.refund_processed(sale_return, actor=reviewer)

    logger.info(
        "sale_return.completed",
        extra={
            "organization_id": str(sale_return.organization_id),
            "sale_return_id": str(sale_return.pk),
            "original_sale_id": str(original_sale.pk),
            "refund_amount": str(sale_return.refund_amount),
        },
    )


def _locked_pending_return(return_id: Any, organization: Any) -> SaleReturn:
    queryset = SaleReturn.objects.select_for_update(of=("self",)).select_related("original_sale")
    if organization is not None:
        queryset = queryset.filter(organization=organization)
    sale_return = queryset.filter(pk=return_id).first()
    if sale_return is None:
        raise SaleNotFoundError("Return not found.", detail={"sale_return_id": str(return_id)})
    if sale_return.status != SaleReturnStatusChoices.PENDING:
        raise SaleValidationError(
            "Only a return waiting for approval can be approved, rejected or cancelled.",
            code="RETURN_NOT_PENDING",
            detail={"sale_return_id": str(sale_return.pk), "status": sale_return.status},
        )
    return sale_return


def _refuse_self_review(sale_return: SaleReturn, actor: Any) -> None:
    """Staff ask, managers decide: nobody approves or rejects their own request."""
    if sale_return.requested_by_id is not None and sale_return.requested_by_id == getattr(actor, "pk", None):
        raise SaleValidationError(
            "Someone else must approve or reject your own return.",
            code="RETURN_SELF_REVIEW",
            detail={"sale_return_id": str(sale_return.pk)},
        )


@transaction.atomic
def approve_sale_return(return_id: Any, *, actor: Any, organization: Any = None) -> SaleReturn:
    """
    A manager approves a pending return: it completes now (stock back, refund made).
    The row is locked, so an approve racing a reject (or a second approve) loses cleanly.
    """
    sale_return = _locked_pending_return(return_id, organization)
    _refuse_self_review(sale_return, actor)
    ensure_subscription_active(sale_return.organization)

    original_sale = sale_return.original_sale
    list(Sale.objects.select_for_update().filter(pk=original_sale.pk).values_list("pk", flat=True))
    original_sale.refresh_from_db()
    if original_sale.cancelled_at is not None:
        raise SaleValidationError(
            "The sale was cancelled after this return was requested. Reject the return instead.",
            detail={"sale_id": str(original_sale.pk)},
        )

    sale_items = {
        item.pk: item for item in SaleItem.objects.select_for_update().filter(sale=original_sale)
    }
    # Pending quantities were held at request time; re-check against what is returned now.
    for return_item in sale_return.items.all():
        sale_item = sale_items[return_item.sale_item_id]
        if sale_item.returned_quantity + return_item.quantity > sale_item.quantity:
            raise SaleValidationError(
                "More is being returned than the sale still has returnable.",
                detail={
                    "sale_item_id": str(sale_item.pk),
                    "returnable": sale_item.quantity - sale_item.returned_quantity,
                },
            )

    _complete_return(sale_return, sale_items, reviewer=actor)
    record_sale_return_decision_event(
        sale_return,
        action=AuditAction.SALES_RETURN_APPROVED,
        actor=actor,
        previous_status=SaleReturnStatusChoices.PENDING,
    )
    notification_triggers.return_decided(sale_return, actor=actor, approved=True)
    return sale_return


@transaction.atomic
def reject_sale_return(return_id: Any, *, actor: Any, reason: str, organization: Any = None) -> SaleReturn:
    """A manager rejects a pending return. Stock, money and the sale are not touched; the reason is kept."""
    reason = (reason or "").strip()
    if not reason:
        raise SaleValidationError("Give a reason for rejecting the return.", detail={"reason": ""})

    sale_return = _locked_pending_return(return_id, organization)
    _refuse_self_review(sale_return, actor)

    sale_return.status = SaleReturnStatusChoices.REJECTED
    sale_return.reviewed_by = actor
    sale_return.reviewed_at = timezone.now()
    sale_return.rejection_reason = reason
    sale_return.save(update_fields=["status", "reviewed_by", "reviewed_at", "rejection_reason", "updated_at"])

    record_sale_return_decision_event(
        sale_return,
        action=AuditAction.SALES_RETURN_REJECTED,
        actor=actor,
        reason=reason,
        previous_status=SaleReturnStatusChoices.PENDING,
    )
    notification_triggers.return_decided(sale_return, actor=actor, approved=False)
    return sale_return


@transaction.atomic
def cancel_sale_return(return_id: Any, *, actor: Any, reason: str = "", organization: Any = None) -> SaleReturn:
    """
    The person who asked withdraws a pending return (PRD §30: Pending > Cancelled), e.g. the
    customer changed their mind. Only the requester can cancel; a manager rejects instead.
    Nothing moves, and the held quantity is freed.
    """
    sale_return = _locked_pending_return(return_id, organization)
    if sale_return.requested_by_id is None or sale_return.requested_by_id != getattr(actor, "pk", None):
        raise SaleValidationError(
            "Only the person who asked for this return can cancel it. A manager can reject it instead.",
            code="RETURN_NOT_REQUESTER",
            detail={"sale_return_id": str(sale_return.pk)},
        )

    reason = (reason or "").strip()
    sale_return.status = SaleReturnStatusChoices.CANCELLED
    sale_return.save(update_fields=["status", "updated_at"])

    record_sale_return_decision_event(
        sale_return,
        action=AuditAction.SALES_RETURN_CANCELLED,
        actor=actor,
        reason=reason,
        previous_status=SaleReturnStatusChoices.PENDING,
    )
    notification_triggers.return_withdrawn(sale_return, actor=actor, reason=reason)
    logger.info(
        "sale_return.cancelled",
        extra={"organization_id": str(sale_return.organization_id), "sale_return_id": str(sale_return.pk)},
    )
    return sale_return

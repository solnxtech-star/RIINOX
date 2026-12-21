"""
Approval requests and the business's approval rules.

Two kinds of request:
- A purchase order over the business's threshold (rule: ApprovalRule, action
  `purchase_order`). The PO can't be sent, marked ordered or received until approved.
- "Ask, then complete" at the till: a cashier who may not do something alone (sell past
  a customer's credit limit, give an invoice discount) asks first. A manager approves, and
  the cashier completes the sale/invoice with `approval_id`. An approval is used once,
  only by the person who asked, and only for up to the amount approved.

Nobody decides their own request, except the Owner (so a one-person business isn't stuck).
"""

from __future__ import annotations

from decimal import Decimal

import auto_prefetch
from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.helper.models import TimeBasedModel


class ApprovalAction(models.TextChoices):
    PURCHASE_ORDER = "purchase_order", _("Purchase order")
    # Same codes as the invoice ports' actions (invoice.services.ports).
    CREDIT_OVERRIDE = "invoice.credit_override", _("Sale over credit limit")
    DISCOUNT = "invoice.discount", _("Invoice discount")


# Actions a business can put a rule on (threshold + deciding roles).
RULE_ACTIONS = (ApprovalAction.PURCHASE_ORDER,)
# Actions a cashier asks for before completing a sale or invoice.
ASK_FIRST_ACTIONS = (ApprovalAction.CREDIT_OVERRIDE, ApprovalAction.DISCOUNT)
ASK_FIRST_CHOICES = [(action.value, action.label) for action in ASK_FIRST_ACTIONS]


class ApprovalStatus(models.TextChoices):
    PENDING = "pending", _("Pending")
    APPROVED = "approved", _("Approved")
    REJECTED = "rejected", _("Rejected")
    CANCELLED = "cancelled", _("Cancelled")
    USED = "used", _("Used")


class ApprovalRule(TimeBasedModel):
    organization = auto_prefetch.ForeignKey(
        "users.Organization", on_delete=models.CASCADE, related_name="approval_rules",
    )
    action = models.CharField(max_length=40, choices=ApprovalAction)
    is_active = models.BooleanField(default=True)
    threshold = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00"), validators=[MinValueValidator(Decimal("0"))],
        help_text=_("Needs approval at or above this amount. 0 = always."),
    )
    approver_roles = models.ManyToManyField(
        "users.Role", blank=True, related_name="approval_rules",
        help_text=_("Roles that may decide. Empty = anyone holding APPROVE_REQUESTS."),
    )
    updated_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )

    class Meta(auto_prefetch.Model.Meta):
        constraints = [
            models.UniqueConstraint(fields=["organization", "action"], name="approval_rule_one_per_action"),
        ]

    def __str__(self) -> str:
        return f"{self.get_action_display()} rule ({self.organization_id})"


class ApprovalRequestQuerySet(auto_prefetch.QuerySet):
    def for_organization(self, organization):
        return self.filter(organization=organization)

    def with_details(self):
        return self.select_related(
            "organization", "warehouse", "customer", "purchase", "purchase__vendor", "requested_by", "decided_by",
        )


class ApprovalRequest(TimeBasedModel):
    organization = auto_prefetch.ForeignKey(
        "users.Organization", on_delete=models.CASCADE, related_name="approval_requests",
    )
    action = models.CharField(max_length=40, choices=ApprovalAction)
    status = models.CharField(max_length=20, choices=ApprovalStatus, default=ApprovalStatus.PENDING)
    amount = models.DecimalField(
        max_digits=14, decimal_places=2,
        help_text=_("What the approval covers: the PO total, the sale total, or the discount."),
    )
    warehouse = auto_prefetch.ForeignKey(
        "warehouse.Warehouse", on_delete=models.PROTECT, null=True, blank=True, related_name="approval_requests",
        help_text=_("Branch the request is for. Only deciders who work there see it."),
    )
    customer = auto_prefetch.ForeignKey(
        "customers.Customer", on_delete=models.PROTECT, null=True, blank=True, related_name="approval_requests",
    )
    purchase = auto_prefetch.ForeignKey(
        "purchase.Purchase", on_delete=models.CASCADE, null=True, blank=True, related_name="approval_requests",
    )
    note = models.TextField(blank=True, default="", help_text=_("Why the requester is asking."))
    details = models.JSONField(default=dict, blank=True, help_text=_("Snapshot shown to the decider."))

    requested_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="approval_requests",
    )
    decided_by = auto_prefetch.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="approval_decisions",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True, default="")
    rejection_reason = models.TextField(blank=True, default="")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=255, blank=True, default="")
    expires_at = models.DateTimeField(
        null=True, blank=True, help_text=_("Ask-first approvals must be used before this time."),
    )
    used_at = models.DateTimeField(null=True, blank=True)

    objects = ApprovalRequestQuerySet.as_manager()

    class Meta(auto_prefetch.Model.Meta):
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "status", "-created_at"], name="approval_org_status_idx"),
        ]
        constraints = [
            # One open request per purchase order at a time.
            models.UniqueConstraint(
                fields=["purchase"], condition=models.Q(status="pending"), name="approval_one_pending_per_po",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_action_display()} {self.amount} ({self.status})"

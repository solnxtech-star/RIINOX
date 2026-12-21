from __future__ import annotations

import uuid

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from core.applications.approvals import services
from core.applications.approvals.api.permissions import ApprovalRequestPermission, ApprovalRulePermission
from core.applications.approvals.api.serializers import (
    ApprovalAskSerializer,
    ApprovalCancelSerializer,
    ApprovalDecisionSerializer,
    ApprovalRejectSerializer,
    ApprovalRequestSerializer,
    ApprovalRuleSerializer,
    ApprovalRuleUpdateSerializer,
)
from core.applications.approvals.models import RULE_ACTIONS, ApprovalAction, ApprovalRequest, ApprovalStatus
from core.applications.notification.audit.context import AuditContext
from core.applications.users.permissions import OrganizationScopedMixin

TAG = ["Approvals"]
WHO_DECIDES = (
    "**Who decides:** the Owner always; for purchase orders the roles named in the rule (or anyone holding "
    "`APPROVE_REQUESTS` if it names none); for till requests anyone holding `APPROVE_REQUESTS`. Deciders must "
    "work at the request's branch. Nobody decides their own request except the Owner."
)


class _OrgMixin(OrganizationScopedMixin):
    def _org(self):
        organization = self.organization
        if organization is None:
            raise NotFound("Organization not found.")
        return organization


@extend_schema(tags=TAG)
class ApprovalRequestViewSet(
    _OrgMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated, ApprovalRequestPermission]
    serializer_class = ApprovalRequestSerializer
    queryset = ApprovalRequest.objects.none()

    def get_queryset(self):
        if not self.request.user.is_authenticated or self.organization is None:
            return ApprovalRequest.objects.none()
        organization = self.organization
        queryset = ApprovalRequest.objects.for_organization(organization).with_details()
        if not services.sees_all_requests(self.request.user, organization):
            queryset = queryset.filter(requested_by=self.request.user)
        queryset = self.scope_to_locations(queryset, field="warehouse")
        params = self.request.query_params
        if params.get("status"):
            wanted = [value for value in params["status"].split(",") if value in ApprovalStatus.values]
            queryset = queryset.filter(status__in=wanted)
        if params.get("action"):
            queryset = queryset.filter(action__in=params["action"].split(","))
        if params.get("mine") in ("1", "true", "True"):
            queryset = queryset.filter(requested_by=self.request.user)
        if params.get("purchase"):
            try:
                queryset = queryset.filter(purchase_id=uuid.UUID(params["purchase"]))
            except ValueError:
                raise ValidationError({"purchase": ["Not a valid purchase order id."]}) from None
        return queryset.order_by("-created_at")

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.organization is not None:
            context["scope"] = self.location_scope
        return context

    def _read(self, request_obj, code=status.HTTP_200_OK):
        fresh = ApprovalRequest.objects.with_details().get(pk=request_obj.pk)
        return Response(self.get_serializer(fresh).data, status=code)

    @extend_schema(
        summary="Approval requests",
        description=(
            "Requests waiting for a decision and past ones, newest first. Deciders (and members holding "
            "`VIEW_APPROVALS`) see every request in their branches; everyone else sees only their own.\n\n"
            "Each row has `requested_by`, `reviewer`, `branch`, `decided_at`, `rejection_reason` and "
            "`allowed_actions` (what the caller may do now: `approve`, `reject`, `cancel`).\n\n"
            "* `?status=pending` (comma-separated: pending, approved, rejected, cancelled, used)\n"
            "* `?action=purchase_order` (or invoice.credit_override, invoice.discount)\n"
            "* `?mine=true`: only the caller's own requests\n"
            "* `?purchase=<id>`: requests for one purchase order\n"
            "* `?location=<branch id>`\n\n" + WHO_DECIDES
        ),
        parameters=[
            OpenApiParameter("status", OpenApiTypes.STR),
            OpenApiParameter("action", OpenApiTypes.STR),
            OpenApiParameter("mine", OpenApiTypes.BOOL),
            OpenApiParameter("purchase", OpenApiTypes.UUID),
        ],
    )
    def list(self, request, *args, **kwargs):
        self._org()
        return super().list(request, *args, **kwargs)

    @extend_schema(
        summary="Ask for approval at the till",
        description=(
            "\"Ask, then complete\". A cashier who can't do something alone asks first:\n\n"
            "* `invoice.credit_override`: a sale that would take the customer past their credit limit. "
            "`amount` = the sale total, `customer_id` required. Walk-in customers can't buy on credit.\n"
            "* `invoice.discount`: an invoice discount by someone without `APPLY_DISCOUNT`. `amount` = the discount.\n\n"
            "Once approved, complete the sale with `credit_approval_id` (POST sales/, POST carts/{id}/checkout/, "
            "POST invoices/{id}/confirm/) or the invoice with `discount_approval_id`. The approval is valid for "
            "24 hours, only for the person who asked, for up to `amount`, for that customer, and only once.\n\n"
            "Purchase orders are not asked here: use POST purchases/{id}/submit-for-approval/.\n\n"
            "**Permission:** any member; the branch must be one of theirs."
        ),
        request=ApprovalAskSerializer,
        responses={201: ApprovalRequestSerializer},
    )
    def create(self, request, *args, **kwargs):
        organization = self._org()
        body = ApprovalAskSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        warehouse = data["warehouse_id"]
        if warehouse.organization_id != organization.pk:
            raise ValidationError({"warehouse_id": ["Branch not found."]})
        self.location_scope.require(warehouse)
        customer = data.get("customer_id")
        if customer is not None and customer.organization_id != organization.pk:
            raise ValidationError({"customer_id": ["Customer not found."]})
        created = services.ask(
            organization, actor=request.user, action=data["action"], amount=data["amount"], warehouse=warehouse,
            customer=customer, note=data.get("note", ""), audit_context=AuditContext.from_request(request),
        )
        return self._read(created, status.HTTP_201_CREATED)

    def _get_visible(self):
        self._org()
        return self.get_object()

    @extend_schema(
        summary="Approve a request",
        description=(
            "Purchase order: it can now be sent to the supplier (POST purchases/{id}/send/). Till request: the "
            "requester has 24 hours to use it.\n\n" + WHO_DECIDES + "\n\nErrors: `403 CANNOT_DECIDE_OWN_REQUEST`, "
            "`403 NOT_AN_APPROVER`, `409 APPROVAL_NOT_PENDING`."
        ),
        request=ApprovalDecisionSerializer,
        responses={200: ApprovalRequestSerializer},
    )
    @action(detail=True, methods=["post"])
    def approve(self, request, *args, **kwargs):
        target = self._get_visible()
        body = ApprovalDecisionSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        decided = services.approve(
            target.organization, target.pk, actor=request.user, note=body.validated_data.get("note", ""),
            audit_context=AuditContext.from_request(request),
        )
        return self._read(decided)

    @extend_schema(
        summary="Reject a request",
        description="`reason` is required and shown to the requester. " + WHO_DECIDES,
        request=ApprovalRejectSerializer,
        responses={200: ApprovalRequestSerializer},
    )
    @action(detail=True, methods=["post"])
    def reject(self, request, *args, **kwargs):
        target = self._get_visible()
        body = ApprovalRejectSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        decided = services.reject(
            target.organization, target.pk, actor=request.user, reason=body.validated_data["reason"],
            audit_context=AuditContext.from_request(request),
        )
        return self._read(decided)

    @extend_schema(
        summary="Withdraw your own request",
        description="Only the person who asked, only while pending. Editing a purchase order's total also "
                    "withdraws its pending request automatically.",
        request=ApprovalCancelSerializer,
        responses={200: ApprovalRequestSerializer},
    )
    @action(detail=True, methods=["post"])
    def cancel(self, request, *args, **kwargs):
        target = self._get_visible()
        body = ApprovalCancelSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        withdrawn = services.cancel(
            target.organization, target.pk, actor=request.user, reason=body.validated_data.get("reason", ""),
            audit_context=AuditContext.from_request(request),
        )
        return self._read(withdrawn)


@extend_schema(tags=TAG)
class ApprovalRuleViewSet(_OrgMixin, viewsets.ViewSet):
    permission_classes = [IsAuthenticated, ApprovalRulePermission]
    lookup_field = "action"
    lookup_value_regex = r"[a-z_.]+"

    @extend_schema(
        summary="Approval rules",
        description=(
            "One entry per action a business can put behind approval. Today: `purchase_order`. "
            "An entry that was never saved comes back with `is_active: false`.\n\n**Permission:** `VIEW_SETTINGS`."
        ),
        responses={200: ApprovalRuleSerializer(many=True)},
    )
    def list(self, request, *args, **kwargs):
        rules = services.list_rules(self._org())
        return Response(ApprovalRuleSerializer(rules, many=True).data)

    @extend_schema(
        summary="Save an approval rule",
        description=(
            "`PUT approval-rules/purchase_order/`. From then on a purchase order whose total is at or above "
            "`threshold` must be approved before it is sent, marked ordered or received "
            "(`409 PURCHASE_APPROVAL_REQUIRED` otherwise). `threshold: 0` = every purchase order. "
            "`approver_role_ids` empty = anyone holding `APPROVE_REQUESTS`; the Owner always may. "
            "`is_active: false` switches the rule off. Audited.\n\n**Permission:** `EDIT_SETTINGS`."
        ),
        request=ApprovalRuleUpdateSerializer,
        responses={200: ApprovalRuleSerializer},
    )
    def update(self, request, action=None, *args, **kwargs):
        organization = self._org()
        if action not in RULE_ACTIONS:
            raise NotFound(f"No approval rule for '{action}'. Rules exist for: {', '.join(RULE_ACTIONS)}.")
        body = ApprovalRuleUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        rule = services.save_rule(
            organization, ApprovalAction(action), is_active=data["is_active"], threshold=data["threshold"],
            approver_roles=list(data.get("approver_role_ids") or []), actor=request.user,
            audit_context=AuditContext.from_request(request),
        )
        return Response(ApprovalRuleSerializer(rule).data)

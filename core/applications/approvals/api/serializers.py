from __future__ import annotations

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from core.applications.approvals import services
from core.applications.approvals.models import ASK_FIRST_CHOICES, ApprovalRequest, ApprovalRule
from core.applications.customers.models import Customer
from core.applications.users.models import Role
from core.applications.warehouse.models import Warehouse


def person(user) -> dict | None:
    if user is None:
        return None
    return {"id": str(user.pk), "name": getattr(user, "name", None) or user.email}


class _PersonSerializer(serializers.Serializer):
    id = serializers.CharField()
    name = serializers.CharField()


class _NamedRefSerializer(serializers.Serializer):
    id = serializers.CharField()
    name = serializers.CharField()


class _PurchaseRefSerializer(serializers.Serializer):
    id = serializers.CharField()
    purchase_number = serializers.CharField()
    supplier = serializers.CharField()
    status = serializers.CharField()


class ApprovalRequestSerializer(serializers.ModelSerializer):
    action_label = serializers.CharField(source="get_action_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    branch = serializers.SerializerMethodField()
    customer = serializers.SerializerMethodField()
    purchase = serializers.SerializerMethodField()
    requested_by = serializers.SerializerMethodField()
    requested_at = serializers.DateTimeField(source="created_at", read_only=True)
    reviewer = serializers.SerializerMethodField()
    is_expired = serializers.SerializerMethodField()
    allowed_actions = serializers.SerializerMethodField(
        help_text="What the caller may do now: approve, reject (deciders), cancel (the requester).",
    )

    class Meta:
        model = ApprovalRequest
        fields = [
            "id", "action", "action_label", "status", "status_label", "amount", "branch", "customer", "purchase",
            "note", "details", "requested_by", "requested_at", "reviewer", "decided_at", "decision_note",
            "rejection_reason", "cancelled_at", "cancel_reason", "expires_at", "is_expired", "used_at",
            "allowed_actions",
        ]
        read_only_fields = fields

    def _user(self):
        request = self.context.get("request")
        return getattr(request, "user", None)

    @extend_schema_field(_NamedRefSerializer(allow_null=True))
    def get_branch(self, obj) -> dict | None:
        return {"id": str(obj.warehouse_id), "name": obj.warehouse.name} if obj.warehouse_id else None

    @extend_schema_field(_NamedRefSerializer(allow_null=True))
    def get_customer(self, obj) -> dict | None:
        return {"id": str(obj.customer_id), "name": obj.customer.name} if obj.customer_id else None

    @extend_schema_field(_PurchaseRefSerializer(allow_null=True))
    def get_purchase(self, obj) -> dict | None:
        if not obj.purchase_id:
            return None
        purchase = obj.purchase
        return {"id": str(purchase.pk), "purchase_number": purchase.purchase_number,
                "supplier": purchase.vendor.company_name, "status": purchase.status}

    @extend_schema_field(_PersonSerializer(allow_null=True))
    def get_requested_by(self, obj) -> dict | None:
        return person(obj.requested_by)

    @extend_schema_field(_PersonSerializer(allow_null=True))
    def get_reviewer(self, obj) -> dict | None:
        return person(obj.decided_by)

    def get_is_expired(self, obj) -> bool:
        from django.utils import timezone

        return bool(obj.status == "approved" and obj.expires_at and obj.expires_at <= timezone.now())

    def get_allowed_actions(self, obj) -> list[str]:
        user = self._user()
        if user is None:
            return []
        return services.allowed_actions(user, obj, scope=self.context.get("scope"))


class ApprovalAskSerializer(serializers.Serializer):
    action = serializers.ChoiceField(
        choices=ASK_FIRST_CHOICES,
        help_text="invoice.credit_override (sale past the customer's credit limit) or invoice.discount.",
    )
    amount = serializers.DecimalField(
        max_digits=14, decimal_places=2,
        help_text="Credit override: the sale/invoice total. Discount: the discount amount.",
    )
    warehouse_id = serializers.PrimaryKeyRelatedField(queryset=Warehouse.objects.all(), help_text="The branch.")
    customer_id = serializers.PrimaryKeyRelatedField(
        queryset=Customer.objects.all(), required=False, allow_null=True,
        help_text="Required for a credit override.",
    )
    note = serializers.CharField(required=False, allow_blank=True, max_length=1000)


class ApprovalDecisionSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, max_length=1000)


class ApprovalRejectSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000, help_text="Shown to the requester.")


class ApprovalCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=255)


class ApprovalRuleSerializer(serializers.ModelSerializer):
    action_label = serializers.CharField(source="get_action_display", read_only=True)
    approver_roles = serializers.SerializerMethodField()
    updated_at = serializers.SerializerMethodField()

    class Meta:
        model = ApprovalRule
        fields = ["action", "action_label", "is_active", "threshold", "approver_roles", "updated_at"]
        read_only_fields = fields

    @extend_schema_field(_NamedRefSerializer(many=True))
    def get_approver_roles(self, obj) -> list[dict]:
        if obj.pk is None:
            return []
        return [{"id": str(role.pk), "name": role.name} for role in obj.approver_roles.all()]

    def get_updated_at(self, obj) -> str | None:
        return obj.updated_at.isoformat() if obj.pk and obj.updated_at else None


class ApprovalRuleUpdateSerializer(serializers.Serializer):
    is_active = serializers.BooleanField()
    threshold = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=0,
        help_text="Needs approval at or above this amount (₦). 0 = every purchase order.",
    )
    approver_role_ids = serializers.PrimaryKeyRelatedField(
        queryset=Role.objects.all(), many=True, required=False,
        help_text="Roles that may decide. Empty = anyone holding APPROVE_REQUESTS. The Owner always may.",
    )

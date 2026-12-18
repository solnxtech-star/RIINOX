from __future__ import annotations

from rest_framework import serializers

from core.applications.users.api.serializers.organization_serializers import OrganizationProfileValidationMixin
from core.applications.warehouse.models import Warehouse, StockLocation
from core.applications.warehouse.services import create_warehouse

_clean_state = OrganizationProfileValidationMixin._clean_state
_clean_phone = OrganizationProfileValidationMixin._clean_phone


class WarehouseSerializer(serializers.ModelSerializer):
    class Meta:
        model = Warehouse
        fields = [
            "id",
            "organization",
            "name",
            "code",
            "address",
            "city",
            "state",
            "phone",
            "email",
            "logo",
            "manager",
            "location_type",
            "is_default",
            "is_active",
            "created_at",
            "updated_at",
        ]
        # is_default changes only through POST .../warehouses/{id}/set-default/,
        # which keeps "exactly one default per organization" true.
        read_only_fields = ["id", "is_default", "created_at", "updated_at"]
        extra_kwargs = {
            "organization": {"required": False},
            "logo": {"help_text": "Image upload (multipart). Send null to remove. Counts towards the plan's storage."},
        }

    def to_internal_value(self, data):
        data = data.copy() if hasattr(data, "copy") else dict(data)
        if "organization" not in data or not data["organization"]:
            view = self.context.get("view")
            url_org = getattr(view, "organization", None) if view else None
            if url_org:
                data["organization"] = str(url_org.id)
        return super().to_internal_value(data)

    def validate(self, attrs):
        view = self.context.get("view")
        url_org = getattr(view, "organization", None) if view else None
        if url_org:
            body_org = attrs.get("organization")
            if body_org and body_org != url_org:
                raise serializers.ValidationError(
                    {"organization": "Organization in payload does not match URL path tenant."}
                )
            attrs["organization"] = url_org

            manager = attrs.get("manager")
            if manager:
                # Validate manager has membership in organization
                if not manager.memberships.filter(organization=url_org, is_active=True).exists():
                    raise serializers.ValidationError(
                        {"manager": "Assigned manager is not an active member of this organization."}
                    )

            # Same rules as the organization's own state and phone, using its country.
            errors = {}
            country = url_org.country or ""
            for field, clean in (("state", _clean_state), ("phone", _clean_phone)):
                if attrs.get(field):
                    try:
                        attrs[field] = clean(attrs[field].strip(), country)
                    except serializers.ValidationError as exc:
                        errors[field] = exc.detail
            if errors:
                raise serializers.ValidationError(errors)
        return super().validate(attrs)

    def create(self, validated_data):
        return create_warehouse(**validated_data)


class StockLocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = StockLocation
        fields = [
            "id",
            "warehouse",
            "name",
            "description",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate(self, attrs):
        view = self.context.get("view")
        url_org = getattr(view, "organization", None) if view else None
        warehouse = attrs.get("warehouse")
        if url_org and warehouse:
            if warehouse.organization_id != url_org.id:
                raise serializers.ValidationError(
                    {"warehouse": "Warehouse does not belong to this organization."}
                )
        return super().validate(attrs)

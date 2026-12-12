"""
The organization's audit log (Activity and audit page). Owner only, read-only.

    GET /api/organizations/{org_id}/audit-logs/                 the table (search, filters, pages)
    GET /api/organizations/{org_id}/audit-logs/{id}/            one event, with "what changed"
    GET /api/organizations/{org_id}/audit-logs/filters/         options for the filter dropdowns
    GET /api/organizations/{org_id}/audit-logs/export/?file_type=xlsx|pdf   the same rows as a file
"""

from __future__ import annotations

from datetime import date
from typing import Any

from django.http import HttpResponse
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from core.applications.notification.api.audit_export import MAX_EXPORT_ROWS
from core.applications.notification.api.audit_export import build_pdf
from core.applications.notification.api.audit_export import build_xlsx
from core.applications.notification.api.audit_schemas import audit_log_schema
from core.applications.notification.audit import presenter
from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.context import AuditContext
from core.applications.notification.audit.queries import KINDS
from core.applications.notification.audit.queries import PERIODS
from core.applications.notification.audit.queries import AuditFilterError
from core.applications.notification.audit.queries import AuditFilters
from core.applications.notification.audit.queries import action_choices
from core.applications.notification.audit.queries import audit_queryset
from core.applications.notification.audit.queries import date_bounds
from core.applications.notification.audit.services import record
from core.applications.notification.models import AuditLog
from core.applications.users.defaults import OWNER_ROLE_SLUG
from core.applications.users.models import Membership
from core.applications.users.permissions import OrganizationScopedMixin
from core.applications.users.permissions import resolve_active_membership
from core.helper.org_time import organization_tz
from core.helper.org_time import organization_today

EXPORT_TYPES = ("xlsx", "pdf")


class IsOrganizationOwnerInURL(BasePermission):
    """Only the Owner of the organization in the URL (platform superusers too). Non-members get 404."""

    message = "Only the organization Owner can view the audit log."

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if getattr(user, "is_superuser", False):
            return True
        membership = resolve_active_membership(request, view)
        if membership is None:
            raise NotFound("Organization not found.")
        return membership.role.is_system and membership.role.slug == OWNER_ROLE_SLUG


# --------------------------------------------------------------------------- #
# Rows
# --------------------------------------------------------------------------- #
def _roles(organization, user_ids: set) -> dict[Any, str]:
    """Each actor's current role in this organization, in one query."""
    if not user_ids:
        return {}
    rows = Membership.objects.filter(organization=organization, user_id__in=user_ids).select_related("role")
    return {m.user_id: m.role.name for m in rows}


def event_row(log: AuditLog, roles: dict, currency: str, tz) -> dict[str, Any]:
    module_code, module_label = presenter.module_of(log.action)
    return {
        "id": str(log.pk),
        "occurred_at": log.created_at.astimezone(tz).isoformat(),
        "actor": {
            "id": log.actor_id,
            "name": presenter.actor_name(log),
            "email": log.actor_email or None,
            "role": roles.get(log.actor_id),
        },
        "action": log.action,
        "action_label": presenter.action_label(log.action),
        "kind": presenter.kind_of(log.action),
        "module": module_code,
        "module_label": module_label,
        "message": presenter.message(log, currency),
        "resource": {"type": log.resource_type or None, "id": log.resource_id or None,
                     "label": log.resource_repr or None},
        "ip_address": log.ip_address,
        "device": presenter.device(log.user_agent),
        "has_changes": bool(log.previous_values or log.new_values),
    }


def event_detail(log: AuditLog, roles: dict, currency: str, tz) -> dict[str, Any]:
    return {
        **event_row(log, roles, currency, tz),
        "changes": presenter.changes(log),
        "reason": log.reason or None,
        "approval_id": str(log.approval_id) if log.approval_id else None,
        "metadata": log.metadata or {},
        "user_agent": log.user_agent or None,
        "request_id": log.request_id or None,
    }


def _int(params, name: str) -> int | None:
    raw = (params.get(name) or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValidationError({name: ["Must be a user id (a whole number)."]}) from None


def _date(params, name: str) -> date | None:
    raw = (params.get(name) or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValidationError({name: ["Use YYYY-MM-DD."]}) from None


def parse_filters(params) -> AuditFilters:
    period = (params.get("period") or "").strip()
    if period and period not in PERIODS:
        raise ValidationError({"period": [f"Use one of: {', '.join(PERIODS)}."]})
    return AuditFilters(
        search=(params.get("search") or "").strip()[:100],
        actor_id=_int(params, "user"),
        module=(params.get("module") or "").strip(),
        action=(params.get("action") or "").strip(),
        kind=(params.get("kind") or "").strip(),
        period=period,
        date_from=_date(params, "date_from"),
        date_to=_date(params, "date_to"),
    )


@audit_log_schema
class AuditLogViewSet(OrganizationScopedMixin, viewsets.GenericViewSet):
    permission_classes = [IsOrganizationOwnerInURL]
    http_method_names = ["get", "head", "options"]

    # -- helpers ---------------------------------------------------------- #
    @property
    def _currency(self) -> str:
        return getattr(self.organization, "currency", None) or "NGN"

    def _filtered(self):
        filters = parse_filters(self.request.query_params)
        try:
            return filters, audit_queryset(self.organization, filters)
        except AuditFilterError as exc:
            raise ValidationError({exc.field: [exc.message]}) from None

    def get_queryset(self):
        if not self.organization:
            return AuditLog.objects.none()
        return self._filtered()[1]

    # -- endpoints -------------------------------------------------------- #
    def list(self, request, *args, **kwargs):
        if not self.organization:
            raise NotFound("Organization not found.")
        page = self.paginate_queryset(self.get_queryset())
        roles = _roles(self.organization, {log.actor_id for log in page if log.actor_id})
        tz = organization_tz(self.organization)
        return self.get_paginated_response([event_row(log, roles, self._currency, tz) for log in page])

    def retrieve(self, request, *args, **kwargs):
        if not self.organization:
            raise NotFound("Organization not found.")
        log = (
            AuditLog.objects.filter(organization=self.organization, pk=kwargs.get("pk"))
            .select_related("actor").first()
            if _is_uuid(kwargs.get("pk")) else None
        )
        if log is None:
            raise NotFound("Audit event not found.")
        roles = _roles(self.organization, {log.actor_id} if log.actor_id else set())
        return Response(event_detail(log, roles, self._currency, organization_tz(self.organization)))

    @action(detail=False, methods=["get"])
    def filters(self, request, *args, **kwargs):
        if not self.organization:
            raise NotFound("Organization not found.")
        members = (
            Membership.objects.filter(organization=self.organization)
            .select_related("user", "role").order_by("user__name", "user__email")
        )
        return Response({
            "users": [
                {"id": m.user_id, "name": m.user.name or m.user.email.split("@")[0], "email": m.user.email,
                 "role": m.role.name, "is_active": m.is_active}
                for m in members
            ],
            "modules": presenter.module_choices(),
            "actions": action_choices(),
            "kinds": [{"value": k, "label": k.capitalize()} for k in KINDS],
            "periods": [{"value": p, "label": p.replace("_", " ").capitalize()} for p in PERIODS],
            "export": {"file_types": list(EXPORT_TYPES), "max_rows": MAX_EXPORT_ROWS},
        })

    @action(detail=False, methods=["get"])
    def export(self, request, *args, **kwargs):
        if not self.organization:
            raise NotFound("Organization not found.")
        file_type = (request.query_params.get("file_type") or "").strip().lower()
        if file_type not in EXPORT_TYPES:
            raise ValidationError({"file_type": [f"Use one of: {', '.join(EXPORT_TYPES)}."]})
        filters, queryset = self._filtered()
        count = queryset.count()
        if count > MAX_EXPORT_ROWS:
            raise ValidationError({"detail": [
                f"{count:,} events match. Narrow the dates or filters to {MAX_EXPORT_ROWS:,} or fewer and try again."
            ]})

        logs = list(queryset)
        roles = _roles(self.organization, {log.actor_id for log in logs if log.actor_id})
        tz = organization_tz(self.organization)
        rows = [event_row(log, roles, self._currency, tz) for log in logs]
        start, end = date_bounds(self.organization, filters)
        today = organization_today(self.organization)
        title = {"organization": self.organization.name, "start": start, "end": end, "generated_on": today,
                 "generated_by": request.user.name or request.user.email, "count": len(rows)}

        if file_type == "xlsx":
            content = build_xlsx(rows, title)
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        else:
            content = build_pdf(rows, title)
            mime = "application/pdf"

        # Taking a copy of the log is itself on record.
        record(
            action=AuditAction.AUDIT_LOG_EXPORTED, organization=self.organization, actor=request.user,
            metadata={"file_type": file_type, "rows": len(rows), "filters": filters.as_dict()},
            context=AuditContext.from_request(request),
        )
        response = HttpResponse(content, content_type=mime)
        response["Content-Disposition"] = f'attachment; filename="audit-log-{today:%Y-%m-%d}.{file_type}"'
        return response


def _is_uuid(value) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
    except (ValueError, TypeError):
        return False
    return True

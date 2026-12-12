"""
Reading an organization's audit log: filters for the audit log page and its exports.

Dates are the organization's own calendar (core.helper.org_time): "today" in Lagos
starts at 00:00 Lagos time, not UTC.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from datetime import timedelta
from typing import Any

from django.db.models import Q
from django.db.models import QuerySet

from core.applications.notification.audit import presenter
from core.applications.notification.models import AuditLog
from core.helper.org_time import day_range
from core.helper.org_time import organization_today
from core.helper.org_time import organization_tz

PERIODS = ("today", "yesterday", "last_7_days", "last_30_days", "last_90_days", "this_month", "last_month", "custom")
KINDS = ("create", "update", "approve", "delete", "security")


class AuditFilterError(ValueError):
    """A filter value the caller must fix; `field` names the query parameter."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class AuditFilters:
    search: str = ""
    actor_id: int | None = None
    module: str = ""
    action: str = ""
    kind: str = ""
    period: str = ""
    date_from: date | None = None
    date_to: date | None = None

    def as_dict(self) -> dict[str, Any]:
        """For the export's own audit event: which slice of the log was taken."""
        return {
            key: (value.isoformat() if isinstance(value, date) else value)
            for key, value in self.__dict__.items()
            if value not in ("", None)
        }


def period_dates(organization, period: str) -> tuple[date, date]:
    """The first and last day (inclusive) of a named period, in the organization's calendar."""
    today = organization_today(organization)
    if period == "today":
        return today, today
    if period == "yesterday":
        day = today - timedelta(days=1)
        return day, day
    if period in ("last_7_days", "last_30_days", "last_90_days"):
        days = int(period.split("_")[1])
        return today - timedelta(days=days - 1), today
    if period == "this_month":
        return today.replace(day=1), today
    if period == "last_month":
        last_day = today.replace(day=1) - timedelta(days=1)
        return last_day.replace(day=1), last_day
    raise AuditFilterError("period", f"Use one of: {', '.join(PERIODS)}.")


def date_bounds(organization, filters: AuditFilters) -> tuple[date | None, date | None]:
    if filters.period and filters.period != "custom":
        return period_dates(organization, filters.period)
    if filters.date_from and filters.date_to and filters.date_from > filters.date_to:
        raise AuditFilterError("date_to", "Must be on or after date_from.")
    return filters.date_from, filters.date_to


def audit_queryset(organization, filters: AuditFilters) -> QuerySet[AuditLog]:
    """The organization's events matching `filters`, newest first, with the actor loaded."""
    queryset = AuditLog.objects.filter(organization=organization).select_related("actor")

    if filters.module:
        prefixes = presenter.prefixes_for_module(filters.module)
        if not prefixes:
            codes = ", ".join(m["value"] for m in presenter.module_choices())
            raise AuditFilterError("module", f"Use one of: {codes}.")
        condition = Q()
        for prefix in prefixes:
            condition |= Q(action__startswith=f"{prefix}.")
        queryset = queryset.filter(condition)

    if filters.action:
        queryset = queryset.filter(action=filters.action)

    if filters.kind:
        if filters.kind not in KINDS:
            raise AuditFilterError("kind", f"Use one of: {', '.join(KINDS)}.")
        actions = [a for a in _known_actions() if presenter.kind_of(a) == filters.kind]
        queryset = queryset.filter(action__in=actions)

    if filters.actor_id is not None:
        queryset = queryset.filter(actor_id=filters.actor_id)

    if filters.search:
        term = filters.search.strip()
        queryset = queryset.filter(
            Q(actor_email__icontains=term)
            | Q(actor__name__icontains=term)
            | Q(resource_repr__icontains=term)
            | Q(action__icontains=term.replace(" ", "_"))
            | Q(reason__icontains=term)
        )

    start, end = date_bounds(organization, filters)
    tz = organization_tz(organization)
    if start:
        queryset = queryset.filter(created_at__gte=day_range(start, start, tz)[0])
    if end:
        queryset = queryset.filter(created_at__lt=day_range(end, end, tz)[1])
    return queryset.order_by("-created_at", "-pk")


def _known_actions() -> list[str]:
    from core.applications.notification.audit.action import AuditAction

    return [value for name, value in vars(AuditAction).items() if name.isupper() and isinstance(value, str)]


def action_choices() -> list[dict[str, str]]:
    """Every action code with its label and module, for the action filter dropdown."""
    rows = []
    for action in sorted(set(_known_actions())):
        module_code, _module_label = presenter.module_of(action)
        rows.append({"value": action, "label": presenter.action_label(action), "module": module_code})
    return sorted(rows, key=lambda r: (r["module"], r["label"]))

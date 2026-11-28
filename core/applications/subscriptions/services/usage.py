from __future__ import annotations

from datetime import date
from typing import Any

from django.db.models import F
from django.db.models.functions import Greatest
from django.utils import timezone

from core.applications.subscriptions.errors import SubscriptionErrorCode as Err
from core.applications.subscriptions.errors import fail
from core.applications.subscriptions.models import LIFETIME_PERIOD
from core.applications.subscriptions.models import UsageCounter
from core.applications.subscriptions.services.entitlements import (
    ensure_subscription_active,
)
from core.applications.subscriptions.services.entitlements import require_entitlements
from core.helper.enums import UsageMetric

MONTHLY_METRICS = frozenset({UsageMetric.TRANSACTIONS})

# Storage is counted in BYTES in its UsageCounter row (so a 300 KB photo costs 300 KB,
# not a whole megabyte) and reported in MB, the unit of Plan.storage_limit_mb.
# Write it only through consume_storage / release_storage.
BYTES_PER_MB = 1024 * 1024


def _bytes_to_mb(value: int) -> int:
    """Whole megabytes, rounded up: 1 byte used shows as 1 MB, never as 0."""
    return -(-int(value) // BYTES_PER_MB)


def _organization_id(organization: Any) -> str:
    return str(getattr(organization, "pk", organization))


def current_period(metric: UsageMetric) -> date:
    """First of the current UTC month for monthly metrics; a fixed sentinel for running totals."""
    if metric in MONTHLY_METRICS:
        return timezone.now().date().replace(day=1)
    return LIFETIME_PERIOD


def _counters(organization_id: str, metric: UsageMetric):
    return UsageCounter.objects.filter(
        organization_id=organization_id, metric=metric, period_start=current_period(metric),
    )


def _try_increment(organization_id: str, metric: UsageMetric, amount: int, limit: int | None) -> bool:
    queryset = _counters(organization_id, metric)
    if limit is not None:
        queryset = queryset.filter(value__lte=limit - amount)  # value + amount <= limit
    return queryset.update(value=F("value") + amount, updated_at=timezone.now()) > 0


def consume_usage(organization: Any, metric: UsageMetric, amount: int = 1) -> None:
    """
    Reserve `amount` of `metric`, or raise PLAN_LIMIT_REACHED. Also the write gate:
    raises SUBSCRIPTION_READ_ONLY for a lapsed organization. An organization already
    over a limit (after a downgrade) keeps its data but cannot add more.
    """
    if amount <= 0:
        raise ValueError("amount must be positive")
    metric = UsageMetric(metric)
    if metric == UsageMetric.STORAGE_MB:
        msg = "Storage is counted in bytes: use consume_storage()."
        raise ValueError(msg)
    organization_id = _organization_id(organization)
    limit = ensure_subscription_active(organization_id).limits[metric.value]

    if _try_increment(organization_id, metric, amount, limit):  # the common path: one query
        return
    # Nothing updated: the counter row doesn't exist yet, or the limit is reached.
    UsageCounter.objects.get_or_create(
        organization_id=organization_id, metric=metric, period_start=current_period(metric),
    )
    if _try_increment(organization_id, metric, amount, limit):
        return

    current = _counters(organization_id, metric).values_list("value", flat=True).first() or 0
    friendly = metric.label.lower()
    raise fail(
        Err.PLAN_LIMIT_REACHED,
        message=f"Your plan allows up to {limit} {friendly}. Upgrade your plan to add more.",
        metric=metric.value,
        limit=limit,
        current=current,
    )


def release_usage(organization: Any, metric: UsageMetric, amount: int = 1) -> None:
    """Give usage back (a deleted user, product, location). Never goes below zero."""
    if amount <= 0:
        raise ValueError("amount must be positive")
    metric = UsageMetric(metric)
    _counters(_organization_id(organization), metric).update(
        value=Greatest(F("value") - amount, 0), updated_at=timezone.now(),
    )


def consume_storage(organization: Any, nbytes: int) -> None:
    """
    Reserve `nbytes` of the plan's storage for an uploaded file, or raise
    PLAN_LIMIT_REACHED (nothing is saved then). Also the write gate for lapsed plans.
    """
    if nbytes <= 0:
        return
    metric = UsageMetric.STORAGE_MB
    organization_id = _organization_id(organization)
    limit_mb = ensure_subscription_active(organization_id).limits[metric.value]
    limit = None if limit_mb is None else limit_mb * BYTES_PER_MB

    if _try_increment(organization_id, metric, nbytes, limit):
        return
    UsageCounter.objects.get_or_create(
        organization_id=organization_id, metric=metric, period_start=current_period(metric),
    )
    if _try_increment(organization_id, metric, nbytes, limit):
        return

    used = _counters(organization_id, metric).values_list("value", flat=True).first() or 0
    raise fail(
        Err.PLAN_LIMIT_REACHED,
        message=(
            f"This file needs {_bytes_to_mb(nbytes)} MB but your plan's {limit_mb} MB of storage is "
            f"{'full' if used >= (limit or 0) else 'nearly full'}. Delete old files or upgrade your plan."
        ),
        metric=metric.value,
        limit=limit_mb,
        current=_bytes_to_mb(used),
    )


def release_storage(organization: Any, nbytes: int) -> None:
    """Give back the storage of a deleted or replaced file. Never goes below zero."""
    if nbytes > 0:
        release_usage(organization, UsageMetric.STORAGE_MB, nbytes)


def get_usage(organization: Any, metric: UsageMetric) -> int:
    """Current usage in the metric's unit (storage in MB, rounded up)."""
    metric = UsageMetric(metric)
    value = _counters(_organization_id(organization), metric).values_list("value", flat=True).first() or 0
    return _bytes_to_mb(value) if metric == UsageMetric.STORAGE_MB else value


def set_usage(organization: Any, metric: UsageMetric, value: int) -> None:
    """Overwrite a counter with a recounted truth. For the periodic reconciliation job."""
    metric = UsageMetric(metric)
    UsageCounter.objects.update_or_create(
        organization_id=_organization_id(organization), metric=metric, period_start=current_period(metric),
        defaults={"value": max(value, 0)},
    )


def lifetime_usage(organization: Any) -> dict[str, int]:
    """Running-total counters (users, products, locations, storage) keyed by metric value."""
    rows = UsageCounter.objects.filter(organization_id=_organization_id(organization), period_start=LIFETIME_PERIOD)
    usage = dict(rows.values_list("metric", "value"))
    if UsageMetric.STORAGE_MB.value in usage:  # stored in bytes, compared with MB limits
        usage[UsageMetric.STORAGE_MB.value] = _bytes_to_mb(usage[UsageMetric.STORAGE_MB.value])
    return usage


def usage_summary(organization: Any) -> dict[str, dict[str, int | None]]:
    """{metric: {"used": n, "limit": n | None}} for the billing page."""
    entitlements = require_entitlements(organization)
    return {
        metric.value: {"used": get_usage(organization, metric), "limit": entitlements.limits[metric.value]}
        for metric in UsageMetric
    }

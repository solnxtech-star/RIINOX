from __future__ import annotations

from datetime import date
from typing import Any

from django.db import transaction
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


def consume_transaction_usage(organization: Any) -> None:
    """
    Count one business transaction (sale, payment, stock movement...) against the monthly allowance.

    Unlike consume_usage, nothing is locked during the request. The counter row used to stay
    locked until the request committed, so every till in a shop took turns.

    * The limit is checked against the current count without a lock: at or over the limit,
      PLAN_LIMIT_REACHED as before (and the raise undoes the caller's transaction).
    * The count is added AFTER the transaction commits (a rolled-back sale is never counted).
    * Soft limit (approved): sales finishing at the same instant can each pass the check, so a
      shop can go over its limit by at most the number of simultaneous requests.
    * Reliable: every counted event is a Transaction row, so reconcile_transaction_usage()
      recounts the month from those rows and corrects any drift (e.g. a server that died
      between the commit and the increment).
    """
    metric = UsageMetric.TRANSACTIONS
    organization_id = _organization_id(organization)
    limit = ensure_subscription_active(organization_id).limits[metric.value]
    if limit is not None:
        current = _counters(organization_id, metric).values_list("value", flat=True).first() or 0
        if current >= limit:
            raise fail(
                Err.PLAN_LIMIT_REACHED,
                message=f"Your plan allows up to {limit} {metric.label.lower()}. Upgrade your plan to add more.",
                metric=metric.value,
                limit=limit,
                current=current,
            )
    transaction.on_commit(lambda: _add_after_commit(organization_id, metric, 1))


def _add_after_commit(organization_id: str, metric: UsageMetric, amount: int) -> None:
    """Runs after commit, in autocommit: a single UPDATE (row created on the month's first use)."""
    if _try_increment(organization_id, metric, amount, None):
        return
    UsageCounter.objects.get_or_create(
        organization_id=organization_id, metric=metric, period_start=current_period(metric),
    )
    _try_increment(organization_id, metric, amount, None)


def reconcile_transaction_usage(organization: Any = None) -> int:
    """
    Recount this month's transactions from the Transaction table (the source of truth) and
    overwrite the counters. One organization, or every organization with activity this month.
    Returns how many counters were corrected.
    """
    from datetime import datetime
    from datetime import timezone as dt_timezone

    from django.db.models import Count

    from core.applications.transactions.models import Transaction

    period = current_period(UsageMetric.TRANSACTIONS)
    since = datetime(period.year, period.month, 1, tzinfo=dt_timezone.utc)
    rows = Transaction.objects.filter(created_at__gte=since)
    if organization is not None:
        rows = rows.filter(organization_id=_organization_id(organization))
    normal = lambda value: str(value).replace("-", "").lower()  # noqa: E731 - UUID text forms differ
    actual = {normal(k): n for k, n in rows.values_list("organization_id").annotate(n=Count("pk")).order_by()}
    if organization is not None:
        actual.setdefault(normal(_organization_id(organization)), 0)

    recorded = {
        normal(k): v
        for k, v in UsageCounter.objects.filter(
            metric=UsageMetric.TRANSACTIONS, period_start=period, organization_id__in=list(actual),
        ).values_list("organization_id", "value")
    }
    corrected = 0
    for organization_id, count in actual.items():
        if recorded.get(organization_id) != count:
            set_usage(organization_id, UsageMetric.TRANSACTIONS, count)
            corrected += 1
    return corrected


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


def check_storage_room(organization: Any, nbytes: int) -> None:
    """
    Refuse an upload that doesn't fit (PLAN_LIMIT_REACHED), reading the counter without a lock.
    The bytes are added after the upload commits (add_storage_after_commit), so the counter row
    is never locked while the file travels to the storage provider. Soft limit, like transactions:
    uploads finishing at the same instant can each pass. Also the write gate for lapsed plans.
    """
    if nbytes <= 0:
        return
    metric = UsageMetric.STORAGE_MB
    organization_id = _organization_id(organization)
    limit_mb = ensure_subscription_active(organization_id).limits[metric.value]
    if limit_mb is None:
        return
    limit = limit_mb * BYTES_PER_MB
    used = _counters(organization_id, metric).values_list("value", flat=True).first() or 0
    if used + nbytes > limit:
        raise fail(
            Err.PLAN_LIMIT_REACHED,
            message=(
                f"This file needs {_bytes_to_mb(nbytes)} MB but your plan's {limit_mb} MB of storage is "
                f"{'full' if used >= limit else 'nearly full'}. Delete old files or upgrade your plan."
            ),
            metric=metric.value,
            limit=limit_mb,
            current=_bytes_to_mb(used),
        )


def add_storage_after_commit(organization: Any, nbytes: int) -> None:
    """Count an upload once its transaction commits (a failed or rolled-back upload is never counted)."""
    if nbytes > 0:
        organization_id = _organization_id(organization)
        transaction.on_commit(lambda: _add_after_commit(organization_id, UsageMetric.STORAGE_MB, nbytes))


def release_storage_after_commit(organization: Any, nbytes: int) -> None:
    """Give back a deleted or replaced file's bytes once the delete commits."""
    if nbytes > 0:
        organization_id = _organization_id(organization)
        transaction.on_commit(lambda: release_usage(organization_id, UsageMetric.STORAGE_MB, nbytes))


def recount_storage(organization: Any, total_bytes: int) -> None:
    """Overwrite the storage counter with a recounted total (backfill / reconciliation)."""
    set_usage(organization, UsageMetric.STORAGE_MB, total_bytes)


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

"""
Next number in a document series such as PO-2026-0004 or PINV-2026-0012.

The old code took the "last" number by sorting the text descending: "PO-2026-9999" sorts above
"PO-2026-10000", so after number 9,999 every new document got the same number and failed. This
asks the database for the highest NUMERIC suffix instead.
"""

from __future__ import annotations

from django.db.models import IntegerField
from django.db.models import Max
from django.db.models import QuerySet
from django.db.models.functions import Cast
from django.db.models.functions import Substr


def next_in_series(queryset: QuerySet, field: str, prefix: str) -> int:
    """1 + the highest number after `prefix` among `queryset`'s `field` values (1 if none)."""
    highest = (
        queryset.filter(**{f"{field}__regex": rf"^{prefix}[0-9]+$"})
        .annotate(_series_n=Cast(Substr(field, len(prefix) + 1), IntegerField()))
        .aggregate(top=Max("_series_n"))["top"]
    )
    return (highest or 0) + 1

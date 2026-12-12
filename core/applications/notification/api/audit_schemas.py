"""API docs for the audit log endpoints (Swagger tag: Audit log)."""

from __future__ import annotations

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.utils import OpenApiResponse
from drf_spectacular.utils import extend_schema
from drf_spectacular.utils import extend_schema_view

TAGS = ["Audit log"]
OWNER_ONLY = "**Access:** the organization **Owner** only (`403` for everyone else, `404` for non-members)."

FILTER_PARAMS = [
    OpenApiParameter("search", str, description="Matches the user's name or email, the record (e.g. INV-0042), "
                     "the action and the reason."),
    OpenApiParameter("user", int, description="Only events by this user id (from `filters/` → `users`)."),
    OpenApiParameter("module", str, description="e.g. `sales`, `invoices`, `security` (from `filters/` → `modules`)."),
    OpenApiParameter("action", str, description="One exact action code, e.g. `invoice.voided` "
                     "(from `filters/` → `actions`)."),
    OpenApiParameter("kind", str, description="Badge group: `create`, `update`, `approve`, `delete`, `security`."),
    OpenApiParameter("period", str, description="`today`, `yesterday`, `last_7_days`, `last_30_days`, "
                     "`last_90_days`, `this_month`, `last_month`, or `custom` with `date_from`/`date_to`. "
                     "Days are the organization's own calendar (Africa/Lagos by default)."),
    OpenApiParameter("date_from", OpenApiTypes.DATE, description="First day, YYYY-MM-DD (with `period=custom` "
                     "or no period)."),
    OpenApiParameter("date_to", OpenApiTypes.DATE, description="Last day, inclusive."),
]

_ROW = {
    "id": "6f1c2a3b4d5e4f60a1b2c3d4e5f60718",
    "occurred_at": "2026-12-12T14:05:31+01:00",
    "actor": {"id": 7, "name": "Chidi Okafor", "email": "chidi@example.com", "role": "Manager"},
    "action": "invoice.voided",
    "action_label": "Invoice voided",
    "kind": "delete",
    "module": "invoices",
    "module_label": "Invoices",
    "message": "Chidi Okafor voided INV-0042",
    "resource": {"type": "invoice.invoice", "id": "0b7c5e9a4c1d4f0e9a2b3c4d5e6f7a8b", "label": "INV-0042"},
    "ip_address": "102.89.34.10",
    "device": "Chrome on Windows",
    "has_changes": True,
}

audit_log_schema = extend_schema_view(
    list=extend_schema(
        tags=TAGS,
        summary="Audit log (the table)",
        description=(
            "Everything people did in the business, newest first: sales, returns, invoices, payments, products, "
            "stock, purchases, customers, expenses, team, roles, settings, and sign-ins (successful, failed, "
            "sign-out). Read-only: audit events can't be changed or deleted, and are kept for 7 years.\n\n"
            "Paged like other lists (`page`, `page_size` up to 100). Times are in the organization's timezone.\n\n"
            "* `kind` colours the action badge: create (green), update (blue), approve (teal), delete (red), "
            "security (orange).\n"
            "* `actor.role` is the user's **current** role. `actor.name` falls back to the email name; events "
            "with no user (automatic jobs) show `System`.\n"
            "* `has_changes`: open the detail to show the before/after table.\n\n" + OWNER_ONLY
        ),
        parameters=FILTER_PARAMS,
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT, description="One page of events.")},
        examples=[OpenApiExample("Page", response_only=True, value={
            "count": 1, "total_pages": 1, "current_page": 1, "page_size": 10, "next": None, "previous": None,
            "results": [_ROW],
        })],
    ),
    retrieve=extend_schema(
        tags=TAGS,
        summary="One audit event (the side panel)",
        description=(
            "The row plus the detail: `changes` (field / label / before / after, unchanged fields left out; "
            "a creation has no `before`), `reason`, `metadata`, the full `user_agent` and `request_id`.\n\n"
            + OWNER_ONLY
        ),
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT), 404: OpenApiResponse(description="Not found.")},
        examples=[OpenApiExample("Event", response_only=True, value={
            **_ROW,
            "changes": [{"field": "status", "label": "Status", "before": "confirmed", "after": "void"}],
            "reason": "Wrong customer",
            "approval_id": None,
            "metadata": {},
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ... Chrome/131.0",
            "request_id": "a1b2c3d4",
        })],
    ),
    filters=extend_schema(
        tags=TAGS,
        summary="Options for the audit log filters",
        description=(
            "Everything the filter menus need in one call: `users` (every member, including deactivated ones, "
            "since they appear in history), `modules`, `actions` (each with its `module`), `kinds`, `periods`, "
            "and the export limits.\n\n" + OWNER_ONLY
        ),
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT)},
    ),
    export=extend_schema(
        tags=TAGS,
        summary="Export the audit log (Excel or PDF)",
        description=(
            "The rows matching the same filters as the table, as a download: `file_type=xlsx` or `file_type=pdf`. "
            "Up to 5,000 events; more is a `400` asking to narrow the dates or filters. The export itself is "
            "recorded in the audit log (`audit_log.exported`).\n\n" + OWNER_ONLY
        ),
        parameters=[
            OpenApiParameter("file_type", str, required=True, enum=["xlsx", "pdf"]),
            *FILTER_PARAMS,
        ],
        responses={
            (200, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"): OpenApiTypes.BINARY,
            (200, "application/pdf"): OpenApiTypes.BINARY,
            400: OpenApiResponse(description="Bad `file_type`, a bad filter, or too many rows."),
        },
    ),
)

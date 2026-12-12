# Activity and audit log: frontend guide v1.0

The "Activity and audit" page shows who did what in an organization, and when.

- **Who can see it:** only the organization's **Owner**. Everyone else gets `403`. A user who is not a member of the organization gets `404`.
- **Read-only:** audit events can never be edited or deleted. Records are kept for 7 years.
- **Times:** every time is in the organization's own timezone (Africa/Lagos for most organizations), so "today" means today in Lagos.

All endpoints sit under `/api/organizations/{org_id}/audit-logs/` and need the usual `Authorization: Bearer <access token>` header.

| What | Endpoint |
|---|---|
| The table | `GET /api/organizations/{org_id}/audit-logs/` |
| One event, with "what changed" | `GET /api/organizations/{org_id}/audit-logs/{id}/` |
| Options for the filter dropdowns | `GET /api/organizations/{org_id}/audit-logs/filters/` |
| Download as Excel or PDF | `GET /api/organizations/{org_id}/audit-logs/export/?file_type=xlsx` or `?file_type=pdf` |

---

## 1. Load the filter options first

`GET .../audit-logs/filters/`

```json
{
  "users": [
    {"id": 12, "name": "Ada Obi", "email": "ada@example.com", "role": "Owner", "is_active": true},
    {"id": 31, "name": "Tunde Bello", "email": "tunde@example.com", "role": "Cashier", "is_active": false}
  ],
  "modules": [
    {"value": "sales", "label": "Sales"},
    {"value": "invoices", "label": "Invoices"},
    {"value": "security", "label": "Sign-ins and security"}
  ],
  "actions": [
    {"value": "invoice.confirmed", "label": "Invoice confirmed", "module": "invoices"}
  ],
  "kinds": [
    {"value": "create", "label": "Create"},
    {"value": "update", "label": "Update"},
    {"value": "approve", "label": "Approve"},
    {"value": "delete", "label": "Delete"},
    {"value": "security", "label": "Security"}
  ],
  "periods": [
    {"value": "today", "label": "Today"},
    {"value": "last_7_days", "label": "Last 7 days"},
    {"value": "custom", "label": "Custom"}
  ],
  "export": {"file_types": ["xlsx", "pdf"], "max_rows": 5000}
}
```

(The lists are shortened here.)

- `users` includes people who have since been removed from the team (`is_active: false`), because their past actions are still in the log. Show them, for example greyed out.
- `actions` carries its `module`. Narrow the action dropdown to the module the user picked.
- Build the dropdowns from this response. Do not hard-code the lists, because new modules and actions will be added.

---

## 2. The table

`GET .../audit-logs/?period=last_7_days&module=sales&page=1`

### Query parameters (all optional, combine freely)

| Parameter | Example | Meaning |
|---|---|---|
| `search` | `ada` | Matches the person's name or email, the record's name (e.g. `INV-0042`), the action, or the reason. Up to 100 characters. |
| `user` | `12` | Only events by this user (an `id` from `filters.users`). |
| `module` | `sales` | A `value` from `filters.modules`. |
| `action` | `invoice.confirmed` | A `value` from `filters.actions`. |
| `kind` | `delete` | `create`, `update`, `approve`, `delete` or `security`. |
| `period` | `last_30_days` | `today`, `yesterday`, `last_7_days`, `last_30_days`, `last_90_days`, `this_month`, `last_month`, `custom`. |
| `date_from`, `date_to` | `2026-12-01` | `YYYY-MM-DD`, both days included. Use with `period=custom` or with no period. Ignored when a named period is set. |
| `page`, `page_size` | `2`, `25` | Default page size 10, maximum 100. |

With no filters, the whole log is returned, newest first.

### Response

```json
{
  "count": 248,
  "total_pages": 25,
  "current_page": 1,
  "page_size": 10,
  "next": "…?page=2",
  "previous": null,
  "results": [
    {
      "id": "6f1c2a9e-0b7d-4c3e-9a51-2d8e4f7b1c30",
      "occurred_at": "2026-12-12T09:41:07+01:00",
      "actor": {"id": 12, "name": "Ada Obi", "email": "ada@example.com", "role": "Owner"},
      "action": "invoice.confirmed",
      "action_label": "Invoice confirmed",
      "kind": "approve",
      "module": "invoices",
      "module_label": "Invoices",
      "message": "Ada Obi confirmed invoice INV-0042 (₦185,000.00)",
      "resource": {"type": "invoice", "id": "…", "label": "INV-0042"},
      "ip_address": "102.89.0.10",
      "device": "Chrome on Windows",
      "has_changes": true
    }
  ]
}
```

How to use the fields:

- **`message`** is a ready-made sentence. Show it as it is; do not build your own from the other fields.
- **`kind`** drives the badge colour (create, update, approve, delete, security).
- **`actor`**: `name` falls back to the first part of the email when the person has no name set, and reads "System" for automatic events (then `id`, `email` and `role` are `null`). For a failed sign-in, `actor` is the account someone tried to get into. `role` is the person's role now, not at the time of the event.
- **`device`** is a short name such as "Chrome on Windows", "Mobile app" or "API client". It may be `null`.
- **`has_changes`**: when `true`, the detail panel has a before/after table. When `false`, don't show the "What changed" section.

### Errors

A bad filter value returns `400` with the field name, for example:

```json
{"period": ["Use one of: today, yesterday, last_7_days, …"]}
{"date_to": ["Must be on or after date_from."]}
{"user": ["Must be a user id (a whole number)."]}
```

---

## 3. Detail panel

`GET .../audit-logs/{id}/`

This returns everything in a table row, plus:

```json
{
  "changes": [
    {"field": "selling_price", "label": "Selling price", "before": "1200.00", "after": "1350.00"},
    {"field": "is_active", "label": "Is active", "before": "Yes", "after": "No"}
  ],
  "reason": "Supplier price went up",
  "approval_id": null,
  "metadata": {},
  "user_agent": "Mozilla/5.0 …",
  "request_id": "…"
}
```

- `changes` lists only the fields that changed. `before` and `after` are text as stored: `true`/`false` come as "Yes"/"No", and amounts are plain numbers such as "1350.00" without the ₦ sign. Either can be `null` (a field that was empty, or a new record).
- `reason` is shown when the person gave one (voids, stock adjustments and similar).
- `metadata` holds extra details. Show it only behind a "Technical details" toggle, if at all.
- An unknown or malformed `id` returns `404`.

---

## 4. Export

`GET .../audit-logs/export/?file_type=xlsx&period=last_30_days&module=sales`

- `file_type` is required: `xlsx` (Excel) or `pdf`.
- Send the **same filters as the table**. The file contains exactly what the table shows, across all pages.
- The response is the file itself (`Content-Disposition: attachment; filename="audit-log-2026-12-12.xlsx"`). Download it as a blob; it is not JSON.
- The limit is **5,000 rows**. Above that, the server returns `400`:
  `{"detail": ["7,412 events match. Narrow the dates or filters to 5,000 or fewer and try again."]}`
  Show this message in the export modal. A good idea is to check `count` from the table first, and warn before calling export.
- Every export is itself recorded in the log as "Audit log exported", with the filters used.
- The PDF writes amounts as "NGN 185,000.00", because the PDF font has no ₦ sign. Excel keeps ₦.

---

## 5. What gets recorded

The log covers sales, returns, invoices, products, stock, purchases, customers, expenses, team and roles, settings, and the following sign-in events:

| Event | `action` | Notes |
|---|---|---|
| Signed in | `auth.login` | Email and password, or Google (`metadata.method` is `password` or `google`). |
| Failed sign-in | `auth.login_failed` | Recorded only when the email belongs to a real, active user, so random guesses do not fill the log. |
| Signed out | `auth.logout` | |

Sign-in events appear in **every** organization the person belongs to, because a sign-in is for the account and not for one shop.

---

## 6. Empty state

When `count` is `0`:
- with filters or a search set, say that nothing matches and offer a "Clear filters" button;
- with no filters, say that nothing has been recorded yet.

## 7. Suggested screen flow

1. On page load: call `filters/` once, then the table with `period=last_7_days`.
2. On a filter change: call the table again with `page=1`.
3. Search: wait about 300 ms after the last keystroke before calling.
4. On a row click: call the detail endpoint and open the side panel.
5. Export: open the modal, choose Excel or PDF, then call export with the current filters.

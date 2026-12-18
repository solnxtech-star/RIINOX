# Frontend requests, batch 1: quick fixes (v1.0)

Answers to the backend implementation requests, batch 1. All paths are under `/api/organizations/{org_id}/`.
Nothing here removes or renames an existing field; everything is additive except the purchase order status rule (section 7).

| # | Request | Where |
|---|---|---|
| 1 | Business profile readback | `GET /api/organizations/{id}/` |
| 2 | Sale → invoice link | `GET sales/`, `GET sales/{id}/`, checkout, `GET customers/{id}/sales/` |
| 3 | Archived by and when | products, invoices |
| 4 | Product suppliers | products |
| 5 | Branch profile fields | `warehouses/` |
| 6 | Supplier return details | `purchases/{id}/`, `purchases/{id}/returns/` |
| 7 | Purchase order status rules | `purchases/` create and edit |

---

## 1. Business profile readback

`GET /api/organizations/{id}/` (and every create/update response) now also returns what the update already accepted:

```json
{
  "tax_id": "12345678-0001",
  "postal_code": "100001",
  "header_text": "Thank you for your custom",
  "footer_text": "Goods sold are not returnable",
  "invoice_template": 3,
  "receipt_template": 4,
  "quote_template": null,
  "credit_note_template": null
}
```

Template fields are template ids (or `null`). Permission: unchanged (any member can read; editing needs the existing organization permission).

## 2. Sale → invoice link

Every sale response now carries its current invoice:

```json
{
  "id": "…",
  "sale_id": "SO-…",
  "invoice_id": "8d1f…",
  "invoice": {"id": "8d1f…", "invoice_number": "INV-2026-0042", "status": "paid"}
}
```

- "Current" means the newest invoice that is not voided. After void-and-correct, it is the corrected one.
- If every invoice of the sale was voided, it is the newest voided one (status `cancelled`).
- `null` only for a sale that was never invoiced (none today: every checkout issues one).
- Stop paging through a customer's invoices to find the match.

## 3. Archived by and when

**Products** (`GET products/`, `GET products/{id}/`):

```json
{
  "status": "archived",
  "archived_at": "2026-12-18T10:41:07+01:00",
  "archived_by": 12,
  "archived_by_name": "Ada Obi",
  "archive_reason": "No longer sold"
}
```

- Set by `POST products/{id}/archive/` (body `{"reason": "…"}`, optional) and by a delete that falls back to archiving.
- Archiving an already archived product keeps the first who/when/why.
- `POST products/{id}/restore/` clears all three.

**Invoices** (list, detail, archive/unarchive responses): new `archived_by`, next to the existing `archived_at`:

```json
{"archived_at": "2026-12-18T10:41:07+01:00", "archived_by": {"id": "12", "name": "Ada Obi", "email": "ada@example.com"}}
```

`null` when not archived. Unarchive clears both.

**Older records:** products and invoices archived before this release have `archived_by: null` (products also `archived_at: null`). The audit log still has who did it.

## 4. Product suppliers

Create and edit (`POST products/`, `PATCH products/{id}/`):

```json
{
  "primary_supplier": "<vendor id>",
  "supplier_ids": ["<vendor id>", "<vendor id>"]
}
```

- `primary_supplier`: the main supplier, or `null` for none.
- `supplier_ids`: the **other** suppliers.
  - Sent: replaces the list. `[]` clears it.
  - Left out: the list stays as it is.

Read back (`GET products/{id}/` and lists):

```json
{
  "primary_supplier": "<vendor id>",
  "suppliers": [
    {"id": "<vendor id>", "company_name": "Dangote Depot", "is_primary": true},
    {"id": "<vendor id>", "company_name": "Apapa Traders", "is_primary": false}
  ]
}
```

- The main supplier is always first in `suppliers`.
- To refill the edit form:
  - the main picker gets `primary_supplier`;
  - the other-suppliers picker gets the `suppliers` with `is_primary: false`.
- Changing the main supplier without sending `supplier_ids` keeps the old main one as an "other" supplier.
- Filter the product list by supplier with `GET products/?supplier=<vendor id>`. This matches the main or any other supplier.

**Errors:** a vendor from another organization returns `400` on `primary_supplier` or `supplier_ids`.
**Permission:** the same as editing the product.

## 5. Branch profile fields

`warehouses/` create and edit now accept:

| Field | Notes |
|---|---|
| `phone` | Normalised to international format: `08031234567` → `+2348031234567` (uses the organization's country). Invalid → `400`. |
| `email` | Must be a valid email. |
| `city` | Free text, up to 100 characters. |
| `state` | State or region. Checked against the same state list as the organization's own `state`. |
| `logo` | Image upload (multipart). Send `null` to remove. Counts towards the plan's storage. When it is empty, use the organization's logo. |

The existing `address` stays for the street address.

## 6. Supplier return details

**Purchase order lines** (`GET purchases/{id}/`, `items[]`) now show:

```json
{"quantity_received": 10, "quantity_returned": 3, "quantity_returnable": 7}
```

Use `quantity_returnable` as the maximum in the return form.

**Recording a return** (`POST purchases/{id}/returns/`):

```json
{
  "return_date": "2026-12-17",
  "reason": "Wrong delivery",
  "items": [
    {"purchase_item": "<item id>", "quantity": 3, "reason": "Torn bags"}
  ]
}
```

- `return_date` is optional. It defaults to today in the organization's timezone, and can't be in the future (`400`).
- `items[].reason` is optional, up to 255 characters. The overall `reason` is still accepted.
- The return response and `GET purchases/{id}/returns/` show `return_date` and `items[].reason`.
- Returns recorded before this release have a `return_date` filled in from the day they were recorded.

## 7. Purchase order status rules

**Behaviour change.** Before, any status could be set with a plain edit. Now:

| Status | How to set it |
|---|---|
| `draft` ↔ `ordered` | `POST purchases/` or `PATCH purchases/{id}/`. Going back to `draft` is only allowed before any goods arrive. |
| `partially_received`, `received` | `POST purchases/{id}/receive/` only. |
| `cancelled` | `POST purchases/{id}/cancel/` only. |

Sending any other status returns `400`, with a message naming the action to use. If the app sets `received` or `cancelled` through a plain edit anywhere, switch to the actions above.

# Frontend notes — batch 6: business settings, tax categories, payment-method and discount rules (v1.0)

All routes are under `/api/organizations/{org_id}/`. Use dashed UUIDs. Money is in naira (NGN).

The settings below are enforced by the server. The frontend should still show the right options, but it no longer needs to enforce these rules itself.

## 1. Business settings (Settings screen)

`GET business-settings/` (permission: `VIEW_SETTINGS`)

```json
{
  "default_payment_terms_days": 0,
  "max_discount_percent": null,
  "receipt_message": "",
  "receiving_requires_expiry": false,
  "document_numbering": [
    {"document_type": "credit_note", "prefix": "CN", "padding": 6, "next_number": 1, "next_preview": "CN-000001"},
    {"document_type": "invoice", "prefix": "INV", "padding": 6, "next_number": 42, "next_preview": "INV-000042"}
  ],
  "can_customize_numbering": true,
  "auto_generate_sku": true,
  "sku_prefix": "",
  "default_minimum_stock_level": 0,
  "expiry_warning_days": 30,
  "payment_methods_by_role": [
    {"role_id": "<role-id>", "role_name": "Sales Representative", "methods": ["cash", "pos"]}
  ],
  "available_payment_methods": [{"value": "cash", "label": "Cash"}, {"value": "pos", "label": "POS"}],
  "updated_at": "2026-12-18T09:30:00+01:00"
}
```

`PATCH business-settings/` (permission: `EDIT_SETTINGS`). Send only the fields that change. The response is the full settings object. Every change is audited.

| Field | What it does |
|---|---|
| `default_payment_terms_days` | 0–365. New customers get this unless the form sends its own value. Use 0 for "due on the day". |
| `max_discount_percent` | 0–100, or `null` for no cap. The most a cashier can take off a sale alone. See section 4. |
| `receipt_message` | Up to 500 characters. Print it at the foot of till receipts. |
| `receiving_requires_expiry` | When `true`, receiving a batch-tracked product needs `expiry_date`. Without it the server returns 400. |
| `auto_generate_sku` | When `false`, products created without a SKU are saved with `sku: null`. |
| `sku_prefix` | Up to 10 letters or digits. Generated SKUs start with it (for example `ADA-…`). Leave it blank to base SKUs on the product name, as before. |
| `default_minimum_stock_level` | Used when a new product is created without `minimum_stock_level`. |
| `expiry_warning_days` | 1–365. Controls the Batch/Expiry alert, the dashboard and reports. This is the same value as the Batch/Expiry notification setting, so changing either changes both. |
| `payment_methods_by_role` | `{"<role-id>": ["cash", "pos"]}`. Sending this replaces the whole map. `null` for a role removes its restriction. Owner and Administrator can't be restricted (400). Unknown methods return 400. Roles that aren't listed may take every method. |

### Document numbering

`PATCH business-settings/numbering/{document_type}/` (permission: `EDIT_SETTINGS`). `document_type` is one of `invoice`, `receipt`, `quote` or `credit_note`.

```json
{"prefix": "ADA-INV", "padding": 5, "next_number": 100}
```

- `prefix`: A–Z, 0–9, `-` and `/`, up to 20 characters.
- `next_number` can only move forward, so no number is issued twice. Changes apply to new documents only.
- Plans without custom numbering get `403 FEATURE_NOT_AVAILABLE`. Use `can_customize_numbering` to grey out the form.
- Changes are audited.

## 2. My till settings (checkout screen)

Cashiers usually don't have `VIEW_SETTINGS`, so the till reads this endpoint instead. Any member of the business can call it.

`GET business-settings/till/`

```json
{
  "payment_methods": ["cash", "pos"],
  "payment_methods_restricted": true,
  "can_apply_discount": true,
  "max_discount_percent": "10.00",
  "receipt_message": "Goods sold can be returned within 7 days with a receipt."
}
```

- Show only `payment_methods` at checkout and on the "record payment" form.
- `can_apply_discount: false`: this member can't discount alone. Any discount needs a manager's approval (section 4).
- `max_discount_percent: null`: no cap for this member. Managers holding `APPROVE_REQUESTS` always get `null`.

## 3. Payment methods by role

The server checks the method on:

- `POST sales/` and cart checkout (every part of a split payment);
- `POST payments/` (recording a payment against an invoice).

If the member's role can't take that method, the server returns:

```json
{"code": "PAYMENT_METHOD_NOT_ALLOWED", "detail": "Your role can't take Bank transfer payments. Ask a manager, or use another method.",
 "context": {"method": "bank_transfer", "allowed_methods": ["cash"]}}
```

The status is `403`.

## 4. Discount cap, then ask

This applies to discounts typed in by hand: the sale discount plus typed line discounts. Automatic bulk discounts never count.

- **Members holding `APPROVE_REQUESTS`:** any discount.
- **Members holding `APPLY_DISCOUNT`:** up to `max_discount_percent` of the sale subtotal.
- **Anyone else, or a discount over the cap:** `403 DISCOUNT_NEEDS_APPROVAL`:

```json
{"code": "DISCOUNT_NEEDS_APPROVAL", "detail": "The most you can take off alone is 10.00%; this is 20.00%. Ask a manager to approve it (discount_approval_id).",
 "context": {"discount": "6000.00", "percent": "20.00", "max_discount_percent": "10.00"}}
```

To ask for approval (same flow as credit approval in batch 5):

1. `POST approvals/` with `{"action": "invoice.discount", "amount": "6000.00", "warehouse_id": "<branch-id>", "note": "Bulk buyer"}`.
2. A manager approves it from the Approvals screen.
3. Resubmit the sale with `"discount_approval_id": "<approval-id>"`. This works on `POST sales/` and on cart checkout.

An approval:

- covers up to its `amount`;
- can be used once, and only by the person who asked;
- expires after 24 hours.

**Fix:** a typed line discount that loses to a bulk discount no longer blocks a sale-level discount.

## 5. Tax categories

`GET tax-categories/` (permission: `VIEW_PRODUCTS`; add `?active=true` for the product form dropdown)

```json
[{"id": "<id>", "name": "VAT 7.5%", "tax_config": "taxable", "rate": "7.50", "effective_rate": "7.50",
  "description": "", "is_active": true, "product_count": 12, "created_at": "…", "updated_at": "…"}]
```

`POST`, `PATCH tax-categories/{id}/` and `DELETE` all need `EDIT_SETTINGS`. Each change is audited.

- **`tax_config`:** `taxable`, `exempt` or `non_taxable`.
- **`rate`:** leave it empty to use the business's default tax rate. `effective_rate` shows what will actually be charged.
- **Using a category:** products take `"tax_category": "<id>"` on create and update. It must be a category from the same business (400 otherwise).
- **Precedence:** a product's category overrides its own `tax_config` and `tax_rate`. Changing a category's rate applies to the next sale or invoice for every product in it. Existing invoices don't change.
- **Deleting:** you can't delete a category that products use (`409 TAX_CATEGORY_IN_USE`). Move the products first, or set `is_active: false`.

## 6. Smaller changes

- **New customers:** `POST customers/` without `payment_terms_days` now gets the business default. Members without `MANAGE_CUSTOMER_CREDIT` can create customers this way. Sending a value above 0 still needs that permission.
- **Receiving batch goods:** with `receiving_requires_expiry` on, each batch-tracked line needs `expiry_date` (`400` otherwise). Receiving more than was ordered is still blocked.

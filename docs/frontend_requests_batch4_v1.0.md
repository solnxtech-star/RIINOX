# Frontend notes — batch 4: stock by branch, variant, batch and storage area (v1.0)

All routes are under `/api/organizations/{org_id}/`. Use dashed UUIDs.

## 1. Opening stock row by row

When creating a product, you can now give its starting stock as rows. Each row says how much stock sits in one branch, for a variant and/or batch, and (optionally) on which shelf or bin.

On `POST products/`, send `opening_stock_rows`:

```json
"opening_stock_rows": [
  {"warehouse_id": "<ikeja-id>", "quantity": 30, "batch_number": "PCM-2401",
   "expiry_date": "2027-03-31", "location_id": "<shelf-a-id>"},
  {"warehouse_id": "<lekki-id>", "quantity": 20, "batch_number": "PCM-2401"}
]
```

### Fields per row

| Field | Required | Notes |
|---|---|---|
| `warehouse_id` | yes | The branch. Must be one the user can work in. |
| `quantity` | yes | Whole number, 1 or more. |
| `variant_sku` | when the product has variants | SKU of one of the `variants` sent in the same request. Not allowed when there are no variants. |
| `batch_number` | when `track_batches` is true | An existing batch is reused; a new number creates the batch. |
| `expiry_date` | no | Only with a `batch_number`. If the batch already exists with a date, it must match that date. |
| `location_id` | no | Storage area (shelf/bin). Must belong to that row's branch and be active. |

### Rules

- **Rows or the old single quantity, not both.** Sending `opening_stock_rows` together with `quantity_in_stock` above 0 gives 400. The old `quantity_in_stock` + `warehouse_id` still works as before.
- **No duplicate rows.** Two rows for the same branch + variant + batch give 400. Add the quantities into one row instead.
- **At most 200 rows.**
- **Products that don't hold stock** (services, or `track_inventory: false`) can't have rows.
- **Errors point at the row**, keyed `opening_stock_rows[i]` with `i` from 0, so you can highlight the right line.
- **All or nothing.** If any row is rejected, the product isn't created.
- `opening_stock` on the product is the total of the rows.

## 2. Seeing stock row by row

The create response now includes `stock_rows`. For any product, use:

`GET products/{id}/stock/`

Optional query parameters:

- `?warehouse=<branch-id>`: one branch only.
- `?include_empty=true`: also show rows at 0 (hidden by default).

Response:

```json
{
  "product_id": "…",
  "total": 50,
  "rows": [
    {
      "inventory_id": "…",
      "branch": {"id": "…", "name": "Ikeja"},
      "variant": null,
      "batch": {"id": "…", "batch_number": "PCM-2401", "expiry_date": "2027-03-31"},
      "location": {"id": "…", "name": "Aisle 1, Shelf A"},
      "quantity": 30
    }
  ]
}
```

- `variant`, `batch` and `location` are `null` when they don't apply.
- Users who can see only some branches see only those branches' rows.
- Permission: `VIEW_INVENTORY`.

## 3. Moving stock to a shelf or bin

Each product/variant/batch at a branch sits in **one** storage area. This moves the whole row; it doesn't split it.

`POST products/{id}/stock/place/`

```json
{"inventory_id": "<from GET …/stock/>", "location_id": "<shelf-b-id>"}
```

- Send `"location_id": null` to take the stock out of any storage area.
- The storage area must be in the same branch as the row, and active. Otherwise you get 400.
- Quantities never change here. To move stock **between branches**, keep using transfers.
- Returns the updated row (same shape as in `…/stock/`).
- Audited as "Inventory stock placed".
- Permission: `TRANSFER_STOCK` (Owner, Administrator, Inventory Manager by default). Other roles get 403, so hide the button for them.

## 4. Correcting a batch

For fixing a typo in a batch number or a wrong expiry date.

`PATCH products/{id}/batches/{batch_id}/`

```json
{"expiry_date": "2027-09-30"}
```

or

```json
{"batch_number": "PCM-2401A"}
```

- **Only `batch_number` and `expiry_date`.** Any other field, or an empty body, gives 400.
- **The batch number can't be blank** or the same as another batch of this product (400).
- **`expiry_date: null`** clears the date.
- **Stock and costs don't change.**
- Returns the batch.
- Audited as "Product batch corrected", with old and new values, so the audit log shows who changed what.
- Permission: `EDIT_PRODUCT`.
- An unknown batch gives 404 `BATCH_NOT_FOUND`.

## Not in this batch

- Splitting one row across several bins (we agreed one bin per row).
- Editing batch costs or quantities. Use stock adjustments for quantities.

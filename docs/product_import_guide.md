# Product import: frontend integration guide

How to build the **Import products** screen. A shop uploads a spreadsheet (CSV or Excel) of its products,
with photo links if it has them, sees a preview with any problems, then imports. Typical source: a Google
Form's response sheet (in Google Sheets: **File > Download > Comma-separated values (.csv)**).

All paths start with `/api/organizations/{org_id}`. Send the JWT as usual. Swagger: **Products**.

---

## 1. Two modes, one API

The server runs imports in one of two modes, set by `BACKGROUND_WORKER_ENABLED` on the server. The
frontend doesn't need to know in advance: every import response says which mode it used.

| | No worker (today) | Background worker (later) |
|---|---|---|
| Import response | `201` with the full report | `202` with `import_id`: "queued" |
| Products | Created during the request | Created by the worker; poll the import or wait for the notification |
| Photos | The page asks for them in batches, with a progress bar (§6) | Fetched in the background; notification when done |
| File size | 5 MB, 500 rows | 5 MB, 5,000 rows |

Build both paths now (they're small); switching the server over then needs no frontend release.

---

## 2. The flow

```
[Download template] [Choose file] -> Preview -> Fix or skip problem rows -> Import -> Photos -> Done
```

| Step | Call | Saves anything? |
|---|---|---|
| Template | `GET /products/import/template/` | No (downloads `riinox-products-template.csv`) |
| Preview | `POST /products/import/` with `dry_run=true` | **No** |
| Import | `POST /products/import/` with `dry_run=false` (same file) | Yes, all at once |
| Photos (no worker) | `POST /products/imports/{import_id}/process-images/`, repeated | Yes, a few per call |
| Status | `GET /products/imports/{import_id}/` | No |
| History | `GET /products/imports/` | No |

Always preview first and only enable **Import** when the preview allows it (§5). The import checks everything
again, so a stale preview can't sneak bad data in.

---

## 3. The request (`POST /products/import/`)

`multipart/form-data`:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `file` | file | required | `.csv` (comma, semicolon or tab) or `.xlsx`. First sheet only. |
| `dry_run` | `true` / `false` | `true` | `true` = preview only |
| `create_missing` | `true` / `false` | `true` | Create categories and brands that don't exist yet |
| `skip_invalid` | `true` / `false` | `false` | Import the good rows and leave rows with problems out |
| `location` | warehouse id | none | Branch for opening quantities. Needed if any row has a quantity. |
| `default_price` | number | none | Selling price for rows without one (or a file with no price column, e.g. a Google Form that didn't ask for it). Each such row gets a `warning` so the shop can correct prices later. |

Permission: `CREATE_PRODUCT` (hide the Import button without it). The **Cost price** column also needs
`EDIT_PRODUCT_COSTS`; without it, rows with a cost are flagged.

---

## 4. Columns

Headings are matched loosely (case, spaces, `_`, `-`, punctuation and anything in brackets are ignored), so
"Product name", "PRODUCT_NAME" and "Price (NGN)" all work. Unrecognised columns (e.g. Google Forms'
`Timestamp` and `Email Address`) are ignored and listed in `columns.ignored`: show them, the user may need to
rename a heading.

| Column | Also accepted | Rules |
|---|---|---|
| **Name** (required) | Product name, Product, Item, Item name, Title | Under 255 characters. See "Duplicates" below |
| **Selling price** (required, unless `default_price` is sent) | Price, Sale price, Unit price, Retail price | More than 0. `2500`, `2,500.00`, `N2500`, `₦2,500` all work |
| Cost price | Cost, Purchase cost, Buying price | 0 or more. Needs `EDIT_PRODUCT_COSTS` |
| Category | Product category | Matched by name, any case. New ones created if `create_missing` |
| Brand | Brand name, Manufacturer | As category |
| Unit | Unit of measurement, UOM | Any unit from `GET /api/units/`: e.g. pcs, kg, l, yd, sqm, bag, crate, sachet, mudu, derica. Names and plurals work too ("pieces", "litres", "bags", "yards", "sq ft", "ctn"). Leave empty for pcs. "Other" is no longer accepted. Full unit list: [units_and_bulk_discounts_guide_v1.0.md](units_and_bulk_discounts_guide_v1.0.md) |
| Type | Product type | physical (default), service, digital, consumable, non-stock. Bundles can't be imported. |
| Opening quantity | Quantity, Qty, Stock, Opening stock | Whole number. Needs `location`. Not for services, digital or non-stock items |
| Minimum stock | Reorder level, Min stock | Whole number (low-stock alert level) |
| SKU | Item code, Product code | Leave empty to generate one. Not for services, digital or non-stock items |
| Barcode | EAN, UPC | Not for services, digital or non-stock items |
| Description | Details, Notes | Free text |
| Image link | Image, Photo, Picture, **or any heading containing "photo" / "image"** (e.g. a Google Form question "Upload a clear photo of the product") | See below |

### Duplicates

- **A row with a code (SKU) is identified by its code.** The same code twice in the file: the second is an
  error ("Same code as row 4."). A code already in the catalogue: `skipped`.
- **Two products may share a name if their codes differ** ("Lunch box" 91-15 and 91-34 are different items).
  The later one is imported with its code added to the name, "Lunch box (91-34)", and a warning says so.
- **A row without a code is identified by its name**: the same name twice in the file is an error; a name
  already in the catalogue is `skipped`.

### Photo links

- Each cell can hold several links, separated by commas (Google Forms does this for multiple uploads). Up to 10
  per product.
- **Google Drive** links (`drive.google.com/open?id=...`, `.../file/d/.../view`) work, **if the files are
  shared as "Anyone with the link"**. Google Form uploads are private by default: the form owner must open the
  form's upload folder in Drive, choose **Share**, then **General access: Anyone with the link (Viewer)**.
- Any other public `https://` image link works too. `http://` links are refused.
- **A bad photo link never blocks a product.** It shows as a row `warning`, and the product is imported
  without that photo.
- Photos are fetched *after* the products are imported (§6), so the import itself stays fast.

---

## 5. The response (preview and import)

```json
{
  "dry_run": true,
  "summary": {
    "rows": 50, "ready": 46, "created": 0, "skipped": 2, "errors": 2,
    "new_categories": ["Beverages", "Pasta"], "new_brands": ["Peak"],
    "plan_room": 450, "images": 61
  },
  "columns": {
    "matched": {"Product name": "name", "Price (NGN)": "price", "Upload a photo": "image"},
    "ignored": ["Timestamp", "Email Address"]
  },
  "problems": [],
  "rows": [
    {"row": 2, "name": "Peak Milk 400g", "status": "ready", "images": 2},
    {"row": 3, "name": "Bread", "status": "error", "errors": {"price": "Set a selling price."}},
    {"row": 4, "name": "Garri", "status": "ready",
     "warnings": ["Photo 1 left out: 'http://...' isn't a secure web link (it must start with https://)."]},
    {"row": 5, "name": "Indomie Chicken", "status": "skipped",
     "message": "Already in your products (same name or SKU); left unchanged."}
  ]
}
```

- `row` is the spreadsheet row number the user sees (the heading is row 1).
- `status`: `ready` (will be imported), `error` (has problems; `errors` is keyed by column), `skipped` (already
  exists, left unchanged), `created` (after an import; also `product_id` and `sku`).
- `warnings`: imported anyway, but something was left out (usually a photo link). Show them in amber.
- `problems`: file-level issues that block the import (missing required columns, plan limit). Show above the table.
- `plan_room`: how many more products the plan allows (`null` = unlimited). `images`: photo links to fetch.

### What to show

1. Summary: "46 ready, 2 already exist, 2 need fixing, 61 photos". Also "New categories: Beverages, Pasta".
2. `problems`, if any, in a red box.
3. The rows table, errors first; each `errors` message under its column; `warnings` in amber.
4. Buttons:
   - **Import 46 products**: when `problems` is empty and `errors` is 0.
   - **Import 46, skip 2 with problems**: when `problems` is empty and `errors` > 0 (sends `skip_invalid=true`).
   - Otherwise: "Fix the file and upload it again".
5. If any row has an opening quantity, a **branch** picker (required).
6. If `summary.images` > 0, a note: "Photos from Google Drive must be shared as 'Anyone with the link'."

---

## 6. After you press Import

### No worker: `201`

The response is the report (all rows `created`), plus:

```json
{"import_id": "…", "status": "completed", "background": false,
 "images": {"total": 61, "done": 0, "failed": 0, "pending": 61, "finished": false, "in_background": false, "failures": []}}
```

If `images.pending` > 0, show "Adding photos… 0 of 61" and call, in a loop:

```
POST /products/imports/{import_id}/process-images/
-> {"processed": 10, "retry_in": null, "images": {"total": 61, "done": 10, "failed": 0, "pending": 51, ...}}
```

- Call again straight away while `images.pending` > 0 and `retry_in` is `null`. Each call takes up to ~20 s.
- If `retry_in` is a number, the remaining photos are waiting to be retried (the site was busy): wait that many
  seconds, then call again.
- Stop when `images.finished` is `true`. Show "61 photos added" or "58 added, 3 couldn't be fetched".
- If the user leaves the page, nothing is lost: the products exist, and the photos carry on next time the import
  page calls `process-images` (show a "Continue adding photos" button on the import's detail page).

### Background worker: `202`

```json
{"import_id": "…", "status": "queued", "background": true,
 "detail": "Import queued. You'll get a notification when it's done."}
```

Show "Importing… you'll get a notification", and either poll `GET /products/imports/{import_id}/` every few
seconds (`status`: `queued` → `running` → `completed` / `failed`) or let the user leave. The person who started
it gets bell notifications: **Import finished** (or **Import failed**), then **Import photos finished**.
Calling `process-images` in this mode only returns progress.

### Failed photos

`images.failures` lists each failed photo: `row`, `product_id`, `product_name`, `url`, `error` (e.g. "The photo
isn't public. In Google Drive, share it (or its folder) as 'Anyone with the link'."). After the user fixes the
sharing, **Retry failed photos**:

```
POST /products/imports/{import_id}/retry-images/  ->  {"requeued": 3, "images": {...}}
```

Then (no worker) run the `process-images` loop again. Or they can add photos to those products by hand.

---

## 7. Import history

`GET /products/imports/`: newest first, paginated. Each: `id`, `file_name`, `status`, `background`,
`created_by_name`, `created_count`, `skipped_count`, `error_count`, `error_code`, `error`, `created_at`,
`finished_at`, `images` (`total`, `done`, `failed`).

`GET /products/imports/{id}/`: the same plus `options`, the full `report` (as §5) and live `images` progress
(with `pending`, `finished` and `failures`). Failed imports are kept too, with their report.

---

## 8. Status codes and errors

| Status | `code` | When | What to do |
|---|---|---|---|
| 200 | | Preview | Show the preview |
| 201 | | Imported (no worker) | Show the result; start the photo loop if needed |
| 202 | | Queued (worker) | "You'll get a notification" |
| 200 | `IMPORT_NOTHING_NEW` | Every row already exists | "Nothing new to import" |
| 400 | `IMPORT_HAS_ERRORS` | Import with problems and `skip_invalid=false`; body includes the full report and `import_id` | Show the report; nothing was saved |
| 400 | `IMPORT_FILE_INVALID` | Not a CSV/.xlsx, old `.xls`, unreadable | Show `detail` |
| 400 | `IMPORT_FILE_TOO_LARGE` / `IMPORT_TOO_MANY_ROWS` | Over the size or row limit | "Split the file" |
| 400 | `IMPORT_ROW_FAILED` | A row failed while saving (rare) | Show `detail` (names the row); nothing was saved. Preview again |
| 400 | `VALIDATION_ERROR` | Empty file, bad option values | Show `errors` |
| 403 | `PERMISSION_DENIED` / `LOCATION_ACCESS_DENIED` | No `CREATE_PRODUCT`, or a branch the user can't use | |
| 404 | | Unknown import, or `location` not in this organization | |
| 429 | | Over 30 imports an hour, or 120 photo calls a minute | Wait, then retry |

---

## 9. Guarantees

- **Nothing is half imported.** An import saves every ready row or nothing. (Photos come after, one by one;
  a failed photo never removes a product.)
- **Re-uploading is safe.** Products already in the catalogue (same name or SKU) are skipped.
- **Two people importing at once** can't create duplicates: imports for one organization run one at a time.
- **Photos are fetched safely:** https only, no private or internal addresses, 5 MB cap, must really be an
  image, time limits, retries for temporary failures.
- **Privacy:** only the recognised columns are kept while an import waits for the worker (no respondent emails
  or timestamps), and they're deleted once it has run.
- Every imported product is in the audit log (`product.created`, `source: "import"`), plus one
  `product.imported` per file.

Not included yet: variants (sizes, colours).

---

## 10. Checklist

- [ ] "Import products" button on the products page, only with `CREATE_PRODUCT`.
- [ ] "Download template" link.
- [ ] File picker for `.csv` and `.xlsx`.
- [ ] Preview: summary, problems, rows table (errors first, warnings in amber), ignored columns, photo count.
- [ ] Google Drive sharing note when the file has photo links.
- [ ] Branch picker when any row has an opening quantity.
- [ ] Import button rules from §5; disable while the request runs.
- [ ] `201`: result, then the photo progress loop (§6). `202`: "you'll get a notification".
- [ ] Failed photos list with **Retry failed photos**.
- [ ] Import history page, with each import's report and a "Continue adding photos" button when photos are pending.

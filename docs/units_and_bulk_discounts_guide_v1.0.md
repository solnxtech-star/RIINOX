# Units, unit names and bulk discounts: frontend guide v1.0

For the developers building the product form, the POS (carts and checkout) and invoices.
It covers three backend changes that work together:

1. **The unit list**: one fixed list of 56 units. Users pick from it; they can't type their own.
2. **Unit display names**: a product's extra units can carry the business's own name
   ("Display tray (12 sachets)"), shown everywhere instead of the standard label.
3. **Bulk discount rules**: "buy 4 cartons, get ₦500 off", saved per unit and type, and applied
   automatically in the cart, at checkout and on invoices.

All paths below start with `/api/organizations/{org_id}` unless they begin with `/api/units/`.

---

## 1. The unit list

### 1.1 Where it comes from

`GET /api/units/` (any logged-in user). Load it once when the product form opens and build every
unit dropdown from it. **Don't hard-code units in the app**: the list can grow, and the server
refuses anything that isn't on it.

```json
[
  {
    "value": "ml",
    "label": "Millilitre",
    "kind": "volume",
    "converts_to": [
      {"unit": "cl", "label": "Centilitre", "fixed_multiplier": "10"},
      {"unit": "l", "label": "Litre", "fixed_multiplier": "1000"},
      {"unit": "carton", "label": "Carton", "fixed_multiplier": null}
    ]
  }
]
```

| Field | Meaning |
|---|---|
| `value` | What you send and store (`unit_of_measurement`, `unit_name`). Never shown to users. |
| `label` | What you show. |
| `kind` | The group, for a grouped dropdown (see 1.2). |
| `converts_to` | The units a product with THIS unit as its base may also be sold in (see 1.4). |
| `fixed_multiplier` | Set when the conversion is a fixed fact (1 l = 1000 ml). `null` = the user types it. |

### 1.2 The 56 units

| Kind (`kind`) | Units (`value`: label) |
|---|---|
| Count (`count`) | `pcs` Piece(s), `pair` Pair, `set` Set, `dozen` Dozen |
| Weight (`weight`) | `mg` Milligram, `g` Gram, `kg` Kilogram, `tonne` Tonne, `oz` Ounce, `lb` Pound |
| Volume (`volume`) | `ml` Millilitre, `cl` Centilitre, `l` Litre, `gal` Gallon, `m3` Cubic metre |
| Length (`length`) | `mm` Millimetre, `cm` Centimetre, `m` Metre, `in` Inch, `ft` Foot, `yd` Yard |
| Area (`area`) | `sqm` Square metre, `sqft` Square foot |
| Time (`time`, for services) | `hr` Hour, `day` Day, `week` Week, `month` Month, `session` Session |
| Packaging (`packaging`) | `box`, `pack`, `carton`, `case`, `crate`, `bag`, `sack`, `bottle`, `can`, `tin`, `jar`, `sachet`, `tube`, `roll`, `sheet`, `bundle`, `bale`, `tray`, `bucket`, `jerrycan`, `drum`, `keg`, `pallet`, `plate` |
| Local market (`local`) | `mudu` Mudu, `derica` Derica, `paint` Paint (bucket), `congo` Congo, `trip` Trip (truck load) |

Suggested dropdown: group by `kind`, sort A to Z inside each group (sorting is up to the app).

### 1.3 "Other" is retired

`other` is no longer in `GET /api/units/` and can't be chosen.

* New products, and products changed to a new unit, get `400` on `unit_of_measurement` if they send `other`.
* A product that **already** has `other` still loads, sells and can be edited, as long as you send the
  same value back (or leave the field out). Once changed to a real unit it can't go back.
* `other` as an extra unit (`unit_conversions[].unit_name`) is always refused.

Tip: if a product comes back with `unit_of_measurement: "other"`, show a hint asking the user to
pick the real unit.

### 1.4 Base unit and extra units

Every product has:

* **One base unit** (`unit_of_measurement`): the **smallest** unit it's sold in. Stock is counted in it.
* **Optional extra units** (`unit_conversions`): bigger units it's also sold in, each with a
  `multiplier` = how many base units one of it holds.

Example: a malt drink counted by the bottle and also sold by the carton of 12.

```json
{
  "name": "Malt 33cl",
  "customer_sale_price": "100.00",
  "unit_of_measurement": "bottle",
  "unit_conversions": [
    {"unit_name": "carton", "multiplier": "12"}
  ]
}
```

A carton then costs 12 × ₦100 = ₦1,200, unless the conversion has its own `price_override`.

Form rules (the server enforces the same and returns `400` on `unit_conversions`):

1. Pick the base unit first.
2. Offer only that unit's `converts_to` list for extra units. A product counted in millilitres can be sold
   by the litre, crate or carton, never by the kilogram.
3. When `fixed_multiplier` is set, fill it in and lock the field (1 yd = 3 ft, 1 kg = 1000 g, 1 day = 24 hr).
4. Otherwise the user types it: at least 1, at most 9,999,999.999. Smaller than 1 means the extra unit is
   smaller than the base unit; make it the base unit instead.

Packaging and local market units can hold anything (a bag of 40 mudu of rice, a crate of 24 bottles).

Fixed multipliers filled in automatically:

| Base unit | Extra unit | Multiplier |
|---|---|---|
| pcs | pair / dozen | 2 / 12 |
| mg | g / kg | 1,000 / 1,000,000 |
| g | kg / tonne | 1,000 / 1,000,000 |
| kg | tonne | 1,000 |
| oz | lb | 16 |
| ml | cl / l / m3 | 10 / 1,000 / 1,000,000 |
| cl | l / m3 | 100 / 100,000 |
| l | m3 | 1,000 |
| mm | cm / m | 10 / 1,000 |
| cm | m | 100 |
| in | ft / yd | 12 / 36 |
| ft | yd | 3 |
| hr | day / week | 24 / 168 |
| day | week | 7 |

---

## 2. Unit display names

### 2.1 What and why

Businesses have their own words for their packs: "Display tray", "Big carton", "Half bag". Rather than
letting users invent units (which would turn "Tray", "tray ", "Trays" and "Display tray" into four
different units and break stock counts, reports and imports), each **extra unit** can carry a
**display name**. The unit itself still comes from the list.

| | Stored | Shown to users |
|---|---|---|
| Unit | `tray` (from the list) | |
| Display name | `Display tray (12 sachets)` | "Display tray (12 sachets)" |

### 2.2 Saving it

Send `display_name` on the extra unit, in the same product create or edit request:

```json
{
  "name": "Glucose sachet",
  "customer_sale_price": "50.00",
  "unit_of_measurement": "sachet",
  "unit_conversions": [
    {"unit_name": "tray", "multiplier": "12", "display_name": "Display tray (12 sachets)"}
  ]
}
```

* Optional, up to 60 characters. Extra spaces are trimmed.
* It comes back on product create, edit and detail (`unit_conversions[].display_name`), so the form
  shows the same text when the product is reopened.
* Only extra units have one. The base unit shows its standard label.
* No unit IDs: `unit_name` identifies a product's extra unit (a product can't have two `tray` units).

Suggested form: unit dropdown, multiplier, then an optional "Name it" text box.

### 2.3 Showing it

These responses return `unit_display_name`. **When it isn't empty, show it instead of the unit label.**

| Where | Field |
|---|---|
| Cart line | `lines[].unit_display_name` |
| Sale line | `items[].unit_display_name` |
| Invoice line | `items[].unit_display_name` |

Sales and invoices keep a copy taken at the time of sale: renaming the unit later doesn't change old
receipts or invoices.

To sell in that unit you still send the unit's `value`: `{"product_id": "...", "unit_name": "tray"}`.

---

## 3. Bulk discount rules

### 3.1 What a rule is

"Buy `min_quantity` or more of `unit_name` and get `discount_amount` off", where `discount_type` says how
the amount comes off.

| Field | Required | Meaning |
|---|---|---|
| `unit_name` | no | The unit the quantity is counted in: the base unit or one of the product's extra units. Leave out (or `null`) for the base unit. |
| `min_quantity` | yes | Buy this many or more, in `unit_name`. At least 1. |
| `discount_type` | no | `per_unit` (default), `line_total` or `percent`. |
| `discount_amount` | yes | ₦ for `per_unit` and `line_total`; the percentage (up to 100) for `percent`. More than 0. |

### 3.2 The three types, worked through

A carton costs ₦1,200. The customer buys 4 cartons: line value ₦4,800.

| Rule | `discount_type` | Discount | Customer pays (before tax) |
|---|---|---|---|
| 4+ cartons, ₦500 off | `line_total` | ₦500, once | ₦4,300 |
| 4+ cartons, ₦100 off each | `per_unit` | 4 × ₦100 = ₦400 | ₦4,400 |
| 4+ cartons, 5% off | `percent` | 5% of ₦4,800 = ₦240 | ₦4,560 |

### 3.3 Saving rules

In the same product create or edit request as the units:

```json
{
  "unit_of_measurement": "bottle",
  "unit_conversions": [
    {"unit_name": "carton", "multiplier": "12", "display_name": "Big carton (12)"}
  ],
  "bulk_discounts": [
    {"unit_name": "carton", "min_quantity": 4, "discount_type": "line_total", "discount_amount": "500.00"},
    {"min_quantity": 24, "discount_type": "per_unit", "discount_amount": "5.00"}
  ]
}
```

The second rule has no `unit_name`, so it counts bottles (the base unit): 24 or more bottles, ₦5 off each.

* Sending `bulk_discounts` replaces all the product's rules. Leaving it out keeps them.
* Rules come back on product create, edit and detail with all four fields.
* Rules saved before this change come back as `per_unit` on the base unit, which is what they always meant.

Refused with `400` (errors under `bulk_discounts`, keyed by the rule's position, e.g. `{"bulk_discounts": [{"0": ["..."]}]}`):

| Problem | Message |
|---|---|
| A unit the product isn't sold in | This product isn't sold by 'crate'. Use its base unit or one of its other units. |
| A percentage over 100 | A percentage discount can't be more than 100. |
| 0 or less | The discount must be more than 0. |
| `min_quantity` under 1 | (standard minimum value error) |

### 3.4 When a rule applies

Automatically, in the cart, at checkout (the sale and its invoice) and on standalone invoices. The app
sends nothing extra.

| Situation | What happens |
|---|---|
| Line reaches `min_quantity` in the rule's unit | The rule applies. |
| Same goods, different unit | No. 48 bottles don't trigger a "4 cartons" rule; the rule counts cartons. |
| Several rules qualify | The one giving the **biggest** discount wins. Rules never add up. |
| Discount bigger than the line | Capped at the line value. |
| Manual line discount on the same line | The **bigger** of the manual discount and the bulk discount is used; they don't add up. |
| Whole-cart discount | Still allowed. It comes off what's left after bulk discounts. |
| Price changed by hand (`unit_price` override) | No bulk discount on that line: the typed price is already a negotiated price. |
| Same product and unit added twice | The cart merges it into one line, so the quantities count together. Invoices refuse duplicate lines. (Only the direct `POST /sales/` endpoint could receive two separate lines; each is checked on its own.) |
| Permission | None needed. A cashier without `APPLY_DISCOUNT` still gets bulk discounts. Manual discounts still need `APPLY_DISCOUNT`. |

### 3.5 Reading it back

**Cart** (`POST/GET /carts/...`), per line:

```json
{
  "unit_name": "carton",
  "unit_display_name": "Big carton (12)",
  "quantity": 4,
  "unit_price": "1200.00",
  "subtotal": "4800.00",
  "discount": "500.00",
  "bulk_discount": "500.00",
  "total": "4300.00"
}
```

* `discount` is everything off the line; `bulk_discount` is the part from rules. Show a "Bulk discount" label
  when `bulk_discount` is more than 0.
* The cart's `discount_amount` includes bulk discounts.

**Sale** (`items[]`): `discount`, `bulk_discount`, `unit_display_name`, as above, kept as at the time of sale.

**Invoice**: each line has `discount_amount`, `bulk_discount` and `unit_display_name`. The invoice has:

| Field | Meaning |
|---|---|
| `discount_amount` | All discounts: bulk + extra. |
| `bulk_discount_amount` | The automatic part. |

Checkout, the sale and its invoice always agree, because they use the same numbers.

### 3.6 Invoices: the `discount` you send is the extra only

On `POST /invoices/`, `PUT /invoices/{id}/` (edit a draft) and `void-and-correct`, the `discount` field is
the **extra** discount on top of bulk discounts. It needs `APPLY_DISCOUNT`. Bulk discounts are worked out from
the lines every time.

* Leaving `discount` out on an edit keeps only the previous extra discount; the bulk part is recalculated from
  the new lines.
* To show the current extra discount in an edit form: `discount_amount - bulk_discount_amount`.
* Don't send `discount_amount` back as `discount`: that would count the bulk discount twice.

Example: 4 cartons (₦4,800), rule ₦500 off, extra discount ₦200.

| Step | `discount_amount` | `bulk_discount_amount` |
|---|---|---|
| Create with `"discount": "200.00"` | 700.00 | 500.00 |
| Edit lines to 5 cartons, no `discount` sent | 700.00 | 500.00 |
| Edit lines to 2 cartons (below the minimum) | 200.00 | 0.00 |

---

## 4. Product import (CSV / Excel)

The Unit column accepts any unit `value` or `label` from section 1.2, and common spellings and plurals:
"pieces", "litres", "kgs", "bags", "crates", "boxes", "yards", "feet", "sq ft", "square metre", "tons",
"lbs", "paint bucket", "ctn". Empty = `pcs`. "Other" is reported as an unknown unit. Display names and bulk
rules aren't in the import file: add them on the product afterwards.

---

## 5. Checklist for the app

- [ ] Product form loads units from `GET /api/units/`; no hard-coded list; "Other" removed.
- [ ] Extra units offer only the base unit's `converts_to`; fixed multipliers filled in and locked.
- [ ] Optional "Name it" box per extra unit, sent as `display_name`.
- [ ] Bulk discount rows: unit (base or one of the extra units), minimum quantity, type, amount.
- [ ] Cart, receipt and invoice show `unit_display_name` when it isn't empty.
- [ ] Cart lines show "Bulk discount" when `bulk_discount` is more than 0.
- [ ] Invoice edit form uses `discount_amount - bulk_discount_amount` for the extra discount.

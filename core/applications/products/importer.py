"""
Product import from a spreadsheet (CSV or Excel), e.g. a Google Form's response sheet.

Two steps, same code path:
  1. Preview (`dry_run=True`): read the file, match its columns, check every row. Nothing is saved.
  2. Import (`dry_run=False`): check again, then create every ready row in ONE transaction,
     through `create_product`, so the same rules apply as adding a product by hand
     (price required, SKUs generated, no SKU for services, plan limits, permissions).

A file with problems imports nothing, unless the caller asks to leave the bad rows out
(`skip_invalid=True`). Rows whose product already exists (same name or SKU) are skipped, so
uploading the same file twice never creates duplicates.

Every real import is recorded as a ProductImport (history, report). Where it runs depends on
settings.BACKGROUND_WORKER_ENABLED, with the same code either way:
  * false: inside the request (files up to PRODUCT_IMPORT_MAX_ROWS_INLINE rows);
  * true: the request only checks the file and queues it; the Celery worker imports it
    (up to PRODUCT_IMPORT_MAX_ROWS_BACKGROUND rows) and notifies the person who started it.
Photo links in the sheet are queued as ProductImportImage rows and fetched by
products.import_images, in batches (no worker) or by the worker.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from dataclasses import dataclass
from dataclasses import field
from datetime import timedelta
from decimal import Decimal
from decimal import InvalidOperation
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models.functions import Lower
from django.utils import timezone

from core.applications.notification.audit.action import AuditAction
from core.applications.notification.audit.context import AuditContext
from core.applications.notification.audit.services import record as audit_record
from core.applications.products.models import NO_STOCK_CODE_TYPES
from core.applications.products.models import Brand
from core.applications.products.models import Category
from core.applications.products.models import Product
from core.applications.products.models import ProductImport
from core.applications.products.models import ProductImportImage
from core.applications.products.models import ProductImportStatus
from core.applications.products.services import create_product
from core.applications.products.units import RETIRED_UNITS
from core.applications.subscriptions.services.entitlements import ensure_subscription_active
from core.applications.subscriptions.services.entitlements import get_limit
from core.applications.subscriptions.services.usage import get_usage
from core.applications.users.models import Organization
from core.applications.users.services import has_org_permission
from core.helper.enums import PermissionCode
from core.helper.enums import ProductTypeChoices
from core.helper.enums import UnitOfMeasureChoices
from core.helper.enums import UsageMetric

logger = logging.getLogger(__name__)

MAX_COLUMNS = 60
MAX_IMAGES_PER_ROW = 10  # = products.services.MAX_IMAGES_PER_PRODUCT
TEMPLATE_HEADERS = [
    "Name", "Selling price", "Cost price", "Category", "Brand", "Unit", "Type",
    "Opening quantity", "Minimum stock", "SKU", "Barcode", "Description", "Image link",
]
TEMPLATE_EXAMPLES = [
    ["Peak Milk 400g", "2500", "2100", "Beverages", "Peak", "pcs", "physical", "24", "6", "", "", "Tin",
     "https://drive.google.com/open?id=REPLACE_WITH_FILE_ID"],
    ["Home delivery", "1500", "", "Services", "", "", "service", "", "", "", "", "Within 5 km", ""],
]


def background_enabled() -> bool:
    from core.helper.background import worker_enabled

    return worker_enabled()


def max_rows() -> int:
    if background_enabled():
        return settings.PRODUCT_IMPORT_MAX_ROWS_BACKGROUND
    return settings.PRODUCT_IMPORT_MAX_ROWS_INLINE


def max_file_bytes() -> int:
    return settings.PRODUCT_IMPORT_MAX_FILE_MB * 1024 * 1024

# Header spellings each field accepts, after normalising (lower case, punctuation removed).
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "name": ("name", "product name", "product", "item", "item name", "product title", "title", "name of product"),
    "price": ("selling price", "price", "sale price", "sales price", "customer sale price", "unit price",
              "retail price", "selling price ngn", "price ngn", "product price"),
    "cost": ("cost price", "cost", "purchase cost", "purchase price", "buying price", "cost price ngn"),
    "category": ("category", "product category", "categories", "product categories"),
    "brand": ("brand", "brand name", "manufacturer", "make", "product brand"),
    "unit": ("unit", "unit of measurement", "unit of measure", "uom", "measure"),
    "type": ("type", "product type", "item type"),
    "quantity": ("opening quantity", "quantity", "qty", "stock", "opening stock", "quantity in stock",
                 "stock quantity", "quantity available", "product quantity", "product qty"),
    "min_stock": ("minimum stock", "min stock", "reorder level", "minimum stock level", "low stock level",
                  "reorder point"),
    "sku": ("sku", "item code", "product code", "code", "product sku"),
    "barcode": ("barcode", "bar code", "ean", "upc"),
    "description": ("description", "details", "product description", "notes"),
    "image": ("image", "images", "image link", "image links", "image url", "image urls", "photo", "photos",
              "photo link", "photo url", "picture", "pictures", "product image", "product images",
              "product photo", "product photos", "upload product image", "upload product photo"),
}
# Google Form questions are often long ("Upload a clear photo of the product"): any otherwise
# unmatched heading containing one of these words is taken as the photo column.
IMAGE_HEADING_WORDS = {"image", "images", "photo", "photos", "picture", "pictures", "pic", "pics"}
REQUIRED_COLUMNS = ("name", "price")

_OFFERED_UNITS = [u for u in UnitOfMeasureChoices if u.value not in RETIRED_UNITS]

UNIT_ALIASES: dict[str, str] = {
    **{u.value: u.value for u in _OFFERED_UNITS},
    **{str(u.label).lower(): u.value for u in _OFFERED_UNITS},
    "paint": "paint", "paint bucket": "paint", "trip": "trip", "truck load": "trip", "truckload": "trip",
    "tons": "tonne", "ton": "tonne", "tonnes": "tonne", "mt": "tonne",
    "milligram": "mg", "milligrams": "mg", "ounce": "oz", "ounces": "oz",
    "pound": "lb", "pounds": "lb", "lbs": "lb",
    "centilitre": "cl", "centiliter": "cl", "gallons": "gal", "cubic metre": "m3", "cubic meter": "m3",
    "cbm": "m3", "millimetre": "mm", "millimeter": "mm", "centimetre": "cm", "centimeter": "cm",
    "inch": "in", "inches": "in", "foot": "ft", "feet": "ft", "yard": "yd", "yards": "yd", "yds": "yd",
    "square metre": "sqm", "square meter": "sqm", "sq m": "sqm", "m2": "sqm",
    "square foot": "sqft", "square feet": "sqft", "sq ft": "sqft", "ft2": "sqft",
    "hour": "hr", "hours": "hr", "hrs": "hr", "pairs": "pair", "sets": "set",
    "piece": "pcs", "pieces": "pcs", "pc": "pcs", "unit": "pcs", "units": "pcs", "each": "pcs", "ea": "pcs",
    "kilogram": "kg", "kilograms": "kg", "kilo": "kg", "kilos": "kg", "kgs": "kg",
    "gram": "g", "grams": "g", "gm": "g",
    "litre": "l", "litres": "l", "liter": "l", "liters": "l", "ltr": "l",
    "millilitre": "ml", "millilitres": "ml", "milliliter": "ml", "milliliters": "ml",
    "boxes": "box", "packs": "pack", "packet": "pack", "packets": "pack",
    "cartons": "carton", "ctn": "carton", "ctns": "carton", "doz": "dozen", "dozens": "dozen",
    "metre": "m", "metres": "m", "meter": "m", "meters": "m",
}


def _lookup_unit(text: str) -> str | None:
    """'Bags', 'crates', 'boxes', 'sq ft': exact alias, then without spaces, then the singular."""
    for candidate in (text, text.replace(" ", "")):
        if candidate in UNIT_ALIASES:
            return UNIT_ALIASES[candidate]
    for suffix in ("es", "s"):
        if text.endswith(suffix) and text[: -len(suffix)] in UNIT_ALIASES:
            return UNIT_ALIASES[text[: -len(suffix)]]
    return None


TYPE_ALIASES: dict[str, str] = {
    "physical": ProductTypeChoices.PHYSICAL, "product": ProductTypeChoices.PHYSICAL,
    "goods": ProductTypeChoices.PHYSICAL, "item": ProductTypeChoices.PHYSICAL,
    "service": ProductTypeChoices.SERVICE, "services": ProductTypeChoices.SERVICE,
    "digital": ProductTypeChoices.DIGITAL,
    "consumable": ProductTypeChoices.CONSUMABLE,
    "non stock": ProductTypeChoices.NON_STOCK, "nonstock": ProductTypeChoices.NON_STOCK,
}


class ImportFileError(Exception):
    """The file itself can't be read (wrong format, too big, empty). Nothing per row to report."""

    def __init__(self, message: str, code: str = "IMPORT_FILE_INVALID"):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass
class ImportOptions:
    dry_run: bool = True
    create_missing: bool = True  # create categories / brands that don't exist yet
    skip_invalid: bool = False  # import the good rows and leave the bad ones out
    location: Any = None  # Warehouse for opening quantities
    # Used for rows with no price (or a file with no price column). Each such row gets a warning,
    # so the shop can find and correct them later.
    default_price: Decimal | None = None


@dataclass
class RowResult:
    row: int  # spreadsheet row number, as the user sees it (header is row 1)
    name: str = ""
    status: str = "ready"  # ready | skipped | error | created
    errors: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)  # imported anyway (e.g. a bad photo link is left out)
    message: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    product_id: str | None = None
    sku: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"row": self.row, "name": self.name, "status": self.status}
        if self.errors:
            out["errors"] = self.errors
        if self.warnings:
            out["warnings"] = self.warnings
        if self.data.get("image_urls"):
            out["images"] = len(self.data["image_urls"])
        if self.message:
            out["message"] = self.message
        if self.product_id:
            out["product_id"] = self.product_id
            out["sku"] = self.sku
        return out


@dataclass
class ImportReport:
    dry_run: bool
    rows: list[RowResult]
    matched_columns: dict[str, str]
    ignored_columns: list[str]
    problems: list[dict[str, str]]
    new_categories: list[str]
    new_brands: list[str]
    plan_room: int | None

    @property
    def ready(self) -> list[RowResult]:
        return [r for r in self.rows if r.status in ("ready", "created")]

    @property
    def has_errors(self) -> bool:
        return bool(self.problems) or any(r.status == "error" for r in self.rows)

    def as_dict(self) -> dict[str, Any]:
        count = lambda status: sum(1 for r in self.rows if r.status == status)  # noqa: E731
        return {
            "dry_run": self.dry_run,
            "summary": {
                "rows": len(self.rows),
                "ready": count("ready"),
                "created": count("created"),
                "skipped": count("skipped"),
                "errors": count("error"),
                "new_categories": self.new_categories,
                "new_brands": self.new_brands,
                "plan_room": self.plan_room,
                "images": sum(
                    len(r.data.get("image_urls", ())) for r in self.rows if r.status in ("ready", "created")
                ),
            },
            "columns": {"matched": self.matched_columns, "ignored": self.ignored_columns},
            "problems": self.problems,
            "rows": [r.as_dict() for r in self.rows],
        }


# --------------------------------------------------------------------------- #
# Reading the file
# --------------------------------------------------------------------------- #
def _normalise(header: Any) -> str:
    text = str(header or "").lower().replace("_", " ").replace("-", " ")
    text = re.sub(r"\(.*?\)", " ", text)  # "Price (NGN)" -> "price"
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # Excel stores 1500 as 1500.0
    return str(value).strip()


def read_rows(upload) -> list[list[str]]:
    """Header row first. Accepts .csv (comma, semicolon or tab) and .xlsx; first sheet only."""
    name = (getattr(upload, "name", "") or "").lower()
    limit_bytes, limit_rows = max_file_bytes(), max_rows()
    too_large = f"The file is larger than {limit_bytes // (1024 * 1024)} MB. Split it into smaller files."
    size = getattr(upload, "size", None)
    if size is not None and size > limit_bytes:
        raise ImportFileError(too_large, "IMPORT_FILE_TOO_LARGE")
    upload.seek(0)
    raw = upload.read(limit_bytes + 1)
    if len(raw) > limit_bytes:
        raise ImportFileError(too_large, "IMPORT_FILE_TOO_LARGE")
    if not raw:
        raise ImportFileError("The file is empty.")

    if name.endswith(".xls") or raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ImportFileError("Old Excel files (.xls) aren't supported. Save it as .xlsx or CSV.")
    if name.endswith(".xlsx") or raw[:2] == b"PK":
        rows = _read_xlsx(raw, limit_rows)
    else:
        rows = _read_csv(raw)

    rows = [row for row in rows if any(cell for cell in row)]  # drop blank lines
    if not rows:
        raise ImportFileError("The file has no rows.")
    if len(rows[0]) > MAX_COLUMNS:
        raise ImportFileError(f"The file has more than {MAX_COLUMNS} columns.")
    if len(rows) - 1 > limit_rows:
        raise ImportFileError(
            f"The file has {len(rows) - 1} products; the limit is {limit_rows} per file. Split it into smaller files.",
            "IMPORT_TOO_MANY_ROWS",
        )
    return rows


def _read_csv(raw: bytes) -> list[list[str]]:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - cp1252 decodes almost anything
        raise ImportFileError("The file isn't readable text. Save it as CSV (UTF-8) or .xlsx.")
    if "\x00" in text:
        raise ImportFileError("The file isn't a CSV or .xlsx file.")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), dialect)]


def _read_xlsx(raw: bytes, limit_rows: int) -> list[list[str]]:
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - any parse failure is "not a valid workbook"
        raise ImportFileError("The Excel file couldn't be read. Save it again as .xlsx or CSV.") from exc
    try:
        sheet = workbook.worksheets[0]
        rows = []
        for values in sheet.iter_rows(values_only=True, max_col=MAX_COLUMNS + 1):
            cells = [_cell_text(v) for v in values]
            while cells and not cells[-1]:  # read_only pads rows to max_col
                cells.pop()
            rows.append(cells)
            if len(rows) > limit_rows + 50:  # stop early; blank trailing rows are dropped later
                break
        return rows
    finally:
        workbook.close()


def match_columns(header: list[str]) -> tuple[dict[int, str], dict[str, str], list[str]]:
    """Column index -> field. Also {original header: field} and the ignored headers."""
    lookup = {alias: fld for fld, aliases in COLUMN_ALIASES.items() for alias in aliases}
    by_index: dict[int, str] = {}
    matched: dict[str, str] = {}
    ignored: list[str] = []
    for index, original in enumerate(header):
        normalised = _normalise(original)
        fld = lookup.get(normalised)
        if fld is None and IMAGE_HEADING_WORDS & set(normalised.split()):
            fld = "image"
        if fld and fld not in by_index.values():
            by_index[index] = fld
            matched[original] = fld
        elif str(original).strip():
            ignored.append(str(original).strip())
    return by_index, matched, ignored


# --------------------------------------------------------------------------- #
# Checking rows
# --------------------------------------------------------------------------- #
def _money(text: str) -> Decimal:
    cleaned = re.sub(r"(?i)^(ngn|n|₦)\s*", "", text.strip())
    cleaned = cleaned.replace(",", "").replace(" ", "").replace("₦", "")
    value = Decimal(cleaned)
    if not value.is_finite():
        raise InvalidOperation
    return value.quantize(Decimal("0.01"))


def _whole_number(text: str) -> int:
    value = Decimal(text.replace(",", "").strip())
    if value != value.to_integral_value() or value < 0:
        raise InvalidOperation
    return int(value)


def _check_row(
    number: int, cells: dict[str, str], *, can_set_costs: bool, default_price: Decimal | None = None
) -> RowResult:
    result = RowResult(row=number, name=cells.get("name", "")[:255])
    errors = result.errors
    data = result.data

    name = cells.get("name", "").strip()
    if not name:
        errors["name"] = "Add a product name."
    elif len(name) > 255:
        errors["name"] = "Keep the name under 255 characters."
    data["name"] = name

    price_text = cells.get("price", "")
    if not price_text and default_price is not None:
        data["customer_sale_price"] = default_price
        result.warnings.append(f"No price: set to the default {default_price}. Update it before selling.")
    elif not price_text:
        errors["price"] = "Set a selling price."
    else:
        try:
            price = _money(price_text)
            if price < Decimal("0.01"):
                errors["price"] = "The selling price must be more than 0."
            data["customer_sale_price"] = price
        except (InvalidOperation, ValueError):
            errors["price"] = f"'{price_text}' isn't a price. Use numbers like 2500 or 2,500.00."

    cost_text = cells.get("cost", "")
    if cost_text:
        if not can_set_costs:
            errors["cost"] = "You don't have permission to set cost prices. Leave this column empty."
        else:
            try:
                cost = _money(cost_text)
                if cost < 0:
                    raise InvalidOperation
                data["purchase_cost"] = cost
            except (InvalidOperation, ValueError):
                errors["cost"] = f"'{cost_text}' isn't a cost price."

    type_text = _normalise(cells.get("type", ""))
    product_type = ProductTypeChoices.PHYSICAL
    if type_text:
        if type_text == "bundle":
            errors["type"] = "Create bundles in the app, not by import."
        elif type_text in TYPE_ALIASES:
            product_type = TYPE_ALIASES[type_text]
        else:
            errors["type"] = f"Unknown type '{cells['type']}'. Use physical, service, digital, consumable or non-stock."
    data["product_type"] = product_type

    unit_text = _normalise(cells.get("unit", ""))
    if unit_text:
        unit = _lookup_unit(unit_text)
        if unit:
            data["unit_of_measurement"] = unit
        else:
            allowed = ", ".join(u.value for u in _OFFERED_UNITS)
            errors["unit"] = f"Unknown unit '{cells['unit']}'. Use one of: {allowed}."

    no_codes = product_type in NO_STOCK_CODE_TYPES
    label = ProductTypeChoices(product_type).label.lower()
    for key, limit in (("sku", 100), ("barcode", 100)):
        value = cells.get(key, "").strip()
        if not value:
            continue
        if no_codes:
            errors[key] = f"A {label} item has no {key.upper() if key == 'sku' else key}. Leave it empty."
        elif len(value) > limit:
            errors[key] = f"Keep the {key} under {limit} characters."
        else:
            data[key] = value

    for key, target in (("quantity", "quantity_in_stock"), ("min_stock", "minimum_stock_level")):
        text = cells.get(key, "")
        if not text:
            continue
        try:
            number_value = _whole_number(text)
        except (InvalidOperation, ValueError):
            errors[key] = f"'{text}' isn't a whole number."
            continue
        if number_value and no_codes:
            errors[key] = f"A {label} item has no stock. Leave this empty."
            continue
        data[target] = number_value

    for key, limit in (("category", 150), ("brand", 150)):
        value = re.sub(r"\s+", " ", cells.get(key, "")).strip()
        if len(value) > limit:
            errors[key] = f"Keep the {key} under {limit} characters."
        elif value:
            data[key] = value

    if cells.get("description"):
        data["description"] = cells["description"]

    if cells.get("image"):
        from core.applications.products.import_images import ImageFetchError
        from core.applications.products.import_images import normalise_link
        from core.applications.products.import_images import split_links

        urls: list[str] = []
        for position, link in enumerate(split_links(cells["image"]), start=1):
            try:
                url = normalise_link(link)
            except ImageFetchError as exc:
                result.warnings.append(f"Photo {position} left out: {exc.message}")
                continue
            if url not in urls:
                urls.append(url)
        if len(urls) > MAX_IMAGES_PER_ROW:
            result.warnings.append(f"Only the first {MAX_IMAGES_PER_ROW} photos are added.")
            urls = urls[:MAX_IMAGES_PER_ROW]
        if urls:
            data["image_urls"] = urls

    if errors:
        result.status = "error"
    return result


def _existing_lookups(organization: Organization) -> tuple[set[str], set[str], dict[str, Category], dict[str, Brand]]:
    products = Product.objects.filter(organization=organization)
    names = set(products.annotate(n=Lower("name")).values_list("n", flat=True))
    skus = {s for s in products.exclude(sku__isnull=True).annotate(s=Lower("sku")).values_list("s", flat=True) if s}
    categories = {c.name.lower(): c for c in Category.objects.filter(organization=organization)}
    brands = {b.name.lower(): b for b in Brand.objects.filter(organization=organization)}
    return names, skus, categories, brands


def build_report(organization: Organization, user: Any, rows: list[list[str]], options: ImportOptions) -> ImportReport:
    header, body = rows[0], rows[1:]
    by_index, matched, ignored = match_columns(header)
    problems: list[dict[str, str]] = []

    required = [f for f in REQUIRED_COLUMNS if not (f == "price" and options.default_price is not None)]
    missing = [fld for fld in required if fld not in by_index.values()]
    if missing:
        wanted = {"name": "Name", "price": "Selling price"}
        problems.append({
            "code": "IMPORT_MISSING_COLUMNS",
            "detail": "The file needs these columns: " + ", ".join(wanted[m] for m in missing)
            + ". Rename your column headings to match the template.",
        })
        return ImportReport(options.dry_run, [], matched, ignored, problems, [], [], None)

    can_set_costs = has_org_permission(user, organization, PermissionCode.EDIT_PRODUCT_COSTS)
    names, skus, categories, brands = _existing_lookups(organization)
    seen_names: dict[str, int] = {}
    seen_skus: dict[str, int] = {}
    new_categories: dict[str, str] = {}
    new_brands: dict[str, str] = {}
    results: list[RowResult] = []

    for offset, raw in enumerate(body):
        number = offset + 2  # the header is row 1
        cells = {fld: (raw[i].strip() if i < len(raw) else "") for i, fld in by_index.items()}
        result = _check_row(number, cells, can_set_costs=can_set_costs, default_price=options.default_price)
        data = result.data
        key = data.get("name", "").lower()
        sku_key = (data.get("sku") or "").lower()

        # Duplicates: a row WITH a code (SKU) is identified by its code, so two products may share
        # a name ("Lunch box" 91-15 and 91-34 are different items); a row without a code is
        # identified by its name.
        if result.status != "error":
            if sku_key:
                if sku_key in skus:
                    result.status = "skipped"
                    result.message = "Already in your products (same code); left unchanged."
                elif sku_key in seen_skus:
                    result.status = "error"
                    result.errors["sku"] = f"Same code as row {seen_skus[sku_key]}."
                elif key in names or key in seen_names:
                    # Same name as another product but a different code: keep both, and add the
                    # code to this one's name so they can be told apart at the till.
                    renamed = f"{data['name']} ({data['sku']})"[:255]
                    data["name"] = result.name = renamed
                    key = renamed.lower()
                    result.warnings.append(f"Same name as another product: named \"{renamed}\" to tell them apart.")
            elif key in names:
                result.status = "skipped"
                result.message = "Already in your products (same name); left unchanged."
            elif key in seen_names:
                result.status = "error"
                result.errors["name"] = f"Same name as row {seen_names[key]}."

        if result.status == "ready":
            for kind, known, new, label in (
                ("category", categories, new_categories, "category"),
                ("brand", brands, new_brands, "brand"),
            ):
                value = data.get(kind)
                if not value or value.lower() in known:
                    continue
                if options.create_missing:
                    new.setdefault(value.lower(), value)
                else:
                    result.status = "error"
                    result.errors[kind] = f"There's no {label} called '{value}'. Create it first, or allow new ones."
            if data.get("quantity_in_stock") and options.location is None:
                result.status = "error"
                result.errors["quantity"] = "Choose the branch where this opening stock is."

        if result.status != "error":
            seen_names.setdefault(key, number)
            if sku_key:
                seen_skus.setdefault(sku_key, number)
        results.append(result)

    if not body:
        problems.append({"code": "IMPORT_NO_ROWS", "detail": "The file has column headings but no products."})

    limit = get_limit(organization, UsageMetric.PRODUCTS)
    plan_room = None if limit is None else max(limit - get_usage(organization, UsageMetric.PRODUCTS), 0)
    ready_count = sum(1 for r in results if r.status == "ready")
    if plan_room is not None and ready_count > plan_room:
        problems.append({
            "code": "PLAN_LIMIT_REACHED",
            "detail": f"Your plan has room for {plan_room} more products, and this file adds {ready_count}. "
            "Upgrade your plan or import fewer rows.",
        })

    # Only name new categories/brands that a row that will actually be imported uses.
    used = {r.data.get("category", "").lower() for r in results if r.status == "ready"}
    used_brands = {r.data.get("brand", "").lower() for r in results if r.status == "ready"}
    return ImportReport(
        dry_run=options.dry_run,
        rows=results,
        matched_columns=matched,
        ignored_columns=ignored,
        problems=problems,
        new_categories=sorted(v for k, v in new_categories.items() if k in used),
        new_brands=sorted(v for k, v in new_brands.items() if k in used_brands),
        plan_room=plan_room,
    )


# --------------------------------------------------------------------------- #
# Importing
# --------------------------------------------------------------------------- #
def preview(organization: Organization, user: Any, upload, options: ImportOptions) -> ImportReport:
    """Check a file and report, row by row. Saves nothing."""
    ensure_subscription_active(organization)
    return build_report(organization, user, read_rows(upload), options)


def start_import(
    organization: Organization, user: Any, upload, options: ImportOptions, *, context: AuditContext | None = None
) -> tuple[ProductImport, ImportReport | None]:
    """
    A real import, recorded as a ProductImport.

    No worker: imported now; returns (job, report). The job is `completed`, or `failed` with the
    report or error (nothing imported). Raises ImportFileError for an unreadable file.

    Worker: the file is checked now (so obvious problems come back at once, and nothing is
    queued for them), then the recognised columns are stored on the job and the worker is
    asked to import it after this transaction commits. Returns (job, None) when queued.
    """
    ensure_subscription_active(organization)
    rows = read_rows(upload)
    file_name = (getattr(upload, "name", "") or "")[:255]
    job = ProductImport.objects.create(
        organization=organization,
        created_by=user,
        file_name=file_name,
        background=background_enabled(),
        options={
            "create_missing": options.create_missing,
            "skip_invalid": options.skip_invalid,
            "location_id": str(options.location.pk) if options.location is not None else None,
            "default_price": str(options.default_price) if options.default_price is not None else None,
        },
        audit_context=_context_dict(context),
    )

    if not job.background:
        return job, _run(job, user, rows, options, context=context)

    report = build_report(organization, user, rows, options)
    if _blocked(report, options):
        _record_outcome(job, report, failed=True)
        return job, report
    job.rows = _compact(rows)
    job.options["ignored_columns"] = report.ignored_columns  # not stored in `rows`
    job.save(update_fields=["rows", "options", "updated_at"])
    from core.applications.products.tasks import run_product_import
    from core.helper.background import run_in_background

    run_in_background(run_product_import, str(job.pk))
    return job, None


def run_job(job_id: str) -> None:
    """The worker's side of a queued import. Safe to deliver twice: only one run claims the job."""
    stale = timezone.now() - timedelta(minutes=30)
    claimed = ProductImport.objects.filter(pk=job_id, rows__isnull=False).filter(
        status=ProductImportStatus.QUEUED
    ).update(status=ProductImportStatus.RUNNING, started_at=timezone.now())
    if not claimed:
        # A run that died half-way (worker killed) may be picked up again; re-running is safe
        # because products already imported are skipped.
        claimed = ProductImport.objects.filter(
            pk=job_id, rows__isnull=False, status=ProductImportStatus.RUNNING, started_at__lt=stale
        ).update(started_at=timezone.now())
    if not claimed:
        return

    job = ProductImport.objects.select_related("organization", "created_by").get(pk=job_id)
    options = ImportOptions(
        dry_run=False,
        create_missing=job.options.get("create_missing", True),
        skip_invalid=job.options.get("skip_invalid", False),
        default_price=Decimal(job.options["default_price"]) if job.options.get("default_price") else None,
    )
    location_id = job.options.get("location_id")
    if location_id:
        from core.applications.warehouse.models import Warehouse

        options.location = Warehouse.objects.filter(pk=location_id, organization=job.organization).first()
    context = AuditContext(**job.audit_context) if job.audit_context else None
    try:
        report = _run(job, job.created_by, job.rows, options, context=context)
    except ImportFileError:
        report = None  # _run recorded the failure on the job
    except Exception:  # noqa: BLE001 - recorded on the job, so the user sees it failed
        logger.exception("product_import.failed job=%s", job_id)
        report = None
        ProductImport.objects.filter(pk=job_id).update(
            status=ProductImportStatus.FAILED, error_code="IMPORT_FAILED",
            error="The import failed unexpectedly. Nothing was imported; please try again.",
            finished_at=timezone.now(),
        )
    # The data is in the products now (or the import failed): keep only the report.
    ProductImport.objects.filter(pk=job_id).update(rows=None)
    job.refresh_from_db()

    from core.applications.notification import triggers

    triggers.import_finished(job)
    if report is not None and job.status == ProductImportStatus.COMPLETED:
        _queue_images_for_worker(job)


def _run(
    job: ProductImport, user: Any, rows: list[list[str]], options: ImportOptions, *, context: AuditContext | None
) -> ImportReport:
    """Import now and record the outcome on the job. Re-raises ImportFileError (job marked failed)."""
    if job.started_at is None:
        job.started_at = timezone.now()
        job.status = ProductImportStatus.RUNNING
        job.save(update_fields=["started_at", "status", "updated_at"])
    try:
        report = import_rows(job.organization, user, rows, options, context=context, job=job)
    except ImportFileError as exc:
        job.status = ProductImportStatus.FAILED
        job.error_code, job.error = exc.code, exc.message
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "error_code", "error", "finished_at", "updated_at"])
        raise
    _record_outcome(job, report, failed=not any(r.status == "created" for r in report.rows) and report.has_errors)
    return report


def _blocked(report: ImportReport, options: ImportOptions) -> bool:
    return bool(report.problems) or (report.has_errors and not options.skip_invalid)


def _record_outcome(job: ProductImport, report: ImportReport, *, failed: bool) -> None:
    report.ignored_columns = report.ignored_columns or job.options.get("ignored_columns", [])
    summary = report.as_dict()["summary"]
    job.report = report.as_dict()
    job.created_count = summary["created"]
    job.skipped_count = summary["skipped"]
    job.error_count = summary["errors"]
    job.status = ProductImportStatus.FAILED if failed else ProductImportStatus.COMPLETED
    if failed and not job.error_code:
        job.error_code = "IMPORT_HAS_ERRORS"
        job.error = "Nothing was imported. Fix the problems listed, or leave the bad rows out."
    job.finished_at = timezone.now()
    if not ProductImportImage.objects.filter(job=job).exists():
        job.images_finished_at = job.finished_at
    job.save(update_fields=[
        "report", "created_count", "skipped_count", "error_count", "status", "error_code", "error",
        "finished_at", "images_finished_at", "updated_at",
    ])


def _queue_images_for_worker(job: ProductImport) -> None:
    if not ProductImportImage.objects.filter(job=job).exists():
        return
    from core.applications.products.tasks import process_import_images
    from core.helper.background import run_in_background

    run_in_background(process_import_images, str(job.pk))


def _compact(rows: list[list[str]]) -> list[list[str]]:
    """Keep only the recognised columns (no respondent emails or timestamps stored)."""
    by_index, _matched, _ignored = match_columns(rows[0])
    keep = sorted(by_index)
    return [[row[i] if i < len(row) else "" for i in keep] for row in rows]


def _context_dict(context: AuditContext | None) -> dict[str, Any]:
    if context is None:
        return {}
    return {"ip_address": context.ip_address, "user_agent": context.user_agent, "request_id": context.request_id}


def import_rows(
    organization: Organization,
    user: Any,
    rows: list[list[str]],
    options: ImportOptions,
    *,
    context: AuditContext | None = None,
    job: ProductImport | None = None,
) -> ImportReport:
    """
    Check the rows again and create every ready one in ONE transaction. The organization row
    is locked, so two imports of the same file can't both create the products. Photo links
    become ProductImportImage rows on `job`.
    """
    with transaction.atomic():
        # no_key: imports still run one at a time per organization, but new sales, audit rows etc.
        # that reference the organization (a foreign-key check) are not blocked meanwhile.
        Organization.objects.select_for_update(no_key=True).filter(pk=organization.pk).first()
        report = build_report(organization, user, rows, options)
        report.dry_run = False
        if _blocked(report, options) or not any(r.status == "ready" for r in report.rows):
            return report

        categories = {c.name.lower(): c for c in Category.objects.filter(organization=organization)}
        brands = {b.name.lower(): b for b in Brand.objects.filter(organization=organization)}
        for name in report.new_categories:
            categories[name.lower()] = Category.objects.create(organization=organization, name=name)
        for name in report.new_brands:
            brands[name.lower()] = Brand.objects.create(organization=organization, name=name)

        photos: list[ProductImportImage] = []
        for result in report.rows:
            if result.status != "ready":
                continue
            fields = dict(result.data)
            category = fields.pop("category", None)
            brand = fields.pop("brand", None)
            quantity = fields.pop("quantity_in_stock", 0)
            image_urls = fields.pop("image_urls", [])
            try:
                product = create_product(
                    organization=organization,
                    created_by=user,
                    category=categories.get(category.lower()) if category else None,
                    brand=brands.get(brand.lower()) if brand else None,
                    quantity_in_stock=quantity,
                    warehouse=options.location if quantity else None,
                    **fields,
                )
            except DjangoValidationError as exc:
                # A rule the preview couldn't see (e.g. a clash created a moment ago). Raising
                # rolls the whole import back, so nothing is half imported.
                detail = "; ".join(
                    f"{key}: {' '.join(str(m) for m in msgs)}" for key, msgs in exc.message_dict.items()
                ) if hasattr(exc, "error_dict") else " ".join(str(m) for m in exc.messages)
                raise ImportFileError(
                    f"Row {result.row} ({result.name}) couldn't be saved: {detail}. Nothing was imported.",
                    "IMPORT_ROW_FAILED",
                ) from exc
            audit_record(
                action=AuditAction.PRODUCT_CREATED,
                organization=organization,
                actor=user,
                resource=product,
                metadata={"sku": product.sku, "source": "import", "row": result.row},
                context=context,
            )
            result.status = "created"
            result.product_id = str(product.pk)
            result.sku = product.sku
            if job is not None:
                photos += [
                    ProductImportImage(job=job, product=product, row=result.row, position=position, url=url)
                    for position, url in enumerate(image_urls)
                ]

        if photos:
            ProductImportImage.objects.bulk_create(photos)
        audit_record(
            action=AuditAction.PRODUCTS_IMPORTED,
            organization=organization,
            actor=user,
            resource=job,
            metadata={
                "file": job.file_name if job else "",
                "created": sum(1 for r in report.rows if r.status == "created"),
                "skipped": sum(1 for r in report.rows if r.status == "skipped"),
                "left_out": sum(1 for r in report.rows if r.status == "error"),
                "photos_queued": len(photos),
                "new_categories": report.new_categories,
                "new_brands": report.new_brands,
            },
            context=context,
        )
        return report


def template_csv() -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(TEMPLATE_HEADERS)
    writer.writerows(TEMPLATE_EXAMPLES)
    return buffer.getvalue()

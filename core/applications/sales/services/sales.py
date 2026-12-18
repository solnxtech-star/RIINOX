from __future__ import annotations

import logging
import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final

from django.db import IntegrityError
from django.db import transaction
from django.utils import timezone

from core.applications.inventory.services import (
    process_sale_inventory_and_ledger,
    reverse_sale_inventory_and_ledger,
)
from core.applications.notification import triggers as notification_triggers
from core.applications.invoice.services.invoices import (
    customer_snapshot,
    issue_invoice_for_sale,
    load_active_customer,
)
from core.applications.business.services import check_discount, check_payment_methods
from core.applications.payment.services import (
    Tender,
    parse_payment,
    parse_split_payment,
    payment_status,
    record_invoice_payment,
)
from core.applications.payment.services.payments import PaymentParseResult
from core.applications.products.bulk_discounts import ZERO
from core.applications.products.bulk_discounts import best_bulk_discount
from core.applications.products.services import get_unit_multiplier
from core.applications.products.services import unit_display_name
from core.applications.sales.models import Sale, SaleItem
from core.applications.sales.services.audit import (
    record_sale_audit_event,
    record_sale_cancellation_audit_event,
)
from core.applications.sales.services.exceptions import (
    SaleCancellationError,
    SaleValidationError,
)
from core.applications.subscriptions.services.entitlements import (
    ensure_subscription_active,
)
from core.helper.enums import (
    SaleReturnStatusChoices,
    SaleFulfillmentStatusChoices,
)
from core.applications.products.tax import TaxPolicy
from core.applications.products.tax import calculate as calculate_tax
from core.helper.money import (
    CENT,
    MAX_MONEY,
    allocate_amount,
    quantize_money,
)
from core.helper.utils import generate_reference

logger = logging.getLogger(__name__)


def _money(value: Any, *, field: str = "amount") -> Decimal:
    """Safely parse and quantize a money value to whole cents."""
    try:
        return quantize_money(value, field=field)
    except ValueError as exc:
        raise SaleValidationError(f"Invalid {field}.", detail={field: str(value)}) from exc


_reference = generate_reference


def _unit_multiplier(product: Any, unit_name: str) -> Decimal:
    """
    How many base units one `unit_name` is. Queries the products service layer;
    raises SaleValidationError if unit conversion is missing.
    """
    try:
        return get_unit_multiplier(product, unit_name)
    except ValueError as exc:
        msg = "This product has no conversion for the selected unit."
        raise SaleValidationError(
            msg,
            detail={"product_id": str(getattr(product, "pk", product)), "unit_name": unit_name},
        ) from exc


def catalog_unit_price(product: Any, unit_name: str, multiplier: Decimal) -> Decimal | None:
    """
    The catalog price of ONE `unit_name` of the product, the same rule invoices use:
    the base price for the base unit; for another unit its `price_override`, else
    base price x multiplier (a carton of 12 costs 12 pieces unless priced itself).
    """
    base = product.customer_sale_price
    if unit_name == product.unit_of_measurement:
        return base
    if "unit_conversions" in getattr(product, "_prefetched_objects_cache", {}):
        conversion = next((c for c in product.unit_conversions.all() if c.unit_name == unit_name), None)
    else:
        conversion = product.unit_conversions.filter(unit_name=unit_name).first()
    if conversion is not None:
        conversion.product = product  # no extra query; same instance the line is priced from
        return conversion.effective_price  # the one pricing rule for converted units
    if base is None:
        return None
    return (Decimal(str(base)) * multiplier).quantize(CENT, rounding=ROUND_HALF_UP)


def _build_lines(
    organization: Any,
    items_data: list[dict[str, Any]],
    header_discount: Any,
    header_tax: Any,
) -> tuple[list[dict[str, Any]], dict[str, Decimal], int]:
    """
    Turn request lines into validated SaleItem dictionaries and calculate totals.
    Backend calculates subtotal, discounts, taxes, and total per PRD §39.

    Tax comes only from the shared calculator (products.tax): the products' tax
    configuration and the organization's tax settings. Tax supplied by the caller
    (`header_tax`, or `tax` / `tax_rate` on a line) is refused, never trusted.
    """
    if not items_data:
        msg = "A sale needs at least one line."
        raise SaleValidationError(msg, detail={"items": []})
    supplied_tax = _money(header_tax or 0, field="tax") != 0 or any(
        _money(raw.get("tax") or 0, field="tax") != 0 or _money(raw.get("tax_rate") or 0, field="tax rate") != 0
        for raw in items_data
    )
    if supplied_tax:
        msg = "Tax is calculated from the product and organization tax settings; it can't be supplied."
        raise SaleValidationError(msg, detail={"tax": "calculated_by_server"})

    lines: list[dict[str, Any]] = []
    overrides = 0
    for raw in items_data:
        product = raw["product"]
        variant = raw.get("variant")
        if product.organization_id != organization.pk:
            msg = "A product belongs to another organization."
            raise SaleValidationError(msg, detail={"product_id": str(product.pk)})
        if variant is not None and variant.product_id != product.pk:
            msg = "The variant does not belong to the product."
            raise SaleValidationError(msg, detail={"variant_id": str(variant.pk)})

        quantity = raw["quantity"]
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            msg = "Quantity must be a whole number of at least 1."
            raise SaleValidationError(
                msg, detail={"product_id": str(product.pk), "quantity": str(quantity)}
            )

        unit_name = raw.get("unit_name") or product.unit_of_measurement
        unit_multiplier = _unit_multiplier(product, unit_name)
        catalog_price = catalog_unit_price(product, unit_name, unit_multiplier)
        price_given = raw.get("unit_price")
        unit_price = _money(
            catalog_price if price_given is None else price_given,
            field="unit price",
        )
        if unit_price < 0:
            msg = "A unit price cannot be negative."
            raise SaleValidationError(msg, detail={"product_id": str(product.pk)})
        price_overridden = catalog_price is not None and unit_price != _money(catalog_price)
        if price_overridden:
            overrides += 1

        # Bulk discount rules apply automatically at the catalog price. A price the
        # cashier set by hand is already a negotiated price, so no rule stacks on it.
        bulk = ZERO if price_overridden else best_bulk_discount(product, unit_name, quantity, unit_price)
        manual = _money(raw.get("discount") or 0, field="discount")

        lines.append(
            {
                "product": product,
                "variant": variant,
                "product_name": raw.get("product_name") or product.name,
                "product_sku": getattr(product, "sku", None),
                "quantity": quantity,
                "unit_name": unit_name,
                "unit_multiplier": unit_multiplier,
                "unit_display_name": unit_display_name(product, unit_name),
                "unit_price": unit_price,
                # The bigger of a manual line discount and the bulk rule wins; they never stack.
                "discount": max(manual, bulk),
                "bulk_discount": bulk if bulk >= manual and bulk > 0 else ZERO,
                "_manual_discount": manual,
            }
        )

    gross = [line["unit_price"] * line["quantity"] for line in lines]
    discount = _money(header_discount or 0, field="discount")
    if discount < 0:
        msg = "The discount cannot be negative."
        raise SaleValidationError(msg, detail={"discount": str(discount)})

    if discount:
        # A typed line discount that lost to the bulk rule isn't applied, so it doesn't block one.
        if any(line["_manual_discount"] and not line["bulk_discount"] for line in lines):
            msg = "Give the discount on the sale or on its lines, not both."
            raise SaleValidationError(msg, detail={"discount": str(discount)})
        # A sale-wide discount comes off what is left after bulk discounts.
        remaining = [g - line["discount"] for line, g in zip(lines, gross, strict=True)]
        if discount > sum(remaining, Decimal(0)):
            msg = "The discount cannot exceed the subtotal."
            raise SaleValidationError(msg, detail={"discount": str(discount)})
        for line, share in zip(lines, allocate_amount(discount, remaining), strict=True):
            line["discount"] = line["discount"] + share
    for line in lines:
        del line["_manual_discount"]

    for line, line_gross in zip(lines, gross, strict=True):
        if line["discount"] > line_gross:
            msg = "A line discount cannot exceed the line value."
            raise SaleValidationError(msg, detail={"product_id": str(line["product"].pk)})

    # Tax per line on the amount after discounts (products.tax). With tax-inclusive
    # pricing the tax is already inside the prices, so it doesn't raise the total.
    taxable = [g - line["discount"] for line, g in zip(lines, gross, strict=True)]
    try:
        taxed = calculate_tax(
            [(line["product"], base) for line, base in zip(lines, taxable, strict=True)],
            TaxPolicy.for_organization(organization),
        )
    except ValueError as exc:
        raise SaleValidationError(str(exc), detail={"tax": "invalid_rate"}) from exc
    for line, line_tax in zip(lines, taxed.lines, strict=True):
        line["tax"] = line_tax.tax
        line["tax_rate"] = line_tax.rate

    subtotal = sum(gross, Decimal(0))
    total_discount = sum((line["discount"] for line in lines), Decimal(0))
    total_tax = taxed.tax
    total = taxed.total
    if subtotal > MAX_MONEY or total > MAX_MONEY:
        msg = "The sale total is too large."
        raise SaleValidationError(msg, detail={"subtotal": str(subtotal), "total": str(total)})

    totals = {
        "subtotal": subtotal,
        "discount_amount": total_discount,
        "tax_amount": total_tax,
        "prices_include_tax": taxed.prices_include_tax,
        "total": total,
    }
    return lines, totals, overrides


SALE_ID_ATTEMPTS = 5


def _new_sale_id() -> str:
    return f"SALE-{uuid.uuid4().hex[:8].upper()}"


def _create_sale_row(data: dict, totals: dict, *, generated_id: bool) -> Sale:
    """
    Insert the sale. Sale ids are unique across the platform and only 8 random characters, so at
    scale two can clash: a generated id is then replaced and the insert retried (in a savepoint,
    so the surrounding transaction survives). A caller-supplied id that clashes is a real error.
    """
    for attempt in range(SALE_ID_ATTEMPTS):
        try:
            with transaction.atomic():
                return Sale.objects.create(**data, **totals)
        except IntegrityError:
            if not generated_id or attempt == SALE_ID_ATTEMPTS - 1:
                raise
            data["sale_id"] = _new_sale_id()
    raise AssertionError("unreachable")

@transaction.atomic
def create_sale(data: dict[str, Any], *, actor: Any = None) -> Sale:
    """
    Create a sale and execute its full lifecycle atomically (PRD §21, §42).

    Coordinates:
    - Entitlement / active subscription verification
    - Pessimistic locking on Customer row to prevent race conditions
    - Location organization verification
    - Backend pricing and apportionment enforcement
    - Payment parsing (tendered cash / card)
    - Inventory deduction via FIFO
    - Synchronous invoice creation
    - Upfront payment recording
    - Centralized audit event logging
    """
    data = dict(data)
    organization = data.get("organization")
    if organization is None:
        msg = "A sale needs an organization."
        raise SaleValidationError(msg, detail={})
    ensure_subscription_active(organization)

    actor = actor or data.get("sales_rep")
    if actor is None:
        msg = "A sale must be attributed to a user."
        raise SaleValidationError(msg, detail={})
    data["sales_rep"] = data.get("sales_rep") or actor

    items_data = list(data.pop("items", []))
    payment_data = data.pop("payment", None)
    split_data = data.pop("payments", None) or None
    if payment_data and split_data:
        msg = "Send either `payment` (one method) or `payments` (several methods), not both."
        raise SaleValidationError(msg, detail={"payments": "conflicts with payment"})
    credit_approval_id = data.pop("credit_approval_id", None)
    discount_approval_id = data.pop("discount_approval_id", None)

    # No customer = an anonymous counter sale to the organization's Walk-in Customer.
    if data.get("customer") is None:
        from core.applications.customers.walk_in import get_walk_in_customer

        data["customer"] = get_walk_in_customer(organization)
    # Lock customer row first to prevent balance/credit race conditions
    customer = load_active_customer(organization, data["customer"].pk, lock=True)
    data["customer"] = customer

    location = data.get("location")
    warehouse = data.get("warehouse")

    if location is not None:
        if location.warehouse.organization_id != organization.pk:
            msg = "The location belongs to another organization."
            raise SaleValidationError(msg, detail={"location_id": str(location.pk)})
        warehouse = location.warehouse
    elif warehouse is not None:
        if warehouse.organization_id != organization.pk:
            msg = "The warehouse belongs to another organization."
            raise SaleValidationError(msg, detail={"warehouse_id": str(warehouse.pk)})
    else:
        from core.applications.warehouse.models import Warehouse
        # No location given: use the organization's default location (PRD §35),
        # falling back to the first active one if the default is inactive.
        active_warehouse = (
            Warehouse.objects.for_organization(organization)
            .filter(is_active=True)
            .order_by("-is_default", "name")
            .first()
        )
        if active_warehouse:
            warehouse = active_warehouse
            location = active_warehouse.stock_locations.filter(is_active=True).first()

    has_tracked_items = any(
        getattr(raw.get("product"), "track_inventory", False) for raw in items_data
    )
    if has_tracked_items and warehouse is None:
        msg = "A warehouse is required to deduct inventory for tracked products."
        raise SaleValidationError(msg, detail={"warehouse": "No warehouse found for this organization."})

    data["warehouse"] = warehouse
    data["location"] = location

    lines, totals, price_overrides = _build_lines(
        organization,
        items_data,
        data.pop("discount_amount", 0),
        data.pop("tax_amount", 0),
    )
    # Discounts given by hand (not automatic bulk ones) are capped by the business settings;
    # above the cap a cashier needs an approval (business.services.check_discount).
    given = totals["discount_amount"] - sum((line["bulk_discount"] for line in lines), Decimal(0))
    check_discount(organization, actor, discount=given, subtotal=totals["subtotal"], approval_id=discount_approval_id)
    if split_data:
        split = parse_split_payment([dict(part) for part in split_data], totals["total"])
        tenders = list(split.tenders)
        payment_result = PaymentParseResult(split.amount, "", None, split.change_due)
    else:
        payment_result = parse_payment(payment_data, totals["total"])
        tenders = (
            [Tender(method=payment_result.method, amount=payment_result.amount, reference=payment_result.reference)]
            if payment_result.amount > 0 else []
        )
    check_payment_methods(actor, organization, [tender.method for tender in tenders])
    paid_now = payment_result.amount
    if getattr(customer, "is_walk_in", False) and paid_now < totals["total"]:
        # Nobody to chase for the balance: walk-in sales are never on credit, not even
        # with a credit-override approval.
        msg = "A walk-in sale must be paid in full. Take the full amount or choose a registered customer."
        raise SaleValidationError(
            msg,
            code="WALK_IN_MUST_PAY_IN_FULL",
            detail={"total": str(totals["total"]), "paid": str(paid_now)},
        )
    change_due = payment_result.change_due

    data.pop("subtotal", None)
    data.pop("total", None)
    data["payment_status"] = payment_status(totals["total"], paid_now)
    # The goods leave stock in this same transaction (process_sale_inventory_and_ledger
    # below), so a sale is fulfilled the moment it exists.
    data["fulfillment_status"] = SaleFulfillmentStatusChoices.FULFILLED
    # A sale is always in its organization's currency, so reports never add two currencies
    # together. A different currency sent by the client is refused, not silently relabelled.
    organization_currency = (getattr(organization, "currency", None) or "NGN").strip().upper()
    requested_currency = str(data.get("currency") or "").strip().upper()
    if requested_currency and requested_currency != organization_currency:
        raise SaleValidationError(
            f"Sales are recorded in the organization's currency ({organization_currency}).",
            code="CURRENCY_MISMATCH",
            detail={"currency": requested_currency, "organization_currency": organization_currency},
        )
    data["currency"] = organization_currency
    generated_id = not data.get("sale_id")
    if generated_id:
        data["sale_id"] = _new_sale_id()

    details = customer_snapshot(
        customer,
        billing_address=data.get("billing_address"),
        shipping_address=data.get("shipping_address"),
    )
    data["billing_address"] = details["billing_address"] or None
    data["shipping_address"] = details["shipping_address"] or None

    sale = _create_sale_row(data, totals, generated_id=generated_id)
    sale.change_due = change_due
    SaleItem.objects.bulk_create([SaleItem(sale=sale, **line) for line in lines])

    process_sale_inventory_and_ledger(sale)
    invoice = issue_invoice_for_sale(
        organization,
        sale,
        actor=actor,
        upfront_payment=paid_now,
        due_date=data.get("due_date"),
        credit_approval_id=credit_approval_id,
    )

    payment_ref = None
    # One line per method. A split payment's lines share a group id, and only the
    # first counts toward the plan's monthly transaction limit.
    tender_group = uuid.uuid4() if len(tenders) > 1 else None
    for index, tender in enumerate(tenders):
        payment, _receipt = record_invoice_payment(
            invoice,
            amount=tender.amount,
            method=tender.method,
            actor=actor,
            currency=sale.currency,
            reference=tender.reference or _reference("PAY", sale.sale_id),
            description=f"Payment for Sale {sale.sale_id}",
            tender_group=tender_group,
            counts_toward_plan=index == 0,
        )
        payment_ref = payment_ref or payment.reference

    record_sale_audit_event(
        sale,
        actor=actor,
        invoice_number=invoice.invoice_number,
        amount_paid=str(paid_now),
        payment_reference=payment_ref,
        price_overrides=price_overrides,
    )
    notification_triggers.sale_completed(sale, actor=actor)
    logger.info(
        "sale.created",
        extra={
            "organization_id": str(organization.pk),
            "sale_id": str(sale.pk),
            "invoice_id": str(invoice.pk),
        },
    )
    return sale


@transaction.atomic
def cancel_sale(
    sale: Sale,
    *,
    actor: Any = None,
    reason: str = "",
) -> Sale:
    """
    Cancel an existing sale per PRD §44 (Cancellations & Immutability).

    Reverses stock movements and records compensatory inventory ledger entries.
    Sets cancelled_at, cancelled_by, cancel_reason, and fulfillment_status = CANCELED.
    """
    # Lock the sale first: two cancels at once (or a cancel racing a return) must not both pass
    # the checks below and put the stock back twice.
    list(Sale.objects.select_for_update().filter(pk=sale.pk).values_list("pk", flat=True))
    sale.refresh_from_db()  # read after the lock: another cancel or return may have just finished
    ensure_subscription_active(sale.organization)

    if sale.cancelled_at is not None:
        raise SaleCancellationError(
            "This sale has already been cancelled.",
            detail={"sale_id": str(sale.pk), "cancelled_at": str(sale.cancelled_at)},
        )

    if sale.returns.exclude(
        status__in=(SaleReturnStatusChoices.REJECTED, SaleReturnStatusChoices.CANCELLED)
    ).exists():
        raise SaleCancellationError(
            "Cannot cancel a sale that has existing returns. Return remaining items instead.",
            detail={"sale_id": str(sale.pk)},
        )

    reverse_sale_inventory_and_ledger(sale, actor=actor, reason=reason)

    sale.cancelled_at = timezone.now()
    sale.cancelled_by = actor or sale.sales_rep
    sale.cancel_reason = reason
    sale.fulfillment_status = SaleFulfillmentStatusChoices.CANCELED
    sale.save(update_fields=["cancelled_at", "cancelled_by", "cancel_reason", "fulfillment_status"])

    record_sale_cancellation_audit_event(sale, actor=actor, reason=reason)
    logger.info(
        "sale.cancelled",
        extra={
            "organization_id": str(sale.organization_id),
            "sale_id": str(sale.pk),
            "reason": reason,
        },
    )
    return sale

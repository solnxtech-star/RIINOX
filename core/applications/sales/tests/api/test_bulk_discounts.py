"""
Bulk discount rules: saved per unit and type on the product, applied automatically in the
cart, at checkout (sale + its invoice) and on standalone invoices.

Shop: a drink sold by the bottle (NGN 100) and by the carton of 12 (NGN 1,200).
Rule: 4 or more cartons -> NGN 500 off the line.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from core.applications.inventory.services import create_opening_stock
from core.applications.invoice.models import InvoiceItem
from core.applications.products.models import ProductBulkDiscount
from core.applications.products.models import ProductUnitConversion
from core.applications.products.tests.api.test_units import UnitsTestBase
from core.applications.sales.models import CartItem
from core.applications.sales.models import Sale
from core.applications.sales.models import SaleItem
from core.applications.sales.tests.api.test_carts import CartTestBase
from core.helper.enums import BulkDiscountTypeChoices as T


def dashed(pk) -> str:
    return str(uuid.UUID(str(pk)))


class RuleValidationTests(UnitsTestBase):
    def _product(self, rules, conversions=None):
        return self.client.post(self.base, {
            "name": "Malt", "customer_sale_price": "100.00", "unit_of_measurement": "bottle",
            "unit_conversions": conversions if conversions is not None else [{"unit_name": "carton", "multiplier": "12"}],
            "bulk_discounts": rules,
        }, format="json")

    def test_rule_saves_unit_and_type(self):
        response = self._product([
            {"unit_name": "carton", "min_quantity": 4, "discount_type": "line_total", "discount_amount": "500.00"},
            {"min_quantity": 24, "discount_amount": "5.00"},
        ])
        self.assertEqual(response.status_code, 201, response.content)
        rules = {r["min_quantity"]: r for r in response.json()["bulk_discounts"]}
        self.assertEqual(rules[4]["unit_name"], "carton")
        self.assertEqual(rules[4]["discount_type"], "line_total")
        self.assertIsNone(rules[24]["unit_name"])  # base unit
        self.assertEqual(rules[24]["discount_type"], "per_unit")  # default, as before

    def test_unit_display_name_and_rule_round_trip(self):
        response = self._product(
            [{"unit_name": "tray", "min_quantity": 4, "discount_type": "line_total", "discount_amount": "500.00"}],
            conversions=[{"unit_name": "tray", "multiplier": "12", "display_name": "  Display   tray (12 sachets) "}],
        )
        self.assertEqual(response.status_code, 201, response.content)
        detail = self.client.get(f"{self.base}{response.json()['id']}/").json()
        self.assertEqual(detail["unit_conversions"][0]["display_name"], "Display tray (12 sachets)")
        self.assertEqual(detail["bulk_discounts"][0]["unit_name"], "tray")

        refused = self._product([], conversions=[{"unit_name": "Display tray", "multiplier": "12"}])
        self.assertEqual(refused.status_code, 400)  # the unit itself still comes from the list

    def test_unit_must_be_one_the_product_sells_in(self):
        response = self._product([{"unit_name": "crate", "min_quantity": 2, "discount_amount": "100.00"}])
        self.assertEqual(response.status_code, 400)
        self.assertIn("bulk_discounts", response.json()["errors"])

    def test_percent_over_100_and_zero_amount_are_refused(self):
        over = self._product([{"min_quantity": 2, "discount_type": "percent", "discount_amount": "120"}])
        self.assertEqual(over.status_code, 400)
        zero = self._product([{"min_quantity": 2, "discount_amount": "0"}])
        self.assertEqual(zero.status_code, 400)


class BulkPricingBase(CartTestBase):
    def setUp(self):
        super().setUp()
        create_opening_stock(self.product, None, None, self.warehouse, 90, self.owner)  # 120 pieces = 10 cartons
        self.rule = ProductBulkDiscount.objects.create(
            product=self.product, unit_name="carton", min_quantity=4,
            discount_type=T.LINE_TOTAL, discount_amount=Decimal("500.00"),
        )

    def _line(self, cart_id, **body):
        response = self._add(cart_id, **body)
        self.assertIn(response.status_code, (200, 201), response.content)
        return response.json()


class CartBulkTests(BulkPricingBase):
    def test_four_cartons_get_500_off_the_line(self):
        body = self._line(self._cart(), quantity=4, unit_name="carton")
        line = body["lines"][0]
        self.assertEqual(line["subtotal"], "4800.00")
        self.assertEqual(line["bulk_discount"], "500.00")
        self.assertEqual(line["discount"], "500.00")
        self.assertEqual(body["discount_amount"], "500.00")

    def test_below_minimum_or_other_unit_gets_nothing(self):
        cart_id = self._cart()
        self.assertEqual(self._line(cart_id, quantity=3, unit_name="carton")["lines"][0]["bulk_discount"], "0.00")
        cart_id = self._cart()
        pieces = self._line(cart_id, quantity=48)["lines"]  # 48 pieces = 4 cartons, but a carton rule
        self.assertEqual([line["bulk_discount"] for line in pieces], ["0.00", "0.00"])

    def test_types_and_the_best_rule_wins(self):
        ProductBulkDiscount.objects.create(product=self.product, unit_name="carton", min_quantity=4,
                                           discount_type=T.PER_UNIT, discount_amount=Decimal("150.00"))
        ProductBulkDiscount.objects.create(product=self.product, unit_name="carton", min_quantity=5,
                                           discount_type=T.PERCENT, discount_amount=Decimal("10"))
        four = self._line(self._cart(), quantity=4, unit_name="carton")["lines"][0]
        self.assertEqual(four["bulk_discount"], "600.00")  # 4 x 150 beats 500 off the line

    def test_percent_rule(self):
        self.rule.discount_type, self.rule.discount_amount = T.PERCENT, Decimal("5")
        self.rule.save()
        line = self._line(self._cart(), quantity=4, unit_name="carton")["lines"][0]
        self.assertEqual(line["bulk_discount"], "240.00")  # 5% of 4,800

    def test_a_cashier_needs_no_discount_rights_for_it(self):
        cart_id = self._cart(user=self.rep)  # no APPLY_DISCOUNT
        line = self._line(cart_id, user=self.rep, quantity=4, unit_name="carton")["lines"][0]
        self.assertEqual(line["bulk_discount"], "500.00")

    def test_bigger_of_manual_and_bulk_wins(self):
        cart_id = self._cart()
        smaller = self._line(cart_id, quantity=4, unit_name="carton", discount="200.00")["lines"][0]
        self.assertEqual((smaller["discount"], smaller["bulk_discount"]), ("500.00", "500.00"))

        CartItem.objects.filter(cart_id=cart_id).delete()
        bigger = self._line(cart_id, quantity=4, unit_name="carton", discount="800.00")["lines"][0]
        self.assertEqual((bigger["discount"], bigger["bulk_discount"]), ("800.00", "0.00"))

    def test_cart_wide_discount_still_allowed_on_top(self):
        cart_id = self._cart()
        self._line(cart_id, quantity=4, unit_name="carton")
        response = self.client.patch(f"{self.base}{cart_id}/", {"discount_amount": "300.00"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["discount_amount"], "800.00")
        self.assertEqual(body["lines"][0]["bulk_discount"], "500.00")

    def test_hand_set_price_gets_no_bulk_discount(self):
        line = self._line(self._cart(), quantity=4, unit_name="carton", unit_price="1100.00")["lines"][0]
        self.assertEqual(line["bulk_discount"], "0.00")


class CheckoutBulkTests(BulkPricingBase):
    def test_sale_and_its_invoice_record_the_bulk_discount(self):
        cart_id = self._cart()
        self._line(cart_id, quantity=4, unit_name="carton")
        self.client.patch(f"{self.base}{cart_id}/", {"customer_id": str(self.customer.pk)}, format="json")
        response = self.client.post(f"{self.base}{cart_id}/checkout/",
                                    {"payment": {"method": "cash", "amount": "4300.00"}}, format="json")
        self.assertEqual(response.status_code, 201, response.content)

        sale = Sale.objects.get(pk=response.json()["id"])
        self.assertEqual(sale.total, Decimal("4300.00"))
        item = SaleItem.objects.get(sale=sale)
        self.assertEqual((item.discount, item.bulk_discount), (Decimal("500.00"), Decimal("500.00")))

        invoice_item = InvoiceItem.objects.get(invoice__sale=sale)
        self.assertEqual(invoice_item.bulk_discount, Decimal("500.00"))

    def test_unit_display_name_shows_on_cart_and_is_kept_on_the_sale(self):
        ProductUnitConversion.objects.filter(product=self.product, unit_name="carton").update(
            display_name="Big carton (12)")
        cart_id = self._cart()
        line = self._line(cart_id, quantity=1, unit_name="carton")["lines"][0]
        self.assertEqual(line["unit_display_name"], "Big carton (12)")
        self.client.patch(f"{self.base}{cart_id}/", {"customer_id": str(self.customer.pk)}, format="json")
        response = self.client.post(f"{self.base}{cart_id}/checkout/",
                                    {"payment": {"method": "cash", "amount": "1200.00"}}, format="json")
        self.assertEqual(response.status_code, 201, response.content)

        # Renaming later doesn't rewrite the receipt or invoice.
        ProductUnitConversion.objects.filter(product=self.product).update(display_name="Renamed")
        sale = Sale.objects.get(pk=response.json()["id"])
        self.assertEqual(SaleItem.objects.get(sale=sale).unit_display_name, "Big carton (12)")
        self.assertEqual(InvoiceItem.objects.get(invoice__sale=sale).unit_display_name, "Big carton (12)")

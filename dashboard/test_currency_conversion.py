from decimal import Decimal
from unittest import TestCase

from types import SimpleNamespace
import json

from .currency_conversion import (CurrencyConversionError, convert, document_rate, payroll_asset_rate,
                                  payment_amounts, order_values, product_values, item_values,
                                  expense_values)


class CurrencyConversionCalculationsTests(TestCase):
    def test_payroll_asset_legacy_rate_uses_current_regardless_of_choice(self):
        for saved in (True, False):
            self.assertEqual(payroll_asset_rate(None, 120, 200, saved), Decimal(120))
            self.assertEqual(payroll_asset_rate(80, 120, 200, saved), Decimal(80 if saved else 200))
        for invalid in (0, -1, "NaN", "Infinity"):
            with self.assertRaises(CurrencyConversionError):
                payroll_asset_rate(None, invalid, 200, False)
            with self.assertRaises(CurrencyConversionError):
                payroll_asset_rate(invalid, 120, 200, False)

    def test_conversion_and_document_rate(self):
        self.assertEqual(convert("10000", "SYP", "USD", "10000"), Decimal("1"))
        self.assertEqual(convert("2.5", "USD", "SYP", "10000"), Decimal("25000"))
        self.assertEqual(document_rate(50, 100, True), Decimal(50))
        self.assertEqual(document_rate(None, 100, True), Decimal(100))
        self.assertEqual(document_rate(50, 100, False), Decimal(100))
        for invalid in (0, -1, "NaN", "Infinity", None):
            with self.assertRaises(CurrencyConversionError):
                convert(10, "SYP", "USD", invalid)

    def test_actual_payment_can_be_preserved_or_revalued(self):
        args = dict(base_amount=1000, native_amount=10, payment_currency="USD",
                    source="SYP", target="USD", chosen_rate=200,
                    saved_payment_rate=100)
        self.assertEqual(payment_amounts(**args, policy="preserve"), (Decimal(10), Decimal(10)))
        self.assertEqual(payment_amounts(**args, policy="revalue"), (Decimal(5), Decimal(5)))

    def test_missing_native_payment_requires_a_saved_rate(self):
        with self.assertRaises(CurrencyConversionError):
            payment_amounts(base_amount=10, native_amount=0, payment_currency="USD",
                            source="SYP", target="USD", chosen_rate=100,
                            saved_payment_rate=None, policy="preserve")

    def test_reverse_direction_keeps_actual_syp_payment(self):
        args = dict(base_amount=10, native_amount=1000, payment_currency="SYP",
                    source="USD", target="SYP", chosen_rate=200,
                    saved_payment_rate=100)
        self.assertEqual(payment_amounts(**args, policy="preserve"), (Decimal(1000), Decimal(1000)))
        self.assertEqual(payment_amounts(**args, policy="revalue"), (Decimal(2000), Decimal(2000)))

    def test_original_currency_payment_is_converted_using_saved_payment_rate(self):
        native, base = payment_amounts(base_amount=1000, native_amount=1000,
                                       payment_currency="SYP", source="SYP", target="USD",
                                       chosen_rate=200, saved_payment_rate=100, policy="preserve")
        self.assertEqual((native, base), (Decimal(1000), Decimal(10)))

    def test_order_preserves_native_payment_and_original_amounts(self):
        order = SimpleNamespace(base_currency="SYP", payment_currency="USD",
                                input_data=None, exchange_rate=100, amount=1000,
                                discount=100, shipping_cost=20, payment=500,
                                amount_payment_currency=5)
        result = order_values(order, "SYP", "USD", 200, False, "preserve")
        self.assertEqual(result["amount"], Decimal(5))
        self.assertEqual(result["payment"], Decimal(5))
        self.assertEqual(result["subtotal_alt"], Decimal(1000))
        self.assertEqual(result["exchange_rate"], Decimal(200))
        self.assertEqual(json.loads(result["input_data"])["values"]["payment_exchange_rate"], "100")

    def test_order_rejects_an_unhandled_two_currency_payment(self):
        order = SimpleNamespace(base_currency="SYP", payment_currency="USD",
                                input_data='{"version":1,"currency":"USD","values":{"secondary_payment":"10"}}',
                                exchange_rate=100, amount=1000, discount=0,
                                shipping_cost=0, payment=0, amount_payment_currency=0)
        with self.assertRaises(CurrencyConversionError):
            order_values(order, "SYP", "USD", 200, False, "preserve")

    def test_two_currency_payment_uses_documented_exchange_rate(self):
        data = {"version": 1, "currency": "SYP", "values": {
            "secondary_payment": "5", "payment_exchange_rate": "100", "payment_input": "500"}}
        order = SimpleNamespace(base_currency="SYP", payment_currency="SYP", input_data=json.dumps(data),
                                exchange_rate=100, amount=1000, discount=0,
                                shipping_cost=0, payment=500, amount_payment_currency=500)
        kept = order_values(order, "SYP", "USD", 200, False, "preserve")
        changed = order_values(order, "SYP", "USD", 200, False, "revalue")
        self.assertEqual(Decimal(json.loads(kept["input_data"])["values"]["secondary_payment"]), Decimal(5))
        self.assertEqual(Decimal(json.loads(changed["input_data"])["values"]["secondary_payment"]), Decimal("2.5"))

    def test_product_and_invoice_line_preserve_source_prices(self):
        product = SimpleNamespace(price=1000, price2=900, price3=800,
                                  unit2_price=5000, buy_price=500, input_data=None)
        result = product_values(product, "SYP", "USD", 100)
        self.assertEqual(result["price"], Decimal(10))
        self.assertEqual(json.loads(result["input_data"])["values"]["price"], "1000")
        item = SimpleNamespace(price=1000, quantity=2, buy_price=500, input_data=None)
        line = item_values(item, SimpleNamespace(payment_currency="SYP"), "SYP", "USD", 100)
        self.assertEqual(line["price"], Decimal(10))
        self.assertEqual(json.loads(line["input_data"])["values"]["total"], "2000")

    def test_expense_preserves_payment_in_its_original_currency(self):
        expense = SimpleNamespace(amount=1000, amount_payment_currency=10,
                                  payment_currency="USD", exchange_rate=100, input_data=None)
        result = expense_values(expense, "SYP", "USD", 200, False, "preserve")
        self.assertEqual(result["amount"], Decimal(10))
        self.assertEqual(result["amount_payment_currency"], Decimal(10))
        self.assertEqual(result["exchange_rate"], Decimal(200))
        self.assertEqual(json.loads(result["input_data"])["values"]["payment_exchange_rate"], "100")

    def test_line_cost_evidence_follows_the_conversion(self):
        data = {"version": 1, "currency": "SYP", "values": {"price": "1000"},
                "consignment": {"owned_unit_cost": "600"},
                "sale_cost_approval": {"currency": "SYP", "unit_cost": "500"}}
        item = SimpleNamespace(price=1000, quantity=2, buy_price=500, input_data=json.dumps(data))
        result = item_values(item, SimpleNamespace(payment_currency="SYP"), "SYP", "USD", 100)
        converted = json.loads(result["input_data"])
        self.assertEqual(converted["consignment"]["owned_unit_cost"], "6")
        self.assertEqual(converted["sale_cost_approval"]["currency"], "USD")
        self.assertEqual(converted["sale_cost_approval"]["unit_cost"], "5")

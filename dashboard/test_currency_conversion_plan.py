from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import QuerySet
from django.test import TestCase
from django.urls import reverse

from accounts.models import Customer
from dashboard.currency_conversion import CurrencyConversionError, execute_store_conversion, prepare_store_conversion
from dashboard.models import FixedAsset
from orders.models import Order, OrderItem
from products.models import Product
from rest_framework.test import APIRequestFactory
from mobile_sync.views import _serialize_order_for_mobile, store_currency_settings
from stores.models import InventoryAdjustment, StockMovement, Store, StoreCurrencyConversionAudit


class StoreCurrencyConversionPlanTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="conversion-owner")
        self.store = Store.objects.create(owner=self.owner, name="Shop", slug="conversion-shop")
        self.product = Product.objects.create(store=self.store, name="A", price=1000, buy_price=500)
        self.client.force_login(self.owner)

    def settings_post(self, **overrides):
        data = {"slug": self.store.slug, "username": self.owner.username,
                "pricing_currency": "USD", "exchange_rate": "100",
                "description": "Changed", "storefront_warehouses": [
                    str(self.store.warehouses.filter(is_active=True).first().pk)]}
        data.update(overrides)
        return self.client.post(reverse("dashboard:store_settings", kwargs={"store_slug": self.store.slug}), data)

    def test_prepares_values_without_changing_the_database(self):
        with transaction.atomic():
            store, plan = prepare_store_conversion(self.store.pk, "USD", 100, True, "preserve")
            product_plan = next(values for obj, values in plan if isinstance(obj, Product))
            self.assertEqual(product_plan["price"], Decimal(10))
            self.assertEqual(store.pricing_currency, "SYP")
        self.product.refresh_from_db()
        self.store.refresh_from_db()
        self.assertEqual(self.product.price, Decimal(1000))
        self.assertEqual(self.store.pricing_currency, "SYP")

    def test_asset_is_included_in_the_plan_without_writing(self):
        asset = FixedAsset.objects.create(store=self.store, name="Asset", value=50)
        with transaction.atomic():
            _, plan = prepare_store_conversion(self.store.pk, "USD", 100, True, "preserve")
            values = next(values for obj, values in plan if isinstance(obj, FixedAsset))
            self.assertEqual(values['value'], Decimal(50))
        asset.refresh_from_db()
        self.assertEqual(asset.value, Decimal(50))
        self.product.refresh_from_db()
        self.assertEqual(self.product.price, Decimal(1000))

    def test_unhandled_two_currency_payment_prevents_the_entire_plan(self):
        Order.objects.create(store=self.store, amount=1000, payment=500,
                             input_data='{"version":1,"currency":"SYP","values":{"secondary_payment":"10"}}')
        with self.assertRaises(CurrencyConversionError):
            with transaction.atomic():
                prepare_store_conversion(self.store.pk, "USD", 100, True, "preserve")
        self.product.refresh_from_db()
        self.assertEqual(self.product.price, Decimal(1000))

    def test_execution_is_atomic_and_keeps_original_values(self):
        order = Order.objects.create(store=self.store, amount=1000, discount=100,
                                     payment=500, base_currency="SYP", payment_currency="SYP",
                                     exchange_rate=100)
        audit_id = execute_store_conversion(self.store.pk, "SYP", "USD", 100, True, "preserve")
        self.store.refresh_from_db()
        self.product.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.store.pricing_currency, "USD")
        self.assertEqual(self.product.price, Decimal(10))
        self.assertEqual(order.amount, Decimal(10))
        audit = StoreCurrencyConversionAudit.objects.get(pk=audit_id)
        self.assertEqual(audit.previous_values[0]["values"]["pricing_currency"], "SYP")
        product_entry = next(x for x in audit.previous_values if x["model"] == "products.product")
        self.assertEqual(Decimal(product_entry["values"]["price"]), Decimal(1000))
        with self.assertRaises(ValueError):
            audit.save()

    def test_invoice_line_and_header_convert_together(self):
        order = Order.objects.create(store=self.store, amount=1000, base_currency="SYP",
                                     payment_currency="SYP", exchange_rate=100)
        item = OrderItem.objects.create(order=order, product=self.product,
                                        quantity=2, price=500, buy_price=200)
        execute_store_conversion(self.store.pk, "SYP", "USD", 100, True, "preserve")
        order.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(order.amount, Decimal(10))
        self.assertEqual(item.price, Decimal(5))
        self.assertEqual(item.buy_price, Decimal(2))
        order.prefetched_mobile_items = [item]
        payload = _serialize_order_for_mobile(order)
        self.assertEqual(payload["base_currency"], "USD")
        self.assertEqual(payload["items"][0]["price"], 5)

    def test_confirmed_store_conversion_keeps_two_currency_payment(self):
        order = Order.objects.create(
            store=self.store, amount=1000, payment=500, base_currency="SYP",
            payment_currency="SYP", exchange_rate=100, amount_payment_currency=500,
            input_data='{"version":1,"currency":"SYP","values":'
                       '{"secondary_payment":"5","payment_exchange_rate":"100","payment_input":"500"}}')
        execute_store_conversion(self.store.pk, "SYP", "USD", 200, False, "preserve")
        order.refresh_from_db()
        import json
        data = json.loads(order.input_data)
        self.assertEqual(Decimal(data["values"]["secondary_payment"]), Decimal(5))
        self.assertEqual(Decimal(data["values"]["payment_exchange_rate"]), Decimal(100))
        self.assertEqual(order.payment_currency, "SYP")
        self.assertEqual(order.payment, Decimal(5))

    def test_invalid_or_stale_conversion_does_not_change_anything(self):
        for expected, rate in (("USD", 100), ("SYP", "0.001")):
            with self.assertRaises(CurrencyConversionError):
                execute_store_conversion(self.store.pk, expected, "USD", rate, True, "preserve")
        self.store.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.store.pricing_currency, "SYP")
        self.assertEqual(self.product.price, Decimal(1000))
        self.assertFalse(StoreCurrencyConversionAudit.objects.exists())

    def test_error_after_first_write_rolls_back_the_data_and_audit(self):
        order = Order.objects.create(store=self.store, amount=1000, base_currency="SYP")
        original_update = QuerySet.update

        def fail_on_order(queryset, **values):
            if queryset.model is Order and "base_currency" in values:
                raise RuntimeError("simulated failure")
            return original_update(queryset, **values)

        with patch.object(QuerySet, "update", fail_on_order):
            with self.assertRaises(RuntimeError):
                execute_store_conversion(self.store.pk, "SYP", "USD", 100, True, "preserve")
        self.store.refresh_from_db()
        self.product.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.store.pricing_currency, "SYP")
        self.assertEqual(self.product.price, Decimal(1000))
        self.assertEqual(order.base_currency, "SYP")
        self.assertFalse(StoreCurrencyConversionAudit.objects.exists())

    def test_conversion_preserves_fractional_party_balance(self):
        customer = Customer.objects.create(store=self.store, name="Customer",
                                           balance=1000, opening_balance=1000)
        execute_store_conversion(self.store.pk, "SYP", "USD", 16000, True, "preserve")
        customer.refresh_from_db()
        self.store.refresh_from_db()
        self.assertEqual(customer.balance, Decimal("0.0625"))
        self.assertEqual(customer.opening_balance, Decimal("0.0625"))
        self.assertEqual(self.store.pricing_currency, "USD")

    def test_inventory_adjustment_cost_keeps_fractional_precision(self):
        adjustment = InventoryAdjustment.objects.create(
            store=self.store, product=self.product, registered_quantity=0,
            actual_quantity=2, difference_quantity=2, unit_cost=1000)
        execute_store_conversion(self.store.pk, "SYP", "USD", 16000, True, "preserve")
        adjustment.refresh_from_db()
        self.assertEqual(adjustment.unit_cost, Decimal("0.0625"))
        self.assertEqual(adjustment.difference_value, Decimal("0.125"))
        adjustment.save()
        adjustment.refresh_from_db()
        self.assertEqual(adjustment.unit_cost, Decimal("0.0625"))

    def test_stock_movement_cost_keeps_fractional_precision(self):
        movement = StockMovement.objects.create(store=self.store, product=self.product,
                                                movement_type="manual", quantity_change=-1, unit_cost=1000)
        execute_store_conversion(self.store.pk, "SYP", "USD", 16000, True, "preserve")
        movement.refresh_from_db()
        self.assertEqual(movement.unit_cost, Decimal("0.0625"))
        movement.save()
        movement.refresh_from_db()
        self.assertEqual(movement.unit_cost, Decimal("0.0625"))

    def test_store_settings_requires_explicit_confirmation(self):
        response = self.client.get(reverse("dashboard:store_settings", kwargs={"store_slug": self.store.slug}))
        self.assertContains(response, 'id="cancel-currency-conversion"')
        self.assertContains(response, 'name="currency_conversion_confirm"')
        self.settings_post()
        self.store.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.store.pricing_currency, "SYP")
        self.assertEqual(self.product.price, Decimal(1000))
        self.assertFalse(StoreCurrencyConversionAudit.objects.exists())

    def test_store_settings_runs_the_confirmed_conversion(self):
        self.settings_post(currency_conversion_confirm="1", currency_conversion_rates="saved",
                           currency_conversion_payment_policy="preserve")
        self.store.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.store.pricing_currency, "USD")
        self.assertEqual(self.product.price, Decimal(10))
        self.assertEqual(self.store.description, "Changed")
        self.assertEqual(StoreCurrencyConversionAudit.objects.count(), 1)
        response = store_currency_settings(APIRequestFactory().get("/", {"merchant_id": self.store.pk}))
        latest = response.data["last_currency_conversion"]
        self.assertEqual(latest["from_currency"], "SYP")
        self.assertEqual(latest["to_currency"], "USD")
        self.assertEqual(Decimal(latest["confirmed_rate"]), Decimal(100))
        self.assertEqual(latest["payment_policy"], "preserve")
        self.assertEqual(latest["record_conversion_version"], 2)
        self.assertEqual(Decimal(latest["legacy_payroll_asset_rate"]), Decimal(1))

    def test_invalid_asset_rate_leaves_all_store_settings_unchanged(self):
        asset = FixedAsset.objects.create(store=self.store, name="Asset", value=50)
        FixedAsset.objects.filter(pk=asset.pk).update(historical_exchange_rate=0)
        self.settings_post(currency_conversion_confirm="1", currency_conversion_rates="saved",
                           currency_conversion_payment_policy="preserve")
        self.store.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.store.pricing_currency, "SYP")
        self.assertNotEqual(self.store.description, "Changed")
        self.assertEqual(self.product.price, Decimal(1000))
        self.assertFalse(StoreCurrencyConversionAudit.objects.exists())

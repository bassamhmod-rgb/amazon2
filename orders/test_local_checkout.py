import json
import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import Customer
from cart.models import Cart, CartItem
from orders.models import Order
from products.models import Product, Category
from stores.models import Store


class LocalCheckoutTests(TestCase):
    def setUp(self):
        owner = get_user_model().objects.create_user(username="local-cart-owner")
        self.store = Store.objects.create(owner=owner, name="Local shop", slug="local-shop",
                                          allow_cash_on_delivery=True)
        self.customer = Customer.objects.create(store=self.store, name="Local buyer", phone="933123456")
        self.product = Product.objects.create(store=self.store, name="First product", price=10, stock=10)
        session = self.client.session
        session["customer_id"] = self.customer.pk
        session.save()

    def prepare(self):
        response = self.client.post(reverse("orders:checkout", args=[self.store.slug]) + "?local=1", {
            "customer_address": "Delivery address", "payment_type": "cod",
        })
        self.assertEqual(response.status_code, 302)
        return self.client.session["checkout_data"]["checkout_token"]

    def validate_cart(self, quantity=2, client=None):
        return (client or self.client).post(
            reverse("cart:validate_local_cart", args=[self.store.slug]),
            {"local_cart": json.dumps([{"id": str(self.product.pk), "quantity": quantity, "price": "10"}])},
        )

    def test_preflight_checks_live_stock_without_saving_cart_or_order(self):
        self.assertEqual(self.validate_cart(10).json(), {"valid": True})
        self.product.stock = 1
        self.product.save(update_fields=["stock"])
        response = self.validate_cart(2)
        self.assertEqual(response.status_code, 409)
        self.assertIn(self.product.name, response.json()["error"])
        self.assertIn("غير متوفرة", response.json()["error"])
        self.assertFalse(Cart.objects.exists())
        self.assertFalse(Order.objects.exists())
        self.assertNotIn("checkout_data", self.client.session)
        self.assertEqual(self.validate_cart(1).json(), {"valid": True})

    def test_preflight_rejects_whole_cart_when_one_line_is_unavailable(self):
        other = Product.objects.create(store=self.store, name="Second product", price=5, stock=0)
        response = self.client.post(reverse("cart:validate_local_cart", args=[self.store.slug]), {
            "local_cart": json.dumps([
                {"id": str(self.product.pk), "quantity": 1, "price": "10"},
                {"id": str(other.pk), "quantity": 1, "price": "5"},
            ]),
        })
        self.assertEqual(response.status_code, 409)
        self.assertIn(other.name, response.json()["error"])
        self.assertFalse(Order.objects.exists())

    def test_preflight_honors_negative_stock_permission_and_paused_sales(self):
        self.product.allow_negative_stock_sale = True
        self.product.save(update_fields=["allow_negative_stock_sale"])
        self.assertEqual(self.validate_cart(20).status_code, 200)
        self.store.sales_paused = True
        self.store.save(update_fields=["sales_paused"])
        self.assertEqual(self.validate_cart().status_code, 409)

    @override_settings(CSRF_FAILURE_VIEW="django.views.csrf.csrf_failure")
    def test_preflight_requires_post_and_csrf_but_allows_guest_shopping(self):
        guest = Client(enforce_csrf_checks=True)
        url = reverse("cart:validate_local_cart", args=[self.store.slug])
        self.assertEqual(guest.get(url).status_code, 405)
        self.assertEqual(self.validate_cart(client=guest).status_code, 403)
        page = guest.get(reverse("stores:store_front", args=[self.store.slug]))
        config = page.context["storefront_data"]
        self.assertEqual(config["validateUrl"], url)
        response = guest.post(url, {
            "local_cart": json.dumps([{"id": str(self.product.pk), "quantity": 1, "price": "10"}]),
        }, HTTP_X_CSRFTOKEN=config["csrfToken"])
        self.assertEqual(response.json(), {"valid": True})
        self.assertIn("no-store", response["Cache-Control"])

    def confirm(self, rows=None, token=None):
        token = token or self.prepare()
        if rows is None:
            rows = [{"id": str(self.product.pk), "quantity": 2, "price": "10", "note": "blue"}]
        return self.client.post(reverse("orders:confirm_order", args=[self.store.slug]), {
            "checkout_token": token, "local_cart": json.dumps(rows),
        })

    def test_customer_orders_wait_for_confirmation_by_default(self):
        self.assertFalse(self.store.auto_confirm_customer_orders)
        self.confirm()
        self.assertEqual(Order.objects.get().status, "pending")

    def test_owner_can_enable_and_disable_auto_confirmation_in_store_settings(self):
        self.client.force_login(self.store.owner)
        for value, expected in [("1", True), ("0", False)]:
            response = self.client.post(reverse("dashboard:store_settings", args=[self.store.slug]), {
                "slug": self.store.slug, "storefront_warehouses": [self.store.warehouses.first().pk],
                "pricing_currency": "SYP", "display_currency": "SYP",
                "auto_confirm_customer_orders": value,
            })
            self.assertEqual(response.status_code, 302)
            self.store.refresh_from_db()
            self.assertEqual(self.store.auto_confirm_customer_orders, expected)

    def test_auto_confirmation_keeps_unpaid_cod_and_is_idempotent(self):
        self.store.auto_confirm_customer_orders = True
        self.store.save(update_fields=["auto_confirm_customer_orders"])
        token = self.prepare()
        self.confirm(token=token)
        order = Order.objects.get()
        self.assertEqual(order.status, "confirmed")
        self.assertEqual(order.created_by_id, self.store.owner_id)
        self.assertEqual(order.created_by_store_user.auth_user_id, self.store.owner_id)
        self.assertEqual(order.amount, Decimal("20"))
        self.assertEqual(order.payment, Decimal("0"))
        self.store.auto_confirm_customer_orders = False
        self.store.save(update_fields=["auto_confirm_customer_orders"])
        self.confirm(token=token)
        self.assertEqual(Order.objects.count(), 1)
        order.refresh_from_db()
        self.assertEqual(order.status, "confirmed")

    def test_cart_is_not_uploaded_or_created_during_checkout_and_review(self):
        response = self.client.get(reverse("orders:checkout", args=[self.store.slug]) + "?local=1")
        self.assertContains(response, 'id="local-cart-config"')
        self.prepare()
        response = self.client.get(reverse("orders:review_order", args=[self.store.slug]))
        self.assertContains(response, 'name="local_cart"')
        self.assertFalse(Cart.objects.exists())
        self.assertFalse(Order.objects.exists())
        self.assertNotIn("local_cart", self.client.session)

    def test_final_confirmation_creates_order_at_server_price_and_is_idempotent(self):
        token = self.prepare()
        response = self.confirm(token=token)
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get()
        self.assertEqual(order.items.get().quantity, 2)
        self.assertEqual(order.items.get().item_note, "blue")
        self.assertEqual(order.net_total, Decimal("20"))
        self.assertEqual(order.payment, 0)
        self.assertFalse(Cart.objects.exists())
        self.assertContains(self.client.get(response.url), '"page": "success"')
        retry = self.confirm(token=token)
        self.assertEqual(retry.url, response.url)
        self.assertEqual(Order.objects.count(), 1)

    def test_invalid_carts_are_rejected_without_creating_orders(self):
        cases = [[], [{"id": str(self.product.pk), "quantity": 0, "price": "10"}],
                 [{"id": str(self.product.pk), "quantity": True, "price": "10"}],
                 [{"id": str(self.product.pk), "quantity": 1.5, "price": "10"}],
                 [{"id": str(self.product.pk), "quantity": 11, "price": "10"}],
                 [{"id": str(self.product.pk), "quantity": 1, "price": "0.01"}],
                 [{"id": str(self.product.pk), "quantity": 1, "price": "NaN"}],
                 [{"id": str(self.product.pk), "quantity": 1, "price": "10"}] * 2]
        token = self.prepare()
        for rows in cases:
            with self.subTest(rows=rows):
                self.assertEqual(self.confirm(rows, token).status_code, 302)
                self.assertFalse(Order.objects.exists())
                self.assertFalse(CartItem.objects.exists())

    def test_foreign_hidden_inactive_products_and_paused_sales_are_rejected(self):
        token = self.prepare()
        owner = get_user_model().objects.create_user(username="other-local-owner")
        other = Store.objects.create(owner=owner, name="Other", slug="other")
        foreign = Product.objects.create(store=other, name="Foreign", price=10, stock=10)
        self.confirm([{"id": str(foreign.pk), "quantity": 1, "price": "10"}], token)
        self.assertFalse(Order.objects.exists())
        for field, blocked in [("purchase_from_center_only", True), ("show_in_storefront", False), ("active", False)]:
            setattr(self.product, field, blocked)
            self.product.save()
            self.confirm(token=token)
            self.assertFalse(Order.objects.exists())
            setattr(self.product, field, not blocked)
        self.product.save()
        self.store.sales_paused = True
        self.store.save()
        self.confirm(token=token)
        self.assertFalse(Order.objects.exists())

    def test_changed_price_and_changed_stock_are_rechecked_at_confirmation(self):
        token = self.prepare()
        self.product.price = 12
        self.product.save()
        self.confirm(token=token)
        self.assertFalse(Order.objects.exists())
        self.product.price = 10
        self.product.stock = 1
        self.product.save()
        self.confirm(token=token)
        self.assertFalse(Order.objects.exists())

    def test_confirmation_requires_post_and_matching_token(self):
        self.prepare()
        url = reverse("orders:confirm_order", args=[self.store.slug])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.confirm(token=str(uuid.uuid4()))
        self.assertFalse(Order.objects.exists())

    def test_storefront_loads_all_categories_for_local_filtering(self):
        category = Category.objects.create(store=self.store, name="Another category")
        product = Product.objects.create(store=self.store, name="Other product", price=15,
                                          stock=5, category=category)
        response = self.client.get(reverse("stores:store_front", args=[self.store.slug]), {"q": "First"})
        self.assertContains(response, f'data-product-id="{product.pk}"')
        self.assertContains(response, 'id="local-catalog-search"')
        self.assertContains(response, 'data-open-local-cart')

    def test_login_return_preserves_local_mode(self):
        self.client.session.flush()
        response = self.client.get(reverse("orders:checkout", args=[self.store.slug]) + "?local=1")
        self.assertIn("local%3D1", response.url)

    def test_hidden_prices_are_not_in_local_catalogue(self):
        self.product.show_price = False
        self.product.save()
        response = self.client.get(reverse("stores:store_front", args=[self.store.slug]))
        self.assertIsNone(response.context["storefront_data"]["products"][0]["price"])
        response = self.client.get(reverse("stores:product_public", args=[self.store.slug, self.product.pk]))
        self.assertIsNone(response.context["storefront_data"]["products"][0]["price"])

    def test_hidden_price_checkout_uses_server_price(self):
        self.product.show_price = False
        self.product.save()
        response = self.confirm(rows=[{"id": str(self.product.pk), "quantity": 2, "price": None}])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Order.objects.get().amount, Decimal("20"))

    def test_checkout_restores_payment_when_returning_from_review(self):
        self.store.allow_full_payment = True
        self.store.save(update_fields=["allow_full_payment"])
        response = self.client.post(reverse("orders:checkout", args=[self.store.slug]) + "?local=1", {
            "customer_address": "Delivery address", "payment_type": "full",
            "payment_transaction_id": "123456",
        })
        self.assertEqual(response.status_code, 302)
        response = self.client.get(reverse("orders:checkout", args=[self.store.slug]) + "?local=1")
        self.assertContains(response, '<option value="full" selected>')
        self.assertEqual(response.context["checkout_data"]["payment_transaction_id"], "123456")

    def test_checkout_defaults_to_previous_customer_order_payment(self):
        self.confirm()
        response = self.client.get(reverse("orders:checkout", args=[self.store.slug]) + "?local=1")
        self.assertContains(response, '<option value="cod" selected>')

    def test_review_collapses_readonly_items_and_keeps_confirmation_form(self):
        self.prepare()
        response = self.client.get(reverse("orders:review_order", args=[self.store.slug]))
        self.assertContains(response, '<details class="checkout-products">')
        self.assertContains(response, 'id="local-cart-items" data-readonly="true"')
        self.assertNotContains(response, '<details class="checkout-products" open')
        self.assertContains(response, 'id="local-confirm-form"')
        self.assertContains(response, 'checkout-confirm-bar')
        self.assertContains(response, 'data-local-total')
        self.assertContains(response, 'تأكيد وإرسال الطلب')
        self.assertNotContains(response, 'لم يتم اختيار أي وسيلة دفع')

    def test_checkout_distinguishes_product_total_from_delivery_and_labels_notes(self):
        response = self.client.get(reverse("orders:checkout", args=[self.store.slug]) + "?local=1")
        self.assertContains(response, 'مجموع المنتجات')
        self.assertContains(response, 'تُحدّد مع المتجر')
        self.assertContains(response, 'for="customer-note"')
        self.assertContains(response, 'id="transfer-methods" hidden disabled')
        self.assertContains(response, 'مراجعة الطلب')

    def test_transfer_accounts_have_distinct_copy_targets(self):
        from stores.models import StorePaymentMethod
        first = StorePaymentMethod.objects.create(store=self.store, name="First", account_number="111")
        second = StorePaymentMethod.objects.create(store=self.store, name="Second", account_number="222")
        response = self.client.get(reverse("orders:checkout", args=[self.store.slug]) + "?local=1")
        for method in [first, second]:
            self.assertContains(response, f'id="wallet-{method.pk}"')
            self.assertContains(response, f'data-copy-account="wallet-{method.pk}"')
        self.assertNotContains(response, 'id="wallet"')

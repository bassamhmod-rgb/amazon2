from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIRequestFactory
from orders.models import Order, OrderItem
from products.models import Product
from stores.models import Store
from .views import products_pull


class PosPurchaseCostTests(TestCase):
    def setUp(self):
        owner = User.objects.create_user(username='pos-cost-owner')
        self.store = Store.objects.create(owner=owner, name='Shop', slug='pos-cost')
        self.product = Product.objects.create(store=self.store, name='Item',
                                              price=20, buy_price=3, stock=0)

    def pull(self, pos=False, **extra):
        request = APIRequestFactory().get('/', {
            'merchant_id': self.store.pk,
            **({'pos_purchase_cost': '1'} if pos else {}), **extra,
        })
        with patch('mobile_sync.views._ensure_store_user_sync_device',
                   return_value=(None, None)):
            response = products_pull(request)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def purchase(self, cost, status='confirmed'):
        order = Order.objects.create(store=self.store, status=status,
                                     transaction_type='purchase', document_kind=1)
        return OrderItem.objects.create(order=order, product=self.product,
                                        quantity=2, price=cost, buy_price=cost)

    def test_pos_cost_and_fallback_do_not_change_store_or_regular_sync(self):
        self.assertEqual(self.pull(True)['items'][0]['buy_price'], 3)
        item = self.purchase(7)
        self.assertEqual(self.pull(True)['items'][0]['buy_price'], 7)
        self.assertEqual(self.pull()['items'][0]['buy_price'], 3)
        self.product.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(self.product.buy_price, Decimal('3'))
        self.assertEqual(item.buy_price, Decimal('7'))

    def test_purchase_change_is_detected_even_with_future_product_cursor(self):
        self.purchase(7)
        first = self.pull(True)
        options = {'since': 999999999, 'snapshot_token': first['snapshot_token']}
        self.assertEqual(self.pull(True, **options)['items'], [])
        self.purchase(9)
        changed = self.pull(True, **options)
        self.assertEqual(changed['items'][0]['buy_price'], 9)
        self.assertEqual(self.pull()['items'][0]['buy_price'], 3)

    def test_pending_purchase_does_not_replace_confirmed_cost(self):
        self.purchase(5)
        self.purchase(9, status='pending')
        self.assertEqual(self.pull(True)['items'][0]['buy_price'], 5)

    def test_legacy_completed_purchase_is_still_supported(self):
        self.purchase(8, status='completed')
        self.assertEqual(self.pull(True)['items'][0]['buy_price'], 8)

    def test_pos_calculated_stock_tracks_quantity_changes_without_product_update(self):
        self.product.stock = Decimal('1.5')
        self.product.save()
        item = self.purchase(7)
        item.direction = 1
        item.bonus_quantity = Decimal('0.5')
        item.save()
        first = self.pull(True)
        self.assertEqual(first['items'][0]['calculated_stock'], 4)
        self.assertEqual(first['items'][0]['stock'], Decimal('1.5'))
        regular = self.pull()['items'][0]
        self.assertNotIn('calculated_stock', regular)
        self.assertEqual(regular['stock'], Decimal('1.5'))

        options = {'since': 999999999, 'snapshot_token': first['snapshot_token']}
        self.assertEqual(self.pull(True, **options)['items'], [])
        item.quantity = Decimal('3.25')
        item.direction = -1
        item.save()
        changed = self.pull(True, **options)['items'][0]
        self.assertEqual(changed['calculated_stock'], -2.25)

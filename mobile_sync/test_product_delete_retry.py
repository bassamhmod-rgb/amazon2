from unittest.mock import patch
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIRequestFactory
from stores.models import Store
from products.models import Product
from orders.models import Order, OrderItem
from .views import sync_push, orders_push


class ProductDeleteRetryTests(TestCase):
    def setUp(self):
        owner = User.objects.create_user(username='product-delete-order')
        self.store = Store.objects.create(owner=owner, name='Shop', slug='product-delete-order')
        self.product = Product.objects.create(store=self.store, name='Product', price=10)

    def delete_product(self, server_id):
        request = APIRequestFactory().post('/', {'merchant_id': self.store.pk, 'changes': [{
            'entity': 'product', 'action': 'delete', 'local_id': 648,
            'server_id': server_id, 'payload': {},
        }]}, format='json')
        with patch('mobile_sync.views._ensure_store_user_sync_device', return_value=(None, None)):
            return sync_push(request)

    def assert_deleted(self, response, server_id):
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn({'entity': 'product', 'action': 'deleted', 'local_id': 648,
            'server_id': server_id}, response.data['applied'])

    def test_retry_after_lost_response_and_missing_product_are_acknowledged(self):
        key = self.product.pk
        self.assert_deleted(self.delete_product(key), key)
        self.assertFalse(Product.objects.filter(pk=key).exists())
        self.assert_deleted(self.delete_product(key), key)
        self.assert_deleted(self.delete_product(999999), 999999)

    def test_live_invoice_is_protected_until_its_deletion_is_accepted(self):
        order = Order.objects.create(store=self.store, transaction_type='sale', status='completed')
        OrderItem.objects.create(order=order, product=self.product, quantity=1, price=10)
        blocked = self.delete_product(self.product.pk)
        self.assertFalse(any(row.get('action') == 'deleted' for row in blocked.data.get('applied', [])))
        self.assertTrue(blocked.status_code >= 400 or blocked.data.get('errors'), blocked.data)
        self.assertIn('فواتير', blocked.data['detail'])
        self.assertNotIn('Product:', blocked.data['detail'])
        self.assertTrue(Product.objects.filter(pk=self.product.pk).exists())
        request = APIRequestFactory().post('/', {'merchant_id': self.store.pk, 'orders': [{
            'local_order_id': 1143, 'server_order_id': order.pk, 'action': 'delete',
            'transaction_type': 'sale', 'document_kind': 1, 'status': 'completed',
            'items': [], 'amount': 10, 'payment': 0,
        }]}, format='json')
        with patch('mobile_sync.views._ensure_store_user_sync_device', return_value=(None, None)):
            accepted = orders_push(request)
        self.assertEqual(accepted.status_code, 200, accepted.data)
        self.assertEqual(accepted.data['applied'][0]['action'], 'deleted')
        self.assert_deleted(self.delete_product(self.product.pk), self.product.pk)

    def test_another_stores_product_is_not_deleted(self):
        owner = User.objects.create_user(username='other-product-delete')
        other = Store.objects.create(owner=owner, name='Other', slug='other-product-delete')
        product = Product.objects.create(store=other, name='Other product', price=10)
        self.assert_deleted(self.delete_product(product.pk), product.pk)
        self.assertTrue(Product.objects.filter(pk=product.pk, store=other).exists())

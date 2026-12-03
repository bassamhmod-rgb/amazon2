import json
from unittest.mock import patch
from django.test import TestCase
from django.contrib.auth.models import User
from rest_framework.test import APIRequestFactory
from stores.models import Store, Warehouse
from accounts.models import Supplier, Customer, PartyFxState
from orders.models import Order
from products.models import Product
from .views import orders_push, orders_pull
from django.urls import reverse


class ConsignmentSyncTests(TestCase):
    def setUp(self):
        owner = User.objects.create_user(username='consignment-test')
        self.store = Store.objects.create(owner=owner, name='Test', slug='consignment-test', pricing_currency='USD')
        self.warehouse, _ = Warehouse.objects.get_or_create(store=self.store, is_main=True, defaults={'name': 'Main'})
        self.supplier = Supplier.objects.create(store=self.store, name='Supplier')
        self.customer = Customer.objects.create(store=self.store, name='Customer')
        self.product = Product.objects.create(store=self.store, name='Phone', price=110, stock=0)

    def push(self, local_id, kind, amount, imei=None, server_id=None, client='consignment-test', base='USD', rate=1):
        base_amount = amount if base == 'USD' else amount * rate
        money = lambda values: json.dumps({'version': 1, 'currency': 'USD', 'values': values})
        line_input = json.loads(money({'price': str(amount), 'quantity': '1', 'total': str(amount)}))
        if imei:
            line_input['device'] = {'imei': imei, 'ownership': 'consignment'}
        request = APIRequestFactory().post('/', {'merchant_id': self.store.pk, 'orders': [{
            'local_order_id': local_id, 'sync_client_id': client, 'server_order_id': server_id,
            'transaction_type': kind, 'status': 'completed', 'amount': base_amount, 'payment': 0,
            'created_at': '2026-12-03T08:00:00Z',
            'base_currency': base, 'payment_currency': 'USD', 'exchange_rate': rate,
            'supplier_server_id': self.supplier.pk if kind.startswith('purchase') else None,
            'customer_server_id': self.customer.pk if kind.startswith('sale') else None,
            'warehouse_server_id': self.warehouse.pk,
            'input_data': money({'subtotal': str(amount), 'discount': '0', 'payment': '0', 'total': str(amount)}),
            'items': [{'local_item_id': 1, 'product_server_id': self.product.pk,
                'quantity': 1, 'price': base_amount, 'direction': 1 if kind in ('purchase', 'sale_return') else -1,
                'input_data': json.dumps(line_input)}]}]}, format='json')
        with patch('mobile_sync.views._ensure_store_user_sync_device', return_value=(None, None)):
            return orders_push(request)

    def balance(self):
        return float(PartyFxState.objects.get(store=self.store, party_kind='supplier', party_id=self.supplier.pk).snapshot['base_balance'])

    def test_foreign_currency_consignment_does_not_create_currency_balances_until_sale(self):
        self.store.pricing_currency = 'SYP'
        self.store.save(update_fields=['pricing_currency'])
        result = self.push(1, 'purchase', 100, '123456789012345', base='SYP', rate=140)
        self.assertEqual(result.status_code, 200, result.data)
        state = PartyFxState.objects.get(store=self.store, party_kind='supplier', party_id=self.supplier.pk)
        self.assertEqual(float(state.snapshot['usd_balance']), 0)
        self.assertEqual(float(state.snapshot['syp_balance']), 0)
        result = self.push(2, 'sale', 110, '123456789012345', base='SYP', rate=160)
        self.assertEqual(result.status_code, 200, result.data)
        state.refresh_from_db()
        self.assertEqual(float(state.snapshot['usd_balance']), 100)
        self.assertEqual(float(state.snapshot['syp_balance']), 0)
        self.assertEqual(float(state.snapshot['base_balance']), 16000)

    def test_purchase_sale_retry_return_and_conflicting_pos(self):
        ordinary = self.push(1, 'purchase', 500)
        self.assertEqual(ordinary.status_code, 200, ordinary.data)
        receipt = self.push(2, 'purchase', 100, '123456789012345')
        self.assertEqual(receipt.status_code, 200, receipt.data)
        self.assertEqual(self.balance(), 500)
        from orders.consignment import supplier_balances
        self.assertEqual(float(supplier_balances(self.store)[self.supplier.pk]), 500)
        self.client.force_login(self.store.owner)
        browser = self.client.get(reverse('dashboard:suppliers_list', kwargs={'store_slug': self.store.slug}))
        self.assertEqual(browser.status_code, 200)
        self.assertEqual(float(browser.context['suppliers'][0].calc_balance), 500)
        inventory = self.client.get(reverse('dashboard:inventory_list', kwargs={'store_slug': self.store.slug}))
        self.assertEqual(inventory.status_code, 200)
        self.assertEqual(float(inventory.context['total_inventory_value']), 500)
        self.assertEqual(len(inventory.context['consignment_devices']), 1)
        sale = self.push(3, 'sale', 110, '123456789012345')
        self.assertEqual(sale.status_code, 200, sale.data)
        self.assertEqual(self.balance(), 600)
        request = APIRequestFactory().get('/', {'merchant_id': self.store.pk})
        with patch('mobile_sync.views._ensure_store_user_sync_device', return_value=(None, None)):
            pulled = orders_pull(request)
        self.assertEqual(pulled.status_code, 200, pulled.data)
        unit = pulled.data['device_inventory'][0]
        self.assertEqual(unit['imei'], '123456789012345')
        self.assertEqual(unit['supplier_server_id'], self.supplier.pk)
        self.assertFalse(unit['available'])
        sale_id = sale.data['applied'][0]['server_order_id']
        retry = self.push(3, 'sale', 110, '123456789012345', sale_id)
        self.assertEqual(retry.status_code, 200, retry.data)
        self.assertEqual(self.balance(), 600)
        conflicting = self.push(4, 'sale', 110, '123456789012345', client='second-pos')
        self.assertNotEqual(conflicting.status_code, 200)
        self.assertEqual(Order.objects.filter(store=self.store, transaction_type='sale').count(), 1)
        returned = self.push(5, 'sale_return', 110, '123456789012345')
        self.assertEqual(returned.status_code, 200, returned.data)
        self.assertEqual(self.balance(), 500)

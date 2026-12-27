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
    def test_duplicate_imei_reports_local_invoice_and_existing_server_invoice(self):
        devices = [{'imei': '111111111111111', 'ownership': 'owned'}]
        first = self.push(901, 'purchase', 100, devices=devices)
        self.assertEqual(first.status_code, 200, first.data)
        existing = first.data['applied'][0]['server_order_id']
        duplicate = self.push(902, 'purchase', 100, devices=devices, client='other-pos')
        self.assertEqual(duplicate.status_code, 409, duplicate.data)
        self.assertIn('المحلية رقم 902', duplicate.data['detail'])
        self.assertIn('في السيرفر', duplicate.data['detail'])
        self.assertNotIn('IMEI already received', duplicate.data['detail'])
        references = duplicate.data['conflict']['invoices']
        self.assertEqual([x['local_order_id'] for x in references if x['location'] == 'local'], [902])
        self.assertEqual([x['server_order_id'] for x in references if x['location'] == 'server'], [existing])
        self.assertEqual(Order.objects.filter(store=self.store).count(), 1)

    def test_grouped_purchase_retry_does_not_receive_devices_twice(self):
        devices = [{'imei': '111111111111111', 'ownership': 'owned'}]
        first = self.push(801, 'purchase', 100, devices=devices)
        self.assertEqual(first.status_code, 200, first.data)
        server_id = first.data['applied'][0]['server_order_id']
        for known_id in (None, server_id):
            retry = self.push(801, 'purchase', 100, devices=devices, server_id=known_id)
            self.assertEqual(retry.status_code, 200, retry.data)
            self.assertEqual(retry.data['applied'][0]['server_order_id'], server_id)
        self.assertEqual(Order.objects.filter(store=self.store).count(), 1)

    def setUp(self):
        owner = User.objects.create_user(username='consignment-test')
        self.store = Store.objects.create(owner=owner, name='Test', slug='consignment-test', pricing_currency='USD')
        self.warehouse, _ = Warehouse.objects.get_or_create(store=self.store, is_main=True, defaults={'name': 'Main'})
        self.supplier = Supplier.objects.create(store=self.store, name='Supplier')
        self.customer = Customer.objects.create(store=self.store, name='Customer')
        self.product = Product.objects.create(store=self.store, name='Phone', price=110, stock=0)

    def push(self, local_id, kind, amount, imei=None, server_id=None, client='consignment-test', base='USD', rate=1, quantity=1, batch=None, party=None, buy_cost=0, devices=None, ownership='owned'):
        base_amount = amount if base == 'USD' else amount * rate
        money = lambda values: json.dumps({'version': 1, 'currency': 'USD', 'values': values})
        line_input = json.loads(money({'price': str(amount), 'quantity': '1', 'total': str(amount)}))
        if imei:
            line_input['device'] = {'imei': imei, 'ownership': 'consignment'}
        if devices:
            line_input['device'] = {'imei': devices[0]['imei'], 'ownership': ownership, 'units': devices}
        if batch is not None:
            line_input['consignment'] = batch
        line_input['values']['total'] = str(amount * quantity)
        line_input['values']['quantity'] = str(quantity)
        request = APIRequestFactory().post('/', {'merchant_id': self.store.pk, 'orders': [{
            'local_order_id': local_id, 'sync_client_id': client, 'server_order_id': server_id,
            'transaction_type': kind, 'status': 'completed', 'amount': base_amount * quantity, 'payment': 0,
            'created_at': '2026-12-03T08:00:00Z',
            'base_currency': base, 'payment_currency': 'USD', 'exchange_rate': rate,
            'supplier_server_id': (party or self.supplier).pk if kind.startswith('purchase') else None,
            'customer_server_id': self.customer.pk if kind.startswith('sale') else None,
            'warehouse_server_id': self.warehouse.pk,
            'input_data': money({'subtotal': str(amount * quantity), 'discount': '0', 'payment': '0', 'total': str(amount * quantity)}),
            'items': [{'local_item_id': 1, 'product_server_id': self.product.pk,
                'quantity': quantity, 'price': base_amount, 'buy_price': buy_cost, 'direction': 1 if kind in ('purchase', 'sale_return') else -1,
                'input_data': json.dumps(line_input)}]}]}, format='json')
        with patch('mobile_sync.views._ensure_store_user_sync_device', return_value=(None, None)):
            return orders_push(request)

    def balance(self):
        return float(PartyFxState.objects.get(store=self.store, party_kind='supplier', party_id=self.supplier.pk).snapshot['base_balance'])

    def test_grouped_owned_devices_sync_history_cost_and_retry(self):
        devices = [{'imei': '111111111111111', 'imei2': '111111111111112', 'ownership': 'owned'},
                   {'imei': '222222222222222', 'ownership': 'owned'}]
        receipt = self.push(501, 'purchase', 100, quantity=2, devices=devices)
        self.assertEqual(receipt.status_code, 200, receipt.data)
        sold = self.push(502, 'sale', 120, quantity=2, devices=devices)
        self.assertEqual(sold.status_code, 200, sold.data)
        sale_id = sold.data['applied'][0]['server_order_id']
        line = Order.objects.get(pk=sale_id).items.get()
        self.assertEqual(float(line.buy_price), 100)
        self.assertEqual(float(line.quantity), 2)
        retried = self.push(502, 'sale', 120, server_id=sale_id, quantity=2, devices=devices)
        self.assertEqual(retried.status_code, 200, retried.data)
        from orders.consignment import stock_snapshot
        stock = stock_snapshot(self.store)
        self.assertEqual(len(stock), 2)
        self.assertEqual([e['kind'] for e in stock[0]['history']], ['purchase', 'sale'])
        conflict = self.push(503, 'sale', 120, quantity=2, devices=devices, client='another-pos')
        self.assertEqual(conflict.status_code, 409, conflict.data)
        self.assertEqual(Order.objects.filter(store=self.store).count(), 2)

    def test_grouped_consignment_and_alias_collision_roll_back(self):
        devices = [{'imei': '111111111111111', 'imei2': '111111111111112', 'ownership': 'consignment'},
                   {'imei': '222222222222222', 'ownership': 'consignment'}]
        receipt = self.push(601, 'purchase', 100, quantity=2, devices=devices, ownership='consignment')
        self.assertEqual(receipt.status_code, 200, receipt.data)
        self.assertEqual(self.balance(), 0)
        sold = self.push(602, 'sale', 120, quantity=2, devices=devices, ownership='consignment')
        self.assertEqual(sold.status_code, 200, sold.data)
        self.assertEqual(self.balance(), 200)
        duplicate = self.push(603, 'purchase', 100, imei='111111111111112')
        self.assertEqual(duplicate.status_code, 409, duplicate.data)
        self.assertEqual(self.balance(), 200)

    def test_tracking_product_requires_numbers_without_reinterpreting_history(self):
        historic = self.push(701, 'purchase', 100)
        self.assertEqual(historic.status_code, 200, historic.data)
        self.product.input_data = json.dumps({'version': 1, 'currency': 'USD', 'values': {'imei_tracking': '1'}})
        self.product.save(update_fields=['input_data'])
        rejected = self.push(702, 'sale', 120)
        self.assertEqual(rejected.status_code, 409, rejected.data)
        self.assertEqual(Order.objects.filter(store=self.store).count(), 1)

    def test_quantity_batches_sync_retry_partial_returns_inventory_and_conflicting_pos(self):
        result = self.push(10, 'purchase', 3, quantity=20,
            batch={'ownership': 'consignment', 'lot_id': 'chargers'})
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(self.balance(), 0)
        sold = self.push(11, 'sale', 5, quantity=4)
        self.assertEqual(sold.status_code, 200, sold.data)
        self.assertEqual(self.balance(), 12)
        sale_id = sold.data['applied'][0]['server_order_id']
        line = Order.objects.get(pk=sale_id).items.get()
        self.assertEqual(float(line.buy_price), 3)
        captured = json.loads(line.input_data)['consignment']
        self.assertEqual(captured['allocations'][0]['lot_id'], 'chargers')
        retried = self.push(11, 'sale', 5, quantity=4, server_id=sale_id, batch=captured)
        self.assertEqual(retried.status_code, 200, retried.data)
        self.assertEqual(self.balance(), 12)
        returned = self.push(12, 'sale_return', 5, quantity=2)
        self.assertEqual(returned.status_code, 200, returned.data)
        self.assertEqual(self.balance(), 6)
        returned = self.push(13, 'purchase_return', 3, quantity=3)
        self.assertEqual(returned.status_code, 200, returned.data)
        self.assertEqual(self.balance(), 6)
        from orders.consignment import stock_snapshot
        lot = next(lot for lot in stock_snapshot(self.store) if lot.get('kind') == 'lot')
        self.assertEqual(float(lot['remaining']), 15)
        request = APIRequestFactory().get('/', {'merchant_id': self.store.pk})
        with patch('mobile_sync.views._ensure_store_user_sync_device', return_value=(None, None)):
            pulled = orders_pull(request)
        self.assertEqual(pulled.status_code, 200, pulled.data)
        self.assertEqual(pulled.data['device_inventory'], [])
        self.assertEqual(float(pulled.data['consignment_inventory'][0]['remaining']), 15)
        self.client.force_login(self.store.owner)
        inventory = self.client.get(reverse('dashboard:inventory_list', kwargs={'store_slug': self.store.slug}))
        self.assertEqual(inventory.status_code, 200)
        self.assertEqual(float(inventory.context['page_obj'][0].consignment_quantity), 15)
        self.assertEqual(float(inventory.context['total_inventory_value']), 0)
        conflict = self.push(14, 'sale', 5, quantity=16, client='another-pos')
        self.assertEqual(conflict.status_code, 409, conflict.data)
        self.assertEqual(self.balance(), 6)

    def test_quantity_lot_native_currency_and_immutable_source_cost(self):
        result = self.push(20, 'purchase', 3, quantity=20, base='SYP', rate=140,
            batch={'ownership': 'consignment', 'lot_id': 'foreign-chargers'})
        self.assertEqual(result.status_code, 200, result.data)
        receipt_id = result.data['applied'][0]['server_order_id']
        self.assertEqual(self.balance(), 0)
        result = self.push(21, 'sale', 5, quantity=4, base='SYP', rate=160)
        self.assertEqual(result.status_code, 200, result.data)
        state = PartyFxState.objects.get(store=self.store, party_kind='supplier', party_id=self.supplier.pk)
        self.assertEqual(float(state.snapshot['usd_balance']), 12)
        self.assertEqual(float(state.snapshot['syp_balance']), 0)
        changed = self.push(20, 'purchase', 4, quantity=20, base='SYP', rate=140,
            server_id=receipt_id, batch={'ownership': 'consignment', 'lot_id': 'foreign-chargers'})
        self.assertEqual(changed.status_code, 409, changed.data)

    def test_quantity_fifo_manual_supplier_and_ambiguous_returns(self):
        other = Supplier.objects.create(store=self.store, name='Other')
        self.assertEqual(self.push(30, 'purchase', 7, quantity=4).status_code, 200)
        result = self.push(31, 'purchase', 3, quantity=20, party=other,
            batch={'ownership': 'consignment', 'lot_id': 'other-lot'})
        self.assertEqual(result.status_code, 200, result.data)
        result = self.push(32, 'sale', 5, quantity=2, batch={'selected_lot': 'other-lot'})
        self.assertEqual(result.status_code, 200, result.data)
        self.product.refresh_from_db()
        self.assertEqual(float(self.product.get_avg_buy_price()), 7)
        result = self.push(33, 'sale', 10, quantity=4, buy_cost=7)
        self.assertEqual(result.status_code, 200, result.data)
        line = Order.objects.get(pk=result.data['applied'][0]['server_order_id']).items.get()
        self.assertEqual(float(line.buy_price), 7)
        ambiguous = self.push(34, 'sale_return', 10, quantity=1)
        self.assertEqual(ambiguous.status_code, 409, ambiguous.data)
        result = self.push(35, 'sale_return', 5, quantity=2, batch={'selected_lot': 'other-lot'})
        self.assertEqual(result.status_code, 200, result.data)
        result = self.push(36, 'sale_return', 10, quantity=4, buy_cost=7, batch={'selected_lot': 'owned'})
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(self.balance(), 28)
        state = PartyFxState.objects.get(store=self.store, party_kind='supplier', party_id=other.pk)
        self.assertEqual(float(state.snapshot['base_balance']), 0)

    def test_owned_stock_movements_and_protection_against_unallocated_consumption(self):
        from stores.models import StockMovement
        from orders.consignment import refresh, ConsignmentConflict
        from django.db import transaction
        from datetime import datetime, timezone
        StockMovement.objects.create(store=self.store, product=self.product, warehouse=self.warehouse,
            movement_type='manual', quantity_change=2, occurred_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
        result = self.push(40, 'purchase', 3, quantity=20,
            batch={'ownership': 'consignment', 'lot_id': 'stock-lot'})
        self.assertEqual(result.status_code, 200, result.data)
        result = self.push(41, 'sale', 5, quantity=4, buy_cost=7)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(self.balance(), 6)
        with self.assertRaises(ConsignmentConflict):
            with transaction.atomic():
                StockMovement.objects.create(store=self.store, product=self.product, warehouse=self.warehouse,
                    movement_type='manual', quantity_change=-20, occurred_at=datetime(2030, 1, 1, tzinfo=timezone.utc))
                refresh(self.store)
        self.assertEqual(StockMovement.objects.filter(store=self.store).count(), 1)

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

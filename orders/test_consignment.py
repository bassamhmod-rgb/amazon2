import json
import unittest
from datetime import datetime, timezone
from decimal import Decimal as D
from types import SimpleNamespace as NS
from .consignment import replay, ledger_document


def invoice(pk, kind, imei=None, price=100, ownership='consignment', supplier=7):
    line = NS(input_data=json.dumps({'device': {'imei': imei, 'ownership': ownership}})
        if imei else None, quantity=D(1), bonus_quantity=D(0), price=D(price),
        product_id=3, warehouse_id=5)
    return NS(pk=pk, transaction_type=kind, document_kind=1, status='completed',
        supplier_id=supplier if kind.startswith('purchase') else None,
        base_currency='USD', exchange_rate=D(1), discount=D(0), shipping_cost=D(0),
        warehouse_id=5, items=NS(all=lambda: [line]), created_at=datetime.now(timezone.utc))


class ConsignmentReplayTests(unittest.TestCase):
    def grouped(self, pk, kind, numbers, price=100, ownership='owned'):
        order = invoice(pk, kind, numbers[0][0], price, ownership)
        line = order.items.all()[0]
        entries = [dict(imei=first, ownership=ownership, **({'imei2': second} if second else {}))
            for first, second in numbers]
        line.input_data = json.dumps({'device': dict(imei=entries[0]['imei'], ownership=ownership, units=entries),
            'currency': 'USD', 'values': {'total': str(price * len(entries))}})
        line.quantity = D(len(entries))
        return order

    def test_grouped_owned_purchase_sale_and_history(self):
        numbers = [('111111111111111', '111111111111112'), ('222222222222221', None)]
        purchase = self.grouped(1, 'purchase', numbers)
        sale = self.grouped(2, 'sale', numbers, 120)
        stock, effects = replay([purchase, sale])
        self.assertEqual(len(stock), 2)
        self.assertEqual(effects, {})
        self.assertEqual(stock[numbers[0][0]]['imei2'], numbers[0][1])
        self.assertEqual([e['kind'] for e in stock[numbers[0][0]]['history']], ['purchase', 'sale'])
        self.assertEqual(stock[numbers[1][0]]['cost'], '100')
        self.assertEqual(purchase.items.all()[0].quantity, D(2))

    def test_grouped_consignment_offsets_all_units_once(self):
        numbers = [('111111111111111', None), ('222222222222222', None)]
        purchase = self.grouped(1, 'purchase', numbers, ownership='consignment')
        sale = self.grouped(2, 'sale', numbers, 120, ownership='consignment')
        returned = self.grouped(3, 'sale_return', numbers, 120, ownership='consignment')
        stock, effects = replay([purchase, sale, returned])
        self.assertEqual([effects[pk][(7, 'USD')] for pk in [1, 2, 3]], [D(-200), D(200), D(-200)])
        self.assertTrue(all(u['available'] for u in stock.values()))

    def test_imei2_cannot_be_received_as_another_device(self):
        purchase = self.grouped(1, 'purchase', [('111111111111111', '111111111111112')])
        with self.assertRaisesRegex(ValueError, 'already received'):
            replay([purchase, invoice(2, 'purchase', '111111111111112', ownership='owned')])

    def test_duplicate_receipt_identifies_both_invoices(self):
        first = invoice(17, 'purchase', '111111111111111', ownership='owned')
        second = invoice(29, 'purchase', '111111111111111', ownership='owned')
        first.accounting_invoice_number = 101
        second.accounting_invoice_number = 202
        with self.assertRaisesRegex(ValueError, r'101.*17.*202.*29'):
            replay([first, second])

    def test_group_count_duplicate_alias_and_malformed_rejected(self):
        purchase = self.grouped(1, 'purchase', [('111111111111111', None), ('222222222222222', None)])
        purchase.items.all()[0].quantity = D(3)
        with self.assertRaisesRegex(ValueError, 'count'):
            replay([purchase])
        for numbers in [[('111111111111111', '111111111111111')],
                        [('111111111111111', None), ('111111111111111', None)],
                        [('bad', None)]]:
            with self.assertRaises(ValueError):
                replay([self.grouped(1, 'purchase', numbers)])

    def test_multi_sale_can_use_devices_from_different_cost_receipts(self):
        a = invoice(1, 'purchase', '111111111111111', 90, ownership='owned')
        b = invoice(2, 'purchase', '222222222222222', 110, ownership='owned')
        sale = self.grouped(3, 'sale', [('111111111111111', None), ('222222222222222', None)], 120)
        stock, _ = replay([a, b, sale])
        self.assertEqual([stock[n]['cost'] for n in stock], ['90', '110'])
        with self.assertRaises(ValueError):
            replay([a, b, sale, sale])
    def test_receipt_sale_return_and_supplier_return(self):
        imei = '123456789012345'
        receipt = invoice(1, 'purchase', imei)
        sale = invoice(2, 'sale', imei, 110)
        returned = invoice(3, 'sale_return', imei, 110)
        supplier_return = invoice(4, 'purchase_return', imei)
        stock, effects = replay([receipt, sale, returned, supplier_return])
        self.assertFalse(stock[imei]['available'])
        self.assertEqual([effects[pk][(7, 'USD')] for pk in range(1, 5)],
            [D(-100), D(100), D(-100), D(100)])
        self.assertEqual(replay([receipt, sale]), replay([receipt, sale]))

    def test_double_sale_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'already sold'):
            replay([invoice(1, 'purchase', '123456789012345'),
                invoice(2, 'sale', '123456789012345'), invoice(3, 'sale', '123456789012345')])

    def test_missing_receipt_and_duplicate_receipt_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'receipt is unavailable'):
            replay([invoice(2, 'sale', '123456789012345')])
        with self.assertRaisesRegex(ValueError, 'already received'):
            replay([invoice(1, 'purchase', '123456789012345'), invoice(2, 'purchase', '123456789012345')])

    def test_owned_and_ordinary_inventory_does_not_create_debt(self):
        stock, effects = replay([invoice(1, 'purchase'),
            invoice(2, 'purchase', '123456789012345', ownership='owned'),
            invoice(3, 'sale', '123456789012345', ownership='owned')])
        self.assertEqual(effects, {})
        self.assertFalse(stock['123456789012345']['available'])

    def test_wrong_supplier_warehouse_and_ownership_are_rejected(self):
        receipt = invoice(1, 'purchase', '123456789012345')
        for field, value in [('supplier_id', 8), ('warehouse_id', 8)]:
            returned = invoice(2, 'purchase_return', '123456789012345')
            setattr(returned, field, value)
            if field == 'warehouse_id':
                returned.items.all()[0].warehouse_id = value
            with self.assertRaises(ValueError):
                replay([receipt, returned])
        with self.assertRaisesRegex(ValueError, 'ownership'):
            replay([receipt, invoice(2, 'sale', '123456789012345', ownership='owned')])

    def test_notice_offsets_receipt_without_cash_or_stock(self):
        order = invoice(1, 'purchase', '123456789012345')
        notice = ledger_document(order, 7, 'USD', D(-100))
        self.assertEqual(notice['amount'], '-100')
        self.assertEqual(notice['document_kind'], 2)
        self.assertEqual(notice['payment'], '0')
        self.assertEqual(notice, ledger_document(order, 7, 'USD', D(-100)))

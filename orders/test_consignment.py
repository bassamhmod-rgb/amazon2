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

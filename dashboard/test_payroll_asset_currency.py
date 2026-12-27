from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db.models import QuerySet
from django.test import TestCase

from dashboard.currency_conversion import CurrencyConversionError, execute_store_conversion
from dashboard.models import FixedAsset
from employees.models import Employee, SalaryPayment, SalaryPaymentVoucher
from stores.models import Store, StoreCurrencyConversionAudit


class PayrollAssetCurrencyTests(TestCase):
    def setUp(self):
        self.store = Store.objects.create(owner=User.objects.create_user(username='payroll-fx'),
            name='FX', slug='payroll-fx', exchange_rate=120)
        self.employee = Employee.objects.create(store=self.store, name='Employee', salary=1200)
        self.voucher = SalaryPaymentVoucher.objects.create(store=self.store, description='Wages')
        self.payment = SalaryPayment.objects.create(store=self.store, employee=self.employee,
            voucher=self.voucher, salary=1200, extra_amount=240, discount_amount=120,
            advance_amount=360, advance_installment_deduction=120, is_received=True)
        self.asset = FixedAsset.objects.create(store=self.store, name='Machine', value=1200,
            existed_before_program=False)

    def legacy(self):
        for obj in (self.employee, self.payment, self.asset):
            values = {'historical_exchange_rate': None}
            if hasattr(obj, 'payment_data'):
                values['payment_data'] = None
            obj.__class__.objects.filter(pk=obj.pk).update(**values)

    def test_legacy_rows_use_stored_current_rate_in_both_modes(self):
        self.legacy()
        execute_store_conversion(self.store.pk, 'SYP', 'USD', 240, False, 'preserve')
        for obj in (self.employee, self.payment, self.asset):
            obj.refresh_from_db()
            self.assertIsNone(obj.historical_exchange_rate)
        self.assertEqual(self.employee.salary, Decimal(10))
        self.assertEqual(self.asset.value, Decimal(10))
        self.assertEqual(self.payment.net_amount, Decimal(13))
        self.assertEqual(self.payment.payment_data['currency'], 'SYP')
        self.assertEqual(Decimal(self.payment.payment_data['amount']), Decimal(1560))
        self.assertEqual(Decimal(self.payment.payment_data['exchange_rate']), Decimal(120))
        audit = StoreCurrencyConversionAudit.objects.get()
        entry = next(row for row in audit.previous_values if row['model'] == 'employees.salarypayment')
        self.assertEqual(Decimal(entry['values']['salary']), Decimal(1200))
        self.assertIsNone(entry['values']['payment_data'])

    def test_historical_rates_and_native_payments_survive_round_trip(self):
        execute_store_conversion(self.store.pk, 'SYP', 'USD', 240, True, 'preserve')
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.value, Decimal(10))
        execute_store_conversion(self.store.pk, 'USD', 'SYP', 360, True, 'preserve')
        self.payment.refresh_from_db()
        self.asset.refresh_from_db()
        self.assertEqual(self.payment.salary, Decimal(1200))
        self.assertEqual(self.asset.value, Decimal(1200))
        self.assertEqual(Decimal(self.payment.payment_data['amount']), Decimal(1560))
        self.assertEqual(self.payment.payment_data['currency'], 'SYP')
        self.assertEqual(self.payment.historical_exchange_rate, Decimal(120))

    def test_selected_rate_changes_book_values_but_preserves_actual_cash(self):
        execute_store_conversion(self.store.pk, 'SYP', 'USD', 240, False, 'preserve')
        self.payment.refresh_from_db()
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.value, Decimal(5))
        self.assertEqual(self.payment.net_amount, Decimal('6.5'))
        self.assertEqual(Decimal(self.asset.payment_data['amount']), Decimal(1200))
        self.assertEqual(Decimal(self.payment.payment_data['amount']), Decimal(1560))

    def test_unpaid_payroll_has_no_native_payment_until_received(self):
        self.payment.is_received = False
        self.payment.save()
        execute_store_conversion(self.store.pk, 'SYP', 'USD', 240, True, 'preserve')
        self.payment.refresh_from_db()
        self.assertIsNone(self.payment.payment_data)
        self.store.refresh_from_db()
        self.payment.store = self.store
        self.payment.is_received = True
        self.payment.save(update_fields=['is_received'])
        self.assertEqual(self.payment.payment_data['currency'], 'USD')
        self.assertEqual(Decimal(self.payment.payment_data['amount']), Decimal(13))
        self.assertEqual(self.payment.historical_exchange_rate, Decimal(240))

    def test_fractional_asset_value_is_not_rounded_to_zero(self):
        FixedAsset.objects.filter(pk=self.asset.pk).update(value=1, historical_exchange_rate=16000)
        execute_store_conversion(self.store.pk, 'SYP', 'USD', 16000, True, 'preserve')
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.value, Decimal('0.0000625'))

    def test_description_edits_preserve_native_payment_and_amount_edits_capture_new_currency(self):
        execute_store_conversion(self.store.pk, 'SYP', 'USD', 240, False, 'preserve')
        self.store.refresh_from_db()
        self.asset.refresh_from_db()
        self.asset.store = self.store
        self.asset.name = 'Renamed'
        self.asset.save()
        self.assertEqual(self.asset.payment_data['currency'], 'SYP')
        self.assertEqual(Decimal(self.asset.payment_data['amount']), Decimal(1200))
        self.asset.value = Decimal(7)
        self.asset.save(update_fields=['value'])
        self.assertEqual(self.asset.payment_data['currency'], 'USD')
        self.assertEqual(Decimal(self.asset.payment_data['amount']), Decimal(7))
        self.assertEqual(self.asset.historical_exchange_rate, Decimal(240))

    def test_invalid_rate_and_failure_after_payroll_write_roll_back_everything(self):
        Employee.objects.filter(pk=self.employee.pk).update(historical_exchange_rate=0)
        with self.assertRaises(CurrencyConversionError):
            execute_store_conversion(self.store.pk, 'SYP', 'USD', 240, False, 'preserve')
        Employee.objects.filter(pk=self.employee.pk).update(historical_exchange_rate=120)
        original = QuerySet.update
        def fail(query, **values):
            if query.model is Employee:
                raise RuntimeError('write failure')
            return original(query, **values)
        with patch.object(QuerySet, 'update', fail):
            with self.assertRaises(RuntimeError):
                execute_store_conversion(self.store.pk, 'SYP', 'USD', 240, True, 'preserve')
        self.asset.refresh_from_db()
        self.store.refresh_from_db()
        self.assertEqual(self.asset.value, Decimal(1200))
        self.assertEqual(self.store.pricing_currency, 'SYP')
        self.assertFalse(StoreCurrencyConversionAudit.objects.exists())

from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase

from employees.models import SalaryPaymentVoucher
from stores.models import Store
from .views import (
    _apply_employee_change, _apply_fixed_asset_change, _apply_salary_payment_change,
    _serialize_employee, _serialize_fixed_asset, _serialize_salary_payment,
)


class HistoricalExchangeRateSyncTests(TestCase):
    def setUp(self):
        self.store = Store.objects.create(
            owner=User.objects.create_user(username="rates-owner"), name="Rates", slug="rates-shop")

    def test_rates_round_trip_and_old_client_does_not_erase_them(self):
        employee, _ = _apply_employee_change(self.store, {"name": "A", "salary": 10,
                                                          "historical_exchange_rate": 12000})
        asset, _ = _apply_fixed_asset_change(self.store, {"name": "B", "value": 10,
                                                          "historical_exchange_rate": 12000})
        voucher = SalaryPaymentVoucher.objects.create(store=self.store, description="C")
        payload = {"employee_id": employee.pk, "voucher_id": voucher.pk, "salary": 10,
                   "historical_exchange_rate": 12000}
        payment, _ = _apply_salary_payment_change(self.store, payload)
        for obj, serialize in ((employee, _serialize_employee), (asset, _serialize_fixed_asset),
                               (payment, _serialize_salary_payment)):
            self.assertEqual(serialize(obj)["historical_exchange_rate"], 12000)
        del payload["historical_exchange_rate"]
        updated, _ = _apply_salary_payment_change(self.store, payload, server_id=payment.pk)
        self.assertEqual(updated.historical_exchange_rate, Decimal(12000))

    def test_invalid_rate_is_rejected(self):
        with self.assertRaises(ValueError):
            _apply_fixed_asset_change(self.store, {"name": "B", "historical_exchange_rate": -1})

    def test_old_client_creation_does_not_invent_historical_evidence(self):
        employee, _ = _apply_employee_change(self.store, {'name': 'Legacy employee', 'salary': 10})
        asset, _ = _apply_fixed_asset_change(self.store, {'name': 'Legacy asset', 'value': 10,
                                                        'existed_before_program': False})
        self.assertIsNone(employee.historical_exchange_rate)
        self.assertIsNone(asset.historical_exchange_rate)
        self.assertIsNone(asset.payment_data)

    def test_native_payment_round_trip_and_explicit_unknown_rate(self):
        payment = {'version': 1, 'currency': 'SYP', 'amount': '1200', 'exchange_rate': '120'}
        asset, _ = _apply_fixed_asset_change(self.store, {'name': 'Asset', 'value': 5,
            'historical_exchange_rate': 120, 'payment_data': payment, 'existed_before_program': False})
        self.assertEqual(_serialize_fixed_asset(asset)['payment_data'], payment)
        asset, _ = _apply_fixed_asset_change(self.store, {'name': 'Asset', 'value': 5,
            'historical_exchange_rate': None, 'payment_data': payment, 'existed_before_program': False}, server_id=asset.pk)
        self.assertIsNone(asset.historical_exchange_rate)
        self.assertEqual(_serialize_fixed_asset(asset)['payment_data'], payment)
        with self.assertRaises(ValueError):
            _apply_fixed_asset_change(self.store, {'name': 'Asset', 'value': 999,
                'payment_data': {**payment, 'exchange_rate': 'NaN'}}, server_id=asset.pk)
        asset.refresh_from_db()
        self.assertEqual(asset.value, Decimal(5))

from django.contrib import admin
from django.test import SimpleTestCase

from stores.admin import StoreAdmin
from stores.models import Store


class StoreCurrencyAdminTests(SimpleTestCase):
    def test_existing_store_currency_cannot_be_edited_in_general_admin(self):
        store_admin = StoreAdmin(Store, admin.site)
        self.assertIn("pricing_currency", store_admin.get_readonly_fields(None, Store(pk=1)))
        self.assertNotIn("pricing_currency", store_admin.get_readonly_fields(None))

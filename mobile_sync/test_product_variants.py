import json
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.db.models.deletion import ProtectedError
from products.models import Product
from products.variants import validate_product_variant, variant_metadata, ensure_stock_product
from stores.models import Store
from .views import _apply_product_change, _serialize_product


class ProductVariantSyncTests(TestCase):
    def setUp(self):
        owner = get_user_model().objects.create_user(username="variants-owner")
        self.store = Store.objects.create(owner=owner, name="Variants", slug="variants")
        self.family = "ab" * 16

    def source(self, role="sku", *, color="Red"):
        variant = dict(version=1, role=role, family_id=self.family)
        if role == "sku":
            variant.update(attributes={"Color": color}, barcode=color.upper())
        else:
            variant["options"] = {"Color": ["Red", "Blue"]}
        return json.dumps(dict(version=1, currency="USD", values={"price": "10"}, variant=variant))

    def test_disable_empty_parent_but_keep_family_with_barcode_free_sku(self):
        parent = self.product("Shirt", self.source("parent"))
        ordinary = json.dumps(dict(version=1, currency="USD", values={"price": "10"}))

        def update(raw):
            return _apply_product_change(self.store, dict(name="Shirt", price=10,
                input_data=raw, stock=0), server_id=parent.pk)[0]

        self.assertIsNone(variant_metadata(update(ordinary).input_data))
        update(self.source("parent"))
        sku = json.loads(self.source())
        del sku["variant"]["barcode"]
        self.product("Shirt - Red", json.dumps(sku))
        with self.assertRaises(ValueError):
            update(ordinary)

    def test_imei_openings_refused_and_historical_stock_preserved(self):
        raw = json.dumps(dict(version=1, currency="USD",
                              values={"price": "10", "imei_tracking": "1"}))
        for stock in (1, Decimal("0.5")):
            with self.assertRaises(ValueError):
                _apply_product_change(self.store, dict(name="Phone", price=10,
                    input_data=raw, stock=stock))
        phone = self.product("Phone", raw)
        Product.objects.filter(pk=phone.pk).update(stock=3)
        _apply_product_change(self.store, dict(name="Phone", price=12,
            input_data=raw, stock=3), server_id=phone.pk)
        phone.refresh_from_db()
        self.assertEqual(phone.stock, 3)
        with self.assertRaises(ValueError):
            _apply_product_change(self.store, dict(name="Phone", price=12,
                input_data=raw, stock=4), server_id=phone.pk)

    def product(self, name, source):
        return _apply_product_change(self.store,
            dict(name=name, price=10, input_data=source, stock=0))[0]

    def test_family_and_skus_roundtrip_without_local_foreign_keys_or_duplicate_retries(self):
        parent = self.product("Shirt", self.source("parent"))
        red = self.product("Shirt - Red", self.source())
        blue = self.product("Shirt - Blue", self.source(color="Blue"))
        for product in (parent, red, blue):
            serialized = _serialize_product(product)
            self.assertEqual(variant_metadata(serialized["input_data"])["family_id"], self.family)
            retry = _apply_product_change(self.store, dict(name=product.name,
                price=11, stock=0, input_data=product.input_data), server_id=product.pk)
            self.assertEqual(retry[0].pk, product.pk)
        self.assertEqual(Product.objects.filter(store=self.store).count(), 3)
        self.assertEqual(set(Product.objects.storefront_visible().values_list("pk", flat=True)),
                         {red.pk, blue.pk})
        self.assertFalse(parent.is_storefront_visible)
        self.assertTrue(red.is_storefront_visible)

    def test_opening_stock_and_family_reassignment_or_removal_are_refused(self):
        sku = self.product("Shirt - Red", self.source())
        for source in (None, self.source(color="Blue")):
            with self.assertRaises(ValueError):
                _apply_product_change(self.store, dict(name=sku.name, price=99,
                    stock=0, input_data=source), server_id=sku.pk)
        for opening in (Decimal("1"), Decimal("0.5")):
            with self.assertRaises(ValueError):
                validate_product_variant(raw=sku.input_data, previous=sku.input_data, stock=opening)
        sku.refresh_from_db()
        self.assertEqual(sku.price, 10)

    def test_duplicate_combination_is_refused_but_price_edits_remain_allowed(self):
        sku = self.product("Shirt - Red", self.source())
        with self.assertRaises(ValueError):
            self.product("Another name", self.source())
        sku.price = 12
        sku.save()
        self.assertEqual(Product.objects.get(pk=sku.pk).price, 12)
        with self.assertRaises(ProtectedError):
            sku.delete()

    def test_parent_cannot_be_used_as_a_stock_item(self):
        parent = self.product("Shirt", self.source("parent"))
        with self.assertRaises(ValueError):
            ensure_stock_product(parent)
        sku = self.product("Shirt - Red", self.source())
        ensure_stock_product(sku)

    def test_ordinary_product_behavior_is_unchanged(self):
        ordinary = Product.objects.create(store=self.store, name="Ordinary", price=3, stock=7)
        ordinary.price = 5
        ordinary.save()
        self.assertEqual(ordinary.real_stock, 7)
        self.assertTrue(ordinary.is_storefront_visible)
        ensure_stock_product(ordinary)
        with self.assertRaises(ValueError):
            validate_product_variant(raw=self.source("parent"), stock=0,
                product=ordinary, store=self.store)

    def test_parent_rename_and_stop_follow_through_to_skus(self):
        parent = self.product("Shirt", self.source("parent"))
        sku = self.product("Shirt - Red", self.source())
        parent.name = "New shirt"
        parent.active = False
        parent.save()
        sku.refresh_from_db()
        self.assertEqual(sku.name, "New shirt — Color: Red")
        self.assertFalse(sku.active)
        self.assertEqual(variant_metadata(sku.input_data)["family_id"], self.family)

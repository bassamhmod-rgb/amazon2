from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIRequestFactory
from accounts.models import Customer, Supplier
from stores.models import Store
from .models import PartyAccountLink
from .party_links import sync
from .customer_resolution import resolve_customers, snapshot_token
from .views import _serialize_customer


class PartyAccountLinkTests(TestCase):
    def setUp(self):
        owner = User.objects.create_user(username='party-link-owner')
        self.store = Store.objects.create(owner=owner, name='Shop', slug='party-link')
        self.customer = Customer.objects.create(store=self.store, name='Customer name', phone='111', opening_balance=100)
        self.supplier = Supplier.objects.create(store=self.store, name='Different supplier name', opening_balance=60)
        self.change = {'link_key': '1' * 32, 'mutation_key': '2' * 32,
                       'customer_id': self.customer.pk, 'supplier_id': self.supplier.pk,
                       'revision': 0, 'deleted': False}

    def call(self, changes=None, owner=True, permissions=None):
        request = APIRequestFactory().post('/', {'merchant_id': self.store.pk,
            'changes': changes or []}, format='json')
        actor = SimpleNamespace(is_owner=owner, permissions=permissions or {})
        with patch('mobile_sync.views._ensure_store_user_sync_device', return_value=(actor, None)):
            return sync(request)

    def test_explicit_relationship_does_not_change_accounts_and_retries_are_idempotent(self):
        for _ in range(2):
            response = self.call([self.change])
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.data['applied'][0]['revision'], 1)
        self.assertEqual(PartyAccountLink.objects.count(), 1)
        self.customer.refresh_from_db()
        self.supplier.refresh_from_db()
        self.assertEqual(self.customer.opening_balance, 100)
        self.assertEqual(self.supplier.opening_balance, 60)
        self.customer.name = 'Renamed'
        self.customer.save()
        self.assertEqual(self.call().data['items'][0]['customer_id'], self.customer.pk)

    def test_cross_store_and_duplicate_accounts_are_rejected_atomically(self):
        self.call([self.change])
        duplicate = {**self.change, 'link_key': '3' * 32, 'mutation_key': '4' * 32}
        self.assertEqual(self.call([duplicate]).status_code, 409)
        other_owner = User.objects.create_user(username='party-link-other')
        other = Store.objects.create(owner=other_owner, name='Other', slug='party-other')
        foreign = Supplier.objects.create(store=other, name='Foreign')
        self.assertEqual(self.call([{**duplicate, 'supplier_id': foreign.pk}]).status_code, 409)
        self.assertEqual(PartyAccountLink.objects.count(), 1)

    def test_unlink_and_relink_apply_in_dependency_order_and_keep_tombstone(self):
        self.call([self.change])
        replacement = {**self.change, 'link_key': '3' * 32, 'mutation_key': '4' * 32}
        unlink = {**self.change, 'revision': 1, 'deleted': True, 'mutation_key': '5' * 32}
        response = self.call([replacement, unlink])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(sum(not x['deleted'] for x in response.data['items']), 1)
        self.assertTrue(response.data['items'][0]['deleted'])
        stale = {**self.change, 'revision': 1, 'mutation_key': '6' * 32}
        self.assertEqual(self.call([stale]).status_code, 409)
        self.assertTrue(PartyAccountLink.objects.get(link_key='1' * 32).deleted)

    def test_permissions_are_checked_for_both_sides(self):
        response = self.call([self.change], owner=False,
            permissions={'customers.view': True, 'suppliers.view': True, 'customers.edit': True})
        self.assertEqual(response.status_code, 403)
        self.call([self.change])
        self.assertEqual(self.call(owner=False).data['items'], [])

    def test_deleted_account_is_reported_as_unlinked_without_destroying_other_account(self):
        self.call([self.change])
        self.customer.delete()
        item = self.call().data['items'][0]
        self.assertTrue(item['deleted'])
        self.assertIsNone(item['customer_id'])
        self.assertTrue(Supplier.objects.filter(pk=self.supplier.pk).exists())

    def test_partial_batch_does_not_commit_on_conflict(self):
        bad = {**self.change, 'link_key': '3' * 32, 'mutation_key': '4' * 32,
               'supplier_id': 999999}
        self.assertEqual(self.call([self.change, bad]).status_code, 409)
        self.assertEqual(PartyAccountLink.objects.count(), 0)

    def test_explicit_customer_merge_preserves_the_relationship_by_identity(self):
        self.call([self.change])
        canonical = Customer.objects.create(store=self.store, name='Canonical', phone='222')
        data = {'operation_id': 'party-link-merge', 'keep_index': 0, 'records': []}
        for index, customer in enumerate([canonical, self.customer]):
            data['records'].append({'server_id': customer.pk, 'source_local_id': index + 10,
                'expected_token': snapshot_token(customer), 'name': customer.name,
                'phone': customer.phone, 'balance': str(customer.balance),
                'opening_balance': str(customer.opening_balance)})
        resolve_customers(self.store, data, _serialize_customer)
        link = PartyAccountLink.objects.get(link_key=self.change['link_key'])
        self.assertEqual(link.customer_id, canonical.pk)
        self.assertEqual(link.supplier_id, self.supplier.pk)
        self.assertEqual(link.revision, 2)

    def test_merging_customers_linked_to_different_suppliers_requires_explicit_unlink(self):
        self.call([self.change])
        other = Customer.objects.create(store=self.store, name='Other customer', phone='222')
        other_supplier = Supplier.objects.create(store=self.store, name='Other supplier')
        self.call([{**self.change, 'link_key': '3' * 32, 'mutation_key': '4' * 32,
                    'customer_id': other.pk, 'supplier_id': other_supplier.pk}])
        data = {'operation_id': 'ambiguous-link-merge', 'keep_index': 0, 'records': []}
        for index, customer in enumerate([self.customer, other]):
            data['records'].append({'server_id': customer.pk, 'source_local_id': index + 10,
                'expected_token': snapshot_token(customer), 'name': customer.name,
                'phone': customer.phone, 'balance': str(customer.balance),
                'opening_balance': str(customer.opening_balance)})
        with self.assertRaises(ValueError):
            resolve_customers(self.store, data, _serialize_customer)
        self.assertEqual(PartyAccountLink.objects.filter(deleted=False).count(), 2)
        self.assertTrue(Customer.objects.filter(pk=other.pk).exists())


    def test_pos_reads_relationship_ids_without_permission_to_manage(self):
        self.call([self.change])
        permissions = {'customers.view': True, 'customers.edit': True}
        response = self.call(owner=False, permissions=permissions)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['items'][0]['customer_id'], self.customer.pk)
        self.assertEqual(self.call([self.change], owner=False,
            permissions=permissions).status_code, 403)

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIRequestFactory
from accounts.models import StoreUser, ensure_owner_store_user
from stores.models import Store
from .views import replace_default_manager_password, store_user_login


class DefaultManagerPasswordTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='default-owner', password='12345')
        self.store = Store.objects.create(owner=self.owner, name='Default', slug='default-password')
        ensure_owner_store_user(self.store)
        self.factory = APIRequestFactory()

    def change(self, new='abcde', **overrides):
        data = dict(merchant_id=self.store.pk, identifier=self.owner.username,
                    password='12345', new_password=new)
        data.update(overrides)
        return replace_default_manager_password(self.factory.post('/', data, format='json'))

    def test_change_updates_owner_and_profiles_and_login(self):
        response = self.change()
        self.assertEqual(response.status_code, 200)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password('abcde'))
        for profile in StoreUser.objects.filter(auth_user=self.owner):
            self.assertEqual(profile.password, response.data['password_hash'])
        login = store_user_login(self.factory.post('/', dict(
            merchant_id=self.store.pk, identifier=self.owner.username, password='abcde'), format='json'))
        self.assertEqual(login.status_code, 200)
        self.assertEqual(self.change('other').status_code, 401)

    def test_reject_short_default_and_wrong_credentials(self):
        for password in ['1234', '12345', '     ', ' 12345 ']:
            self.assertEqual(self.change(password).status_code, 400)
        self.assertEqual(self.change(password='wrong').status_code, 401)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password('12345'))

    def test_seller_default_login_is_unchanged_and_cannot_change_owner(self):
        seller = StoreUser.objects.create(store=self.store, name='Seller', identifier='seller')
        seller.set_password('12345')
        seller.save()
        self.assertEqual(self.change(identifier='seller').status_code, 401)
        login = store_user_login(self.factory.post('/', dict(
            merchant_id=self.store.pk, identifier='seller', password='12345'), format='json'))
        self.assertEqual(login.status_code, 200)
        self.assertEqual(self.change('12345x').status_code, 200)

    def test_reject_other_store_and_duplicate_password(self):
        other = User.objects.create_user(username='different-owner', password='12345')
        store = Store.objects.create(owner=other, name='Other', slug='other-owner-default')
        self.assertEqual(self.change(merchant_id=store.pk).status_code, 401)
        seller = StoreUser.objects.create(store=self.store, identifier='seller', name='Seller')
        seller.set_password('abcde')
        seller.save()
        self.assertEqual(self.change().status_code, 400)

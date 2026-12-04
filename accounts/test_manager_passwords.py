from django.contrib.auth.models import User
from django.test import TestCase
from accounts.forms import SignUpForm
from accounts.models import StoreUser, ensure_owner_store_user
from accounts.store_user_forms import StoreUserForm
from dashboard.account_views import OwnerAccountForm
from stores.models import Store


class ManagerPasswordPolicyTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='policy-owner', password='123')
        self.store = Store.objects.create(owner=self.owner, name='Policy', slug='password-policy')
        self.profile = ensure_owner_store_user(self.store)

    def user_form(self, profile, password):
        return StoreUserForm(data=dict(identifier=profile.identifier, name=profile.name,
                                      is_active='on', raw_password=password), instance=profile)

    def test_manager_edit_rejects_short_and_accepts_five(self):
        for password in ['1234', ' 1234 ']:
            form = self.user_form(self.profile, password)
            self.assertFalse(form.is_valid())
            self.assertIn('raw_password', form.errors)
        self.assertTrue(self.user_form(self.profile, 'abcde').is_valid())

    def test_blank_preserves_legacy_short_password(self):
        form = self.user_form(self.profile, '')
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password('123'))

    def test_employee_creation_and_edit_still_accept_short_password(self):
        employee = StoreUser(store=self.store, identifier='staff', name='Staff')
        form = self.user_form(employee, '12')
        self.assertTrue(form.is_valid(), form.errors)
        employee = form.save()
        form = self.user_form(employee, '1')
        self.assertTrue(form.is_valid(), form.errors)

    def test_owner_settings_apply_minimum_but_allow_username_only_edit(self):
        for password, valid in [('1234', False), ('abcde', True), ('', True)]:
            form = OwnerAccountForm(data=dict(username=self.owner.username,
                current_password='123', new_password=password, confirmation=password), owner=self.owner)
            self.assertEqual(form.is_valid(), valid, form.errors)

    def test_registration_applies_manager_minimum(self):
        for password, valid in [('1234', False), ('abcde', True)]:
            form = SignUpForm(data=dict(username='new-owner', email='new@example.com',
                                       password1=password, password2=password))
            self.assertEqual(form.is_valid(), valid, form.errors)
